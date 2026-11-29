"""Vitr's private index storage under `.vitr/index/`.

    .vitr/index/lock                       the reindex lock (a directory, so an index may be named `lock`)
    .vitr/index/<name>/current.json        the live build's record, replaced atomically
    .vitr/index/<name>/builds/<id>/        one complete build, never changed after publication

`vitr reindex` holds an exclusive lock on `lock` for its whole run. A query holds a shared lock on the
build directory it resolved until it finishes, and a build is removed only under an exclusive lock on
that directory, after it is renamed out of the way, so a query never reads a partial or removed build.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .canonical import read_json, write_json
from .config import Config, Index
from .errors import VitrError

LOCK = "lock"
CURRENT = "current.json"
BUILDS = "builds"
BUILD_ID = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}\Z")
BUILT = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
DIGEST = re.compile(r"^[0-9a-f]{64}\Z")
RECORD_KEYS = ("name", "id", "kind", "sources", "sources_sha256", "documents", "chunks", "built")
OPEN_ATTEMPTS = 5


def _fcntl():
    try:
        import fcntl
    except ImportError:
        raise VitrError("Vitr's index storage needs POSIX file locks (fcntl), which this platform lacks") from None
    return fcntl


def _open_directory(path: Path) -> int:
    return os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))


def storage(config: Config) -> Path:
    return config.state / "index"


def index_dir(config: Config, name: str) -> Path:
    return storage(config) / name


def build_dir(config: Config, name: str, build_id: str) -> Path:
    return index_dir(config, name) / BUILDS / build_id


def new_build_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(4)


# Records ----------------------------------------------------------------

def check_record(record: Any, name: str) -> dict[str, Any]:
    """The record of index `name`'s live build, or a VitrError naming what is wrong with it."""
    def bad(reason: str) -> VitrError:
        return VitrError(f"Index {name} has a corrupt {CURRENT} ({reason}); run `vitr reindex`")

    if not isinstance(record, dict) or sorted(record) != sorted(RECORD_KEYS):
        raise bad(f"it must hold exactly {', '.join(RECORD_KEYS)}")
    if record["name"] != name:
        raise bad(f"it names index {record['name']!r}")
    if not isinstance(record["id"], str) or not BUILD_ID.match(record["id"]):
        raise bad("its id is not a build id")
    if not isinstance(record["kind"], str) or not record["kind"]:
        raise bad("its kind is not a string")
    if not isinstance(record["sources"], list) or not all(isinstance(s, str) for s in record["sources"]):
        raise bad("its sources are not a list of names")
    if not isinstance(record["sources_sha256"], str) or not DIGEST.match(record["sources_sha256"]):
        raise bad("its sources_sha256 is not a SHA-256 digest")
    for key in ("documents", "chunks"):
        if not isinstance(record[key], int) or isinstance(record[key], bool) or record[key] < 0:
            raise bad(f"its {key} is not a non-negative integer")
    if not isinstance(record["built"], str) or not BUILT.match(record["built"]):
        raise bad("its built time is not a UTC timestamp")
    return record


def read_current(config: Config, name: str) -> dict[str, Any] | None:
    """The validated live record of `name`, or None when it has never been published."""
    path = index_dir(config, name) / CURRENT
    try:
        record = read_json(path)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise VitrError(f"Index {name} has an unreadable {CURRENT} ({error}); run `vitr reindex`") from None
    record = check_record(record, name)
    directory = build_dir(config, name, record["id"])
    if directory.is_symlink() or not directory.is_dir():
        raise VitrError(f"Index {name}'s live build {record['id']} is missing; run `vitr reindex`")
    return record


def compatible(record: dict[str, Any], index: Index) -> bool:
    return record["kind"] == index.kind and record["sources"] == list(index.sources)


@contextmanager
def open_current(config: Config, name: str) -> Iterator[Path]:
    """The live build directory of `name`, held under a shared lock until the caller finishes with it."""
    fcntl = _fcntl()
    index = config.indexes[name]
    for _ in range(OPEN_ATTEMPTS):
        record = read_current(config, name)
        if record is None:
            raise VitrError(f"Index {name} has no published build; run `vitr reindex`")
        if not compatible(record, index):
            raise VitrError(f"Index {name}'s live build was made with kind {record['kind']!r} and sources "
                            f"{record['sources']}, not the configured ones; run `vitr reindex`")
        directory = build_dir(config, name, record["id"])
        try:
            handle = _open_directory(directory)
        except FileNotFoundError:
            continue
        except OSError as error:
            raise VitrError(f"Index {name}'s live build {record['id']} cannot be opened: {error}") from None
        try:
            fcntl.flock(handle, fcntl.LOCK_SH)
            try:
                here = os.stat(directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            held = os.fstat(handle)
            if (here.st_dev, here.st_ino) != (held.st_dev, held.st_ino):
                continue
            yield directory
            return
        finally:
            os.close(handle)
    raise VitrError(f"Index {name}'s live build kept being replaced while it was opened; try again")


# Reindex storage --------------------------------------------------------

@contextmanager
def lock(config: Config) -> Iterator[None]:
    """The exclusive reindex lock, held for a whole run and released however the run ends."""
    fcntl = _fcntl()
    path = storage(config) / LOCK
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise VitrError(f"{path} must be the directory Vitr locks; remove it")
    handle = _open_directory(path)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


def new_build(config: Config, name: str) -> tuple[str, Path]:
    """A new, empty build directory for `name`."""
    builds = index_dir(config, name) / BUILDS
    builds.mkdir(parents=True, exist_ok=True)
    for _ in range(OPEN_ATTEMPTS):
        build_id = new_build_id()
        if not BUILD_ID.match(build_id):
            raise VitrError(f"{build_id!r} is not a build id")
        directory = builds / build_id
        try:
            directory.mkdir()
        except FileExistsError:
            continue
        return build_id, directory
    raise VitrError(f"Could not create a new build directory for index {name}")


def publish(config: Config, name: str, record: dict[str, Any]) -> None:
    """Make `record`'s build the live one, by atomically replacing `current.json`."""
    check_record(record, name)
    directory = build_dir(config, name, record["id"])
    if directory.is_symlink() or not directory.is_dir():
        raise VitrError(f"The build directory of index {name} disappeared before publication")
    write_json(index_dir(config, name) / CURRENT, record)


def _remove_entry(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path)


def remove_build(path: Path) -> None:
    """Remove one build once no query holds it: lock it, rename it out of the way, then delete it."""
    if path.is_symlink() or not path.is_dir() or not BUILD_ID.match(path.name):
        _remove_entry(path)
        return
    fcntl = _fcntl()
    handle = _open_directory(path)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        removing = path.with_name(f".{path.name}.removing")
        os.rename(path, removing)
        shutil.rmtree(removing)
    finally:
        os.close(handle)


def discard(directory: Path) -> None:
    """Remove a build attempt that was never published."""
    if directory.exists() or directory.is_symlink():
        _remove_entry(directory)


def remove_other_builds(config: Config, name: str, keep: str) -> None:
    builds = index_dir(config, name) / BUILDS
    for entry in sorted(builds.iterdir()):
        if entry.name != keep:
            remove_build(entry)


def _clear(directory: Path) -> None:
    """Remove an index's storage: its record first, so no new query resolves it, then its builds."""
    (directory / CURRENT).unlink(missing_ok=True)
    builds = directory / BUILDS
    if builds.is_dir() and not builds.is_symlink():
        for entry in sorted(builds.iterdir()):
            remove_build(entry)
    for entry in sorted(directory.iterdir()):
        _remove_entry(entry)


def remove_unconfigured(config: Config) -> list[str]:
    """Remove everything in `.vitr/index/` that is not a configured index, keeping the lock. Returns the names."""
    removed = []
    base = storage(config)
    if not base.is_dir():
        return removed
    for entry in sorted(base.iterdir()):
        if entry.name in config.indexes:
            continue
        if entry.name == LOCK and entry.is_dir() and not entry.is_symlink():
            if any(entry.iterdir()):
                _clear(entry)
                removed.append(entry.name)
            continue
        if entry.is_dir() and not entry.is_symlink():
            _clear(entry)
            entry.rmdir()
        else:
            entry.unlink()
        removed.append(entry.name)
    return removed
