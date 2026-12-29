"""Bounded private failed-target evidence; the candidate is the child's only writable subtree."""
from __future__ import annotations

import codecs
import contextlib
import contextvars
import hashlib
import hmac
import io
import json
import locale
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any

from . import actors, execution_source, limits
from .canonical import canonical, sha256
from .errors import VitrError

KIND = "vitr-diagnostic/1"
TARGET_BYTES = 2 * 1024 * 1024
EXECUTION_BYTES = 64 * 1024 * 1024
MAX_TARGETS = 128
MAX_FILES = 16
MAX_SLOTS = 128
MANIFEST_BYTES = 128 * 1024
FREE_FLOOR = int(10.5 * 1024**3)
TAIL = 4000
LOG_SUFFIXES = {".log", ".txt", ".jsonl", ".stdout", ".stderr", ".out", ".err"}
CURRENT = contextvars.ContextVar("vitr_diagnostic_context", default=None)
REASONS = frozenset({"STAGING_UNAVAILABLE", "CAPTURE_LIMIT", "CAPTURE_WRITE_FAILED", "PIPE_READ_FAILED",
    "SOURCE_CHANGED", "FULL_STREAM_CAPTURE_UNAVAILABLE", "DECLARATION_OR_POLICY_ERROR", "PRIVACY_POLICY_REQUIRED",
    "FILE_LIMIT", "DECLARED_LOG_UNAVAILABLE", "PRIVACY_FULL_CAPTURE_REQUIRED", "PRIVACY_DENIED",
    "PRIVACY_VALIDATION_FAILED", "PRIVACY_WITHHELD", "LOW_SPACE", "STORE_CAPACITY", "PUBLICATION_FAILED",
    "MANIFEST_UNAVAILABLE", "EXECUTION_LIMIT", "INVALID_METADATA"})


def _reasons(values):
    if not isinstance(values, list):
        return ["INVALID_METADATA"]
    return sorted({value if isinstance(value, str) and value in REASONS else "INVALID_METADATA" for value in values})


def _artifacts_valid(artifacts):
    if not isinstance(artifacts, list) or len(artifacts) > MAX_FILES:
        return False
    for item in artifacts:
        if not isinstance(item, dict) or item.get("kind") not in ("stdout", "stderr", "log"):
            return False
        name = item.get("name")
        if not isinstance(name, str) or len(name) > 128 or re.fullmatch(r"[A-Za-z0-9_.-]+", name) is None or name in (".", "..", "manifest.json"):
            return False
        if not isinstance(item.get("bytes"), int) or not isinstance(item.get("observed_bytes"), int):
            return False
        if not 0 <= item["bytes"] <= min(TARGET_BYTES, item["observed_bytes"]):
            return False
        if not isinstance(item.get("sha256"), str) or re.fullmatch(r"[0-9a-f]{64}", item["sha256"]) is None:
            return False
        if "INVALID_METADATA" in _reasons(item.get("problems", [])):
            return False
    return len({item["name"] for item in artifacts}) == len(artifacts) and sum(item["bytes"] for item in artifacts) <= TARGET_BYTES



class EvidenceError(VitrError):
    def __init__(self, message, evidence):
        super().__init__(message)
        self.evidence = evidence


class Quota:
    def __init__(self):
        self.used = 0
        self.targets = {}
        self.mutex = threading.Lock()

    def release(self, target):
        with self.mutex:
            self.used -= self.targets.pop(target, 0)

    def take(self, target, size):
        with self.mutex:
            available = max(0, min(size, TARGET_BYTES - self.targets.get(target, 0), EXECUTION_BYTES - self.used))
            self.targets[target] = self.targets.get(target, 0) + available
            self.used += available
            return available


def _private(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir() or stat.S_IMODE(directory.stat().st_mode) & 0o077:
        raise OSError("diagnostic directory is not private")


def _sync(directory):
    descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _json(path, document):
    data = canonical(document)
    if len(data) > MANIFEST_BYTES:
        raise OSError("diagnostic manifest exceeds bound")
    handle, temporary = tempfile.mkstemp(prefix=".manifest-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _sync(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _safe_path(root, relative):
    value = Path(relative)
    if value.is_absolute() or ".." in value.parts or not value.parts:
        raise OSError("unsafe diagnostic path")
    current = root
    for part in value.parts:
        current = current / part
        if current.is_symlink():
            raise OSError("diagnostic symlink")
    current.resolve().relative_to(root.resolve())
    return current


def _open_regular(path):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(descriptor)
        raise OSError("diagnostic is not a private regular file")
    return os.fdopen(descriptor, "rb"), info


def _unknown(*problems):
    return {"state": "UNKNOWN", "manifest": None, "problems": sorted(set(problems))}


class Context:
    def __init__(self, execution, target, quota, enabled=True):
        self.execution = execution
        self.target = target
        self.key = sha256(target)
        self.directory = execution.stage / self.key
        self.quota = quota
        self.enabled = enabled

    def take(self, size):
        return self.quota.take(self.key, size) if self.enabled else 0


@contextlib.contextmanager
def staging(context):
    token = CURRENT.set(context)
    try:
        yield
    finally:
        CURRENT.reset(token)


def run(root, command, env=None):
    """Drain both pipes with bounded tails and optional private bounded capture.

    The runner starts in its own session, so the test set's time limit (`limits.CURRENT`), when
    one applies, kills its whole process group; a target the limit killed reports `timed_out`."""
    context = CURRENT.get()
    limit = limits.CURRENT.get()
    streams = []
    prefix = uuid.uuid4().hex
    for kind in ("stdout", "stderr"):
        item = {"kind": kind, "name": f"{prefix}.{kind}", "observed_bytes": 0, "bytes": 0,
                "sha256": hashlib.sha256(), "tail": "", "problems": [], "writer": None}
        if context is not None:
            try:
                if not context.enabled or shutil.disk_usage(root).free < FREE_FLOOR:
                    raise OSError("capture not admitted")
                _private(context.directory)
                item["writer"] = open(context.directory / item["name"], "xb")
                os.chmod(context.directory / item["name"], 0o600)
            except OSError:
                item["problems"].append("STAGING_UNAVAILABLE")
        streams.append(item)
    try:
        process = subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                   start_new_session=True,
                                   pass_fds=(*actors.inherited_fds(), *execution_source.inherited_fds()))
    except OSError as error:
        for item in streams:
            if item["writer"]:
                item["writer"].close()
        if context is not None:
            shutil.rmtree(context.directory, ignore_errors=True)
        raise VitrError(f"Could not start {command[0]}: {error}") from error

    def drain(pipe, item):
        decoder = io.IncrementalNewlineDecoder(
            codecs.getincrementaldecoder(locale.getpreferredencoding(False))("replace"), translate=True)
        try:
            while True:
                data = pipe.read(65536)
                if not data:
                    break
                item["observed_bytes"] += len(data)
                item["tail"] = (item["tail"] + decoder.decode(data))[-TAIL:]
                writer = item["writer"]
                if context is not None and writer is not None:
                    amount = context.take(len(data))
                    if amount < len(data):
                        item["problems"].append("CAPTURE_LIMIT")
                    try:
                        writer.write(data[:amount])
                        item["sha256"].update(data[:amount])
                        item["bytes"] += amount
                    except OSError:
                        item["problems"].append("CAPTURE_WRITE_FAILED")
                        with contextlib.suppress(OSError):
                            writer.close()
                        item["writer"] = None
            item["tail"] = (item["tail"] + decoder.decode(b"", final=True))[-TAIL:]
        except OSError:
            item["problems"].append("PIPE_READ_FAILED")
        finally:
            pipe.close()
            if item["writer"] is not None:
                try:
                    item["writer"].flush()
                    os.fsync(item["writer"].fileno())
                except OSError:
                    item["problems"].append("CAPTURE_WRITE_FAILED")
                finally:
                    item["writer"].close()

    workers = [threading.Thread(target=drain, args=(pipe, item), daemon=True)
               for pipe, item in zip((process.stdout, process.stderr), streams)]
    if limit is not None:
        limit.register(process)
    for worker in workers:
        worker.start()
    try:
        code = process.wait()
    finally:
        timed_out = limit.unregister(process) if limit is not None else False
    for worker in workers:
        # A process the limit killed may have left a descendant outside its group holding a pipe:
        # its output is read for a bounded grace only, so the set never waits on it.
        worker.join(limits.DRAIN_GRACE if timed_out else None)
    if code == 0 and any("PIPE_READ_FAILED" in item["problems"] for item in streams):
        raise VitrError("Successful target output observation is incomplete")
    result = {"outcome": "passed" if code == 0 else "failed", "exit": code,
              "output": (streams[0]["tail"] + streams[1]["tail"])[-TAIL:]}
    if timed_out:
        result["timed_out"] = True
    if context is not None and code != 0:
        result["_capture"] = [{key: value for key, value in item.items() if key not in ("writer", "tail", "sha256")}
                              | {"sha256": item["sha256"].hexdigest()} for item in streams]
    elif context is not None:
        shutil.rmtree(context.directory, ignore_errors=True)
    return result


def _log(context, root, relative, tracked):
    if not isinstance(relative, str) or len(relative) > 4096 or any(c in relative for c in "*?[]\0"):
        raise OSError("unsafe declaration")
    source = _safe_path(root, relative)
    normalized = source.relative_to(root).as_posix()
    if normalized in tracked or source.suffix.lower() not in LOG_SUFFIXES:
        raise OSError("source/database/nonlog declaration")
    reader, before = _open_regular(source)
    name = "log-" + sha256(normalized) + source.suffix.lower()
    digest = hashlib.sha256()
    total = 0
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    problems = []
    destination = context.directory / name
    created = False
    try:
        with reader, open(destination, "xb") as writer:
            created = True
            os.chmod(destination, 0o600)
            while data := reader.read(65536):
                if b"\0" in data:
                    raise OSError("binary diagnostic")
                decoder.decode(data)
                amount = context.take(len(data))
                if amount < len(data):
                    problems.append("CAPTURE_LIMIT")
                writer.write(data[:amount]); digest.update(data[:amount]); total += amount
                if amount < len(data):
                    break
            decoder.decode(b"", final=True)
            if _identity(before) != _identity(os.fstat(reader.fileno())):
                problems.append("SOURCE_CHANGED")
            writer.flush(); os.fsync(writer.fileno())
    except (OSError, UnicodeError):
        if created:
            destination.unlink(missing_ok=True)
        raise
    return {"kind": "log", "source": normalized, "name": name, "observed_bytes": before.st_size,
            "bytes": total, "sha256": digest.hexdigest(), "problems": problems}


def finish(context, config, runner, outcome, tracked):
    """Stage a complete failed outcome and apply runner-owned declarations/privacy."""
    outcome = dict(outcome)
    capture = outcome.pop("_capture", None)
    if capture is not None and (not _artifacts_valid(capture) or sorted(a["kind"] for a in capture) != ["stderr", "stdout"]):
        capture = None
    if outcome.get("outcome") != "failed":
        shutil.rmtree(context.directory, ignore_errors=True)
        return outcome
    problems = []
    artifacts = capture or []
    if not capture:
        problems.append("FULL_STREAM_CAPTURE_UNAVAILABLE")
    for artifact in artifacts:
        problems.extend(_reasons(artifact.get("problems", [])))
    declarations = []
    try:
        hook = getattr(runner, "diagnostic_files", None)
        if hook is not None:
            declarations = hook(config, context.target, dict(outcome))
            if not isinstance(declarations, list) or not all(isinstance(p, str) for p in declarations):
                raise TypeError("declarations must be a list of strings")
        policy = getattr(runner, "allow_diagnostic", None)
        if policy is not None and not callable(policy):
            raise TypeError("privacy policy must be callable")
    except Exception:
        policy = False
        declarations = []
        problems.append("DECLARATION_OR_POLICY_ERROR")
    withheld = policy is False or bool(declarations and policy is None)
    if declarations and policy is None:
        problems.append("PRIVACY_POLICY_REQUIRED")
    if len(declarations) > MAX_FILES - 2:
        problems.append("FILE_LIMIT")
        declarations = declarations[:MAX_FILES - 2]
    try:
        _private(context.directory)
        if not withheld:
            seen_logs = set()
            for relative in dict.fromkeys(declarations):
                try:
                    normalized = _safe_path(config.root, relative).relative_to(config.root).as_posix()
                    if normalized in seen_logs:
                        continue
                    seen_logs.add(normalized)
                    artifact = _log(context, config.root, normalized, tracked)
                    artifacts.append(artifact)
                    problems.extend(artifact["problems"])
                except (OSError, ValueError, UnicodeError):
                    problems.append("DECLARED_LOG_UNAVAILABLE")
        if policy:
            if not capture or any(a.get("bytes") != a.get("observed_bytes") for a in artifacts):
                withheld = True
                problems.append("PRIVACY_FULL_CAPTURE_REQUIRED")
            for artifact in artifacts:
                try:
                    staged_path = _safe_path(context.directory, artifact["name"])
                    allowed = policy(config, context.target, artifact["kind"], staged_path)
                    if allowed is not True:
                        withheld = True
                        problems.append("PRIVACY_DENIED")
                except Exception:
                    withheld = True
                    problems.append("PRIVACY_VALIDATION_FAILED")
        if withheld:
            outcome["output"] = "Diagnostic output withheld by project privacy policy"
            for child in context.directory.iterdir():
                if child.is_file() or child.is_symlink():
                    child.unlink()
            artifacts = []
            outcome["output"] = "Diagnostic output withheld by project privacy policy"
            problems.append("PRIVACY_WITHHELD")
        document = {"kind": KIND, "execution": context.execution.identity, "target": context.target,
                    "target_sha256": context.key, "runner": context.execution.runner,
                    "commit": context.execution.commit, "code_sha256": context.execution.code_digest,
                    "outcome": "failed", "exit": outcome.get("exit"), "artifacts": artifacts,
                    "state": "UNKNOWN" if problems else "COMPLETE", "problems": sorted(set(problems))}
        context.execution.sign(document)
        _json(context.directory / "manifest.json", document)
        outcome["_diagnostic"] = document
    except (OSError, ValueError):
        outcome["_diagnostic"] = {"kind": KIND, "execution": context.execution.identity,
            "target": context.target, "target_sha256": context.key, "runner": context.execution.runner,
            "commit": context.execution.commit, "code_sha256": context.execution.code_digest,
            "outcome": "failed", "exit": outcome.get("exit"), "state": "UNKNOWN",
            "problems": sorted(set(problems + ["STAGING_UNAVAILABLE"])), "artifacts": []}
        context.execution.sign(outcome["_diagnostic"])
    return outcome


class Execution:
    def __init__(self, candidate, state, commit, code_digest, runner, targets, tracked):
        self.stage = candidate / "diagnostics"
        self.store = state / "diagnostics"
        self.identity = uuid.uuid4().hex
        self._stage_key = secrets.token_bytes(32)
        self.commit = commit
        self.code_digest = code_digest
        self.runner = runner
        self.targets = targets
        self.tracked = tracked

    def sign(self, document):
        body = {key: value for key, value in document.items() if key != "stage_mac"}
        document["stage_mac"] = hmac.new(self._stage_key, canonical(body), hashlib.sha256).hexdigest()

    def authentic(self, document):
        try:
            body = {key: value for key, value in document.items() if key != "stage_mac"}
            expected = hmac.new(self._stage_key, canonical(body), hashlib.sha256).hexdigest()
            return isinstance(document.get("stage_mac"), str) and hmac.compare_digest(expected, document["stage_mac"])
        except (TypeError, ValueError):
            return False

    def context(self, target, quota, number):
        return Context(self, target, quota, number < MAX_TARGETS)

    def _publish(self, target, document):
        problems = _reasons(document.get("problems", []))
        slot = pending = final = None
        published = False
        try:
            _private(self.store)
            if shutil.disk_usage(self.store).free < FREE_FLOOR:
                return _unknown(*problems, "LOW_SPACE")
            for number in range(MAX_SLOTS):
                slot = self.store / f"slot-{number:03d}"
                try:
                    slot.mkdir(mode=0o700)
                    break
                except FileExistsError:
                    slot = None
            if slot is None:
                return _unknown(*problems, "STORE_CAPACITY")
            pending = slot / "pending"
            _private(pending)
            artifacts = document.get("artifacts", [])
            if len(artifacts) > MAX_FILES or sum(a["bytes"] for a in artifacts) > TARGET_BYTES:
                raise OSError("artifact limits")
            source_root = self.stage / sha256(target)
            for artifact in artifacts:
                source = _safe_path(source_root, artifact["name"])
                reader, before = _open_regular(source)
                if before.st_size != artifact["bytes"]:
                    raise OSError("artifact changed")
                destination = _safe_path(pending, artifact["name"])
                digest = hashlib.sha256()
                with reader, open(destination, "xb") as writer:
                    os.chmod(destination, 0o600)
                    copied = 0
                    while data := reader.read(65536):
                        copied += len(data)
                        if copied > artifact["bytes"]:
                            raise OSError("artifact changed")
                        writer.write(data); digest.update(data)
                    if digest.hexdigest() != artifact["sha256"] or _identity(before) != _identity(os.fstat(reader.fileno())):
                        raise OSError("artifact hash changed")
                    writer.flush(); os.fsync(writer.fileno())
            final_document = {**document, "capture_state": document.get("state", "UNKNOWN"),
                              "kind": KIND, "execution": self.identity, "target": target,
                              "target_sha256": sha256(target), "runner": self.runner,
                              "commit": self.commit, "code_sha256": self.code_digest}
            final_document.pop("state", None)
            final_document.pop("stage_mac", None)
            _json(pending / "manifest.json", final_document)
            _sync(pending)
            final = slot / (self.identity + "-" + sha256(target))
            os.rename(pending, final)
            published = True
            _sync(slot); _sync(self.store)
            manifest = final / "manifest.json"
            data = manifest.read_bytes()
            return {"state": document.get("state", "UNKNOWN"),
                    "manifest": {"path": manifest.relative_to(self.store.parent).as_posix(),
                                 "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)},
                    "problems": sorted(set(problems))}
        except (OSError, ValueError, KeyError, TypeError):
            if slot is not None and not published:
                shutil.rmtree(slot, ignore_errors=True)
            return _unknown(*problems, "PUBLICATION_FAILED")

    def publish(self, outcomes=None):
        results = {}
        total = 0
        retained = 0
        for target in self.targets:
            outcome = outcomes.get(target) if outcomes is not None else None
            if outcome is not None and outcome.get("outcome") != "failed":
                continue
            document = outcome.pop("_diagnostic", None) if outcome is not None else None
            if document is None:
                try:
                    source = _safe_path(self.stage / sha256(target), "manifest.json")
                    if source.stat().st_size > MANIFEST_BYTES:
                        raise OSError("manifest limit")
                    document = json.loads(source.read_bytes())
                    if document.get("target_sha256") != sha256(target) or document.get("commit") != self.commit:
                        raise ValueError("diagnostic identity")
                except (OSError, ValueError):
                    if outcome is None:
                        continue
                    document = {"state": "UNKNOWN", "problems": ["MANIFEST_UNAVAILABLE"], "artifacts": []}
            valid = (isinstance(document, dict) and self.authentic(document) and document.get("kind") == KIND
                     and document.get("execution") == self.identity
                     and document.get("target_sha256") == sha256(target) and document.get("target") == target
                     and document.get("commit") == self.commit and document.get("code_sha256") == self.code_digest
                     and document.get("runner") == self.runner and document.get("outcome") == "failed"
                     and document.get("state") in ("COMPLETE", "UNKNOWN")
                     and "INVALID_METADATA" not in _reasons(document.get("problems", []))
                     and _artifacts_valid(document.get("artifacts")))
            if not valid:
                evidence = _unknown(*_reasons(document.get("problems", [])) if isinstance(document, dict) else [],
                                    "INVALID_METADATA")
                results[sha256(target)] = evidence
                if outcome is not None:
                    outcome.pop("_capture", None)
                    outcome["diagnostics"] = evidence
                continue
            if document["state"] == "COMPLETE" and (document["problems"]
                    or sorted(a["kind"] for a in document["artifacts"] if a["kind"] != "log") != ["stderr", "stdout"]
                    or any(a["bytes"] != a["observed_bytes"] for a in document["artifacts"])):
                document = {**document, "state": "UNKNOWN", "problems": ["INVALID_METADATA"]}
            payload = sum(item["bytes"] for item in document["artifacts"])
            if retained >= MAX_TARGETS or total + payload > EXECUTION_BYTES:
                evidence = _unknown("EXECUTION_LIMIT")
            else:
                evidence = self._publish(target, document)
                total += payload
                retained += 1
            results[sha256(target)] = evidence
            if outcome is not None:
                outcome.pop("_capture", None)
                outcome["diagnostics"] = evidence
        return results
