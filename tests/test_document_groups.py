"""Named document groups: index-only knowledge selected by path globs, reached only through retrieval."""

import os
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest

from vitr import corpus, indexes, steps
from vitr.canonical import canonical, read_json, sha256
from vitr.config import Index, parse
from vitr.errors import ConfigError, VitrError

from helpers import CONFIG, FileRetriever, ScriptedEngine, indexed_project, proposal_answer, use_retriever

GROUPS = """
[corpus.documents]
issues = ["docs/issues/**/*.md"]
guides = ["docs/guides/**", "docs/runbooks/*.md"]

[corpus.indexes.issues]
kind = "files"
sources = ["documents.issues"]

[corpus.indexes.guides]
kind = "files"
sources = ["authorities", "documents.guides"]
"""

ISSUE = "Issue conclusion: the export job stalls on a full queue and must drain it first.\n"


@contextmanager
def populated():
    """A throwaway project with two indexes over two document groups and their folders."""
    project = indexed_project(GROUPS)
    project.write("docs/issues/2026/0001.md", ISSUE)
    project.write("docs/issues/2026/0002.md", "Second conclusion.\n")
    project.write("docs/issues/0003.md", "Third conclusion.\n")
    project.write("docs/issues/notes.txt", "Not markdown, so the issues glob skips it.\n")
    project.write("docs/guides/setup.md", "# Setup\n")
    project.write("docs/guides/deep/more.rst", "More\n")
    project.write("docs/guides/image.png", "not text")
    project.write("docs/runbooks/restart.md", "# Restart\n")
    project.write("docs/runbooks/nested/skip.md", "# Not matched by *.md\n")
    try:
        yield project
    finally:
        project.close()


@pytest.fixture
def project():
    with populated() as project:
        yield project


def configured(documents, sources=None, **corpus_settings):
    data = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]},
            "corpus": {"authorities": ["a.md"], **corpus_settings}}
    if documents is not None:
        data["corpus"]["documents"] = documents
    if sources is not None:
        data["corpus"]["indexes"] = {"i": {"kind": "k", "sources": sources, "depth": 2}}
    return parse(Path("/project"), data)


def paths(config, *sources):
    return [path for path, _ in corpus.documents(config, sources)]


# Configuration ----------------------------------------------------------

REJECTED = [
    ("docs/**", None, "must map document group names"),
    ({"": ["a/*.md"]}, None, "group name"),
    ({"a.b": ["a/*.md"]}, None, "group name"),
    ({"a b": ["a/*.md"]}, None, "group name"),
    ({"g": "a/*.md"}, None, "non-empty list"),
    ({"g": []}, None, "non-empty list"),
    ({"g": ["a/*.md", 3]}, None, "non-empty list"),
    ({"g": [""]}, None, "is empty"),
    ({"g": ["/etc/*.md"]}, None, "absolute"),
    ({"g": ["docs\\*.md"]}, None, "POSIX"),
    ({"g": ["docs//*.md"]}, None, "empty, . or .. component"),
    ({"g": ["docs/"]}, None, "empty, . or .. component"),
    ({"g": ["./docs/*.md"]}, None, "empty, . or .. component"),
    ({"g": ["docs/../../*.md"]}, None, "empty, . or .. component"),
    ({"g": [".."]}, None, "empty, . or .. component"),
    ({"g": [".vitr/**"]}, None, "never knowledge"),
    ({"g": ["docs/.git/*.md"]}, None, "never knowledge"),
    ({"g": ["docs/*.md"]}, ["documents.other"], r"documents\.other, which \[corpus\.documents\] does not configure"),
    (None, ["documents.g"], r"documents\.g, which \[corpus\.documents\] does not configure"),
    ({"g": ["docs/*.md"]}, ["documents."], "unknown sources 'documents.'"),
    ({"g": ["docs/*.md"]}, ["documents.a.b"], "unknown sources 'documents.a.b'"),
    ({"g": ["docs/*.md"]}, ["documents"], "unknown sources 'documents'"),
    ({"g": ["docs/*.md"]}, ["documents.g", "documents.g"], "more than once"),
    ({"g": ["docs/*.md"]}, ["documents.g", "history"], "history, which \\[corpus\\] does not configure"),
]


def test_configuration(subtests):
    for documents, sources, message in REJECTED:
        with subtests.test(documents=documents, sources=sources):
            with pytest.raises(ConfigError, match=message):
                configured(documents, sources)

    config = configured({"b": ["docs/b/**"], "a-1": ["*.md", "x/y?.txt"], "unused": ["u/**"]},
                        ["documents.b", "authorities", "documents.a-1"])
    assert config.documents == {"a-1": ("*.md", "x/y?.txt"), "b": ("docs/b/**",), "unused": ("u/**",)}
    assert list(config.documents) == ["a-1", "b", "unused"]
    assert config.indexes["i"] == Index("i", "k", ("documents.b", "authorities", "documents.a-1"), {"depth": 2})
    assert configured(None).documents == {}
    assert configured(None, ["authorities"]).indexes["i"].sources == ("authorities",)


# Collection -------------------------------------------------------------

def test_collection(project):
    project.write(".vitr/ab.md", "state is never knowledge")
    project.write("docs/issues/.git/HEAD.md", "never knowledge")
    project.write("top.md", "root level")
    project.write("docs/a1.md", "one")
    project.write("docs/ab.md", "two")
    project.write("docs/a12.md", "not matched by ?")
    config = project.config()

    assert paths(config, "documents.issues") == [
        "docs/issues/0003.md", "docs/issues/2026/0001.md", "docs/issues/2026/0002.md"]
    assert paths(config, "documents.guides") == [
        "docs/guides/deep/more.rst", "docs/guides/setup.md", "docs/runbooks/restart.md"]

    with use_retriever():
        result = steps.reindex(config)
    assert result["status"] == "COMPLETE", result
    issues, guides = result["indexes"]["issues"], result["indexes"]["guides"]
    assert issues["sources"] == ["documents.issues"] and issues["documents"] == 3
    built = read_json(project.root / ".vitr/index/issues/builds" / issues["id"] / "documents.json")
    assert [path for path, _ in built] == paths(config, "documents.issues"), "each index holds only its own folder"
    assert dict(built)["docs/issues/2026/0001.md"] == ISSUE
    assert guides["documents"] == 4, "authorities and the guides group"

    patterns = (project.root / "vitr.toml").read_text().replace(
        'issues = ["docs/issues/**/*.md"]',
        'issues = ["docs/issues/**/*.md", "docs/issues/2026/*.md", "**/a?.md", "top.md", "docs/architecture.md"]')
    project.write("vitr.toml", patterns)
    config = project.config()
    combined = paths(config, "documents.issues", "authorities", "documents.guides")
    assert combined == sorted(combined) and len(combined) == len(set(combined))
    assert combined == ["docs/a1.md", "docs/ab.md", "docs/architecture.md", "docs/guides/deep/more.rst",
                        "docs/guides/setup.md", "docs/issues/0003.md", "docs/issues/2026/0001.md",
                        "docs/issues/2026/0002.md", "docs/runbooks/restart.md", "top.md"]
    assert paths(config, "documents.issues") == paths(config, "documents.issues"), "deterministic"


def failure(project, glob):
    project.write("vitr.toml", (project.root / "vitr.toml").read_text().replace(
        '"docs/issues/**/*.md"', f'"{glob}"'))
    return project.config()


UNMATCHED = [
    ("docs/issues/*.yaml", r"glob 'docs/issues/\*\.yaml' matches no text file"),
    ("docs/issues/*.txt.bak", "matches no text file"),
    ("docs/missing/**/*.md", "directory docs/missing does not exist"),
    ("docs/issues/2026/0009.md", "matches no text file"),
]


def test_collection_failures(subtests, tmp_path):
    for glob, message in UNMATCHED:
        with subtests.test(glob=glob), populated() as project:
            config = failure(project, glob)
            with pytest.raises(ConfigError, match=message):
                corpus.documents(config, ("documents.issues",))
    for check in (keeps_live_builds_and_continues, fails_on_text_and_reads, fails_on_links):
        with subtests.test(check=check.__name__), populated() as project:
            check(project, tmp_path / check.__name__)


def keeps_live_builds_and_continues(project, scratch):
    config = project.config()
    with use_retriever():
        live = steps.reindex(config)["indexes"]["issues"]
    for path in (project.root / "docs/issues").rglob("*.md"):
        path.unlink()
    with use_retriever():
        result = steps.reindex(config)
    assert result["status"] == "ERROR" and list(result["errors"]) == ["issues"]
    assert "matches no text file" in result["errors"]["issues"] and "live build is unchanged" in result["errors"]["issues"]
    assert list(result["indexes"]) == ["guides"], "the other index still rebuilds"
    assert read_json(project.root / ".vitr/index/issues/current.json")["id"] == live["id"]
    assert sorted(p.name for p in (project.root / ".vitr/index/issues/builds").iterdir()) == [live["id"]]


def fails_on_text_and_reads(project, scratch):
    config = project.config()
    (project.root / "docs/issues/2026/0002.md").write_bytes(b"\xff\xfe not utf-8")
    with pytest.raises(ConfigError, match="0002.md is not UTF-8"):
        corpus.documents(config, ("documents.issues",))
    (project.root / "docs/issues/2026/0002.md").write_text("fine")

    with mock.patch("pathlib.Path.read_text", side_effect=PermissionError(13, "Permission denied")):
        with pytest.raises(ConfigError, match="cannot be read"):
            corpus.documents(config, ("documents.issues",))

    real_walk = os.walk

    def walk(top, onerror=None, followlinks=False):
        onerror(PermissionError(13, "Permission denied", str(Path(top) / "2026")))
        yield from real_walk(top, onerror=onerror, followlinks=followlinks)

    with mock.patch("vitr.corpus.os.walk", walk):
        with pytest.raises(ConfigError, match=r"glob 'docs/issues/\*\*/\*\.md': .*2026 cannot be read"):
            corpus.documents(config, ("documents.issues",))


def fails_on_links(project, scratch):
    outside = scratch / "outside"
    outside.mkdir(parents=True)
    (outside / "leak.md").write_text("knowledge from outside the project")
    config = project.config()

    (project.root / "docs/guides/linked").symlink_to(outside, target_is_directory=True)
    assert "docs/guides/linked/leak.md" not in paths(config, "documents.guides"), "directory links are not followed"
    inner = project.root / "docs/guides/inner"
    inner.symlink_to(project.root / "docs/issues", target_is_directory=True)
    assert not [p for p in paths(config, "documents.guides") if p.startswith("docs/guides/inner/")]

    (project.root / "docs/issues/leak.md").symlink_to(outside / "leak.md")
    with pytest.raises(ConfigError, match="docs/issues/leak.md is a link that leads outside the project"):
        corpus.documents(config, ("documents.issues",))
    (project.root / "docs/issues/leak.md").unlink()

    (project.root / "docs/issues/same.md").symlink_to(project.root / "docs/issues/0003.md")
    assert "docs/issues/same.md" in paths(config, "documents.issues"), "a file link inside the project counts"
    (project.root / "docs/issues/broken.md").symlink_to(project.root / "docs/issues/gone.md")
    with pytest.raises(ConfigError, match="broken.md is not a readable file"):
        corpus.documents(config, ("documents.issues",))
    (project.root / "docs/issues/broken.md").unlink()

    (project.root / "docs/runbooks/restart.md").unlink()
    (project.root / "docs/runbooks/nested/skip.md").unlink()
    (project.root / "docs/runbooks/nested").rmdir()
    (project.root / "docs/runbooks").rmdir()
    (project.root / "docs/runbooks").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ConfigError, match="docs/runbooks is a link; Vitr does not follow directory links"):
        corpus.documents(config, ("documents.guides",))
    (project.root / "docs/runbooks").unlink()
    (project.root / "docs/runbooks").symlink_to(project.root / "docs/guides", target_is_directory=True)
    with pytest.raises(ConfigError, match="docs/runbooks is a link"):
        corpus.documents(config, ("documents.guides",))


# Prompt inputs ----------------------------------------------------------

def test_prompt_inputs(project, subtests):
    with subtests.test(check="independent corpus settings"), populated() as other:
        keeps_independent_corpus_settings(other)

    class Unrelated(FileRetriever):
        def query(self, directory, text, limit):
            return []

    config = project.config()
    with use_retriever():
        assert steps.reindex(config)["status"] == "COMPLETE"
    context_text = "How does the export job behave?"

    with mock.patch("vitr.corpus._group", side_effect=AssertionError("gathering collects no group files")), \
            use_retriever(lambda config, name: Unrelated()):
        context = corpus.gather(config, context_text)
    assert list(context.authorities) == ["docs/architecture.md"]
    assert context.listings == {"decisions": ["docs/decisions/0001.md"], "history": [], "patterns": []}
    assert context.retrieved == []

    engine = ScriptedEngine(proposal_answer())
    with engine.patch(), use_retriever(lambda config, name: Unrelated()):
        steps.propose(config, "Add subtraction to the app.", "claude")
    quiet = engine.requests[0].prompt
    assert "docs/issues" not in quiet and "docs/guides" not in quiet and "docs/runbooks" not in quiet
    assert ISSUE.strip() not in quiet

    engine = ScriptedEngine(proposal_answer())
    with engine.patch(), use_retriever(lambda config, name: Unrelated() if name == "guides" else FileRetriever()):
        steps.propose(config, "Add subtraction to the app.", "claude")
    loud = engine.requests[0].prompt
    labels = [line.split(" ", 2)[2].rstrip(">") for line in loud.splitlines()
              if line.startswith("<<<DATA ") and " retrieved " in line]
    assert labels == ["retrieved issues docs/issues/0003.md", "retrieved issues docs/issues/2026/0001.md",
                      "retrieved issues docs/issues/2026/0002.md"]
    assert ISSUE.strip() in loud, "retrieved group text arrives as fenced data"
    assert "docs/guides" not in loud

    private = ("Issue conclusion held only by the index: the nightly reconciliation job pauses intake while "
               "it rewrites every ledger partition in place. ") * 2
    project.write("docs/issues/2026/0001.md", private)
    with use_retriever():
        assert steps.reindex(config, ["issues"])["status"] == "COMPLETE"
    engine = ScriptedEngine(proposal_answer(title=private[:150]))
    with engine.patch(), use_retriever(lambda config, name: Unrelated() if name == "guides" else FileRetriever()):
        result = steps.propose(config, "Add subtraction to the app.", "claude")
    assert result["status"] == "INCOMPLETE" and "quotes private corpus text verbatim" in result["missing"]


def keeps_independent_corpus_settings(project):
    project.write("vitr.toml", (project.root / "vitr.toml").read_text().replace(
        'decisions = "docs/decisions/"', 'decisions = "docs/decisions/"\nhistory = "docs/issues/"'))
    config = project.config()
    with use_retriever():
        assert steps.reindex(config)["status"] == "COMPLETE"
        context = corpus.gather(config, "anything")
    assert "docs/issues/2026/0001.md" in context.listings["history"], "a folder also configured as history is listed"


# Freshness --------------------------------------------------------------

def test_freshness(project):
    config = project.config()
    with mock.patch("vitr.extensions.load", side_effect=AssertionError("status loads no retriever")):
        assert steps.status(config)["indexes"] == {"guides": None, "issues": None}
    assert not (project.root / ".vitr/index").exists()
    with use_retriever():
        built = steps.reindex(config)["indexes"]["issues"]
    documents = corpus.documents(config, ("documents.issues",))
    assert built["documents"] == 3
    assert built["sources_sha256"] == sha256(canonical([[path, sha256(text)] for path, text in documents]))

    def fresh():
        with mock.patch("vitr.extensions.load", side_effect=AssertionError("status loads no retriever")):
            report = steps.status(config)
        assert report["status"] == "COMPLETE", report
        return report["indexes"]["issues"]["fresh"], report["indexes"]["guides"]["fresh"]

    assert fresh() == (True, True)
    project.write("docs/issues/2026/0002.md", "Edited conclusion.\n")
    assert fresh() == (False, True), "edited"
    with use_retriever():
        steps.reindex(config, ["issues"])
    assert fresh() == (True, True)
    project.write("docs/issues/2027/0004.md", "Added.\n")
    assert fresh() == (False, True), "added"
    with use_retriever():
        steps.reindex(config, ["issues"])
    (project.root / "docs/issues/2027/0004.md").unlink()
    assert fresh() == (False, True), "removed"
    project.write("docs/issues/2027/ignored.png", "not text")
    with use_retriever():
        steps.reindex(config, ["issues"])
    project.write("docs/issues/2027/also-ignored.png", "still not text")
    assert fresh() == (True, True), "non-text files never affect freshness"

    for path in (project.root / "docs/issues").rglob("*.md"):
        path.unlink()
    report = steps.status(config)
    assert report["status"] == "ERROR" and "matches no text file" in report["message"]


# Record validation ------------------------------------------------------

RECORD = {"name": "issues", "id": "20261129T155115Z-3f2a9c01", "kind": "files",
          "sources": ["authorities", "documents.issues"],
          "sources_sha256": "9d5ed678fe57bcca610140957afab571b3c1f4b2e9a3b1d1a2f8d2f0e6c1a0b7",
          "documents": 3, "chunks": 3, "built": "2026-11-29T15:51:15Z"}


RECORD_SOURCES = [
    (["documents.issues"], True),
    (["authorities", "documents.issues"], True),
    (["documents.retired-group"], True),
    (["documents."], False),
    (["documents"], False),
    (["documents.a.b"], False),
    (["documents.a b"], False),
    (["documents.issues", "documents.issues"], False),
    ([], False),
    ([3], False),
]


def test_record_validation(subtests):
    for sources, valid in RECORD_SOURCES:
        with subtests.test(sources=sources):
            record = {**RECORD, "sources": sources}
            if valid:
                assert indexes.check_record(record, "issues") == record
            else:
                with pytest.raises(VitrError, match="its sources are not a non-empty list"):
                    indexes.check_record(record, "issues")
    index = Index("issues", "files", ("documents.issues",))
    assert indexes.compatible({**RECORD, "sources": ["documents.issues"]}, index)
    retired = {**RECORD, "sources": ["documents.retired-group"]}
    indexes.check_record(retired, "issues")
    assert not indexes.compatible(retired, index), "a valid historical record that no longer matches is incompatible"
