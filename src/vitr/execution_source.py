"""Immutable execution facts, scoped to the trusted native launch lineage.

This stdlib interface describes executing source. It provides no independent
attestation of an arbitrary launcher and grants no application authority.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import uuid

from .errors import VitrError

try:
    import fcntl
except ImportError:  # Ordinary non-native commands remain available on other hosts.
    fcntl = None

KIND = "vitr-execution-source/1"
VARIABLE = "VITR_EXECUTION_SOURCE_FD"
MAX_BYTES = 65536
MAX_PATH_BYTES = 8192
GIT_KEYS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
            "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")
_CURRENT = contextvars.ContextVar("vitr_execution_source", default=None)
_KEYS = {"kind", "execution_id", "commit", "tree", "code_sha256", "source_root",
         "candidate_root", "index", "configuration", "git_environment"}


class ExecutionSourceUnavailable(VitrError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _refuse(reason):
    raise ExecutionSourceUnavailable(reason)


def _hex(value, size):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{%d}' % size, value) is not None


def _path(value):
    try:
        valid = (isinstance(value, str) and 0 < len(value.encode('utf-8')) <= MAX_PATH_BYTES
                 and '\0' not in value and os.path.isabs(value) and os.path.normpath(value) == value)
    except UnicodeError:
        valid = False
    if not valid:
        _refuse('INVALID_DOCUMENT')


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('duplicate key')
        result[key] = value
    return result


def parse(raw):
    """Strict public document parser. A valid document alone authenticates no issuer."""
    try:
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
            raise ValueError()
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if not isinstance(data, dict) or set(data) != _KEYS or data['kind'] != KIND:
            raise ValueError()
        for key, size in [('execution_id', 32), ('commit', 40), ('tree', 40), ('code_sha256', 64)]:
            if not _hex(data[key], size):
                raise ValueError()
        for key in ('source_root', 'candidate_root'):
            _path(data[key])
        for key in ('index', 'configuration'):
            item = data[key]
            if not isinstance(item, dict) or set(item) != {'path', 'sha256'} or not _hex(item['sha256'], 64):
                raise ValueError()
            _path(item['path'])
        environment = data['git_environment']
        if not isinstance(environment, dict) or set(environment) != set(GIT_KEYS):
            raise ValueError()
        for key, value in environment.items():
            if value is None:
                if key in GIT_KEYS[:3]:
                    raise ValueError()
                continue
            if not isinstance(value, str) or len(value.encode('utf-8')) > MAX_PATH_BYTES:
                raise ValueError()
            for path in value.split(os.pathsep) if key == GIT_KEYS[-1] else [value]:
                _path(path)
        if (environment['GIT_WORK_TREE'] != data['candidate_root']
                or environment['GIT_INDEX_FILE'] != data['index']['path']):
            raise ValueError()
        return data
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        _refuse('INVALID_DOCUMENT')


def _identity(info):
    stable = (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size)
    # Linux shmem updates timestamps even for a seal-denied write. Its permanent
    # seals (checked on every read) plus exact bytes establish content immutability.
    return stable if info.st_nlink == 0 else (*stable, info.st_mtime_ns, info.st_ctime_ns)


def _read_fd(descriptor):
    if fcntl is None or not hasattr(os, 'pread'):
        _refuse('UNAVAILABLE')
    try:
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink not in (0, 1)
                or not 0 < before.st_size <= MAX_BYTES
                or fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY):
            _refuse('INVALID_DESCRIPTOR')
        if before.st_nlink == 0:
            # Anonymous Linux backing must be irrevocably sealed, never an unlinked mutable file.
            seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
            if not sys.platform.startswith('linux') or fcntl.fcntl(descriptor, fcntl.F_GET_SEALS) & seals != seals:
                _refuse('INVALID_DESCRIPTOR')
        raw = os.pread(descriptor, before.st_size + 1, 0)
        if len(raw) != before.st_size or _identity(os.fstat(descriptor)) != _identity(before):
            _refuse('INPUT_CHANGED')
        return raw, _identity(before)
    except (OSError, ValueError, OverflowError, AttributeError):
        _refuse('INVALID_DESCRIPTOR')


def read():
    """Read the advertised original facts FD with pread, without changing its offset."""
    value = os.environ.get(VARIABLE)
    if value is None:
        _refuse('UNAVAILABLE')
    if not re.fullmatch('[0-9]+', value) or len(value) > 10:
        _refuse('INVALID_DESCRIPTOR')
    raw, _ = _read_fd(int(value))
    return parse(raw)


def inherited_fds():
    """Only native-owned registration is forwarded; environment cannot register an FD."""
    owner = _CURRENT.get()
    if owner is None:
        return ()
    if os.environ.get(VARIABLE) != str(owner.fd):
        _refuse('INPUT_CHANGED')
    owner.check()
    return (owner.fd,)


class _Facts:
    def __init__(self, raw, config):
        self.fd, self.directory, self.path = None, None, None
        self.directory_identity = None
        if fcntl is None or not hasattr(os, 'pread'):
            _refuse('UNAVAILABLE')
        try:
            if sys.platform.startswith('linux'):
                writer = os.memfd_create('vitr-execution-source', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
                try:
                    with os.fdopen(writer, 'wb', closefd=False) as stream:
                        stream.write(raw)
                        stream.flush()
                    seals = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
                    fcntl.fcntl(writer, fcntl.F_ADD_SEALS, seals)
                    self.fd = os.open('/proc/self/fd/' + str(writer), os.O_RDONLY | os.O_CLOEXEC)
                finally:
                    os.close(writer)
            elif sys.platform == 'darwin':
                parent = config.state / 'runs'
                parent.mkdir(parents=True, exist_ok=True)
                self.directory = Path(tempfile.mkdtemp(prefix='execution-source-', dir=parent)).resolve()
                if self.directory.is_relative_to(Path(json.loads(raw)['candidate_root']).parent):
                    _refuse('INPUT_CHANGED')
                self.directory_identity = self._directory_identity(self.directory)
                self.path = self.directory / 'facts.json'
                writer = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
                with os.fdopen(writer, 'wb') as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                self.fd = os.open(self.path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
            else:
                _refuse('UNAVAILABLE')
            actual, self.identity = _read_fd(self.fd)
            if actual != raw:
                _refuse('INPUT_CHANGED')
            self.digest = hashlib.sha256(raw).digest()
            self.namespaces = []
            if self.directory is not None:
                for directory in (self.directory, *self.directory.parents):
                    self.namespaces.append((directory, self._directory_identity(directory)))
                    if directory == config.root.resolve():
                        break
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _directory_identity(path):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or path.resolve() != path:
            _refuse('INPUT_CHANGED')
        return info.st_dev, info.st_ino, info.st_mode, info.st_uid

    def check(self):
        try:
            raw, identity = _read_fd(self.fd)
            if identity != self.identity or hashlib.sha256(raw).digest() != self.digest:
                _refuse('INPUT_CHANGED')
            if self.path is not None:
                if _identity(self.path.lstat()) != self.identity:
                    _refuse('INPUT_CHANGED')
                for path, identity in self.namespaces:
                    if self._directory_identity(path) != identity:
                        _refuse('INPUT_CHANGED')
        except OSError:
            _refuse('INPUT_CHANGED')

    @property
    def read_only(self):
        return () if self.directory is None else (self.directory,)

    @property
    def immutable_files(self):
        return () if self.path is None else (self.path,)

    @property
    def protected_directories(self):
        return tuple(path for path, _ in self.namespaces)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.directory is not None:
            # Never delete another directory after an external namespace replacement.
            if (self.directory_identity is not None
                    and self._directory_identity(self.directory) != self.directory_identity):
                _refuse('INPUT_CHANGED')
            shutil.rmtree(self.directory)
            self.directory = None


@contextlib.contextmanager
def execution(config, commit, candidate, environment, code_digest):
    """Construct one original context before confinement, restore nested registration on exit."""
    from . import gitio
    saved = os.environ.pop(VARIABLE, None)
    token = _CURRENT.set(None)
    owner = None
    try:
        if fcntl is None or not hasattr(os, 'pread'):
            _refuse('UNAVAILABLE')
        configuration = config.root / 'vitr.toml'
        actual = hashlib.sha256(configuration.read_bytes()).hexdigest()
        if not config.configuration_sha256 or actual != config.configuration_sha256:
            _refuse('INPUT_CHANGED')
        facts = gitio.execution_source_inputs(config.root, commit, candidate / 'files',
                                              candidate / 'index', environment)
        document = dict(kind=KIND, execution_id=uuid.uuid4().hex, commit=commit,
                        tree=facts['tree'], code_sha256=code_digest,
                        source_root=str(config.root.resolve()), candidate_root=str((candidate / 'files').resolve()),
                        index=facts['index'], configuration={'path': str(configuration.resolve()), 'sha256': actual},
                        git_environment={key: environment.get(key) for key in GIT_KEYS})
        raw = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(',', ':'), sort_keys=True).encode('utf-8')
        parse(raw)
        owner = _Facts(raw, config)
        os.environ[VARIABLE] = str(owner.fd)
        _CURRENT.set(owner)
        yield owner
    finally:
        try:
            if owner is not None:
                try:
                    owner.check()
                finally:
                    owner.close()
        finally:
            _CURRENT.reset(token)
            if saved is None:
                os.environ.pop(VARIABLE, None)
            else:
                os.environ[VARIABLE] = saved
