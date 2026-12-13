"""Execution facts are immutable native data; they are never domain authority."""
import contextlib
import dataclasses
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest

from vitr import config, execution_source as source, gitio, steps

ROOT = Path(__file__).resolve().parents[1]
# Distribution validation may use an existing canonical project, never another checkout.
NATIVE_ROOT = Path(os.environ.get('VITR_TEST_EXECUTION_REPOSITORY', ROOT)).resolve()


def document(root=ROOT):
    candidate = root / '.vitr/runs/declared/files'
    return dict(kind=source.KIND, execution_id='a' * 32, commit='b' * 40, tree='c' * 40,
                code_sha256='d' * 64, source_root=str(root), candidate_root=str(candidate),
                index={'path': str(candidate.parent / 'index'), 'sha256': 'e' * 64},
                configuration={'path': str(root / 'vitr.toml'), 'sha256': 'f' * 64},
                git_environment=dict(zip(source.GIT_KEYS, [str(root / '.git'), str(candidate),
                    str(candidate.parent / 'index'), None, None, None])))


def encoded(value=None):
    return json.dumps(document() if value is None else value).encode()


@pytest.mark.parametrize('bad', [b'', b'\xff', b'{}', b'[]', b'{"kind":NaN}',
    b'{"kind":"x","kind":"y"}', encoded() + b'{}', b' ' * (source.MAX_BYTES + 1)])
def test_closed_document_refuses_bad_encoding_shape_and_bounds(bad):
    with pytest.raises(source.ExecutionSourceUnavailable, match='INVALID_DOCUMENT'):
        source.parse(bad)


def test_exact_document_and_path_boundaries():
    raw = encoded()
    assert source.parse(raw + b' ' * (source.MAX_BYTES - len(raw))) == document()
    for key in ('extra', 'kind'):
        value = document()
        if key == 'extra': value[key] = 'denied'
        else: del value[key]
        with pytest.raises(source.ExecutionSourceUnavailable): source.parse(encoded(value))
    for key in ('source_root', 'candidate_root'):
        for bad in ('relative', '/x\0y', '/' + 'x' * 8192):
            value = document(); value[key] = bad
            with pytest.raises(source.ExecutionSourceUnavailable): source.parse(encoded(value))
    value = document(); value['source_root'] = '/' + 'x' * 8191
    assert source.parse(encoded(value))['source_root'] == value['source_root']
    for key, bad in [('execution_id', 'a' * 31), ('commit', 'z' * 40), ('tree', None), ('code_sha256', 5)]:
        value = document(); value[key] = bad
        with pytest.raises(source.ExecutionSourceUnavailable): source.parse(encoded(value))
    for key in ('index', 'configuration'):
        value = document(); value[key]['extra'] = True
        with pytest.raises(source.ExecutionSourceUnavailable): source.parse(encoded(value))
    value = document(); value['git_environment']['GIT_NAMESPACE'] = 'denied'
    with pytest.raises(source.ExecutionSourceUnavailable): source.parse(encoded(value))
    value = document(); value['git_environment']['GIT_DIR'] = None
    with pytest.raises(source.ExecutionSourceUnavailable): source.parse(encoded(value))
    value = document(); value['git_environment']['GIT_ALTERNATE_OBJECT_DIRECTORIES'] = '/a:/b'
    assert source.parse(encoded(value)) == value
    value['git_environment']['GIT_ALTERNATE_OBJECT_DIRECTORIES'] = '/a:relative'
    with pytest.raises(source.ExecutionSourceUnavailable): source.parse(encoded(value))


@contextlib.contextmanager
def backing():
    owner = source._Facts(encoded(), config.load(ROOT))
    try: yield owner
    finally: owner.close()


@contextlib.contextmanager
def kernel_backing():
    """Native self-hosting attacks the original protected inode without resandboxing."""
    if source.VARIABLE not in os.environ:
        with backing() as owner:
            yield owner, encoded(), False
        return
    facts = source.read()  # An advertised broken native context never falls through.
    assert facts['candidate_root'] == str(ROOT)
    descriptor = os.dup(int(os.environ[source.VARIABLE]))
    raw, identity = source._read_fd(descriptor)
    class Original:
        fd = descriptor
        path = None
        directory = None
        def check(self):
            actual, held = source._read_fd(self.fd)
            assert actual == raw and held == identity
    owner = Original()
    if sys.platform == 'darwin':
        # Test-only kernel pathname introspection for adversarial alias operations;
        # the public reader continues to use only the original FD and pread.
        owner.path = Path(os.fsdecode(fcntl.fcntl(descriptor, fcntl.F_GETPATH, b'\0' * 1024).split(b'\0', 1)[0]))
        owner.directory = owner.path.parent
    try:
        yield owner, raw, True
    finally:
        os.close(descriptor)


def test_original_readonly_descriptor_and_offset_independence(monkeypatch):
    with backing() as owner:
        monkeypatch.setenv(source.VARIABLE, str(owner.fd))
        assert source.read() == document()
        assert source.inherited_fds() == (), 'untrusted environment never registers a native-owned FD'
        duplicate = os.dup(owner.fd)
        try:
            os.read(duplicate, 11)
            offset = os.lseek(owner.fd, 0, os.SEEK_CUR)
            with ThreadPoolExecutor(max_workers=4) as pool:
                assert all(value == document() for value in pool.map(lambda _: source.read(), range(32)))
            assert os.lseek(owner.fd, 0, os.SEEK_CUR) == offset
            reader = "import os,json;f=int(os.environ['VITR_EXECUTION_SOURCE_FD']);print(json.loads(os.pread(f,65537,0))['execution_id'])"
            result = subprocess.run([sys.executable, '-I', '-S', '-c', reader], pass_fds=(owner.fd,),
                                    capture_output=True, text=True, check=True)
            assert result.stdout.strip() == document()['execution_id']
            children = []
            for _ in range(3):
                pid = os.fork()
                if pid == 0:
                    os._exit(0 if source.read() == document() else 1)
                children.append(pid)
            assert all(os.waitpid(pid, 0)[1] == 0 for pid in children)
        finally: os.close(duplicate)
        owner.check()
    with pytest.raises(source.ExecutionSourceUnavailable): source.read()


def test_descriptor_refusals(monkeypatch, tmp_path):
    monkeypatch.delenv(source.VARIABLE, raising=False)
    with pytest.raises(source.ExecutionSourceUnavailable, match='UNAVAILABLE'): source.read()
    for value in ('-1', 'not-fd', '9' * 100):
        monkeypatch.setenv(source.VARIABLE, value)
        with pytest.raises(source.ExecutionSourceUnavailable, match='INVALID_DESCRIPTOR'): source.read()
    path = tmp_path / 'facts'; path.write_bytes(encoded())
    for flags in (os.O_RDWR, os.O_WRONLY):
        fd = os.open(path, flags)
        try:
            monkeypatch.setenv(source.VARIABLE, str(fd))
            with pytest.raises(source.ExecutionSourceUnavailable, match='INVALID_DESCRIPTOR'): source.read()
        finally: os.close(fd)
    alias = tmp_path / 'alias'; os.link(path, alias)
    fd = os.open(path, os.O_RDONLY)
    try:
        monkeypatch.setenv(source.VARIABLE, str(fd))
        with pytest.raises(source.ExecutionSourceUnavailable): source.read()
    finally: os.close(fd)
    alias.unlink()
    path.write_bytes(b'{}')
    fd = os.open(path, os.O_RDONLY)
    try:
        monkeypatch.setenv(source.VARIABLE, str(fd))
        with pytest.raises(source.ExecutionSourceUnavailable, match='INVALID_DOCUMENT'): source.read()
    finally: os.close(fd)


def test_actual_kernel_backing_cannot_be_mutated_or_aliased():
    """Run actual OS confinement; no mocked platform or fake repository supplies this result."""
    parent = Path(os.environ['TMPDIR']) if source.VARIABLE in os.environ else ROOT / 'Vault/tmp/ada-native-execution-context'
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix='kernel-', dir=parent))
    try:
        with kernel_backing() as (owner, expected, inherited):
            def probe():
                denied = []
                def attack(name, action):
                    try: action()
                    except OSError: denied.append(name)
                    else: raise AssertionError(name + ' mutated immutable facts')
                attack('write', lambda: os.write(owner.fd, b'x'))
                attack('pwrite', lambda: os.pwrite(owner.fd, b'x', 0))
                attack('truncate', lambda: os.ftruncate(owner.fd, 0))
                alias = ('/proc/self/fd/' if sys.platform.startswith('linux') else '/dev/fd/') + str(owner.fd)
                def reopen():
                    fd = os.open(alias, os.O_RDWR)
                    try: os.pwrite(fd, b'x', 0)
                    finally: os.close(fd)
                attack('fd-reopen-mutation', reopen)
                attack('fd-hardlink', lambda: os.link(alias, run / 'fd-alias'))
                if owner.path is not None:
                    attack('path-reopen', lambda: os.open(owner.path, os.O_RDWR))
                    attack('hardlink', lambda: os.link(owner.path, run / 'alias'))
                    attack('chmod', lambda: os.chmod(owner.path, 0o600))
                    attack('unlink', lambda: owner.path.unlink())
                    attack('rename-file', lambda: os.rename(owner.path, run / 'moved'))
                    attack('rename-directory', lambda: os.rename(owner.directory, run / 'moved-directory'))
                    attack('symlink-replacement', lambda: owner.path.symlink_to(run / 'other'))
                    attack('flags', lambda: os.chflags(owner.path, 0))
                else:
                    attack('hardlink-fd', lambda: os.link(alias, run / 'alias'))
                    seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
                    assert fcntl.fcntl(owner.fd, fcntl.F_GET_SEALS) & seals == seals
                    attack('remove-seals', lambda: fcntl.fcntl(owner.fd, fcntl.F_ADD_SEALS, 0))
                    # An actual namespace bind/remount can never remove inode seals.
                    import ctypes
                    target = run / 'bind-target'; target.write_bytes(b'ordinary')
                    libc = ctypes.CDLL(None, use_errno=True)
                    libc.mount.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
                                           ctypes.c_ulong, ctypes.c_void_p)
                    mounted = libc.mount(os.fsencode(alias), os.fsencode(target), None, 4096, None) == 0
                    if mounted:
                        try:
                            def through_bind():
                                fd = os.open(target, os.O_RDWR)
                                try: os.pwrite(fd, b'x', 0)
                                finally: os.close(fd)
                            attack('bind-mutation', through_bind)
                        finally: libc.umount(os.fsencode(target))
                    else:
                        assert ctypes.get_errno() != 0
                        denied.append('bind-denied')
                (run / 'ordinary-output').write_text('ordinary native run permissions retained')
                assert os.pread(owner.fd, source.MAX_BYTES + 1, 0) == expected
                return denied
            result = probe() if inherited else gitio.confine(ROOT, run, probe,
                additional_read_only=owner.read_only, protected_directories=owner.protected_directories,
                immutable_files=owner.immutable_files)
            assert len(result) >= 6
            assert (run / 'ordinary-output').read_text() == 'ordinary native run permissions retained'
            owner.check()
    finally: shutil.rmtree(run)


def test_real_native_entry_with_and_without_profiles(monkeypatch):
    if source.VARIABLE in os.environ:
        # The public native entry already constructed and confined this invocation.
        # Ordinary source observers explicitly forward the original descriptor.
        facts = source.read()
        assert facts['candidate_root'] == str(ROOT)
        index = Path(facts['index']['path'])
        assert hashlib.sha256(index.read_bytes()).hexdigest() == facts['index']['sha256']
        expected_index = {path: (mode, blob) for mode, kind, blob, path in gitio.tree_entries(ROOT, facts['commit']) if kind == 'blob'}
        listing = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files', '--stage', '-z'])
        actual_index = {}
        for entry in listing.split(b'\0'):
            if entry:
                meta, path = entry.split(b'\t', 1); mode, blob, stage = meta.decode().split()
                assert stage == '0'
                actual_index[path.decode()] = (mode, blob)
        assert actual_index == expected_index
        original = Path(facts['configuration']['path'])
        assert hashlib.sha256(original.read_bytes()).hexdigest() == facts['configuration']['sha256']
        for name in ('src/vitr/execution_source.py', 'src/vitr/steps.py'):
            assert (ROOT / name).read_bytes() == gitio.show(ROOT, facts['commit'], name)
        assert Path(source.__file__).resolve() == ROOT / 'src/vitr/execution_source.py'
        fd = int(os.environ[source.VARIABLE])
        script = "import os,json;f=int(os.environ['VITR_EXECUTION_SOURCE_FD']);print(json.loads(os.pread(f,65537,0))['execution_id'])"
        result = subprocess.run([sys.executable, '-I', '-S', '-c', script],
                                pass_fds=(fd,), capture_output=True, text=True, check=True)
        assert result.stdout.strip() == facts['execution_id']
        assert source.read() == facts
        return
    cfg = config.load(NATIVE_ROOT)
    commit = gitio.resolve(NATIVE_ROOT, 'HEAD~1')
    current = gitio.resolve(NATIVE_ROOT, 'HEAD')
    assert commit != current
    for profiles in (False, True):
        # Linux ignores configured strict-actor profiles; this controlled Config tests
        # that branch without changing the existing project's configuration file.
        declared = cfg.actors or {'isolated': config.ActorProfile(('@runner',), ('tests',), (), ())}
        selected = dataclasses.replace(cfg, actors=declared if profiles else {})
        candidate = steps._candidate_copy(selected, commit)
        seen = candidate / 'observed.json'
        def runner(config, target):
            # This callback executes in the genuine confined runner child.
            actual = source.read()
            assert actual['commit'] == commit and actual['candidate_root'] == str(config.root)
            assert source.inherited_fds() and actual['source_root'] == str(NATIVE_ROOT)
            # The subprocess has no optional Vitr/application import.
            from vitr import diagnostics
            script = "import os,json;f=int(os.environ['VITR_EXECUTION_SOURCE_FD']);print(json.loads(os.pread(f,65537,0))['commit'])"
            result = diagnostics.run(config.root, [sys.executable, '-I', '-S', '-c', script])
            assert result['outcome'] == 'passed' and commit in result['output']
            seen.write_text(json.dumps(actual))
            return {'outcome': 'passed'}
        try:
            before = os.environ.get(source.VARIABLE)
            with mock.patch('vitr.extensions.runner', return_value=runner):
                outcomes = steps._run_targets(selected, commit, candidate, ['tests/facts'])
            assert outcomes['tests/facts']['outcome'] == 'passed'
            assert json.loads(seen.read_text())['commit'] == commit
            assert gitio.resolve(NATIVE_ROOT, 'HEAD') == current, 'canonical refs stay untouched'
            assert os.environ.get(source.VARIABLE) == before and source.inherited_fds() == ()
        finally: shutil.rmtree(candidate)


def test_producer_rejects_materialization_index_and_configuration_drift():
    cfg = config.load(NATIVE_ROOT); commit = gitio.resolve(NATIVE_ROOT, 'HEAD')
    candidate = steps._candidate_copy(cfg, commit)
    try:
        environment = gitio.candidate_environment(NATIVE_ROOT, commit, candidate / 'files', candidate / 'index')
        selected = candidate / 'files/README.md'
        raw = selected.read_bytes(); selected.write_bytes(raw + b'changed')
        with pytest.raises(Exception, match='Execution source bytes changed'):
            with source.execution(cfg, commit, candidate, environment, 'a' * 64): pass
        selected.write_bytes(raw)
        original_mode = selected.stat().st_mode & 0o777
        selected.chmod(original_mode ^ 0o100)
        with pytest.raises(Exception, match='mode changed'):
            with source.execution(cfg, commit, candidate, environment, 'a' * 64): pass
        selected.chmod(original_mode)
        index = candidate / 'index'; original = index.read_bytes(); index.write_bytes(b'bad-index')
        with pytest.raises(Exception, match='execution source index'):
            with source.execution(cfg, commit, candidate, environment, 'a' * 64): pass
        index.write_bytes(original)
        with pytest.raises(source.ExecutionSourceUnavailable, match='INPUT_CHANGED'):
            with source.execution(dataclasses.replace(cfg, configuration_sha256='0' * 64),
                                  commit, candidate, environment, 'a' * 64): pass
        assert source.inherited_fds() == ()
    finally: shutil.rmtree(candidate)


def test_scoped_nested_source_context_restores_original_and_refuses_forged_registration(monkeypatch):
    cfg = config.load(NATIVE_ROOT); commit = gitio.resolve(NATIVE_ROOT, 'HEAD')
    first, second = (steps._candidate_copy(cfg, commit) for _ in range(2))
    monkeypatch.setenv(source.VARIABLE, 'caller-value')
    try:
        env1 = gitio.candidate_environment(NATIVE_ROOT, commit, first / 'files', first / 'index')
        env2 = gitio.candidate_environment(NATIVE_ROOT, commit, second / 'files', second / 'index')
        with source.execution(cfg, commit, first, env1, 'a' * 64):
            outer, locator = source.read(), os.environ[source.VARIABLE]
            with pytest.raises(RuntimeError, match='controlled failure'):
                with source.execution(cfg, commit, second, env2, 'a' * 64):
                    inner = source.read()
                    assert inner['execution_id'] != outer['execution_id']
                    assert inner['candidate_root'] != outer['candidate_root']
                    inner_locator = os.environ[source.VARIABLE]
                    monkeypatch.setenv(source.VARIABLE, locator)
                    assert source.read()['candidate_root'] != inner['candidate_root']
                    with pytest.raises(source.ExecutionSourceUnavailable, match='INPUT_CHANGED'):
                        source.inherited_fds()
                    monkeypatch.setenv(source.VARIABLE, inner_locator)
                    raise RuntimeError('controlled failure')
            assert os.environ[source.VARIABLE] == locator and source.read() == outer
            monkeypatch.setenv(source.VARIABLE, '12345')
            with pytest.raises(source.ExecutionSourceUnavailable, match='INPUT_CHANGED'): source.inherited_fds()
            monkeypatch.setenv(source.VARIABLE, locator)
        assert os.environ[source.VARIABLE] == 'caller-value' and source.inherited_fds() == ()
    finally:
        shutil.rmtree(first); shutil.rmtree(second)


def test_native_startup_and_confinement_failures_restore_and_close_original(monkeypatch):
    if source.VARIABLE in os.environ:
        facts = source.read(); fd = int(os.environ[source.VARIABLE])
        with pytest.raises(OSError):
            subprocess.run(['/definitely-unavailable-vitr-observer'], pass_fds=(fd,), check=True)
        script = "import os;assert os.pread(int(os.environ['VITR_EXECUTION_SOURCE_FD']),65537,0);raise SystemExit(7)"
        result = subprocess.run([sys.executable, '-I', '-S', '-c', script], pass_fds=(fd,))
        assert result.returncode == 7 and source.read() == facts
        return
    cfg = dataclasses.replace(config.load(NATIVE_ROOT), actors={})
    commit = gitio.resolve(NATIVE_ROOT, 'HEAD')
    for phase in ('runner', 'confinement'):
        candidate = steps._candidate_copy(cfg, commit)
        before = set((cfg.state / 'runs').glob('execution-source-*'))
        monkeypatch.setenv(source.VARIABLE, 'original-caller')
        def failed_runner(config, target):
            assert source.read()['commit'] == commit
            raise RuntimeError('controlled runner failure')
        patches = [mock.patch('vitr.extensions.runner', return_value=failed_runner)]
        if phase == 'confinement':
            patches.append(mock.patch('vitr.gitio._darwin_confinement' if sys.platform == 'darwin'
                                      else 'vitr.gitio._linux_confinement', side_effect=OSError('controlled confinement refusal')))
        try:
            with contextlib.ExitStack() as stack:
                for patch in patches: stack.enter_context(patch)
                with pytest.raises(Exception, match='controlled'):
                    steps._run_targets(cfg, commit, candidate, ['tests/failure'])
            assert source.inherited_fds() == () and os.environ[source.VARIABLE] == 'original-caller'
            assert set((cfg.state / 'runs').glob('execution-source-*')) == before
        finally: shutil.rmtree(candidate)


def test_safe_overflow_and_changed_backing_identity(monkeypatch):
    monkeypatch.setenv(source.VARIABLE, '9999999999')
    with pytest.raises(source.ExecutionSourceUnavailable, match='INVALID_DESCRIPTOR'): source.read()
    with backing() as owner:
        if owner.path is not None:
            before = owner.path.read_bytes()
            owner.path.chmod(0o600)
            owner.path.write_bytes(before + b' ')
            with pytest.raises(source.ExecutionSourceUnavailable, match='INPUT_CHANGED'): owner.check()


def test_missing_native_stdlib_primitive_preserves_module_import(monkeypatch):
    # No mocked OS or native guarantee: this tests ordinary command importability.
    import builtins
    import importlib.util
    original = builtins.__import__
    def without_fcntl(name, *args, **kwargs):
        if name == 'fcntl':
            raise ImportError('controlled unavailable native primitive')
        return original(name, *args, **kwargs)
    spec = importlib.util.spec_from_file_location('vitr.execution_source_probe', source.__file__)
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as unavailable:
        unavailable.setattr(builtins, '__import__', without_fcntl)
        spec.loader.exec_module(module)
    assert module.fcntl is None
    with pytest.raises(module.ExecutionSourceUnavailable, match='UNAVAILABLE'):
        module._read_fd(0)
    with pytest.raises(module.ExecutionSourceUnavailable, match='UNAVAILABLE'):
        with module.execution(None, None, None, None, None): pass
    script = """import builtins,sys
sys.path.insert(0,sys.argv[1])
original=builtins.__import__
def no_fcntl(name,*args,**kwargs):
 if name=='fcntl':raise ImportError('controlled unavailable native primitive')
 return original(name,*args,**kwargs)
builtins.__import__=no_fcntl
from pathlib import Path
from vitr import cli,mcp,config,steps,execution_source
assert callable(steps.ask) and callable(steps.verify) and mcp.TOOLS
assert config.load(Path(sys.argv[2])).name=='vitr'
try: cli.main(['--version'])
except SystemExit as error: assert error.code==0
else: raise AssertionError('version did not exit')
try:
 with execution_source.execution(None,None,None,None,None):pass
except execution_source.ExecutionSourceUnavailable as error: assert error.reason=='UNAVAILABLE'
else:raise AssertionError('unsupported native execution admitted')
print('ORDINARY_MODULES_OK')
"""
    result = subprocess.run([sys.executable, '-c', script, str(Path(source.__file__).parents[1]), str(ROOT)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'ORDINARY_MODULES_OK' in result.stdout


def test_gitlink_materialization_and_exact_index_binding(tmp_path, monkeypatch):
    """Production materializer/validator with controlled parent-tree metadata, no submodule object."""
    from types import SimpleNamespace
    from vitr.errors import VitrError
    files = tmp_path / 'files'; index = tmp_path / 'index'
    oid, tree_id = 'a' * 40, 'b' * 40
    entries = [('160000', 'commit', oid, 'vendor/module')]
    def no_blobs(_):
        raise AssertionError('gitlink commit must never be opened or fetched')
    gitio.write_entries(entries, tmp_path, files, no_blobs)
    index.write_bytes(b'controlled parent index')
    monkeypatch.setattr(gitio, 'tree_entries', lambda *_: entries)
    def git(root, *args, **kwargs):
        assert args == ('rev-parse', 'c' * 40 + '^{tree}')
        return tree_id + '\n'
    monkeypatch.setattr(gitio, 'git', git)
    listing = [b'160000 ' + oid.encode() + b' 0\tvendor/module\0']
    def command(argv, **kwargs):
        assert argv == ['git', '-C', str(files), 'ls-files', '--stage', '-z']
        return SimpleNamespace(returncode=0, stdout=listing[0])
    monkeypatch.setattr(gitio.subprocess, 'run', command)
    env = dict(GIT_DIR=str(tmp_path / '.git'), GIT_WORK_TREE=str(files), GIT_INDEX_FILE=str(index))
    validate = lambda: gitio.execution_source_inputs(tmp_path, 'c' * 40, files, index, env)
    assert validate() == {'tree': tree_id, 'index': {'path': str(index),
        'sha256': hashlib.sha256(index.read_bytes()).hexdigest()}}
    listing[0] = b'160000 ' + b'd' * 40 + b' 0\tvendor/module\0'
    with pytest.raises(VitrError, match='index changed'): validate()
    listing[0] = b'160000 ' + oid.encode() + b' 1\tvendor/module\0'
    with pytest.raises(VitrError, match='index entry'): validate()
    listing[0] = b'160000 ' + oid.encode() + b' 0\tvendor/module\0'
    target = files / 'vendor/module'
    (target / 'unexpected').write_text('not an uninitialized gitlink')
    with pytest.raises(VitrError, match='gitlink materialization'): validate()
    (target / 'unexpected').unlink(); target.rmdir(); target.write_text('wrong type')
    with pytest.raises(VitrError, match='gitlink materialization'): validate()
    target.unlink(); target.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(VitrError, match='gitlink materialization'): validate()
    target.unlink(); target.mkdir()
    for invalid in [('100644', 'commit', oid, 'vendor/module'),
                    ('160000', 'blob', oid, 'vendor/module'),
                    ('160000', 'commit', 'z' * 40, 'vendor/module')]:
        entries[:] = [invalid]
        with pytest.raises(VitrError, match='Invalid execution source tree'): validate()


def test_original_test_and_check_targets_execute_with_captured_gitlink():
    """The existing unit Git owner models stage-0 gitlinks; this is no kernel/authority receipt."""
    from helpers import Project, ScriptedEngine, proposal_answer
    project = Project()
    try:
        oid = 'a' * 40
        (project.root / 'vendor/module').mkdir(parents=True)
        project.repository.gitlinks['vendor/module'] = oid
        with ScriptedEngine(proposal_answer()).patch():
            proposed = steps.propose(project.config(), 'Controlled gitlink fixture.', 'claude')
        assert proposed['verdict'] == 'APPROVED', proposed
        base = project.head(); commit = project.commit('existing target with gitlink')
        assert not gitio.exists(project.root, oid), 'the foreign commit object is absent'
        assert ('160000', 'commit', oid, 'vendor/module') in gitio.tree_entries(project.root, commit)
        tested = steps.test(project.config(), Path(proposed['spec']))
        assert tested['verdict'] == 'APPROVED', tested
        checked = steps.check(project.config(), base)
        assert checked['verdict'] == 'APPROVED', checked
        assert project.head() == commit and not list((project.root / 'vendor/module').iterdir())
    finally: project.close()


def test_real_captured_index_refresh_preserves_uninitialized_gitlink(tmp_path):
    """Use the existing repository and an owned index only; no object/ref/submodule writes."""
    commit = gitio.resolve(NATIVE_ROOT, 'HEAD')
    files, index = tmp_path / 'files', tmp_path / 'index'
    gitio.materialize(NATIVE_ROOT, commit, files)
    environment = gitio.candidate_environment(NATIVE_ROOT, commit, files, index)
    env = {**os.environ, **environment}
    oid = hashlib.sha1(b'vitr controlled absent submodule fixture').hexdigest()
    absent = subprocess.run(['git', '-C', str(files), 'cat-file', '-e', oid + '^{commit}'],
                            env=env, capture_output=True)
    assert absent.returncode != 0
    relative = 'controlled-uninitialized-module'
    (files / relative).mkdir()
    for args in [('update-index', '--add', '--cacheinfo', '160000,' + oid + ',' + relative),
                 ('-c', 'core.splitIndex=false', '-c', 'core.fsmonitor=false', 'update-index', '-q', '--refresh')]:
        result = subprocess.run(['git', '-C', str(files), *args], env=env, capture_output=True)
        assert result.returncode == 0, result.stderr.decode(errors='replace')
    result = subprocess.check_output(['git', '-C', str(files), 'ls-files', '--stage', '-z', '--', relative], env=env)
    assert result == b'160000 ' + oid.encode() + b' 0\t' + relative.encode() + b'\0'
    assert gitio.resolve(NATIVE_ROOT, 'HEAD') == commit
    assert not list((files / relative).iterdir())
