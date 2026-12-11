"""Execution-local, typed actor capability. Candidate code runs only after confinement.

The broker and its authority are created before the ordinary candidate sandbox. The
unnamed inherited endpoint grants a subset of that authority, never a shell or policy.
"""
from __future__ import annotations

import array
import contextlib
import contextvars
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import re
import select
import selectors
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

from .errors import VitrError

try:
    import fcntl
    import resource
except ImportError:  # Non-Unix hosts retain ordinary ask/review/configuration support.
    fcntl = resource = None

REQUEST_BYTES = 65536
RESPONSE_BYTES = 1048576
TAIL_BYTES = 65536
OUTPUT_BYTES = 2 * 1024 * 1024
FRAME_SECONDS = 5
MAX_TIMEOUT = 3600
_KEYS = {"profile", "argv", "cwd", "scratch", "env", "timeout"}
_RESULT_KEYS = {"status", "returncode", "stdout", "stderr", "reason"}
_REASONS = {"TIMEOUT", "OUTPUT_LIMIT", "INVALID_REQUEST", "AUTHORITY_DENIED", "INVALID_DESCRIPTOR",
            "INVALID_SCRATCH", "INPUT_CHANGED", "CONFINEMENT_FAILED", "LAUNCH_FAILED"}
_VARIABLES = ("VITR_ACTOR_FD", "VITR_ACTOR_SCRATCH", "VITR_ACTOR_SOURCE_ROOT", "TMPDIR")
_ENDPOINT = contextvars.ContextVar("vitr_actor_endpoint", default=None)
_CLIENT_LOCK = threading.Lock()
_STATUS_FD = None
_CONTROLLER_FDS = set()


def _after_fork():
    # The confined runner inherits the public client endpoint only.
    for descriptor in tuple(_CONTROLLER_FDS):
        os.close(descriptor)
    _CONTROLLER_FDS.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


class _BSDInfo(ctypes.Structure):
    # Darwin SDK sys/proc_info.h: PROC_PIDTBSDINFO, available since macOS10.5.
    _fields_ = [("head", ctypes.c_uint32 * 12), ("comm", ctypes.c_char * 16),
                ("name", ctypes.c_char * 32), ("tail", ctypes.c_uint32 * 6),
                ("seconds", ctypes.c_uint64), ("microseconds", ctypes.c_uint64)]


def _process_identity(pid):
    info = _BSDInfo()
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    library.proc_pidinfo.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                    ctypes.c_void_p, ctypes.c_int)
    count = library.proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))
    if count != ctypes.sizeof(info):
        return None
    return (int(info.head[3]), int(info.seconds), int(info.microseconds)), int(info.head[1])


def _status(kind, pid, identity=None):
    if _STATUS_FD is not None:
        os.write(_STATUS_FD, json.dumps([kind, pid, identity], separators=(",", ":")).encode() + b"\n")


def _orphan_cleanup(identity):
    pid = identity[0]
    current = _process_identity(pid)
    if current is None or current[0] != tuple(identity):
        return
    # The recorded actor cannot fork; exact birth identity prevents PID reuse.
    if current[1] != 5:  # SZOMB: already nonexecuting, awaiting init's reap.
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        current = _process_identity(pid)
        if current is None or current[0] != tuple(identity):
            return
        time.sleep(.01)
    if current[1] != 5:
        raise VitrError("Owned actor cleanup could not be established")


def _controller(pid, status, guard, result):
    active, pending = None, bytearray()
    os.set_blocking(status, False)
    try:
        while True:
            if select.select([status], [], [], .02)[0]:
                data = os.read(status, 4096)
                pending.extend(data)
                if len(pending) > 4096:
                    raise VitrError("Actor lifecycle channel overflow")
                while b"\n" in pending:
                    line, _, rest = pending.partition(b"\n")
                    pending = bytearray(rest)
                    kind, actor, identity = json.loads(line)
                    if kind == "active":
                        active = tuple(identity)
                        if active[0] != actor:
                            raise VitrError("Actor lifecycle identity mismatch")
                    elif kind == "done" and active is not None and actor == active[0]:
                        active = None
                    else:
                        raise VitrError("Actor lifecycle ordering failed")
            with result["wait_lock"]:
                found, wait_status = os.waitpid(pid, os.WNOHANG)
                if found:
                    result["wait_status"] = wait_status
            if found:
                # Broker writes DONE before exit; drain its final complete status.
                while True:
                    try:
                        data = os.read(status, 4096)
                    except BlockingIOError:
                        break
                    if not data:
                        break
                    pending.extend(data)
                for line in pending.splitlines():
                    kind, actor, identity = json.loads(line)
                    if kind == "active":
                        active = tuple(identity)
                    elif kind == "done" and active is not None and actor == active[0]:
                        active = None
                result["wait_status"] = wait_status
                break
        if active is not None:
            _orphan_cleanup(active)
    except BaseException as error:
        result["error"] = type(error).__name__
        if active is not None:
            _orphan_cleanup(active)
    finally:
        # EOF is withheld until the recorded actor is nonexecuting/reaped.
        _CONTROLLER_FDS.difference_update((guard.fileno(), status))
        guard.close()
        os.close(status)



class ActorUnavailable(VitrError):
    """A safe local capability error; never authorizes direct execution."""


class _Refused(Exception):
    def __init__(self, reason):
        self.reason = reason


def inherited_fds():
    value = _ENDPOINT.get()
    return () if value is None else (value,)


def _identity(path):
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise _Refused("INPUT_CHANGED")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return (info.st_dev, info.st_ino, info.st_size, digest)


def _inside(path, root):
    return path == root or root in path.parents


def _literal(path, root, *, exists=True):
    """Check every path component, including ancestors of the authority root."""
    path = Path(path)
    if not path.is_absolute() or any(p in (".", "..") for p in str(path).split("/")):
        raise _Refused("AUTHORITY_DENIED")
    if "\0" in str(path) or "\n" in str(path) or "\r" in str(path):
        raise _Refused("AUTHORITY_DENIED")
    if not _inside(path, root):
        raise _Refused("AUTHORITY_DENIED")
    current = Path(path.anchor)
    for component in path.parts[1:]:
        current /= component
        if current.is_symlink():
            raise _Refused("AUTHORITY_DENIED")
    if exists and not path.exists():
        raise _Refused("AUTHORITY_DENIED")
    if path.exists() and path.is_file() and path.stat().st_nlink != 1:
        raise _Refused("AUTHORITY_DENIED")
    return path


def _unaliased(root):
    """A generated subtree must not silently expose an external hardlink inode."""
    def entries():
        yield root
        if root.is_dir():
            yield from root.rglob("*")
    for path in entries():
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise VitrError("Actor read inputs contain a hardlinked regular file")


def _decode(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError("constant")))


def _encode(value, limit):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if not data or len(data) > limit:
        raise ActorUnavailable("INVALID_REQUEST")
    return struct.pack("!I", len(data)) + data


def _receive(endpoint, limit, *, descriptors, wait_seconds=FRAME_SECONDS):
    """Bounded stream framing; collect and close every received descriptor on error."""
    received = []
    deadline = time.monotonic() + wait_seconds
    first = True

    def read_exact(amount):
        nonlocal deadline, first
        chunks = bytearray()
        while len(chunks) < amount:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([endpoint], [], [], remaining)[0]:
                raise ActorUnavailable("TRANSPORT_FAILED")
            data, ancillary, flags, _ = endpoint.recvmsg(amount - len(chunks), socket.CMSG_SPACE(8))
            if first and data:
                deadline, first = time.monotonic() + FRAME_SECONDS, False
            for level, kind, raw in ancillary:
                if level != socket.SOL_SOCKET or kind != socket.SCM_RIGHTS:
                    raise ActorUnavailable("TRANSPORT_FAILED")
                values = array.array("i")
                values.frombytes(raw[:len(raw) - len(raw) % values.itemsize])
                received.extend(values)
            if flags & socket.MSG_CTRUNC or not data:
                raise ActorUnavailable("TRANSPORT_FAILED")
            chunks.extend(data)
        return bytes(chunks)
    try:
        length = struct.unpack("!I", read_exact(4))[0]
        if not 0 < length <= limit:
            raise ActorUnavailable("TRANSPORT_FAILED")
        data = read_exact(length)
        if len(received) != (1 if descriptors else 0):
            raise _Refused("INVALID_DESCRIPTOR")
        value = _decode(data)
        return value, received.pop() if descriptors else None
    except BaseException:
        for descriptor in received:
            os.close(descriptor)
        raise


def _descriptor(descriptor):
    if fcntl is None:
        raise _Refused("INVALID_DESCRIPTOR")
    info = os.fstat(descriptor)
    mode = fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or mode != os.O_RDONLY:
        raise _Refused("INVALID_DESCRIPTOR")
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, mode)


def _request(value):
    if not isinstance(value, dict) or set(value) != _KEYS:
        raise _Refused("INVALID_REQUEST")
    argv, env, seconds = value["argv"], value["env"], value["timeout"]
    if (not isinstance(argv, list) or not 1 <= len(argv) <= 256
            or any(not isinstance(s, str) or "\0" in s or len(s.encode()) > 8192 for s in argv)
            or not argv[0] or not isinstance(env, dict) or len(env) > 64):
        raise _Refused("INVALID_REQUEST")
    if any(not isinstance(k, str) or not isinstance(v, str) or "\0" in k + v
           or len(k.encode()) > 128 or len(v.encode()) > 8192 for k, v in env.items()):
        raise _Refused("INVALID_REQUEST")
    if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
            or not 0 < seconds <= MAX_TIMEOUT or not math.isfinite(seconds)):
        raise _Refused("INVALID_REQUEST")
    if any(not isinstance(value[k], str) or not value[k] or "\0" in value[k]
           for k in ("profile", "cwd", "scratch")):
        raise _Refused("INVALID_REQUEST")
    return value


def _result(status, returncode=None, stdout="", stderr="", reason=None):
    return dict(status=status, returncode=returncode, stdout=stdout, stderr=stderr, reason=reason)


def _valid_result(value):
    if not isinstance(value, dict) or set(value) != _RESULT_KEYS:
        return False
    status, code, reason = value["status"], value["returncode"], value["reason"]
    if code is not None and (isinstance(code, bool) or not isinstance(code, int)):
        return False
    if not all(isinstance(value[k], str) for k in ("stdout", "stderr")):
        return False
    if status == "complete":
        return isinstance(code, int) and reason is None
    if status == "timeout":
        return isinstance(code, int) and reason == "TIMEOUT"
    return status == "error" and reason in _REASONS


def run(argv, *, profile, cwd, scratch, env, timeout, descriptor):
    """Reference stdlib client. No Popen kwargs, streams, policy or root selectors."""
    request = _request(dict(profile=profile, argv=list(argv), cwd=str(cwd), scratch=str(scratch),
                            env=env, timeout=timeout))
    try:
        number = int(os.environ["VITR_ACTOR_FD"])
        if not stat.S_ISSOCK(os.fstat(number).st_mode):
            raise ValueError()
        _descriptor(descriptor)
        packet = _encode(request, REQUEST_BYTES)
    except (KeyError, ValueError, OSError, _Refused) as error:
        raise ActorUnavailable("UNAVAILABLE") from error
    with _CLIENT_LOCK, socket.fromfd(number, socket.AF_UNIX, socket.SOCK_STREAM) as endpoint:
        endpoint.settimeout(timeout + FRAME_SECONDS + 2)
        try:
            sent = endpoint.sendmsg([packet], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                                array.array("i", [descriptor]))])
            endpoint.sendall(packet[sent:])
            value, _ = _receive(endpoint, RESPONSE_BYTES, descriptors=False, wait_seconds=timeout + 2)
            if not _valid_result(value):
                raise ActorUnavailable("TRANSPORT_FAILED")
            return value
        except BaseException as error:
            # A half-close signals cancellation; EOF arrives only after broker reaping.
            try:
                endpoint.shutdown(socket.SHUT_WR)
                endpoint.settimeout(FRAME_SECONDS)
                while endpoint.recv(4096):
                    pass
            except OSError:
                pass
            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                raise
            raise ActorUnavailable("TRANSPORT_FAILED") from error


@dataclass(frozen=True)
class _Executable:
    path: Path
    identity: tuple
    directories: tuple[Path, ...]
    libraries: tuple[Path, ...]
    excluded: tuple[Path, ...]
    library_identities: tuple = ()
    image: Path | None = None
    image_identity: tuple = ()

    def check(self):
        if self.path.resolve() != self.path or _identity(self.path) != self.identity:
            raise _Refused("INPUT_CHANGED")
        if self.image is not None and (self.image.resolve() != self.image or _identity(self.image) != self.image_identity):
            raise _Refused("INPUT_CHANGED")
        for library, identity in self.library_identities:
            if library.resolve() != library or _identity(library) != identity:
                raise _Refused("INPUT_CHANGED")


def _native_image(path):
    # Reject scripts before any unconfined runtime metadata invocation.
    with path.open("rb") as stream:
        magic = stream.read(4)
    if magic not in (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
                     b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
                     b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca"):
        raise VitrError("Actor runtime must be a native executable")


def _runtime(path, interpreter):
    directories, excluded, image = (), (), path
    _native_image(path)
    roots = [path]
    if interpreter:
        code = ("import ctypes,json,os,sys; b=ctypes.create_string_buffer(4096); "
                "l=ctypes.CDLL('/usr/lib/libproc.dylib'); n=l.proc_pidpath(os.getpid(),b,4096); "
                "assert n>0; print(json.dumps({'image':b.value.decode(),'paths':sys.path}))")
        command = [str(path), "-I", "-S", "-c", code]
        def metadata(executable):
            result = subprocess.run(command, executable=executable, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={"PATH": "/usr/bin:/bin"},
                timeout=10, check=True)
            value = json.loads(result.stdout)
            if (not isinstance(value, dict) or set(value) != {"image", "paths"}
                    or not isinstance(value["image"], str) or not Path(value["image"]).is_absolute()
                    or not isinstance(value["paths"], list)
                    or any(not isinstance(p, str) or not p or not Path(p).is_absolute() for p in value["paths"])):
                raise VitrError("Actor runtime metadata is invalid")
            return value
        first = metadata(path)
        image = Path(first["image"]).resolve(strict=True)
        _native_image(image)
        if not os.access(image, os.X_OK) or image.stat().st_mode & 0o022:
            raise VitrError("Actor runtime image is not protected and executable")
        second = metadata(image)
        if first != second:
            raise VitrError("Actor runtime direct image metadata changed")
        entries = first["paths"] + second["paths"]
        directories = tuple(dict.fromkeys(Path(p).resolve() for p in entries
            if "site-packages" not in Path(p).resolve().parts and Path(p).is_dir()))
        excluded = tuple(p / "site-packages" for p in directories)
        roots.append(image)
        for directory in directories:
            roots.extend(directory.glob("*.so"))
    libraries, pending, visited = set(), list(roots), set()
    while pending:
        binary = pending.pop()
        if binary in visited:
            continue
        visited.add(binary)
        output = subprocess.run(["/usr/bin/otool", "-L", str(binary)], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=10, check=True).stdout
        names = [line.strip().split(" (", 1)[0] for line in output.splitlines()[1:] if line.startswith("\t")]
        rpaths = None
        for name in names:
            if name.startswith(("/System/Library/", "/usr/lib/")):
                continue
            if name.startswith("@loader_path/"):
                library = binary.parent / name.removeprefix("@loader_path/")
            elif name.startswith("@executable_path/"):
                library = path.parent / name.removeprefix("@executable_path/")
            elif name.startswith("@rpath/"):
                if rpaths is None:
                    load = subprocess.run(["/usr/bin/otool", "-l", str(binary)], capture_output=True,
                                          text=True, timeout=10, check=True).stdout
                    rpaths = re.findall(r"cmd LC_RPATH\n\s+cmdsize \d+\n\s+path (.*?) \(offset", load)
                possibilities = [Path(p.replace("@loader_path", str(binary.parent)).replace(
                    "@executable_path", str(path.parent))) / name.removeprefix("@rpath/") for p in rpaths]
                possibilities += [path.parent.parent / "lib" / name.removeprefix("@rpath/")]
                library = next((p for p in possibilities if p.is_file()), None)
                if library is None:
                    raise VitrError("Actor runtime has an unresolved library")
            else:
                library = Path(name)
            library = library.resolve(strict=True)
            if library != binary and library not in libraries:
                _identity(library)
                libraries.add(library)
                pending.append(library)
    return directories, tuple(sorted(libraries)), excluded, image


class Authority:
    """Immutable roots/profile/runtime snapshot; mutable scratch belongs to broker only."""
    def __init__(self, config, candidate, tracked):
        self.candidate = (candidate / "files").resolve()
        self.inputs = (candidate / "actor-inputs").resolve()
        self.outputs = (candidate / "actor-outputs").resolve()
        for existing in candidate.rglob("*"):
            if existing.is_file() and not existing.is_symlink() and existing.stat().st_nlink != 1:
                raise VitrError("A fresh native actor run must contain no hardlinks")
        _process_identity(os.getpid())
        self.inputs.mkdir(mode=0o700)
        self.outputs.mkdir(mode=0o700)
        self.profiles, self.allocated = {}, {}
        self.read_only = [self.outputs]
        self.config_path = config.root / "vitr.toml"
        self.configuration_sha256 = config.configuration_sha256
        if not self.configuration_sha256:
            raise VitrError("Actor profiles require a loaded configuration snapshot")
        self.check_config()
        runtime_cache = {}
        for name, profile in config.actors.items():
            sources = tuple(_literal(self.candidate / p, self.candidate) for p in profile.candidate_read)
            generated = tuple(_literal(config.root / p, config.root) for p in profile.generated_read)
            for admitted_root in (*sources, *generated):
                _unaliased(admitted_root)
            for root in profile.generated_read:
                if any(path == root or path.startswith(root + "/") for path in tracked):
                    raise VitrError("Actor generated inputs contain tracked authored files")
            executables = {}
            for selector in profile.executables:
                selected = config.python or sys.executable if selector == "@runner" else selector
                found = shutil.which(selected)
                if found is None:
                    raise VitrError("Actor executable is unavailable")
                path = Path(found).resolve(strict=True)
                identity = _identity(path)
                if not os.access(path, os.X_OK) or path.stat().st_mode & 0o022:
                    raise VitrError("Actor executable is not protected and executable")
                if path not in runtime_cache:
                    runtime_cache[path] = _runtime(path, selector == "@runner")
                directories, libraries, excluded, image = runtime_cache[path]
                executable = _Executable(path, identity, directories, libraries, excluded,
                    tuple((library, _identity(library)) for library in libraries), image, _identity(image))
                executables[str(path)] = executable
                self.read_only.extend((path, image, *directories, *libraries))
            self.profiles[name] = (sources, generated, executables, frozenset(profile.environment))
            self.read_only.extend((*sources, *generated))
        self.read_only = tuple(dict.fromkeys(self.read_only))
        protected = {candidate.resolve(), self.candidate, self.inputs, self.outputs}
        for root in self.read_only:
            if _inside(root, candidate.resolve()):
                protected.update(p for p in root.parents if _inside(p, candidate.resolve()))
                if root.is_dir():
                    protected.add(root)
        self.protected_directories = tuple(sorted(protected))
        self.namespace_identities = tuple((p, self._directory_identity(p)) for p in self.protected_directories)

    @staticmethod
    def _directory_identity(path):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or path.resolve() != path:
            raise _Refused("INPUT_CHANGED")
        return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_uid

    def check_namespaces(self):
        for path, identity in self.namespace_identities:
            if self._directory_identity(path) != identity:
                raise _Refused("INPUT_CHANGED")

    def check_config(self):
        if hashlib.sha256(self.config_path.read_bytes()).hexdigest() != self.configuration_sha256:
            raise _Refused("INPUT_CHANGED")

    def admit(self, value, descriptor):
        _request(value)
        _descriptor(descriptor)
        self.check_config()
        self.check_namespaces()
        if value["profile"] not in self.profiles:
            raise _Refused("AUTHORITY_DENIED")
        sources, generated, executables, environment = self.profiles[value["profile"]]
        executable = executables.get(value["argv"][0])
        if executable is None or not set(value["env"]) <= environment:
            raise _Refused("AUTHORITY_DENIED")
        executable.check()
        cwd = Path(value["cwd"])
        if not (_inside(cwd, self.inputs) or any(_inside(cwd, root) or (_inside(cwd, self.candidate) and _inside(root, cwd)) for root in sources)):
            raise _Refused("AUTHORITY_DENIED")
        _literal(cwd, self.inputs if _inside(cwd, self.inputs) else self.candidate)
        if not cwd.is_dir():
            raise _Refused("AUTHORITY_DENIED")
        scratch = Path(value["scratch"])
        if scratch.parent != self.outputs or not re.fullmatch(r"[A-Za-z0-9_-]+", scratch.name):
            raise _Refused("INVALID_SCRATCH")
        if scratch in self.allocated:
            if _literal(scratch, self.outputs).stat().st_ino != self.allocated[scratch]:
                raise _Refused("INVALID_SCRATCH")
            for path in scratch.rglob("*"):
                if path.is_symlink() or path.is_file() and path.stat().st_nlink != 1:
                    raise _Refused("INVALID_SCRATCH")
        else:
            try:
                scratch.mkdir(mode=0o700)
            except OSError as error:
                raise _Refused("INVALID_SCRATCH") from error
            self.allocated[scratch] = scratch.stat().st_ino
        return executable, sources, generated, scratch


def _sandbox(executable, sources, generated, inputs, scratch, cwd=None):
    def quoted(path):
        return json.dumps(str(path), ensure_ascii=False)
    def paths(operation, directories=(), files=()):
        filters = [f"(subpath {quoted(p)})" for p in directories]
        filters += [f"(literal {quoted(p)})" for p in files]
        return f"(allow {operation} {' '.join(filters)})\n" if filters else ""
    directories = [p for p in (*sources, *generated) if p.is_dir()]
    files = [p for p in (*sources, *generated) if p.is_file()]
    profile = "(version 1)\n(allow default)\n(deny file-read-data)\n(deny file-write*)\n"
    profile += paths("file-read-data", [*directories, *executable.directories, inputs, scratch,
                      Path('/System/Library'), Path('/usr/lib'), Path('/usr/share/zoneinfo'),
                      Path('/private/var/db/timezone')], [*files, executable.path, executable.image or executable.path, *executable.libraries,
                      Path('/dev/null'), Path('/dev/random'), Path('/dev/urandom'), Path('/')])
    if cwd is not None:
        profile += f"(allow file-read-data (require-all (literal {quoted(cwd)}) (vnode-type DIRECTORY)))\n"
    for excluded in executable.excluded:
        profile += f"(deny file-read-data (subpath {quoted(excluded)}))\n"
    profile += paths("file-write*", [scratch], [Path('/dev/null')])
    profile += f"(deny file-write* (literal {quoted(scratch)}))\n"
    profile += "(deny file-link file-mount file-write-owner file-write-flags)\n"
    profile += "(deny network*)\n(deny process-fork)\n(deny process-exec)\n"
    profile += f"(allow process-exec (literal {quoted(executable.image or executable.path)}))\n"
    profile += "(deny signal)\n(allow signal (target self))\n"
    library = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
    library.sandbox_init.argtypes = (ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_char_p))
    error = ctypes.c_char_p()
    if library.sandbox_init(profile.encode(), 0, ctypes.byref(error)):
        if error.value:
            library.sandbox_free_error(error)
        raise _Refused("CONFINEMENT_FAILED")


def _kill(pid):
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        found, status = os.waitpid(pid, os.WNOHANG)
        if found:
            return os.waitstatus_to_exitcode(status)
        time.sleep(.01)
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


def _execute(authority, value, descriptor, endpoint):
    admission = authority.admit(value, descriptor)
    # No further broker file opens/closes for this inode before actor reaping.
    try:
        fcntl.lockf(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB, 0, 0, os.SEEK_SET)
    except OSError as error:
        raise _Refused("AUTHORITY_DENIED") from error
    try:
        return _execute_locked(authority, value, descriptor, endpoint, admission)
    finally:
        fcntl.lockf(descriptor, fcntl.LOCK_UN, 0, 0, os.SEEK_SET)


def _execute_locked(authority, value, descriptor, endpoint, admission):
    executable, sources, generated, scratch = admission
    descriptor_identity = _descriptor(descriptor)
    pipes = [os.pipe() for _ in range(4)]
    (output_read, output_write), (error_read, error_write), (setup_read, setup_write), (gate_read, gate_write) = pipes
    pid, reaped, announced, selector = None, False, False, None
    streams = {output_read: bytearray(), error_read: bytearray(), setup_read: bytearray()}
    observed = {output_read: 0, error_read: 0}
    try:
        pid = os.fork()
        if pid == 0:
            reason = "LAUNCH_FAILED"
            try:
                os.close(gate_write)
                if _STATUS_FD is not None:
                    os.close(_STATUS_FD)
                os.setsid()
                for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                    signal.signal(number, signal.SIG_DFL)
                if os.read(gate_read, 2) != b"go":
                    os._exit(70)
                setup = fcntl.fcntl(setup_write, fcntl.F_DUPFD_CLOEXEC, 10)
                null = os.open(os.devnull, os.O_RDONLY)
                os.dup2(null, 0)
                os.dup2(output_write, 1)
                os.dup2(error_write, 2)
                os.dup2(descriptor, 3, inheritable=True)
                os.closerange(4, setup)
                os.closerange(setup + 1, min(resource.getrlimit(resource.RLIMIT_NOFILE)[0], 1048576))
                if _descriptor(3) != descriptor_identity:
                    raise _Refused("INVALID_DESCRIPTOR")
                executable.check()
                authority.check_namespaces()
                os.chdir(value["cwd"])
                _sandbox(executable, sources, generated, authority.inputs, scratch, Path(value["cwd"]))
                environment = {"PATH": str(executable.path.parent) + ":/usr/bin:/bin", "HOME": str(scratch),
                               "TMPDIR": str(scratch), "LANG": "C.UTF-8", **value["env"]}
                os.execve(executable.image or executable.path, value["argv"], environment)
            except BaseException as error:
                if isinstance(error, _Refused):
                    reason = error.reason
                try:
                    os.write(setup if 'setup' in locals() else setup_write, reason.encode())
                except OSError:
                    pass
            os._exit(70)
        identity = _process_identity(pid)
        if identity is None:
            raise _Refused("LAUNCH_FAILED")
        _status("active", pid, identity[0])
        announced = True
        os.write(gate_write, b"go")
        for descriptor_pipe in (output_write, error_write, setup_write, gate_read, gate_write):
            os.close(descriptor_pipe)
        pipes = [(output_read,), (error_read,), (setup_read,)]
        selector = selectors.DefaultSelector()
        for descriptor_pipe in streams:
            os.set_blocking(descriptor_pipe, False)
            selector.register(descriptor_pipe, selectors.EVENT_READ)
        selector.register(endpoint, selectors.EVENT_READ)
        deadline = time.monotonic() + value["timeout"]
        status, reason, code = "complete", None, None
        while True:
            if os.getppid() == 1:
                raise ActorUnavailable("TRANSPORT_FAILED")
            if time.monotonic() >= deadline:
                status, reason = "timeout", "TIMEOUT"
                break
            for key, _ in selector.select(.05):
                if key.fileobj is endpoint:
                    raise ActorUnavailable("TRANSPORT_FAILED")
                descriptor_pipe = key.fd
                data = os.read(descriptor_pipe, 65536)
                if not data:
                    selector.unregister(descriptor_pipe)
                    continue
                streams[descriptor_pipe].extend(data)
                if descriptor_pipe in observed:
                    observed[descriptor_pipe] += len(data)
                    del streams[descriptor_pipe][:-TAIL_BYTES]
                    if observed[descriptor_pipe] > OUTPUT_BYTES:
                        status, reason = "error", "OUTPUT_LIMIT"
                elif len(streams[descriptor_pipe]) > 128:
                    raise ActorUnavailable("TRANSPORT_FAILED")
            if reason:
                break
            found, wait_status = os.waitpid(pid, os.WNOHANG)
            if found:
                code, reaped = os.waitstatus_to_exitcode(wait_status), True
                for descriptor_pipe in streams:
                    while True:
                        try:
                            data = os.read(descriptor_pipe, 65536)
                        except BlockingIOError:
                            break
                        if not data:
                            break
                        streams[descriptor_pipe].extend(data)
                        if descriptor_pipe in observed:
                            observed[descriptor_pipe] += len(data)
                            del streams[descriptor_pipe][:-TAIL_BYTES]
                break
        if not reaped:
            code = _kill(pid)
            reaped = True
        setup_reason = bytes(streams[setup_read]).decode("ascii", errors="replace")
        if setup_reason:
            status, reason = "error", setup_reason if setup_reason in _REASONS else "LAUNCH_FAILED"
        if any(count > OUTPUT_BYTES for count in observed.values()):
            status, reason = "error", "OUTPUT_LIMIT"
        # Child is already reaped: same-inode opens can no longer shorten its lease.
        executable.check()
        authority.check_config()
        return _result(status, code, bytes(streams[output_read]).decode("utf-8", errors="replace"),
                       bytes(streams[error_read]).decode("utf-8", errors="replace"), reason)
    finally:
        if pid is not None and not reaped:
            _kill(pid)
        if announced:
            _status("done", pid)
        if selector is not None:
            selector.close()
        for pair in pipes:
            for descriptor_pipe in pair:
                try:
                    os.close(descriptor_pipe)
                except OSError:
                    pass


def _serve(authority, endpoint, parent):
    # This process is core-owned and has never entered candidate confinement.
    def stop(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    try:
        while os.getppid() == parent:
            if not select.select([endpoint], [], [], .1)[0]:
                continue
            descriptor = None
            try:
                value, descriptor = _receive(endpoint, REQUEST_BYTES, descriptors=True)
                result = _execute(authority, value, descriptor, endpoint)
            except _Refused as error:
                result = _result("error", reason=error.reason)
            except (ValueError, UnicodeError, TypeError, struct.error):
                result = _result("error", reason="INVALID_REQUEST")
            finally:
                if descriptor is not None:
                    os.close(descriptor)
            endpoint.sendall(_encode(result, RESPONSE_BYTES))
    except (ActorUnavailable, OSError, SystemExit):
        pass
    finally:
        endpoint.close()


@contextlib.contextmanager
def execution(config, candidate, tracked):
    """Create and revoke one native capability without putting runtime state in Config."""
    saved = {key: os.environ.get(key) for key in _VARIABLES}
    for key in _VARIABLES[:-1]:
        os.environ.pop(key, None)
    token = _ENDPOINT.set(None)
    endpoint, pid, monitor = None, None, None
    lifecycle = {"wait_lock": threading.Lock()}
    try:
        if sys.platform != "darwin" or not config.actors:
            yield None
            return
        try:
            authority = Authority(config, Path(candidate), tracked)
        except (_Refused, OSError, subprocess.SubprocessError) as error:
            raise VitrError("Actor authority is unavailable before candidate execution") from error
        server, endpoint = socket.socketpair()
        status_read, status_write = os.pipe()
        parent = os.getpid()
        pid = os.fork()
        if pid == 0:
            global _STATUS_FD
            status_code = 70
            try:
                os.setsid()
                endpoint.close()
                os.close(status_read)
                _STATUS_FD = status_write
                _serve(authority, server, parent)
                status_code = 0
            finally:
                # Child exceptions must never unwind into parent cleanup (pid=0).
                os._exit(status_code)
        os.close(status_write)
        authority.broker_pid = pid
        _CONTROLLER_FDS.update((server.fileno(), status_read))
        monitor = threading.Thread(target=_controller, args=(pid, status_read, server, lifecycle), daemon=True)
        monitor.start()
        os.environ.update(VITR_ACTOR_FD=str(endpoint.fileno()), VITR_ACTOR_SCRATCH=str(authority.outputs),
                          VITR_ACTOR_SOURCE_ROOT=str(config.root.resolve()), TMPDIR=str(authority.inputs))
        _ENDPOINT.set(endpoint.fileno())
        yield authority
    finally:
        cleanup_error = None
        try:
            if endpoint is not None:
                try:
                    endpoint.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                endpoint.close()
            if pid is not None:
                with lifecycle["wait_lock"]:
                    if "wait_status" not in lifecycle:
                        try:
                            os.kill(pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                if monitor is not None:
                    monitor.join(5)
                    if monitor.is_alive() or lifecycle.get("error"):
                        cleanup_error = VitrError("Actor controller cleanup failed")
        finally:
            _CONTROLLER_FDS.clear()
            _ENDPOINT.reset(token)
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        if cleanup_error is not None:
            raise cleanup_error
