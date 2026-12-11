"""Closed admission and real kernel boundaries for the native local capability."""
import array
import contextlib
import dataclasses
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import struct
import sys
import threading
import time
import uuid

import pytest

from vitr import actors, config, diagnostics, gitio
from vitr.errors import ConfigError
from helpers import Project

PROFILE = {'executables': ['@runner'], 'candidate_read': ['src', 'tests'],
           'generated_read': [], 'environment': ['CI']}


def parsed_profile(values):
    project = Project()
    try:
        import tomllib
        data = tomllib.loads((project.root / 'vitr.toml').read_text())
        data['tests']['actors'] = {'isolated': values}
        return config.parse(project.root, data)
    finally:
        project.close()


def test_config_admission():
    assert parsed_profile(PROFILE).actors['isolated'].executables == ('@runner',)
    assert parsed_profile(dict(PROFILE,candidate_read=['customer-fixtures'])).actors['isolated']
    invalid = [dict(PROFILE, shell=True), {k:v for k,v in PROFILE.items() if k != 'environment'},
               dict(PROFILE, executables=[]), dict(PROFILE, candidate_read=[]),
               dict(PROFILE, executables=['/bin/sh']), dict(PROFILE, executables=['node', 'node']),
               dict(PROFILE, candidate_read=['../source']), dict(PROFILE, candidate_read=['src//lib']),
               dict(PROFILE, candidate_read=['src', 'src/lib']), dict(PROFILE, candidate_read=['.git']),
               dict(PROFILE, candidate_read=['.vitr']), dict(PROFILE, generated_read=['.vitr']),
               dict(PROFILE, environment=['DYLD_INSERT_LIBRARIES']), dict(PROFILE, environment=['PATH']),
               dict(PROFILE, environment=['NODE_OPTIONS']), dict(PROFILE, environment=['CI', 'CI'])]
    for value in invalid:
        with pytest.raises(ConfigError):
            parsed_profile(value)


def request(**changes):
    return dict(profile='isolated', argv=[str(Path(sys.executable).resolve()), '-I', '-S', '-c', 'pass'],
                cwd=str(Path(__file__).parent), scratch='/owned/result', env={}, timeout=10, **changes)


def test_protocol_boundaries():
    valid = request()
    assert actors._request(valid) == valid
    for key, value in [('argv', []), ('timeout', True), ('timeout', float('nan')),
                       ('timeout', 0), ('timeout', 3601), ('timeout', 10**1000), ('env', {'CI': 1}), ('cwd', '')]:
        changed = dict(valid, **{key:value})
        with pytest.raises(actors._Refused):
            actors._request(changed)
    for key in ['shell', 'executable', 'preexec_fn', 'stdin', 'pass_fds', 'policy', 'roots']:
        with pytest.raises(actors._Refused):
            actors._request(dict(valid, **{key:True}))
    for raw in [b'{"env":{},"env":{}}', b'{"x":NaN}', b'\xff']:
        with pytest.raises((ValueError, UnicodeError)):
            actors._decode(raw)
    with pytest.raises(actors.ActorUnavailable):
        actors._encode({'argv':['x' * actors.REQUEST_BYTES]}, actors.REQUEST_BYTES)
    for count in [0, 2]:
        left, right = socket.socketpair()
        descriptors = [os.open(os.devnull, os.O_RDONLY) for _ in range(count)]
        try:
            ancillary = [] if not count else [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', descriptors))]
            left.sendmsg([actors._encode(valid, actors.REQUEST_BYTES)], ancillary)
            with pytest.raises(actors._Refused):
                actors._receive(right, actors.REQUEST_BYTES, descriptors=True)
        finally:
            left.close(); right.close()
            for fd in descriptors:
                os.close(fd)
    for value in [{}, dict(actors._result('complete', 0), extra=True), actors._result('complete', True),
                  actors._result('complete', 0, reason='TIMEOUT'), actors._result('timeout', None, reason='TIMEOUT')]:
        assert not actors._valid_result(value)
    left, right = socket.socketpair()
    left.sendall(struct.pack('!I', actors.REQUEST_BYTES + 1))
    try:
        with pytest.raises(actors.ActorUnavailable):
            actors._receive(right, actors.REQUEST_BYTES, descriptors=False)
    finally:
        left.close(); right.close()


class _Profile(str):
    def __new__(cls, captured, canonical, generated, sources=("src", "tests")):
        value = str.__new__(cls, 'isolated')
        value.captured, value.canonical, value.generated = captured, canonical, generated
        value.sources = sources
        return value


@contextlib.contextmanager
def capability(tmp_path):
    """Reuse native self-hosting admission; direct pytest creates its own trusted parent."""
    if 'VITR_ACTOR_FD' in os.environ:
        canonical=Path(os.environ['VITR_ACTOR_SOURCE_ROOT']).resolve()
        declared=config.load(canonical).actors['isolated']
        assert len(declared.generated_read)==1
        yield _Profile(Path(__file__).parents[1],canonical,canonical/declared.generated_read[0],declared.candidate_read)
        return
    if sys.platform != 'darwin':
        yield None
        return
    root = tmp_path / 'authority'
    root.mkdir()
    (root / 'vitr.toml').write_text('''[project]\nname="sample"\n[change_classes]\nfeature={tests="spec"}\n[code]\ninclude=["src/**"]\n[tests.actors.isolated]\nexecutables=["@runner"]\ncandidate_read=["src","tests"]\ngenerated_read=["generated"]\nenvironment=["CI"]\n''')
    candidate = root / 'run'
    (candidate / 'files/src').mkdir(parents=True)
    (candidate / 'files/tests').mkdir()
    (candidate / 'files/src/input.txt').write_text('captured')
    (root/'generated').mkdir()
    (root/'generated/marker').write_text('generated')
    (root/'src').mkdir()
    (root/'src/authored.txt').write_text('canonical')
    authority = config.load(root)
    with actors.execution(authority, candidate, ()):
        yield _Profile(candidate/'files',root,root/'generated')


def invoke(profile, code, *, timeout=10, environment=None, scratch=None, cwd=None):
    inputs = Path(os.environ['TMPDIR'])
    lease = inputs / ('lease-' + uuid.uuid4().hex)
    lease.write_text('lease')
    fd = os.open(lease, os.O_RDONLY)
    target = Path(os.environ['VITR_ACTOR_SCRATCH']) / (scratch or uuid.uuid4().hex)
    try:
        return actors.run([str(Path(sys.executable).resolve()), '-I', '-S', '-c', code], profile=profile,
                          cwd=cwd or inputs, scratch=target, env=environment or {}, timeout=timeout,
                          descriptor=fd), target
    finally:
        os.close(fd)
        lease.unlink()


def test_authority_admission(tmp_path):
    # Dynamic synthetic input trees are data under Vitr-owned TMPDIR only.
    with capability(tmp_path) as profile:
        if profile is None:
            assert sys.platform != 'darwin'
            return
        inputs = Path(os.environ['TMPDIR'])
        dynamic = inputs / uuid.uuid4().hex
        dynamic.mkdir()
        (dynamic / 'source.txt').write_text('synthetic')
        result, _ = invoke(profile, f"from pathlib import Path;print(Path({str(dynamic / 'source.txt')!r}).read_text())", cwd=dynamic)
        assert result['status'] == 'complete' and result['stdout'].strip() == 'synthetic', result
        result, _ = invoke(profile, 'pass', cwd=Path('/'))
        assert result['reason'] == 'AUTHORITY_DENIED'
        result, _ = invoke(profile, 'pass', environment={'DYLD_INSERT_LIBRARIES':'/foreign'})
        assert result['reason'] == 'AUTHORITY_DENIED'
        lease = inputs / uuid.uuid4().hex
        lease.write_text('data')
        fd = os.open(lease, os.O_RDONLY)
        os.close(fd)
        with pytest.raises(actors.ActorUnavailable):
            actors.run(['/foreign/runtime'], profile=profile, cwd=inputs,
                       scratch=Path(os.environ['VITR_ACTOR_SCRATCH']) / uuid.uuid4().hex,
                       env={}, timeout=1, descriptor=fd)
        lease.unlink()
        real = Path(sys.executable).resolve()
        executable = actors._Executable(real, ('stale',), (), (), ())
        with pytest.raises(actors._Refused, match='INPUT_CHANGED'):
            executable.check()
        value = inputs / uuid.uuid4().hex
        value.symlink_to('/etc/passwd')
        with pytest.raises(actors._Refused):
            actors._literal(value, inputs)
        value.unlink()
        fresh = inputs / uuid.uuid4().hex
        (fresh/'run/files/src').mkdir(parents=True)
        (fresh/'vitr.toml').write_text('[project]\nname="sample"\n[change_classes]\nfeature={tests="spec"}\n[code]\ninclude=["src/**"]\n')
        hardlink = fresh/'run/files/src/data'
        hardlink.write_text('owned')
        (fresh/'run/files/alias').hardlink_to(hardlink)
        from vitr.errors import VitrError
        with pytest.raises(VitrError, match='hardlinks'):
            actors.Authority(config.load(fresh),fresh/'run',())
        symlink_case=inputs/uuid.uuid4().hex
        (symlink_case/'outside').mkdir(parents=True)
        (symlink_case/'view').mkdir()
        (symlink_case/'outside/original').write_text('owned')
        (symlink_case/'outside/alias').hardlink_to(symlink_case/'outside/original')
        (symlink_case/'view/link').symlink_to(symlink_case/'outside',target_is_directory=True)
        actors._unaliased(symlink_case/'view')
        generated_case=inputs/uuid.uuid4().hex
        (generated_case/'run/files/src').mkdir(parents=True)
        (generated_case/'generated').mkdir()
        (generated_case/'src').mkdir()
        (generated_case/'src/private').write_text('private owned fixture')
        (generated_case/'generated/alias').hardlink_to(generated_case/'src/private')
        (generated_case/'vitr.toml').write_text('[project]\nname="sample"\n[change_classes]\nfeature={tests="spec"}\n[code]\ninclude=["src/**"]\n[tests.actors.isolated]\nexecutables=["@runner"]\ncandidate_read=["src"]\ngenerated_read=["generated"]\nenvironment=[]\n')
        with pytest.raises(VitrError,match='hardlinked regular file'):
            actors.Authority(config.load(generated_case),generated_case/'run',())
        writable = inputs / uuid.uuid4().hex
        writable.write_text('data')
        descriptor = os.open(writable, os.O_RDWR)
        try:
            with pytest.raises(actors._Refused):
                actors._descriptor(descriptor)
        finally:
            os.close(descriptor); writable.unlink()


def test_native_nested_actor(tmp_path):
    with capability(tmp_path) as profile:
        if profile is None:
            assert sys.platform != 'darwin'
            return
        def selected_file(root):
            return root if root.is_file() else next(p for p in sorted(root.rglob('*')) if p.is_file() and not p.is_symlink())
        captured = selected_file(profile.captured/profile.sources[0])
        generated = profile.generated/'marker'
        canonical = selected_file(profile.canonical/profile.sources[0])
        private = profile.captured/'temporary-output'/('private-'+uuid.uuid4().hex)
        private.parent.mkdir(parents=True,exist_ok=True)
        private.write_text('private')
        symlink=Path(os.environ['TMPDIR'])/uuid.uuid4().hex
        symlink.symlink_to(canonical)
        prefix = f'''from pathlib import Path
import sys
assert Path(sys.executable).read_bytes()
assert Path({str(captured)!r}).read_bytes()
assert Path({str(generated)!r}).read_text()=='generated'
for name in [{str(private)!r},{str(canonical)!r},{str(symlink)!r}]:
 try: Path(name).read_bytes()
 except PermissionError: pass
 else: raise AssertionError('unadmitted read allowed')
'''
        code = prefix + '''import os,fcntl,json
assert os.read(0,1)==b''
assert os.read(3,5)==b'lease'
assert fcntl.fcntl(3,fcntl.F_GETFL)&os.O_ACCMODE==os.O_RDONLY
from pathlib import Path
scratch=Path(os.environ['TMPDIR']);(scratch/'report.json').write_text('captured')
print(json.dumps({'session':os.getsid(0)==os.getpid(),'scratch':str(scratch)}))
'''
        result, target = invoke(profile, code)
        assert result['status'] == 'complete' and result['returncode'] == 0, result
        assert json.loads(result['stdout']) == {'session':True,'scratch':str(target)}
        assert (target/'report.json').read_text() == 'captured'
        private.unlink()
        symlink.unlink()
        # The already-confined native runner itself cannot mutate broker output.
        if os.environ.get('GIT_WORK_TREE') and '.vitr/runs/' in os.environ['GIT_WORK_TREE']:
            with pytest.raises(OSError):
                (target/'runner-write').write_text('forbidden')


def test_kernel_denials(tmp_path):
    with capability(tmp_path) as profile:
        if profile is None:
            assert sys.platform != 'darwin'
            return
        inputs = Path(os.environ['TMPDIR'])
        private = inputs.parent / ('private-' + uuid.uuid4().hex)
        private.write_text('private')
        source = inputs / ('input-' + uuid.uuid4().hex)
        source.write_text('source')
        program = f'''import os,socket,signal
from pathlib import Path
private=Path({str(private)!r}); source=Path({str(source)!r}); scratch=Path(os.environ['TMPDIR'])
def denied(call):
 try: call()
 except OSError: return
 raise AssertionError('operation allowed')
denied(lambda:private.read_bytes())
denied(lambda:source.write_text('changed'))
for protected in [{str(profile.generated/'marker')!r},{str(Path(sys.executable).resolve())!r}]:
 try: descriptor=os.open(protected,os.O_WRONLY)
 except PermissionError: pass
 else: os.close(descriptor);raise AssertionError('protected write-open allowed')
try: os.symlink(str(source),scratch/'symlink')
except OSError: pass
else: denied(lambda:(scratch/'symlink').write_text('changed'))
denied(lambda:os.link(source,scratch/'alias'))
denied(lambda:os.rename(scratch,scratch.with_name('foreign')))
denied(lambda:os.kill(os.getppid(),signal.SIGCONT))
denied(lambda:socket.create_connection(('127.0.0.1',9),timeout=.1))
try:
 pid=os.fork()
except OSError: pass
else:
 if pid==0:os._exit(91)
 os.waitpid(pid,0);raise AssertionError('fork allowed')
denied(lambda:os.execv('/bin/echo',['echo','escaped']))
(scratch/'allowed').write_text('ok')
print('denied')
'''
        try:
            result, target = invoke(profile, program)
            assert result['returncode'] == 0 and result['stdout'].strip() == 'denied', result
            assert source.read_text() == 'source'
            assert (target/'allowed').read_text() == 'ok'
        finally:
            private.unlink(); source.unlink()


def test_owned_cleanup(tmp_path):
    with capability(tmp_path) as profile:
        if profile is None:
            assert sys.platform != 'darwin'
            return
        result, _ = invoke(profile, "import time; print('running',flush=True);time.sleep(20)", timeout=.1)
        assert result['status'] == 'timeout' and result['reason'] == 'TIMEOUT', result
        assert result['returncode'] < 0
        result, _ = invoke(profile, "import os;os.write(1,b'x'*3000000)")
        assert result['status'] == 'error' and result['reason'] == 'OUTPUT_LIMIT', result
        assert len(result['stdout']) <= actors.TAIL_BYTES
        result, _ = invoke(profile, 'raise SystemExit(7)')
        assert result['status'] == 'complete' and result['returncode'] == 7
        result, _ = invoke(profile, "print('after-cleanup')")
        assert result['stdout'].strip() == 'after-cleanup', result


def test_runner_compatibility(tmp_path, monkeypatch):
    # Only the actual execution context is allowed into diagnostics.run pass_fds.
    assert actors.inherited_fds() == ()
    result = diagnostics.run(tmp_path, [sys.executable, '-c', "print('ordinary')"])
    assert result['outcome'] == 'passed' and result['output'].strip() == 'ordinary'
    p = Project()
    try:
        saved = os.environ.get('VITR_ACTOR_FD')
        with actors.execution(p.config(), p.root, ()) as authority:
            assert authority is None and actors.inherited_fds() == ()
            assert 'VITR_ACTOR_FD' not in os.environ
        assert os.environ.get('VITR_ACTOR_FD') == saved
    finally:
        p.close()


def test_lease_custody(tmp_path, monkeypatch):
    """The actual actor unlocks both lock types; broker retains process-owned SH."""
    with capability(tmp_path) as profile:
        if profile is None:
            assert sys.platform != 'darwin'
            return
        inputs = Path(os.environ['TMPDIR'])
        class Admitted:
            def admit(self, value, descriptor):
                return ('admitted',)
        with monkeypatch.context() as fault:
            def denied_lock(*args):
                raise BlockingIOError('owned injected conflicting lock')
            def unreachable(*args):
                raise AssertionError('launch reached after lease refusal')
            fault.setattr(actors.fcntl,'lockf',denied_lock)
            fault.setattr(actors,'_execute_locked',unreachable)
            with pytest.raises(actors._Refused,match='AUTHORITY_DENIED'):
                actors._execute(Admitted(),{},None,None)
        path = inputs / ('custody-' + uuid.uuid4().hex)
        path.write_text('lease')
        descriptor = os.open(path, os.O_RDONLY)
        fcntl.flock(descriptor, fcntl.LOCK_SH)
        scratch = Path(os.environ['VITR_ACTOR_SCRATCH']) / uuid.uuid4().hex
        code = '''import os,fcntl,time,json
from pathlib import Path
fcntl.flock(3,fcntl.LOCK_UN)
fcntl.lockf(3,fcntl.LOCK_UN,0,0,os.SEEK_SET)
(Path(os.environ['TMPDIR'])/'alive').write_text(json.dumps({'pid':os.getpid()}))
time.sleep(20)
'''
        consumer = os.fork()
        if consumer == 0:
            try:
                actors.run([str(Path(sys.executable).resolve()), '-I', '-S', '-c', code],
                    profile=profile,cwd=inputs,scratch=scratch,env={},timeout=25,descriptor=descriptor)
            finally:
                os._exit(0)
        os.close(descriptor)
        actor = None
        writer = None
        try:
            deadline = time.monotonic() + 10
            while not (scratch/'alive').exists() and time.monotonic() < deadline:
                time.sleep(.01)
            assert (scratch/'alive').exists()
            actor = json.loads((scratch/'alive').read_text())['pid']
            os.kill(consumer, signal.SIGKILL)
            os.waitpid(consumer, 0)
            consumer = None
            writer = os.open(path, os.O_RDWR)
            with pytest.raises(BlockingIOError):
                fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.kill(actor, signal.SIGTERM)
            # Child client died; parent drains the same serialized endpoint response.
            with socket.fromfd(int(os.environ['VITR_ACTOR_FD']), socket.AF_UNIX, socket.SOCK_STREAM) as endpoint:
                response, _ = actors._receive(endpoint, actors.RESPONSE_BYTES, descriptors=False)
            assert response['status'] == 'complete' and response['returncode'] == -signal.SIGTERM
            actor = None
            fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            denied_scratch=Path(os.environ['VITR_ACTOR_SCRATCH'])/uuid.uuid4().hex
            readonly=os.open(path,os.O_RDONLY)
            try:
                response=actors.run([str(Path(sys.executable).resolve()),'-I','-S','-c',
                    "import os;from pathlib import Path;(Path(os.environ['TMPDIR'])/'executed').write_text('bad')"],
                    profile=profile,cwd=inputs,scratch=denied_scratch,env={},timeout=2,descriptor=readonly)
                assert response['status']=='error' and response['reason']=='AUTHORITY_DENIED',response
                assert not (denied_scratch/'executed').exists()
            finally:
                os.close(readonly)
        finally:
            if actor is not None:
                try: os.kill(actor, signal.SIGKILL)
                except ProcessLookupError: pass
            if consumer is not None:
                try: os.kill(consumer, signal.SIGKILL)
                except ProcessLookupError: pass
                os.waitpid(consumer, 0)
            if writer is not None:
                os.close(writer)
            path.unlink()


def test_runtime_alias_protection(tmp_path):
    """Owned synthetic inodes only: preexisting alias, new alias, RUN temp/source."""
    if sys.platform != 'darwin':
        assert sys.platform != 'darwin'
        return
    supplied = os.environ.get('VITR_TEST_RUNTIME_ALIAS_ROOT')
    native = 'VITR_ACTOR_FD' in os.environ
    if native:
        assert supplied, 'Native validation prepares the owned alias fixture before confinement'
        root = Path(supplied)
        runtime, alias = root/'runtime', root/'alias'
        run = Path(os.environ['TMPDIR']).parent
        captured = Path(__file__).parents[1]
    else:
        root = tmp_path/'alias-proof';root.mkdir()
        runtime = root/'runtime';runtime.write_text('runtime')
        alias = root/'alias';alias.hardlink_to(runtime)
        run = root/'run';(run/'files/src').mkdir(parents=True)
        captured = run/'files'
        (captured/'src/protected').write_text('source')
    def exercise():
        if not native:
            gitio._darwin_confinement([runtime, captured/'src'], run, writable_only=True)
        for target in (runtime, alias):
            try:
                fd = os.open(target, os.O_WRONLY)
            except PermissionError:
                pass
            else:
                os.close(fd);raise AssertionError('runtime alias writable')
        destination = Path(os.environ['TMPDIR'])/'new-runtime-alias' if native else run/'new-runtime-alias'
        try: os.link(runtime,destination)
        except PermissionError: pass
        else: raise AssertionError('new runtime alias allowed')
        temp = captured/'temporary-output'/('actor-check-'+uuid.uuid4().hex)
        temp.mkdir(parents=True)
        (temp/'allowed').write_text('ok')
        assert temp.is_relative_to(run)
        protected = Path(__file__) if native else captured/'src/protected'
        with pytest.raises(PermissionError):
            os.open(protected, os.O_WRONLY)
        return True
    if native:
        assert exercise()
    else:
        read,write=os.pipe();pid=os.fork()
        if pid==0:
            os.close(read)
            try:os.write(write,b'pass' if exercise() else b'fail')
            except BaseException as e:os.write(write,repr(e).encode())
            os._exit(0)
        os.close(write);result=os.read(read,65536);os.close(read);os.waitpid(pid,0)
        assert result==b'pass',result
        assert runtime.read_text()=='runtime'


def test_controller_cleanup(tmp_path):
    """Broker death cannot produce EOF before exact-owned actor cleanup."""
    if sys.platform != 'darwin':
        assert sys.platform != 'darwin'
        return
    server,client=socket.socketpair()
    status_read,status_write=os.pipe()
    broker=os.fork()
    if broker==0:
        client.close();os.close(status_read)
        actor=os.fork()
        if actor==0:
            os.close(status_write);server.close()
            time.sleep(20);os._exit(0)
        identity=actors._process_identity(actor)[0]
        os.write(status_write,json.dumps(['active',actor,identity]).encode()+b'\n')
        time.sleep(20);os.waitpid(actor,0);os._exit(0)
    os.close(status_write)
    result={'wait_lock':threading.Lock()}
    monitor=threading.Thread(target=actors._controller,args=(broker,status_read,server,result))
    monitor.start()
    # Allow the fixed broker fixture to announce its actual owned child.
    time.sleep(.1)
    with result['wait_lock']:
        os.kill(broker,signal.SIGKILL)
    client.settimeout(5)
    assert client.recv(1)==b''
    monitor.join(5)
    client.close()
    assert not monitor.is_alive() and not result.get('error'),result


if __name__ == '__main__':
    # Explicit developer fixture preparation, outside native confinement. It creates
    # two tiny owned synthetic hardlinks; it never touches installed runtime bytes.
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--prepare-native-fixture',type=Path,required=True)
    arguments=parser.parse_args()
    destination=arguments.prepare_native_fixture.resolve()
    destination.mkdir(parents=True,exist_ok=False)
    (destination/'runtime').write_text('owned synthetic runtime')
    (destination/'alias').hardlink_to(destination/'runtime')
    project_root=config.find_root(Path(__file__).resolve().parent)
    declared=config.load(project_root).actors['isolated']
    assert len(declared.generated_read)==1
    generated=project_root/declared.generated_read[0]
    generated.mkdir(parents=True,exist_ok=True)
    (generated/'marker').write_text('generated')
    print(destination)


def test_cwd_metadata_scope(tmp_path):
    with capability(tmp_path) as profile:
        if profile is None:
            return
        private = profile.captured/'cwd-private'
        private.write_text('private')
        code = f"""import os
from pathlib import Path
assert os.getcwd()=={str(profile.captured)!r}
try: Path({str(private)!r}).read_bytes()
except PermissionError: pass
else: raise AssertionError('cwd granted file data')
assert 'cwd-private' in [p.name for p in Path.cwd().iterdir()]
"""
        try:
            result, _ = invoke(profile, code, cwd=profile.captured)
            assert result['returncode']==0, result
            unrelated=profile.captured/'unrelated-cwd';unrelated.mkdir(exist_ok=True)
            result,_=invoke(profile,'raise AssertionError()',cwd=unrelated)
            assert result['reason']=='AUTHORITY_DENIED',result
            result,_=invoke(profile,'raise AssertionError()',cwd=profile.canonical)
            assert result['reason']=='AUTHORITY_DENIED',result
        finally:
            private.unlink()


def test_runtime_image_binding(tmp_path):
    if sys.platform!='darwin':
        return
    if 'VITR_ACTOR_FD' in os.environ:
        with capability(tmp_path) as profile:
            result,_=invoke(profile,"import ctypes,os; b=ctypes.create_string_buffer(4096); l=ctypes.CDLL('/usr/lib/libproc.dylib'); assert l.proc_pidpath(os.getpid(),b,4096)>0; print(b.value.decode())")
            assert result['returncode']==0 and result['stdout'].strip().startswith('/'),result
        return
    selected=Path(sys.executable).resolve()
    directories,libraries,excluded,image=actors._runtime(selected,True)
    assert image.is_absolute() and image.is_file()
    assert all('site-packages' not in p.parts for p in directories)
    assert all(p/'site-packages' in excluded for p in directories)
    executable=actors._Executable(selected,actors._identity(selected),directories,libraries,excluded,
        tuple((p,actors._identity(p)) for p in libraries),image,actors._identity(image))
    executable.check()
    from dataclasses import replace
    with pytest.raises(actors._Refused):
        replace(executable,image_identity=('changed',)).check()
    script=tmp_path/'script'
    script.write_text('#!/bin/sh\nexit 0\n')
    with pytest.raises(Exception,match='native executable'):
        actors._runtime(script,True)


def test_namespace_ancestor_protection(tmp_path):
    if sys.platform!='darwin':
        return
    # Standalone owned kernel namespace proves ancestor replacement denial.
    if 'VITR_ACTOR_FD' not in os.environ:
        run=tmp_path/'namespace'
        source=run/'files/app/src'
        source.mkdir(parents=True)
        (source/'marker').write_text('captured')
        inputs=run/'actor-inputs';inputs.mkdir()
        replacement=run/'replacement';replacement.mkdir()
        pid=os.fork()
        if pid==0:
            try:
                gitio._darwin_confinement([source],run,writable_only=True,
                    protected_directories=(run,run/'files',inputs))
                for old in (source.parent,inputs,run/'files'):
                    try: old.rename(run/('moved-'+old.name))
                    except PermissionError: pass
                    else: raise AssertionError('namespace mutation allowed')
                (inputs/'created').write_text('allowed')
                (run/'files/temp').mkdir()
                os._exit(0)
            except BaseException:
                os._exit(1)
        assert os.waitpid(pid,0)[1]==0
    with capability(tmp_path) as profile:
        if os.environ.get('GIT_WORK_TREE'):
            for root in (profile.captured,Path(os.environ['TMPDIR']),Path(os.environ['VITR_ACTOR_SCRATCH'])):
                with pytest.raises(PermissionError):
                    root.rename(root.with_name(root.name+'-replaced'))
            (Path(os.environ['TMPDIR'])/('allowed-'+uuid.uuid4().hex)).mkdir()
