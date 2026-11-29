"""Named indexes: configuration, source collection, reindexing, publication and cleanup."""

import json
from pathlib import Path
from unittest import mock

import pytest

from vitr import corpus, extensions, indexes, steps
from vitr.canonical import canonical, read_json, sha256
from vitr.config import Index, parse
from vitr.errors import ConfigError, VitrError

from helpers import CONFIG, INDEXES, FileRetriever, indexed_project, use_retriever

RECORD_KEYS = {"name", "id", "kind", "sources", "sources_sha256", "documents", "chunks", "built"}


@pytest.fixture
def project():
    project = indexed_project()
    yield project
    project.close()


def configured(indexes_table, **corpus):
    data = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]},
            "corpus": {"authorities": ["a.md"], "decisions": "d/", **corpus}}
    if indexes_table is not None:
        data["corpus"]["indexes"] = indexes_table
    return parse(Path("/project"), data)


def builds(project, name):
    directory = project.root / ".vitr/index" / name / "builds"
    return sorted(p.name for p in directory.iterdir()) if directory.is_dir() else []


# Configuration ----------------------------------------------------------

def test_named_indexes_parse_and_keep_retriever_settings():
    config = configured({"b-2": {"kind": "chroma", "sources": ["code"]},
                         "a_1": {"kind": "other", "sources": ["authorities", "decisions"], "model": "m", "depth": 3}})
    assert list(config.indexes) == ["a_1", "b-2"]
    assert config.indexes["a_1"] == Index("a_1", "other", ("authorities", "decisions"), {"model": "m", "depth": 3})
    assert config.indexes["b-2"].settings == {}
    assert configured(None).indexes == {}
    assert not hasattr(config, "index")


@pytest.mark.parametrize("table, message", [
    ({"": {"kind": "k", "sources": ["code"]}}, "name"),
    ({"a b": {"kind": "k", "sources": ["code"]}}, "name"),
    ({"a.b": {"kind": "k", "sources": ["code"]}}, "name"),
    ({"é": {"kind": "k", "sources": ["code"]}}, "name"),
    ({"x": "chroma"}, "must be a table"),
    ({"x": {"sources": ["code"]}}, "kind"),
    ({"x": {"kind": "", "sources": ["code"]}}, "kind"),
    ({"x": {"kind": 3, "sources": ["code"]}}, "kind"),
    ({"x": {"kind": "k"}}, "sources"),
    ({"x": {"kind": "k", "sources": []}}, "sources"),
    ({"x": {"kind": "k", "sources": "code"}}, "sources"),
    ({"x": {"kind": "k", "sources": ["code", 1]}}, "sources"),
    ({"x": {"kind": "k", "sources": ["tests"]}}, "unknown sources 'tests'"),
    ({"x": {"kind": "k", "sources": ["code", "code"]}}, "more than once"),
    ({"x": {"kind": "k", "sources": ["history"]}}, "does not configure"),
    ({"x": {"kind": "k", "sources": ["code"], "path": "somewhere"}}, "remove the location"),
    ({"x": {"kind": "k", "sources": ["code"], "collection": "c"}}, "remove the location"),
    ("chroma", "must map index names"),
])
def test_malformed_indexes_are_rejected(table, message):
    with pytest.raises(ConfigError, match=message):
        configured(table)


def test_removed_index_setting_is_rejected():
    with pytest.raises(ConfigError, match=r"\[corpus\.indexes\.<name>\].*vitr reindex"):
        configured(None, index={"kind": "chroma"})


# Source documents -------------------------------------------------------

def test_documents_cover_every_source_once_sorted_with_digest(project):
    project.write("vitr.toml", CONFIG.replace('topics = "docs/topics.toml"\n', 'topics = "docs/topics.toml"\n'
                  'history = "docs/history/"\npatterns = "docs/patterns/"\n')
                  .replace('include = ["src/**", "tests/**"]', 'include = ["**"]\nexclude = ["tests/**"]'))
    project.write("docs/history/0001.md", "# Past\n")
    project.write("docs/patterns/one.md", "# Pattern\n")
    project.write("docs/patterns/skip.bin", "binary")
    project.write(".gitignore", "ignored.py\n")
    project.write("ignored.py", "secret = 1\n")
    project.write("src/untracked.py", "x = 1\n")
    project.write(".vitr/runs/r/run.json", "{}")
    config = project.config()

    knowledge = corpus.documents(config, ("history", "authorities", "decisions", "patterns", "authorities"))
    assert [p for p, _ in knowledge] == ["docs/architecture.md", "docs/decisions/0001.md",
                                         "docs/history/0001.md", "docs/patterns/one.md"]
    code = [p for p, _ in corpus.documents(config, ("code",))]
    assert "src/app.py" in code and "src/untracked.py" in code and ".gitignore" in code
    assert not [p for p in code if p.startswith(("tests/", ".vitr/")) or p == "ignored.py"]
    assert code == sorted(code)
    both = corpus.documents(config, ("code", "decisions"))
    assert len(both) == len({p for p, _ in both}), "overlapping sources contribute a file once"

    expected = sha256(canonical([[path, sha256(text)] for path, text in knowledge]))
    assert corpus.digest(knowledge) == expected
    assert dict(knowledge)["docs/history/0001.md"] == "# Past\n"


def test_unreadable_sources_fail_plainly(project):
    config = project.config()
    (project.root / "docs/decisions/0002.md").write_bytes(b"\xff\xfe not utf-8")
    with pytest.raises(ConfigError, match="0002.md is not UTF-8"):
        corpus.documents(config, ("decisions",))
    (project.root / "docs/decisions/0002.md").unlink()
    (project.root / "docs/architecture.md").unlink()
    with pytest.raises(ConfigError, match="architecture.md does not exist"):
        corpus.documents(config, ("authorities",))


# Reindexing -------------------------------------------------------------

def test_reindex_builds_two_indexes_with_exact_records(project):
    config = project.config()
    with use_retriever():
        result = steps.reindex(config)
    assert result["status"] == "COMPLETE", result
    assert set(result) == {"step", "class", "status", "verdict", "indexes", "errors"}
    assert (result["step"], result["class"], result["verdict"], result["errors"]) == (
        "reindex", "deterministic", None, {})
    assert list(result["indexes"]) == ["code", "knowledge"]
    for name, sources in (("knowledge", ["authorities", "decisions"]), ("code", ["code"])):
        record = result["indexes"][name]
        assert set(record) == RECORD_KEYS | {"replaced"}
        assert record["replaced"] is None
        assert (record["name"], record["kind"], record["sources"]) == (name, "files", sources)
        documents = corpus.documents(config, tuple(sources))
        assert (record["documents"], record["chunks"]) == (len(documents), len(documents))
        assert record["sources_sha256"] == corpus.digest(documents)
        assert indexes.BUILT.match(record["built"]) and indexes.BUILD_ID.match(record["id"])
        current = read_json(project.root / ".vitr/index" / name / "current.json")
        assert current == {k: v for k, v in record.items() if k != "replaced"}
        assert builds(project, name) == [record["id"]]
    stored = json.loads((project.root / ".vitr/index/knowledge/builds" / result["indexes"]["knowledge"]["id"]
                         / "documents.json").read_text())
    assert [p for p, _ in stored] == ["docs/architecture.md", "docs/decisions/0001.md"]
    assert steps.exit_code(result) == 0


def test_rebuild_replaces_and_removes_the_previous_build_even_when_unchanged(project):
    config = project.config()
    with use_retriever():
        first = steps.reindex(config)["indexes"]["knowledge"]
        second = steps.reindex(config)["indexes"]["knowledge"]
    assert second["id"] != first["id"]
    assert second["replaced"] == first["id"]
    assert second["sources_sha256"] == first["sources_sha256"]
    assert builds(project, "knowledge") == [second["id"]]


def test_selection_rebuilds_only_the_named_indexes(project):
    config = project.config()
    with use_retriever():
        first = steps.reindex(config)["indexes"]
        selected = steps.reindex(config, ["knowledge", "knowledge"])
        assert list(selected["indexes"]) == ["knowledge"]
        assert read_json(project.root / ".vitr/index/code/current.json")["id"] == first["code"]["id"]
        assert builds(project, "code") == [first["code"]["id"]]
        both = steps.reindex(config, ["knowledge", "code"])
    assert list(both["indexes"]) == ["code", "knowledge"]


def test_unknown_selection_fails_before_mutation(project):
    config = project.config()
    with use_retriever():
        result = steps.reindex(config, ["knowledge", "missing"])
        assert (result["status"], result["indexes"]) == ("ERROR", {})
        assert "missing" in result["errors"]["$run"]
        assert not (project.root / ".vitr").exists()
        assert steps.reindex(config, "knowledge")["errors"]["$run"].startswith("The indexes to rebuild")
    assert steps.exit_code(result) == 3


def failing(names, error=RuntimeError("embedding offline")):
    class Failing(FileRetriever):
        def build(self, documents, directory):
            (Path(directory) / "partial").write_text("half")
            raise error

    return lambda config, name: Failing() if name in names else FileRetriever()


def test_failed_build_keeps_live_build_and_continues(project):
    config = project.config()
    with use_retriever():
        live = steps.reindex(config)["indexes"]["knowledge"]
    with use_retriever(failing({"knowledge"})):
        result = steps.reindex(config)
    assert result["status"] == "ERROR"
    assert list(result["errors"]) == ["knowledge"]
    assert "knowledge" in result["errors"]["knowledge"] and "embedding offline" in result["errors"]["knowledge"]
    assert list(result["indexes"]) == ["code"], "successful publications stay in the result"
    assert read_json(project.root / ".vitr/index/knowledge/current.json")["id"] == live["id"]
    assert builds(project, "knowledge") == [live["id"]], "the attempt's directory is removed"
    assert steps.exit_code(result) == 3


def test_failed_first_build_publishes_nothing(project):
    with use_retriever(failing({"code"}, VitrError("store refused"))):
        result = steps.reindex(project.config())
    assert list(result["errors"]) == ["code"] and list(result["indexes"]) == ["knowledge"]
    assert not (project.root / ".vitr/index/code/current.json").exists()
    assert builds(project, "code") == []


@pytest.mark.parametrize("counts", [{"chunks": -1}, {"chunks": True}, {"chunks": 1.0}, {"chunks": 1, "documents": 2},
                                    {}, None, [1]])
def test_invalid_build_results_are_rejected(project, counts):
    class Odd(FileRetriever):
        def build(self, documents, directory):
            return counts

    with use_retriever(lambda config, name: Odd()):
        result = steps.reindex(project.config(), ["code"])
    assert "exactly" in result["errors"]["code"]
    assert builds(project, "code") == []


def test_source_failure_names_the_index_and_continues(project):
    (project.root / "docs/architecture.md").unlink()
    with use_retriever():
        result = steps.reindex(project.config())
    assert "architecture.md does not exist" in result["errors"]["knowledge"]
    assert list(result["indexes"]) == ["code"]


def test_publication_failure_keeps_the_live_build(project):
    config = project.config()
    with use_retriever():
        live = steps.reindex(config)["indexes"]["code"]
        with mock.patch("vitr.indexes.write_json", side_effect=OSError("disk full")):
            result = steps.reindex(config, ["code"])
    assert "disk full" in result["errors"]["code"] and result["indexes"] == {}
    assert read_json(project.root / ".vitr/index/code/current.json")["id"] == live["id"]
    assert builds(project, "code") == [live["id"]]


def test_build_that_removes_its_directory_is_not_published(project):
    class Vanishing(FileRetriever):
        def build(self, documents, directory):
            Path(directory).rmdir()
            return {"chunks": 0}

    with use_retriever(lambda config, name: Vanishing()):
        result = steps.reindex(project.config(), ["code"])
    assert "disappeared" in result["errors"]["code"]
    assert not (project.root / ".vitr/index/code/current.json").exists()


def test_cleanup_failure_is_an_error_without_rollback(project):
    config = project.config()
    with use_retriever():
        steps.reindex(config)
        with mock.patch("vitr.indexes.remove_build", side_effect=OSError("busy device")):
            result = steps.reindex(config, ["code"])
    assert result["status"] == "ERROR"
    new = result["indexes"]["code"]["id"]
    assert "published build " + new in result["errors"]["code"] and "busy device" in result["errors"]["code"]
    assert read_json(project.root / ".vitr/index/code/current.json")["id"] == new


def test_unconfigured_storage_is_removed_and_lock_kept(project):
    with use_retriever():
        steps.reindex(project.config())
    stray = project.root / ".vitr/index/chroma.sqlite3"
    stray.write_text("old layout")
    project.write("vitr.toml", CONFIG + INDEXES.split("[corpus.indexes.code]")[0])
    with use_retriever():
        result = steps.reindex(project.config(), [])
    assert (result["status"], result["indexes"]) == ("COMPLETE", {})
    assert sorted(p.name for p in (project.root / ".vitr/index").iterdir()) == ["knowledge", "lock"]

    project.write("vitr.toml", CONFIG)
    result = steps.reindex(project.config())
    assert (result["status"], result["indexes"], result["errors"]) == ("COMPLETE", {}, {})
    assert [p.name for p in (project.root / ".vitr/index").iterdir()] == ["lock"]


def test_cleanup_never_follows_links_out_of_storage(project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    with use_retriever():
        steps.reindex(project.config())
    (project.root / ".vitr/index/linked").symlink_to(outside)
    (project.root / ".vitr/index/code/builds/elsewhere").symlink_to(outside)
    with use_retriever():
        assert steps.reindex(project.config())["status"] == "COMPLETE"
    assert (outside / "keep.txt").read_text() == "keep"
    assert not (project.root / ".vitr/index/linked").exists()
    assert len(builds(project, "code")) == 1


def test_unconfigured_storage_failure_is_a_run_error(project):
    with use_retriever():
        steps.reindex(project.config())
        with mock.patch("vitr.indexes.remove_unconfigured", side_effect=OSError("read-only")):
            result = steps.reindex(project.config())
    assert "read-only" in result["errors"]["$run"] and set(result["indexes"]) == {"code", "knowledge"}


def test_factory_receives_config_and_settings(project):
    project.write("vitr.toml", CONFIG + '\n[corpus.indexes.notes]\nkind = "files"\nsources = ["decisions"]\n'
                  'depth = 2\n')
    config = project.config()
    seen = []

    def factory(config_arg, settings):
        seen.append((config_arg, settings))
        return FileRetriever()

    with mock.patch("vitr.extensions.load", return_value=factory) as load:
        retriever = extensions.retriever(config, "notes")
    load.assert_called_once_with("vitr.retrievers", "files")
    assert isinstance(retriever, FileRetriever) and seen == [(config, {"depth": 2})]


def test_missing_extension_is_reported_for_that_index(project):
    result = steps.reindex(project.config())
    assert set(result["errors"]) == {"code", "knowledge"}
    assert "No vitr.retrievers extension named 'files'" in result["errors"]["code"]


def test_storage_refuses_links_on_the_way(project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    with use_retriever():
        steps.reindex(project.config())
    builds_dir = project.root / ".vitr/index/code/builds"
    for entry in builds_dir.iterdir():
        indexes.remove_build(entry)
    builds_dir.rmdir()
    builds_dir.symlink_to(outside)
    with use_retriever():
        result = steps.reindex(project.config(), ["code"])
        assert "not a link" in result["errors"]["code"]
        with pytest.raises(VitrError, match="not a link.*then run `vitr reindex`"):
            corpus.gather(project.config(), "x")
    assert sorted(p.name for p in outside.iterdir()) == ["keep.txt"]
    assert steps.status(project.config())["status"] == "ERROR"


@pytest.mark.parametrize("change", [{"sources": []}, {"sources": ["tests"]}, {"sources": ["code", "code"]},
                                    {"built": "2026-99-99T99:99:99Z"}, {"built": "2026-02-30T00:00:00Z"}])
def test_published_records_are_validated(project, change):
    with use_retriever():
        steps.reindex(project.config())
    current = project.root / ".vitr/index/code/current.json"
    current.write_text(json.dumps({**read_json(current), **change}))
    report = steps.status(project.config())
    assert report["status"] == "ERROR" and "corrupt current.json" in report["message"]


def test_source_paths_are_normalized_before_deduplication(project):
    project.write("vitr.toml", CONFIG.replace('authorities = ["docs/architecture.md"]',
                                              'authorities = ["./docs/architecture.md", "docs/architecture.md", '
                                              '"docs/decisions/../decisions/0001.md"]'))
    config = project.config()
    found = corpus.documents(config, ("authorities", "decisions"))
    assert [p for p, _ in found] == ["docs/architecture.md", "docs/decisions/0001.md"]
    project.write("vitr.toml", CONFIG.replace('authorities = ["docs/architecture.md"]', 'authorities = ["../x.md"]'))
    with pytest.raises(ConfigError, match="not a file inside the project"):
        corpus.documents(project.config(), ("authorities",))


def test_superseded_pointer_is_read_again(project):
    config = project.config()
    with use_retriever():
        first = steps.reindex(config, ["code"])["indexes"]["code"]
        second = steps.reindex(config, ["code"])["indexes"]["code"]
    stale = {k: v for k, v in first.items() if k != "replaced"}
    real = indexes._read_record
    answers = [stale]

    def read_record(config_arg, name):
        return answers.pop() if answers else real(config_arg, name)

    with mock.patch("vitr.indexes._read_record", read_record):
        assert indexes.read_current(config, "code")["id"] == second["id"]
    answers.append(stale)
    with use_retriever(), mock.patch("vitr.indexes._read_record", read_record):
        with indexes.open_current(config, "code") as directory:
            assert directory.name == second["id"]
    live_build = project.root / ".vitr/index/code/builds" / second["id"]
    indexes.remove_build(live_build)
    with pytest.raises(VitrError, match=f"live build {second['id']} is missing; run `vitr reindex`"):
        indexes.read_current(config, "code")
    with pytest.raises(VitrError, match="is missing; run `vitr reindex`"):
        with indexes.open_current(config, "code"):
            pass


def test_a_linked_state_directory_is_refused(project, tmp_path):
    outside = tmp_path / "outside"
    (outside / "index/obsolete").mkdir(parents=True)
    (outside / "index/obsolete/keep.txt").write_text("keep")
    (project.root / ".vitr").symlink_to(outside)
    with use_retriever():
        result = steps.reindex(project.config())
        assert "not a link" in result["errors"]["$run"] and "vitr reindex" in result["errors"]["$run"]
        with pytest.raises(VitrError, match="Index code cannot be read: .*not a link.*vitr reindex"):
            corpus.gather(project.config(), "x")
    assert (outside / "index/obsolete/keep.txt").read_text() == "keep"
    assert sorted(p.relative_to(outside).as_posix() for p in outside.rglob("*")) == [
        "index", "index/obsolete", "index/obsolete/keep.txt"], "nothing is written through the link"
