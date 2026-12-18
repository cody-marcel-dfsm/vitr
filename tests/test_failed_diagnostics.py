"""Failed evidence survives candidate cleanup privately, bounded and hash-bound."""
import hashlib
import io
import json
import os
import stat
import sys
from pathlib import Path
from unittest import mock

import pytest

from helpers import Project, ScriptedEngine, proposal_answer
from vitr import diagnostics, extensions, runners, steps
from vitr.canonical import read_json, sha256
from vitr.errors import VitrError


@pytest.fixture(autouse=True)
def controlled_fixture_volume(monkeypatch):
    # The in-process Git fake lives on tmpfs; its small synthetic volume is not the
    # canonical data volume whose real production free-space floor remains unchanged.
    monkeypatch.setattr(diagnostics, "FREE_FLOOR", 0)


@pytest.fixture
def project():
    value = Project()
    yield value
    value.close()


def specification(project, tests=None):
    values = {"tests": tests} if tests else {}
    with ScriptedEngine(proposal_answer(**values)).patch():
        result = steps.propose(project.config(), "Controlled failed evidence.", "claude")
    assert result["verdict"] == "APPROVED", result
    project.commit("controlled committed target")
    return Path(result["spec"])


def actor(script, declarations=None, privacy=None):
    def run(config, target):
        return runners._run(config, [sys.executable, "-c", script])
    if declarations is not None:
        run.diagnostic_files = declarations
    if privacy is not None:
        run.allow_diagnostic = privacy
    return run


def execute(project, script, declarations=None, privacy=None, path=None):
    path = path or specification(project)
    run = actor(script, declarations, privacy)
    with mock.patch.object(extensions, "runner", return_value=run):
        return steps.test(project.config(), path)


def bundle(project, evidence):
    reference = evidence["manifest"]
    assert reference
    path = project.root / ".vitr" / reference["path"]
    data = path.read_bytes()
    assert hashlib.sha256(data).hexdigest() == reference["sha256"] and len(data) == reference["bytes"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    manifest = json.loads(data)
    assert manifest["kind"] == "vitr-diagnostic/1"
    for artifact in manifest["artifacts"]:
        content = (path.parent / artifact["name"]).read_bytes()
        assert len(content) == artifact["bytes"]
        assert hashlib.sha256(content).hexdigest() == artifact["sha256"]
        assert stat.S_IMODE((path.parent / artifact["name"]).stat().st_mode) == 0o600
    return path, manifest


def no_candidate(project):
    assert not list((project.root / ".vitr/runs").glob("candidate-*"))


def test_failed_complete_output_over_4000_bytes_is_retained(project):
    script = "import sys;sys.stdout.write('HEAD-OUT'+('x'*9000));sys.stderr.write('HEAD-ERR'+('y'*7000));sys.exit(7)"
    result = execute(project, script)
    assert result["verdict"] == "REJECTED" and result["tests"][0]["exit"] == 7
    outcome = result["tests"][0]
    assert len(outcome["output"]) == 4000 and "HEAD-ERR" not in outcome["output"]
    assert outcome["diagnostics"]["state"] == "COMPLETE"
    path, manifest = bundle(project, outcome["diagnostics"])
    assert manifest["commit"] == result["commit"] and manifest["code_sha256"] == result["code_sha256"]
    assert manifest["target"] == outcome["target"] and manifest["outcome"] == "failed" and manifest["exit"] == 7
    contents = {a["kind"]: (path.parent / a["name"]).read_bytes() for a in manifest["artifacts"]}
    assert contents == {"stdout": b"HEAD-OUT" + b"x" * 9000, "stderr": b"HEAD-ERR" + b"y" * 7000}
    no_candidate(project)


def test_passing_target_retains_no_payload(project):
    result = execute(project, "print('p'*7000)")
    assert result["verdict"] == "APPROVED"
    assert "diagnostics" not in result["tests"][0]
    assert not list((project.root / ".vitr/diagnostics").glob("slot-*"))
    no_candidate(project)


def test_declared_logs_and_privacy_hook_rules(project):
    script = "from pathlib import Path;Path('generated').mkdir();Path('generated/worker.log').write_text('full child reason');raise SystemExit(1)"
    declared = lambda config, target, outcome: ["generated/worker.log"]
    accepted = execute(project, script, declared, lambda *args: True)
    assert accepted["tests"][0]["diagnostics"]["state"] == "COMPLETE"
    path, manifest = bundle(project, accepted["tests"][0]["diagnostics"])
    logs = [a for a in manifest["artifacts"] if a["kind"] == "log"]
    assert len(logs) == 1 and (path.parent / logs[0]["name"]).read_text() == "full child reason"
    withheld = execute(project, script, declared)
    assert withheld["verdict"] == "REJECTED"
    assert "PRIVACY_POLICY_REQUIRED" in withheld["tests"][0]["diagnostics"]["problems"]
    _, manifest = bundle(project, withheld["tests"][0]["diagnostics"])
    assert manifest["artifacts"] == []
    no_candidate(project)


@pytest.mark.parametrize("deny", ["false", "exception", "nonboolean"])
def test_project_privacy_withholds_all_raw_data_and_sanitizes_report(project, deny):
    secret = "private-test-value-do-not-retain"
    def policy(config, target, kind, path):
        if deny == "exception":
            raise RuntimeError(secret)
        return False if deny == "false" else secret
    result = execute(project, f"import sys;print({secret!r});sys.stderr.write({secret!r});sys.exit(1)", privacy=policy)
    outcome = result["tests"][0]
    assert outcome["diagnostics"]["state"] == "UNKNOWN"
    assert secret not in json.dumps(result)
    path, manifest = bundle(project, outcome["diagnostics"])
    assert manifest["artifacts"] == []
    assert secret not in path.read_text()
    assert [p.name for p in path.parent.iterdir()] == ["manifest.json"]


@pytest.mark.parametrize("case", ["tracked", "symlink", "hardlink", "directory", "binary", "escape", "glob", "database"])
def test_unsafe_declarations_never_archive_source_database_or_external_files(project, case):
    project.write("tracked.log", "tracked source fixture")
    path = specification(project)
    scripts = {
        "tracked": "from pathlib import Path;Path('tracked.log').write_text('changed tracked source')",
        "symlink": "from pathlib import Path;Path('linked.log').symlink_to('tracked.log')",
        "hardlink": "import os;os.link('tracked.log','linked.log')",
        "directory": "from pathlib import Path;Path('cluster.log').mkdir()",
        "binary": "from pathlib import Path;Path('binary.log').write_bytes(b'\\x00database')",
        "escape": "pass", "glob": "pass",
        "database": "from pathlib import Path;Path('database.db').write_bytes(b'data')"}
    names = {"tracked": "tracked.log", "symlink": "linked.log", "hardlink": "linked.log",
             "directory": "cluster.log", "binary": "binary.log", "escape": "../external.log", "glob": "*.log", "database": "database.db"}
    result = execute(project, scripts[case] + ";raise SystemExit(1)", lambda *args: [names[case]], lambda *args: True, path)
    outcome = result["tests"][0]
    assert outcome["diagnostics"]["state"] == "UNKNOWN"
    _, manifest = bundle(project, outcome["diagnostics"])
    assert not [a for a in manifest["artifacts"] if a["kind"] == "log"]
    no_candidate(project)


def test_capture_limit_keeps_known_failure_and_unknown_completeness(project):
    with mock.patch.object(diagnostics, "TARGET_BYTES", 1024):
        result = execute(project, "import sys;print('x'*10000);sys.stderr.write('y'*10000);sys.exit(9)")
    assert result["verdict"] == "REJECTED" and result["tests"][0]["exit"] == 9
    evidence = result["tests"][0]["diagnostics"]
    assert evidence["state"] == "UNKNOWN" and "CAPTURE_LIMIT" in evidence["problems"]
    _, manifest = bundle(project, evidence)
    assert sum(a["bytes"] for a in manifest["artifacts"]) <= 1024
    assert sum(a["observed_bytes"] for a in manifest["artifacts"]) >= 20000


def test_atomic_private_publication_and_capacity(project):
    path = specification(project)
    with mock.patch.object(diagnostics, "MAX_SLOTS", 1):
        native_rename, native_sync = os.rename, os.fsync
        renamed = []
        def publish(source, destination):
            assert Path(source).name == "pending"
            assert (Path(source) / "manifest.json").is_file()
            assert stat.S_IMODE(Path(source).stat().st_mode) == 0o700
            assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in Path(source).iterdir())
            renamed.append((source, destination))
            return native_rename(source, destination)
        with mock.patch.object(diagnostics.os, "rename", side_effect=publish), \
                mock.patch.object(diagnostics.os, "fsync", wraps=native_sync) as synced:
            first = execute(project, "raise SystemExit(1)", path=path)
        assert len(renamed) == 1 and synced.call_count >= 6
        old_path, _ = bundle(project, first["tests"][0]["diagnostics"])
        old_bytes = old_path.read_bytes()
        second = execute(project, "raise SystemExit(2)", path=path)
    assert second["tests"][0]["diagnostics"]["state"] == "UNKNOWN"
    assert "STORE_CAPACITY" in second["tests"][0]["diagnostics"]["problems"]
    assert second["tests"][0]["exit"] == 2 and old_path.read_bytes() == old_bytes


def test_private_write_failure_is_unknown_without_changing_test_exit(project):
    original = diagnostics._json
    def fail_publication(path, document):
        if any(part.startswith("slot-") for part in path.parts):
            raise OSError("private write failed")
        return original(path, document)
    with mock.patch.object(diagnostics, "_json", side_effect=fail_publication):
        result = execute(project, "import sys;print('full reason');sys.exit(3)")
    assert result["verdict"] == "REJECTED" and result["tests"][0]["exit"] == 3
    assert result["tests"][0]["diagnostics"]["state"] == "UNKNOWN"
    assert result["tests"][0]["diagnostics"]["manifest"] is None
    no_candidate(project)


def test_later_runner_failure_publishes_earlier_bundles(project):
    tests = [{"id": "T1", "layer": "unit", "target": "tests/test_app.py", "covers": ["A1"], "purpose": "first"},
             {"id": "T2", "layer": "unit", "target": "tests/test_app.py::test_add", "covers": ["A1"], "purpose": "second"}]
    path = specification(project, tests)
    def run(config, target):
        if "::" in target:
            raise VitrError("later actor unavailable")
        return runners._run(config, [sys.executable, "-c", "print('earlier failed reason');raise SystemExit(5)"])
    with mock.patch.object(extensions, "runner", return_value=run):
        result = steps.test(project.config(), path)
    assert result["status"] == "ERROR" and result["verdict"] is None
    assert "later actor unavailable" in result["message"]
    reference = result["diagnostics"][sha256("tests/test_app.py")]
    assert reference["state"] == "COMPLETE"
    bundle(project, reference)
    no_candidate(project)


def test_check_shares_failed_bundle_between_specs_and_records_after_cleanup(project):
    base = project.head()
    path = specification(project)
    with ScriptedEngine(proposal_answer(title="Second specification")).patch():
        other = steps.propose(project.config(), "Shared failing target.", "claude")
    project.commit("second specification")
    run = actor("print('shared failure');raise SystemExit(1)")
    with mock.patch.object(extensions, "runner", return_value=run):
        result = steps.check(project.config(), base)
    assert result["verdict"] == "REJECTED"
    records = [read_json(p) for p in (project.root / ".vitr/tests").glob("*.json")]
    refs = [record["tests"][0]["diagnostics"] for record in records]
    assert len(refs) == 2 and refs[0] == refs[1]
    assert len(list((project.root / ".vitr/diagnostics").glob("slot-*"))) == 1
    bundle(project, refs[0]); no_candidate(project)


def test_real_builtin_pytest_failure_preserves_full_report(project):
    project.write("tests/test_app.py", "def test_failure():\n    print('EARLY-REASON-' + 'x'*10000)\n    assert False\n")
    path = specification(project)
    result = steps.test(project.config(), path)
    assert result["verdict"] == "REJECTED"
    item = result["tests"][0]
    assert item["diagnostics"]["state"] == "COMPLETE"
    saved, manifest = bundle(project, item["diagnostics"])
    stdout = next(a for a in manifest["artifacts"] if a["kind"] == "stdout")
    assert b"EARLY-REASON" in (saved.parent / stdout["name"]).read_bytes()
    no_candidate(project)


def test_unknown_never_passes_or_invents_defect(project):
    path = specification(project)
    class BrokenRead:
        def read(self, size):
            raise OSError("incomplete observation")
        def close(self):
            pass
    class KnownExit:
        def __init__(self):
            self.stdout = BrokenRead()
            self.stderr = io.BytesIO(b"known stderr")
        def wait(self):
            return 7
    with mock.patch.object(diagnostics.subprocess, "Popen", return_value=KnownExit()):
        result = execute(project, "unused controlled actor", path=path)
    assert result["status"] == "COMPLETE" and result["verdict"] == "REJECTED"
    item = result["tests"][0]
    assert item["exit"] == 7 and item["outcome"] == "failed"
    assert item["diagnostics"]["state"] == "UNKNOWN"
    assert "PIPE_READ_FAILED" in item["diagnostics"]["problems"]
    assert "INVALID_METADATA" not in item["diagnostics"]["problems"]


@pytest.mark.parametrize("cap", ["target", "execution", "bundles", "files"])
def test_caps_mark_unknown_and_keep_draining(project, cap):
    if cap == "files":
        path = specification(project)
        script = "from pathlib import Path;[Path('log'+str(i)+'.log').write_text('reason') for i in range(3)];raise SystemExit(7)"
        with mock.patch.object(diagnostics, "MAX_FILES", 4):
            result = execute(project, script, lambda *args: [f"log{i}.log" for i in range(3)], lambda *args: True, path)
        item = result["tests"][0]
        assert item["exit"] == 7 and "FILE_LIMIT" in item["diagnostics"]["problems"]
        _, manifest = bundle(project, item["diagnostics"])
        assert len(manifest["artifacts"]) == 4
        return
    tests = [{"id": f"T{i}", "layer": "unit", "target": f"tests/test_app.py::case{i}", "covers": ["A1"], "purpose": "bound"}
             for i in range(3)]
    path = specification(project, tests)
    settings = {"TARGET_BYTES": 512} if cap == "target" else {"TARGET_BYTES": 1024, "EXECUTION_BYTES": 1500} if cap == "execution" else {"MAX_TARGETS": 1}
    with mock.patch.multiple(diagnostics, **settings):
        result = execute(project, "print('x'*1000);raise SystemExit(7)", path=path)
    assert result["verdict"] == "REJECTED"
    assert all(item["exit"] == 7 for item in result["tests"]), "every actor completed; limits do not stop draining"
    assert any(item["diagnostics"]["state"] == "UNKNOWN" for item in result["tests"])
    payload = 0
    for item in result["tests"]:
        evidence = item["diagnostics"]
        if evidence["manifest"]:
            _, manifest = bundle(project, evidence)
            size = sum(a["bytes"] for a in manifest["artifacts"])
            payload += size
            if cap == "target":
                assert size <= 512
    if cap == "execution":
        assert payload <= 1500
    if cap == "bundles":
        assert len(list((project.root / ".vitr/diagnostics").glob("slot-*"))) == 1
        assert all("EXECUTION_LIMIT" in item["diagnostics"]["problems"] for item in result["tests"][1:])


def test_candidate_removed_and_repository_untouched(project):
    path = specification(project)
    head = project.head()
    commits = {key: dict(value) for key, value in project.repository.commits.items()}
    original = (project.root / "tests/test_app.py").read_bytes()
    result = execute(project, "print('bounded reason');raise SystemExit(1)", path=path)
    assert result["verdict"] == "REJECTED"
    assert project.head() == head and project.repository.commits == commits
    assert (project.root / "tests/test_app.py").read_bytes() == original
    no_candidate(project)
    assert not list((project.root / ".vitr/diagnostics").rglob("*.py"))


def test_compact_result_shapes_unchanged(project):
    result = execute(project, "import sys;sys.stdout.buffer.write(b'one\\r\\ntwo\\rthree\\n');sys.stderr.buffer.write(b'err\\r\\nend\\r');sys.exit(1)")
    item = result["tests"][0]
    assert item["output"] == "one\ntwo\nthree\nerr\nend\n"
    assert set(item) == {"id", "target", "outcome", "exit", "output", "seconds", "diagnostics"}
    path, manifest = bundle(project, item["diagnostics"])
    stdout = next(a for a in manifest["artifacts"] if a["kind"] == "stdout")
    assert (path.parent / stdout["name"]).read_bytes() == b"one\r\ntwo\rthree\n"
    assert "stage_mac" not in manifest


def test_staging_failure_retains_its_real_safe_reason(project):
    original = diagnostics._private
    def unavailable(path):
        if "diagnostics" in path.parts and any(part.startswith("candidate-") for part in path.parts):
            raise OSError("staging unavailable")
        return original(path)
    with mock.patch.object(diagnostics, "_private", side_effect=unavailable):
        result = execute(project, "print('reason');raise SystemExit(6)")
    evidence = result["tests"][0]["diagnostics"]
    assert result["verdict"] == "REJECTED" and result["tests"][0]["exit"] == 6
    assert evidence["state"] == "UNKNOWN"
    assert "STAGING_UNAVAILABLE" in evidence["problems"]
    assert "INVALID_METADATA" not in evidence["problems"]


def test_staged_metadata_tampering_cannot_bypass_parent_validation(project):
    tests = [{"id": "T1", "layer": "unit", "target": "tests/test_app.py", "covers": ["A1"], "purpose": "first"},
             {"id": "T2", "layer": "unit", "target": "tests/test_app.py::next", "covers": ["A1"], "purpose": "second"}]
    path = specification(project, tests)
    secret = "never-export-unsafe-reason"
    def run(config, target):
        if "::" in target:
            context = diagnostics.CURRENT.get()
            manifest = context.execution.stage / sha256("tests/test_app.py") / "manifest.json"
            data = json.loads(manifest.read_text()); data["problems"] = [secret]
            manifest.write_text(json.dumps(data))
            raise VitrError("later actor unavailable")
        return runners._run(config, [sys.executable, "-c", "print('safe original');raise SystemExit(1)"])
    with mock.patch.object(extensions, "runner", return_value=run):
        result = steps.test(project.config(), path)
    evidence = result["diagnostics"][sha256("tests/test_app.py")]
    assert evidence["state"] == "UNKNOWN" and "INVALID_METADATA" in evidence["problems"]
    assert secret not in json.dumps(result)
    assert not list((project.root / ".vitr/diagnostics").glob("slot-*"))


def test_zero_exit_pipe_observation_failure_remains_operational_error(project):
    path = specification(project)
    class BrokenRead:
        def read(self, size):
            raise OSError("observation failed")
        def close(self):
            pass
    class ZeroExit:
        def __init__(self):
            self.stdout = BrokenRead(); self.stderr = io.BytesIO(b"")
        def wait(self):
            return 0
    with mock.patch.object(diagnostics.subprocess, "Popen", return_value=ZeroExit()):
        result = execute(project, "unused controlled actor", path=path)
    assert result["status"] == "ERROR" and result["verdict"] is None
    assert "observation is incomplete" in result["message"]
    no_candidate(project)


def test_duplicate_log_path_aliases_preserve_one_verified_artifact(project):
    script = "from pathlib import Path;Path('worker.log').write_text('unique reason');raise SystemExit(1)"
    result = execute(project, script, lambda *args: ["worker.log", "./worker.log"], lambda *args: True)
    evidence = result["tests"][0]["diagnostics"]
    assert evidence["state"] == "COMPLETE"
    path, manifest = bundle(project, evidence)
    logs = [a for a in manifest["artifacts"] if a["kind"] == "log"]
    assert len(logs) == 1 and (path.parent / logs[0]["name"]).read_text() == "unique reason"


def test_original_source_descriptor_reaches_stdlib_observer_and_restores_scope(project, monkeypatch):
    """The unit Git model supplies controlled facts; actual OS protection is tested separately."""
    from vitr import execution_source
    monkeypatch.setenv(execution_source.VARIABLE, 'untrusted-caller-locator')
    result = execute(project, '''import os,json,fcntl,sys
fd=int(os.environ['VITR_EXECUTION_SOURCE_FD'])
assert fcntl.fcntl(fd,fcntl.F_GETFL)&os.O_ACCMODE==os.O_RDONLY
assert 'vitr' not in sys.modules
raw=os.pread(fd,65537,0);data=json.loads(raw)
assert data['kind']=='vitr-execution-source/1'
assert data['candidate_root']==os.getcwd()
assert data['git_environment']['GIT_WORK_TREE']==os.getcwd()
print('SOURCE='+data['commit'])
''')
    assert (result['status'], result['verdict']) == ('COMPLETE', 'APPROVED'), result
    assert 'SOURCE=' + result['commit'] in result['tests'][0]['output']
    assert os.environ[execution_source.VARIABLE] == 'untrusted-caller-locator'
    assert execution_source.inherited_fds() == ()
