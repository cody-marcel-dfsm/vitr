"""`vitr check` over a commit range, and the pytest runner's configured interpreter."""

import json
import os
import stat
import sys
from pathlib import Path
from unittest import mock

import pytest

from vitr import gitio, mcp, runners, steps
from vitr.canonical import read_json, write_json
from vitr.config import parse
from vitr.errors import ConfigError

from helpers import CONFIG, Project, ScriptedEngine, proposal_answer

FIELDS = {"step", "class", "status", "verdict", "base", "commit", "code_paths", "specs", "problems",
          "uncommitted_code_paths"}


@pytest.fixture
def project():
    project = Project()
    yield project
    project.close()


def head(project):
    return project.head()


def propose(project, **overrides):
    engine = ScriptedEngine(proposal_answer(**overrides))
    with engine.patch():
        result = steps.propose(project.config(), "Add subtraction to the app.", "claude")
    assert result["verdict"] == "APPROVED", result
    return Path(result["spec"]).relative_to(project.root).as_posix()


def no_runner():
    return mock.patch("vitr.extensions.runner", side_effect=AssertionError("no test may run"))


def test_code_change_without_specification_is_rejected(project):
    base = head(project)
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit("code only")
    result = steps.check(project.config(), base)
    assert set(result) == FIELDS
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
    assert (result["base"], result["commit"]) == (base, head(project))
    assert result["code_paths"] == ["src/app.py"]
    assert result["specs"] == []
    assert len(result["problems"]) == 1 and "src/app.py" in result["problems"][0]
    assert steps.exit_code(result) == 1


def test_a_repair_commit_naming_its_pieces_committed_specification_is_checked_against_it(project):
    """A piece's repair commit names the specification an earlier commit of the piece committed. A range
    holding only the repair carries its specification and runs its tests; it never fails for lacking one."""
    spec, first = owned(project, "Piece", "tests/test_app.py"), None
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.write("tests/test_app.py", "def test_app():\n    assert True\n")
    first = project.commit(f"the piece\n\nSpec: {spec}")
    project.write("src/app.py", "def add(a, b):\n    return a + b\n")
    project.commit(f"its repair\n\nSpec: {spec}\n\nCo-Authored-By: someone")
    result, ran = checked(project, first)
    assert result["problems"] == [] and result["verdict"] == "APPROVED", result
    assert [entry["path"] for entry in result["specs"]] == [spec] and ran == ["tests/test_app.py"]
    # The named specification's tests decide: a broken repair is rejected by them.
    repaired = head(project)
    metadata = steps.check(project.config(), first, "build", repaired, metadata_only=True)
    assert metadata["changed_spec_paths"] == []
    project.write("src/app.py", "def add(a, b):\n    return a + b  # broken\n")
    project.commit(f"a broken repair\n\nSpec: {spec}")
    result, _ = checked(project, repaired)
    assert result["verdict"] == "REJECTED" and result["problems"] == [], result
    assert result["specs"][0]["test"] == "REJECTED"
    # Code with no Spec line, or one naming no committed specification, still has none.
    missing = Path(spec).parent.as_posix() + "/missing.json"
    for message in ("unnamed code", "a missing one\n\nSpec: " + missing):
        start = head(project)
        project.write("src/app.py", "def add(a, b):\n    return a + b  # " + str(len(message)) + "\n")
        project.commit(message)
        result, _ = checked(project, start)
        assert result["verdict"] == "REJECTED" and "without a specification" in result["problems"][0], result
    # A Spec line naming a committed symbolic link to the specification names no specification.
    start = head(project)
    link = Path(spec).parent.as_posix() + "/link.json"
    os.symlink(Path(spec).name, project.root / link)
    project.write("src/app.py", "def add(a, b):\n    return a + b  # linked\n")
    project.commit("the link")
    linked = head(project)
    project.write("src/app.py", "def add(a, b):\n    return a + b  # via the link\n")
    project.commit("code naming the link\n\nSpec: " + link)
    result, _ = checked(project, linked)
    assert result["verdict"] == "REJECTED" and "without a specification" in result["problems"][0], result
    assert start


def test_docs_only_range_approves_with_nothing_to_run(project):
    base = head(project)
    project.write("docs/architecture.md", "# Architecture\n\nRecords live in two tables.\n")
    project.commit("docs")
    with no_runner():
        result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED")
    assert (result["code_paths"], result["specs"], result["problems"]) == ([], [], [])


def test_valid_specification_with_passing_tests_approves(project):
    base = head(project)
    spec = propose(project)
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit("change with spec")
    config = project.config()
    result = steps.check(config, base, "build")
    assert set(result) == FIELDS
    assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED"), result
    assert result["code_paths"] == ["src/app.py"]
    document = read_json(project.root / spec)
    assert result["specs"] == [{"path": spec, "seal": document["seal"], "problems": [], "test": "APPROVED"}]
    recorded = list((project.root / ".vitr/tests").glob(f"{document['seal']}-*.json"))
    assert len(recorded) == 1
    assert read_json(recorded[0])["verdict"] == "APPROVED"
    assert steps.exit_code(result) == 0


def test_failing_test_rejects(project):
    base = head(project)
    propose(project)
    project.write("src/app.py", "def add(a, b):\n    return a - b\n")
    project.commit("broken change")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
    assert result["specs"][0]["test"] == "REJECTED"
    assert result["specs"][0]["problems"] == []


def test_invalid_specification_rejects_and_others_still_run(project):
    base = head(project)
    broken = propose(project, title="Broken change")
    valid = propose(project, title="Valid change")
    document = read_json(project.root / broken)
    document["title"] = "Edited after sealing"
    write_json(project.root / broken, document)
    project.commit("two specs")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
    entries = {entry["path"]: entry for entry in result["specs"]}
    assert set(entries) == {broken, valid}
    assert "the seal does not match the content" in entries[broken]["problems"]
    assert entries[broken]["test"] is None
    assert (entries[valid]["problems"], entries[valid]["test"]) == ([], "APPROVED")


def test_unfinished_test_step_is_error_not_rejection(project):
    base = head(project)
    spec = propose(project)
    project.write("vitr.toml", CONFIG.replace('runner = "pytest"\n', ""))
    project.commit("spec without a runner")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("ERROR", None)
    assert spec in result["message"] and "runner" in result["message"]
    assert steps.exit_code(result) == 3


def test_policy_and_unknown_base(project):
    project.write("vitr.toml", CONFIG + '\n[policy.review_only]\nallow = ["model"]\ndecides = ["model"]\n')
    project.commit("policy")
    config = project.config()
    result = steps.check(config, head(project), "review_only")
    assert (result["status"], result["verdict"]) == ("POLICY", None)
    result = steps.check(config, "0" * 40)
    assert (result["status"], result["verdict"]) == ("ERROR", None)


def test_mcp_tool_matches_command_line(project, capsys):
    tool = next(t for t in mcp.TOOLS if t["name"] == "check")
    assert tool["inputSchema"]["required"] == ["base"]
    assert set(tool["inputSchema"]["properties"]) == {"base", "commit", "context", "metadata_only"}
    assert tool["inputSchema"]["properties"]["metadata_only"]["type"] == "boolean"
    base = head(project)
    propose(project)
    project.commit("spec")
    from vitr import cli
    code = cli.main(["-C", str(project.root), "check", "--base", base])
    printed = json.loads(capsys.readouterr().out)
    assert code == 0
    assert mcp.call(project.root, "check", {"base": base}) == printed
    fixed = head(project)
    project.write("docs/later.md", "# Later\n")
    project.commit("later")
    code = cli.main(["-C", str(project.root), "check", "--base", base, "--commit", fixed])
    printed = json.loads(capsys.readouterr().out)
    assert code == 0 and printed["commit"] == fixed
    assert mcp.call(project.root, "check", {"base": base, "commit": fixed}) == printed


def test_check_of_a_fixed_commit_ignores_commits_made_after_it(project):
    base = head(project)
    spec = propose(project)
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit("change with spec")
    fixed = head(project)
    fixed_code = gitio.code_digest(steps._candidate_code(project.config(), fixed))
    # Another session commits a broken change, new code and a revised specification after the
    # commit was captured.
    project.write("src/app.py", "def add(a, b):\n    return a - b\n")
    project.write("src/other.py", "VALUE = 1\n")
    later_spec = spec[:-len(".json")] + "-later.json"
    project.write(later_spec, (project.root / spec).read_text())
    project.commit("later, with a broken change and another specification")
    assert head(project) != fixed
    result = steps.check(project.config(), base, "build", fixed)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED"), result
    assert (result["base"], result["commit"]) == (base, fixed)
    assert result["code_paths"] == ["src/app.py"]
    assert [entry["path"] for entry in result["specs"]] == [spec]
    document = read_json(project.root / spec)
    records = [read_json(path) for path in (project.root / ".vitr/tests").glob(f"{document['seal']}-*.json")]
    assert [(r["commit"], r["code_sha256"], r["verdict"]) for r in records] == [(fixed, fixed_code, "APPROVED")]
    # HEAD itself carries the failing change.
    assert steps.check(project.config(), base, "build")["verdict"] == "REJECTED"
    unknown = steps.check(project.config(), base, "build", "0" * 40)
    assert (unknown["status"], unknown["verdict"]) == ("ERROR", None)


def test_check_keeps_candidate_when_head_moves_during_run(project):
    base = head(project)
    spec = propose(project)
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit("change with spec")
    fixed = head(project)
    copy = steps._candidate_copy

    def commit_then_copy(config, commit):
        # Another session commits while the check runs, after it resolved its candidate.
        project.write("src/app.py", "def add(a, b):\n    return a - b\n")
        project.commit("committed during the check")
        return copy(config, commit)

    with mock.patch.object(steps, "_candidate_copy", side_effect=commit_then_copy):
        result = steps.check(project.config(), base, "build")
    assert head(project) != fixed
    assert (result["status"], result["verdict"], result["commit"]) == ("COMPLETE", "APPROVED", fixed), result
    document = read_json(project.root / spec)
    records = [read_json(path) for path in (project.root / ".vitr/tests").glob(f"{document['seal']}-*.json")]
    assert [(r["commit"], r["verdict"]) for r in records] == [(fixed, "APPROVED")]


def configured(tests):
    data = {"project": {"name": "x"}, "change_classes": {"docs": {}}, "code": {"include": ["src/**"]},
            "tests": tests}
    return parse(Path("/project"), data)


def test_tests_python_setting_is_parsed_and_checked():
    assert configured({"runner": "pytest"}).python is None
    assert configured({"python": "python3.12"}).python == "python3.12"
    assert configured({"python": ".venv/bin/python"}).python == "/project/.venv/bin/python"
    for bad in ("", "  ", 3, ["python3"]):
        with pytest.raises(ConfigError):
            configured({"python": bad})


def fake_interpreter(directory: Path, name: str) -> Path:
    """An executable that records its arguments and succeeds."""
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{path}.args"\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_pytest_runner_uses_configured_interpreter(project, tmp_path):
    root = str(project.root)
    arguments = ["-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", root, "--confcutdir", root,
                 "-c", os.devnull, "--durations=20", "--durations-min=1.0",
                 "-p", "vitr_test_limits", "--vitr-test-time-limit=80", "tests/test_app.py"]
    script = fake_interpreter(project.root, "env/bin/python")
    project.write("vitr.toml", CONFIG.replace('runner = "pytest"', 'runner = "pytest"\npython = "env/bin/python"'))
    outcome = runners.pytest(project.config(), "tests/test_app.py")
    assert outcome["outcome"] == "passed"
    assert Path(f"{script}.args").read_text().split("\n")[:-1] == arguments

    command = fake_interpreter(tmp_path, "projectpython")
    project.write("vitr.toml", CONFIG.replace('runner = "pytest"', 'runner = "pytest"\npython = "projectpython"'))
    with mock.patch.dict(os.environ, {"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"}):
        assert runners.pytest(project.config(), "tests/test_app.py")["outcome"] == "passed"
    assert Path(f"{command}.args").read_text().split("\n")[:-1] == arguments

    project.write("vitr.toml", CONFIG)
    with mock.patch.object(runners, "_run", return_value={"outcome": "passed"}) as run:
        runners.pytest(project.config(), "tests/test_app.py")
    assert run.call_args.args[1] == [sys.executable, *arguments]


def test_missing_interpreter_fails_plainly(project):
    spec = propose(project)
    project.write("vitr.toml", CONFIG.replace('runner = "pytest"', 'runner = "pytest"\npython = "env/missing/python"'))
    project.commit("spec and missing interpreter")
    with mock.patch("subprocess.run", wraps=__import__("subprocess").run) as run:
        result = steps.test(project.config(), project.root / spec)
    assert (result["status"], result["verdict"]) == ("ERROR", None)
    assert "env/missing/python" in result["message"]
    assert all(call.args[0][0] != sys.executable for call in run.call_args_list)
    assert not (project.root / ".vitr/tests").exists() or not list((project.root / ".vitr/tests").iterdir())


def test_unreadable_specification_is_named_and_others_still_run(project):
    base = head(project)
    valid = propose(project)
    project.write("specs/garbled.json", "{not json")
    project.commit("garbled spec")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED")
    entries = {entry["path"]: entry for entry in result["specs"]}
    assert entries["specs/garbled.json"]["test"] is None
    assert "not a readable JSON specification" in entries["specs/garbled.json"]["problems"][0]
    assert entries[valid]["test"] == "APPROVED"


@pytest.mark.parametrize("directory", ["./specs/", ".", "./"])
def test_specs_directory_is_normalized(project, directory):
    project.write("vitr.toml", CONFIG.replace('name = "sample"', f'name = "sample"\nspecs = "{directory}"'))
    project.commit("specs directory")
    base = head(project)
    spec = propose(project)
    project.commit("spec")
    result = steps.check(project.config(), base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "APPROVED"), result
    assert spec in [entry["path"] for entry in result["specs"]]


def test_each_distinct_target_runs_once_and_every_specification_is_recorded(project):
    base = head(project)
    second = {"id": "T2", "layer": "unit", "target": "tests/test_other.py", "covers": ["A1"], "purpose": "proves more"}
    first = propose(project, title="First change")
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit(f"first owner\n\nSpec: {first}")
    revised = propose(project, title="Revised change", scope=["tests/test_other.py"],
                      tests=[*proposal_answer()["tests"], second])
    project.write("tests/test_other.py", "def test_other():\n    assert True\n")
    project.write("src/app.py", "def add(a, b):\n    return a + b\n")
    current = project.commit(f"second owner\n\nSpec: {revised}")
    ran = []

    def counting(config, target):
        ran.append(target)
        return {"outcome": "failed" if target == "tests/test_other.py" else "passed"}

    with mock.patch("vitr.extensions.runner", return_value=counting):
        result = steps.check(project.config(), base)
    # Targets run concurrently, so their start order is free; each distinct target runs exactly once
    # and the records below keep first-appearance order.
    assert sorted(ran) == ["tests/test_app.py", "tests/test_other.py"], "each distinct target ran once"
    entries = {entry["path"]: entry["test"] for entry in result["specs"]}
    assert entries == {first: "APPROVED", revised: "REJECTED"}
    assert result["verdict"] == "REJECTED"
    recorded = {read_json(path)["spec"]: read_json(path) for path in (project.root / ".vitr" / "tests").glob("*.json")}
    assert {record["commit"] for record in recorded.values()} == {current}
    assert {seal: [t["target"] for t in record["tests"]] for seal, record in recorded.items()} == {
        read_json(project.root / first)["seal"]: ["tests/test_app.py"],
        read_json(project.root / revised)["seal"]: ["tests/test_app.py", "tests/test_other.py"]}
    timed = [t for record in recorded.values() for t in record["tests"]]
    assert all(isinstance(t["seconds"], float) and t["seconds"] >= 0 for t in timed), \
        "every recorded target carries its own wall time"


def test_unavailable_confinement_is_error_for_test_and_check(project):
    from vitr import gitio
    from vitr.errors import VitrError
    base = head(project)
    first = propose(project, title="First change")
    second = propose(project, title="Second change")
    project.commit("two specifications")
    refusal = VitrError("Candidate tests cannot run read-only against the project's repository: unshare: Operation not permitted")
    ran = []
    with mock.patch.object(gitio, "confine", side_effect=refusal), \
            mock.patch("vitr.extensions.runner", return_value=lambda config, target: ran.append(target)):
        tested = steps.test(project.config(), project.root / first)
        checked = steps.check(project.config(), base)
    assert ran == [], "no target runs"
    assert (tested["status"], tested.get("verdict")) == ("ERROR", None), tested
    assert "cannot run read-only" in tested["message"]
    assert (checked["status"], checked.get("verdict")) == ("ERROR", None), checked
    assert first in checked["message"] and second in checked["message"] and "cannot run read-only" in checked["message"]
    assert not list((project.root / ".vitr" / "tests").glob("*.json")), "no result is recorded"


def replacement(project, title, parent=None, target="tests/test_app.py"):
    """Use the production proposal revision path; never hand-edit a generated seal."""
    answer = proposal_answer(title=title, scope=[target.split("::", 1)[0]], tests=[{"id": "T1", "layer": "unit", "target": target,
                                               "covers": ["A1"], "purpose": "current obligation"}])
    with ScriptedEngine(answer).patch():
        result = steps.propose(project.config(), "Revise the current obligations.", "claude",
                               revise=project.root / parent if parent else None)
    assert result["verdict"] == "APPROVED", result
    return Path(result["spec"]).relative_to(project.root).as_posix()


def selected(project, base, commit="HEAD"):
    ran = []
    with mock.patch("vitr.extensions.runner", return_value=lambda config, target:
                    ran.append(target) or {"outcome": "passed"}):
        result = steps.check(project.config(), base, "build", commit)
    return result, ran


def test_replacement_chain_retires_missing_targets_and_preserves_records(project, capsys):
    base = head(project)
    a = replacement(project, "A retired", target="tests/deleted_a.py")
    b = replacement(project, "B retired", a, "tests/deleted_b.py")
    c = replacement(project, "C active", b)
    other = replacement(project, "Independent active")
    project.commit("approved replacement chain and independent obligation")
    historical = project.root / ".vitr/tests/historical.json"
    historical.parent.mkdir(parents=True, exist_ok=True)
    historical.write_text('{"historical": true}\n')
    result, ran = selected(project, base)
    assert result["verdict"] == "APPROVED", result
    assert ran == ["tests/test_app.py"]
    seals = {p: read_json(project.root / p)["seal"] for p in (a, b, c, other)}
    expected = [{"path": p, "seal": seals[p], "problems": [], "test": None,
                 "replaced_by": seals[q]} for p, q in ((a, b), (b, c))]
    expected += [{"path": p, "seal": seals[p], "problems": [], "test": "APPROVED"} for p in (c, other)]
    assert result["specs"] == sorted(expected, key=lambda e: e["path"])
    assert historical.read_text() == '{"historical": true}\n'
    assert sorted(p.name for p in historical.parent.glob("*.json")) == sorted([
        "historical.json", *[f"{seals[p]}-{gitio.code_digest(steps._candidate_code(project.config(), head(project)))}.json"
                             for p in (c, other)]])
    from vitr import cli
    with mock.patch("vitr.extensions.runner", return_value=lambda config, target: {"outcome": "passed"}):
        assert cli.main(["-C", str(project.root), "check", "--base", base, "--context", "build"]) == 0
        printed = json.loads(capsys.readouterr().out)
        assert mcp.call(project.root, "check", {"base": base, "context": "build"}) == printed == result


def test_unchanged_successor_runs_when_intermediate_changes_and_named_commit_is_fixed(project):
    a = replacement(project, "Ancestor", target="deleted.py")
    b = replacement(project, "Middle", a, "deleted-too.py")
    c = replacement(project, "Current", b)
    project.commit("chain")
    base = head(project)
    # Reformat only: a changed specification can retain its sealed content identity.
    project.write(b, json.dumps(read_json(project.root / b), indent=4))
    fixed = project.commit("reformat intermediate")
    d = replacement(project, "Later", c, "later.py")
    project.commit("later successor")
    result, ran = selected(project, base, fixed)
    assert result["verdict"] == "APPROVED", result
    assert ran == ["tests/test_app.py"]
    assert [e["path"] for e in result["specs"]] == sorted([a, b, c])
    assert d not in [e["path"] for e in result["specs"]]


@pytest.mark.parametrize("problem", ["unknown", "fork", "duplicate", "bad-ancestor", "bad-json", "malformed", "bad-shape"])
def test_invalid_component_reports_paths_and_keeps_independent_obligations(project, problem, capsys):
    a = replacement(project, "Ancestor", target="retired.py")
    old = read_json(project.root / a)
    if problem == "fork":
        replacement(project, "Unchanged sibling", a, "sibling.py")
    if problem == "duplicate":
        project.write("specs/duplicate.json", (project.root / a).read_text())
    if problem == "bad-ancestor":
        old["title"] = "tampered ancestor"
        write_json(project.root / a, old)
    if problem == "bad-json":
        project.write(a, "{bad JSON")
    if problem == "bad-shape":
        old["change_class"] = []
        write_json(project.root / a, old)
    project.commit("historical inputs")
    base = head(project)
    # For invalid predecessors construct the new document through sealing of a test fixture;
    # the proposal path is exercised by the valid chain and fork cases.
    if problem in ("bad-ancestor", "bad-json", "unknown", "malformed", "bad-shape"):
        from vitr import spec as specifications
        b = replacement(project, "Invalid component", target="dependent.py")
        doc = read_json(project.root / b)
        doc["replaces"] = {"unknown": "0" * 64, "malformed": [],
                           "bad-ancestor": old["seal"], "bad-json": old["seal"], "bad-shape": old["seal"]}[problem]
        write_json(project.root / b, specifications.sealed(doc))
    else:
        b = replacement(project, "Changed successor", a, "dependent.py")
    independent = replacement(project, "Independent", target="independent.py")
    project.commit("dependent and independent change")
    result, ran = selected(project, base)
    assert result["verdict"] == "REJECTED", result
    assert ran == ["independent.py"]
    entries = {e["path"]: e for e in result["specs"]}
    assert entries[b]["problems"] and entries[b]["test"] is None and "replaced_by" not in entries[b]
    assert entries[independent]["test"] == "APPROVED"
    if problem != "bad-json" and problem not in ("unknown", "malformed"):
        assert a in entries and entries[a]["problems"] and a in str(entries[b]["problems"])
    if problem == "bad-ancestor":
        assert "seal does not match" in str(entries[a]["problems"])
    if problem == "fork":
        assert "ambiguous replacement fork" in str(entries[b]["problems"])
    if problem == "duplicate":
        assert "duplicate specification seal" in str(entries[b]["problems"])
    from vitr import cli
    with mock.patch("vitr.extensions.runner", return_value=lambda config, target: {"outcome": "passed"}):
        assert cli.main(["-C", str(project.root), "check", "--base", base, "--context", "build"]) == 1
        printed = json.loads(capsys.readouterr().out)
        assert mcp.call(project.root, "check", {"base": base, "context": "build"}) == printed == result


def test_disconnected_invalid_and_duplicate_historical_specs_are_ignored(project):
    old = replacement(project, "Disconnected")
    project.write("specs/disconnected-duplicate.json", (project.root / old).read_text())
    project.write("specs/invalid.json", "{")
    project.commit("unrelated historical artifacts")
    base = head(project)
    current = replacement(project, "Current")
    project.commit("current change")
    result, ran = selected(project, base)
    assert result["verdict"] == "APPROVED", result
    assert ran == ["tests/test_app.py"]
    assert [e["path"] for e in result["specs"]] == [current]


def test_changed_malformed_json_is_reported_without_hiding_valid_chain(project):
    base = head(project)
    project.write("specs/broken.json", "{")
    a = replacement(project, "Ancestor", target="retired.py")
    replacement(project, "Current", a)
    project.commit("malformed JSON and valid chain")
    result, ran = selected(project, base)
    assert result["verdict"] == "REJECTED"
    assert ran == ["tests/test_app.py"]
    assert "not a readable JSON" in str(result["specs"])


def test_cycle_guard_fails_closed_even_if_shape_verifier_accepts_cycle(project):
    # A real content seal prevents constructing a self-consistent cycle. Exercise the
    # graph's explicit guard independently, so this invariant survives verifier changes.
    from vitr import spec as specifications
    docs = {"specs/a.json": {"seal": "a" * 64, "replaces": "b" * 64},
            "specs/b.json": {"seal": "b" * 64, "replaces": "a" * 64}}
    with mock.patch.object(specifications, "verify", return_value=[]):
        entries = specifications.replacement_entries(docs, {}, ["specs/a.json"], project.config())
    assert all(e["test"] is None and "replaced_by" not in e and "cycle" in str(e["problems"]) for e in entries)


@pytest.mark.parametrize("field", ["change_class", "acceptance_id", "covers_member"])
@pytest.mark.parametrize("value", [[], {}], ids=["array", "object"])
@pytest.mark.parametrize("position", ["changed", "ancestor", "successor"])
def test_malformed_fields_reject_only_their_component(project, capsys, field, value, position):
    from vitr import cli, spec as specifications
    base = head(project)
    parent = replacement(project, "Parent", target="retired.py") if position == "successor" else None
    bad = replacement(project, "Malformed", parent, "malformed.py")
    doc = read_json(project.root / bad)
    if field == "change_class":
        doc["change_class"] = value
    elif field == "acceptance_id":
        doc["acceptance"][0]["id"] = value
    else:
        doc["tests"][0]["covers"] = [value]
    write_json(project.root / bad, specifications.sealed(doc))
    if position != "changed":
        project.commit("malformed historical component member")
        base = head(project)
        if position == "ancestor":
            replacement(project, "Changed successor", bad, "dependent.py")
        else:
            project.write(parent, json.dumps(read_json(project.root / parent), indent=4))
    independent = replacement(project, "Independent", target="independent.py")
    project.commit("current range")
    result, ran = selected(project, base)
    assert (result["status"], result["verdict"]) == ("COMPLETE", "REJECTED"), result
    assert ran == ["independent.py"]
    assert all(e["test"] is None and e["problems"] and bad in str(e["problems"])
               and "replaced_by" not in e for e in result["specs"] if e["path"] != independent)
    assert next(e for e in result["specs"] if e["path"] == independent)["test"] == "APPROVED"
    with mock.patch("vitr.extensions.runner", return_value=lambda config, target: {"outcome": "passed"}):
        assert cli.main(["-C", str(project.root), "check", "--base", base, "--context", "build"]) == 1
        printed = json.loads(capsys.readouterr().out)
        assert mcp.call(project.root, "check", {"base": base, "context": "build"}) == printed == result


# Every active specification at the integrated candidate --------------------------------------

def owned(project, title, target):
    """A specification whose one test target is `target`, sealed through the production path."""
    return propose(project, title=title, scope=["src/app.py", target],
                   tests=[{"id": "T1", "layer": "unit", "target": target, "covers": ["A1"], "purpose": title}])


def present(config, target):
    """Passes when the target exists in the candidate copy and the copy's app is not broken."""
    files = config.root
    broken = "broken" in (files / "src/app.py").read_text()
    return {"outcome": "passed" if (files / target).is_file() and not broken else "failed"}


def checked(project, base, copies=None, config=None, commit="HEAD"):
    original = steps._candidate_copy

    def copy(config, commit):
        if copies is not None:
            copies.append(commit)
        return original(config, commit)

    ran = []
    with mock.patch("vitr.extensions.runner", return_value=lambda config, target:
                    ran.append(target) or present(config, target)), \
            mock.patch.object(steps, "_candidate_copy", side_effect=copy):
        result = steps.check(config or project.config(), base, "build", commit)
    return result, ran


def record_of(project, spec):
    seal = read_json(project.root / spec)["seal"]
    found = [read_json(p) for p in (project.root / ".vitr" / "tests").glob(f"{seal}-*.json")]
    assert len(found) == 1, found
    return found[0]


def test_removed_current_target_fails_without_executing_its_historical_copy(project):
    base = head(project)
    a = owned(project, "Session A", "tests/test_a.py")
    project.write("tests/test_a.py", "def test_a():\n    assert True\n")
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    first = project.commit(f"session A\n\nSpec: {a}")
    b = owned(project, "Session B retires A's test file", "tests/test_app.py")
    (project.root / "tests/test_a.py").unlink()
    project.write("src/app.py", "def add(a, b):\n    return a + b\n")
    second = project.commit(f"session B\n\nSpec: {b}")
    copies = []
    result, ran = checked(project, base, copies)
    assert result["verdict"] == "REJECTED", result
    assert {e["path"]: e["test"] for e in result["specs"]} == {a: "REJECTED", b: "APPROVED"}
    assert first != second and copies == [second] and sorted(ran) == ["tests/test_a.py", "tests/test_app.py"]
    record = record_of(project, a)
    assert record["commit"] == second
    assert record["code_sha256"] == gitio.code_digest(steps._candidate_code(project.config(), second))
    assert not list((project.root / ".vitr" / "runs").glob("candidate-*")), "every copy is removed"


def test_current_broken_code_fails_every_affected_active_specification(project):
    base = head(project)
    a = owned(project, "Session A", "tests/test_app.py")
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit(f"session A\n\nSpec: {a}")
    b = owned(project, "Session B", "tests/test_b.py")
    project.write("tests/test_b.py", "def test_b():\n    assert True\n")
    project.write("src/app.py", "def add(a, b):\n    return a + b  # broken\n")
    project.commit(f"session B\n\nSpec: {b}")
    result, _ = checked(project, base)
    assert {e["path"]: e["test"] for e in result["specs"]} == {a: "REJECTED", b: "REJECTED"}
    assert result["verdict"] == "REJECTED"


def test_trailers_and_document_edits_never_override_the_integrated_candidate(project):
    base = head(project)
    a = owned(project, "Session A", "tests/test_app.py")
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    first = project.commit(f"session A\n\nSpec: {a}")
    project.write(a, json.dumps(read_json(project.root / a), indent=4))
    project.commit("reformat A's specification only")
    project.write("docs/notes.md", "notes\n")
    project.commit(f"docs naming A\n\nSpec: {a}")
    project.write(a, json.dumps(read_json(project.root / a), indent=2))
    project.write("src/app.py", "def add(a, b):\n    return a + b  # broken\n")
    project.commit("another session's code and A's file, without A's Spec line")
    project.write(a, json.dumps(read_json(project.root / a), indent=3))
    project.commit(f"A's file again, named\n\nSpec: {a}")
    # Broad code patterns and Spec trailers still cannot select earlier executable code.
    import dataclasses
    result, _ = checked(project, base, config=dataclasses.replace(project.config(), code_include=("**",)))
    assert next(e for e in result["specs"] if e["path"] == a)["test"] == "REJECTED", result
    result, _ = checked(project, base)
    entry = next(e for e in result["specs"] if e["path"] == a)
    assert entry["test"] == "REJECTED", result
    current = head(project)
    assert first != current
    digest = gitio.code_digest(steps._candidate_code(project.config(), current))
    record = read_json(project.root / ".vitr" / "tests" / f"{read_json(project.root / a)['seal']}-{digest}.json")
    assert (record["commit"], record["code_sha256"]) == (current, digest)


def test_interleaved_owned_and_unnamed_specs_share_one_candidate_and_target(project):
    base = head(project)
    a = owned(project, "First", "tests/test_app.py")
    b = owned(project, "Second", "tests/test_app.py")
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    shared = project.commit(f"two specifications\n\nSpec: {a}\nSpec: {b}")
    c = owned(project, "Unnamed", "tests/test_app.py")
    project.write("src/app.py", "def add(a, b):\n    return a + b\n")
    last = project.commit("no trailer")
    copies = []
    result, ran = checked(project, base, copies)
    assert result["verdict"] == "APPROVED", result
    assert shared != last and copies == [last] and ran == ["tests/test_app.py"]
    assert (record_of(project, a)["commit"], record_of(project, b)["commit"], record_of(project, c)["commit"]) == (
        last, last, last)


def test_historical_spec_trailer_cannot_resurrect_a_removed_current_target(project):
    base = head(project)
    a = owned(project, "Session A", "tests/test_a.py")
    project.write("tests/test_a.py", "def test_a():\n    assert True\n")
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    first = project.commit(f"session A\n\nSpec: {a}\n\nCo-Authored-By: Someone <x@example.com>\n")
    (project.root / "tests/test_a.py").unlink()
    project.write("src/app.py", "def add(a, b):\n    return a + b\n")
    project.commit("another session retires A's test file")
    result, _ = checked(project, base)
    assert next(e for e in result["specs"] if e["path"] == a)["test"] == "REJECTED", result
    assert record_of(project, a)["commit"] == head(project) != first


@pytest.mark.parametrize("where", ["copy", "run", "unexpected"])
def test_single_candidate_failure_names_every_incomplete_specification(project, where):
    base = head(project)
    a = owned(project, "Session A", "tests/test_app.py")
    project.write("src/app.py", "def add(a, b):\n    return b + a\n")
    project.commit(f"session A\n\nSpec: {a}")
    b = owned(project, "Session B", "tests/test_app.py")
    project.write("src/app.py", "def add(a, b):\n    return a + b\n")
    project.commit(f"session B\n\nSpec: {b}")
    if where == "copy":
        failing = mock.patch.object(gitio, "materialize", side_effect=OSError("disk full"))
    elif where == "run":
        failing = mock.patch.object(steps, "_run_target_set", side_effect=OSError("runner vanished"))
    else:
        failing = mock.patch.object(steps, "_run_target_set", side_effect=RuntimeError("runner raised"))
    with failing:
        result = steps.check(project.config(), base, "build")
    assert (result["status"], result.get("verdict")) == ("ERROR", None) and steps.exit_code(result) != 0
    assert a in json.dumps(result) and b in json.dumps(result), result
    assert ("disk full" if where == "copy" else "runner") in json.dumps(result), "the original failure is kept"
    assert not list((project.root / ".vitr" / "runs").glob("candidate-*")), "no copy survives a failure"


def test_current_missing_pytest_selector_fails_through_cli_and_mcp(project, capsys):
    """A real pytest collection failure cannot borrow a historical owner's test."""
    from vitr import cli
    base = head(project)
    project.write('tests/test_legacy.py', 'def test_old():\n    assert True\n')
    target = 'tests/test_legacy.py::test_old'
    first = propose(project, title='Historical selector', scope=['tests/test_legacy.py'],
                    tests=[{'id': 'T1', 'layer': 'unit', 'target': target, 'covers': ['A1'],
                            'purpose': 'Original selector'}])
    project.commit(f'original selector\n\nSpec: {first}')
    second = owned(project, 'Current selector replacement', 'tests/test_app.py')
    project.write('tests/test_legacy.py', 'def test_new():\n    assert True\n')
    current = project.commit(f'current selector\n\nSpec: {second}')
    assert cli.main(['-C', str(project.root), 'check', '--base', base, '--commit', current]) == 1
    printed = json.loads(capsys.readouterr().out)
    assert mcp.call(project.root, 'check', {'base': base, 'commit': current}) == printed
    assert {row['path']: row['test'] for row in printed['specs']} == {first: 'REJECTED', second: 'APPROVED'}
    record = record_of(project, first)
    assert record['commit'] == current and len(record['tests']) == 1
    assert record['tests'][0]['target'] == target and record['tests'][0]['outcome'] == 'failed'
    assert record['tests'][0]['exit'] != 0
    assert not list((project.root / '.vitr/runs').glob('candidate-*'))
