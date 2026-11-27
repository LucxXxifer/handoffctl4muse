"""Recover only the approved input of one files job from a static local snapshot."""

from contextlib import contextmanager
import errno
import fcntl
import os
from pathlib import Path
import stat

from . import bundle
from .ledger import LedgerError
from .workflow import Workflow, WorkflowError, _check_pin, _identifier, matching_files_manifest, pinned


LEDGER = "ledger.sqlite3"
TARGET = "original.bundle"
UNCONFIRMED = "copy was not confirmed; leave the recovery directory unchanged"


class CopyUnconfirmed(WorkflowError):
    pass


def _open_directory(name, parent=None, *, required=True):
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as error:
        if error.errno in (errno.ENOTDIR, errno.ELOOP) or (required and error.errno == errno.ENOENT):
            raise WorkflowError("INVALID", "workspace directories must exist without links") from None
        raise


@contextmanager
def _workspace(path):
    if path.anchor != "/" or len(path.parts) < 2 or ".." in path.parts or "\x00" in str(path):
        raise WorkflowError("INVALID", "choose an absolute private workspace without links")
    current = _open_directory(path.anchor)
    try:
        for part in path.parts[1:]:
            child = _open_directory(part, current)
            os.close(current)
            current = child
            info = os.fstat(current)
            sticky_root = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
            if info.st_uid not in (0, os.geteuid()) or (info.st_mode & 0o022 and not sticky_root):
                raise WorkflowError("INVALID", "workspace ancestors must be controlled directories")
        _private_directory(current)
        yield current
    finally:
        os.close(current)


def _private_directory(descriptor):
    info = os.fstat(descriptor)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise WorkflowError("INVALID", "workspace directories must be owned by you with mode 0700")


@contextmanager
def _private_child(parent, name, *, required=True):
    child = _open_directory(name, parent, required=required)
    try:
        _private_directory(child)
        yield child
    finally:
        os.close(child)


def _file_stamp(parent, name, modes=(0o400, 0o600)):
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) not in modes):
        raise WorkflowError("INVALID", "expected a private single-link regular file")
    return _stamp(info)


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _ledger_stamp(state):
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            os.stat(LEDGER + suffix, dir_fd=state, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise WorkflowError("INVALID", "snapshot has a SQLite sidecar")
    before = _file_stamp(state, LEDGER)
    with os.fdopen(os.open(LEDGER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=state), "rb",
                   buffering=0) as stream:
        if _stamp(os.fstat(stream.fileno())) != before:
            raise WorkflowError("INVALID", "snapshot changed during ledger inspection")
        header = stream.read(100)
    if len(header) != 100 or not header.startswith(b"SQLite format 3\0") or header[18:20] != b"\x01\x01":
        raise WorkflowError("INVALID", "snapshot requires a rollback-mode SQLite ledger")
    if _file_stamp(state, LEDGER) != before:
        raise WorkflowError("INVALID", "snapshot changed during ledger inspection")
    return before


def _same_directory(parent, name, opened):
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not os.path.samestat(info, os.fstat(opened)):
        raise WorkflowError("INVALID", "workspace directory changed")
    _private_directory(opened)


def _empty(output):
    if os.listdir(output):
        raise WorkflowError("CONFLICT", "recovery directory is not empty")


def _pinned(path, pin):
    try:
        return pinned(path, pin)
    except bundle.BundleError:
        raise WorkflowError("MISMATCH", "bundle does not match the approved format") from None


def copy_original(workspace, key, pin):
    if os.name != "posix":
        raise WorkflowError("INVALID", "original input copy requires POSIX")
    _identifier(key)
    _check_pin(pin)
    state_path = workspace / "state"
    cache_path = state_path / "bundles"
    target = workspace / "recovered" / TARGET
    publishing = False
    try:
        with (_workspace(workspace) as root, _private_child(root, "state") as state,
              _private_child(root, "recovered") as output):
            if any(os.path.samestat(os.fstat(output), os.fstat(fd)) for fd in (root, state)):
                raise WorkflowError("INVALID", "recovery directory must be separate from state")
            _empty(output)
            ledger_before = _ledger_stamp(state)
            row = Workflow(state_path).status(key)
            if row["key"] != key or not matching_files_manifest(row["manifest"], pin):
                raise WorkflowError("MISMATCH", "job does not match the approved files input")
            if _ledger_stamp(state) != ledger_before:
                raise WorkflowError("INVALID", "snapshot changed during job lookup")

            with _private_child(state, "bundles", required=False) as cache:
                if os.path.samestat(os.fstat(output), os.fstat(cache)):
                    raise WorkflowError("INVALID", "recovery directory must be separate from the cache")
                source_before = _file_stamp(cache, pin)
                raw, manifest, _ = _pinned(cache_path / pin, pin)
                if not matching_files_manifest(row["manifest"], pin, manifest):
                    raise WorkflowError("MISMATCH", "approved files manifest does not match the retained package")

                def check_snapshot():
                    _same_directory(root, "state", state)
                    _same_directory(root, "recovered", output)
                    _same_directory(state, "bundles", cache)
                    if _ledger_stamp(state) != ledger_before or _file_stamp(cache, pin) != source_before:
                        raise WorkflowError("INVALID", "snapshot changed during copy")

                try:
                    fcntl.flock(output, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise WorkflowError("CONFLICT", "another original input copy is publishing") from None
                _empty(output)
                check_snapshot()
                publishing = True
                try:
                    bundle.write_new(target, raw)
                except FileExistsError:
                    raise WorkflowError("CONFLICT", "recovery file already exists") from None
                target_before = _file_stamp(output, TARGET, (0o600,))
                restored, _, _ = _pinned(target, pin)
                if restored != raw or _file_stamp(output, TARGET, (0o600,)) != target_before:
                    raise WorkflowError("MISMATCH", "recovered input differs from the approved input")
                check_snapshot()
    except WorkflowError as error:
        if publishing and error.code != "CONFLICT":
            raise CopyUnconfirmed(error.code, UNCONFIRMED) from None
        raise
    except LedgerError as error:
        if error.code == "NOT_FOUND":
            raise WorkflowError("NOT_FOUND", "original job or ledger not found") from None
        raise WorkflowError("IO_ERROR", "snapshot ledger could not be read") from None
    except KeyboardInterrupt:
        if publishing:
            raise CopyUnconfirmed("INTERRUPTED", UNCONFIRMED) from None
        raise
    except (OSError, ValueError, IndexError, RecursionError) as error:
        if publishing:
            raise CopyUnconfirmed("IO_ERROR", UNCONFIRMED) from None
        if isinstance(error, FileNotFoundError):
            raise WorkflowError("NOT_FOUND", "required snapshot file or directory not found") from None
        if isinstance(error, bundle.BundleError) or getattr(error, "errno", None) in (errno.ELOOP, errno.ENOTDIR):
            raise WorkflowError("INVALID", "snapshot path must not use links or unexpected file types") from None
        raise WorkflowError("IO_ERROR", "original input could not be read") from None
    return {"status": "INPUT_COPY_VERIFIED", "scope": "ORIGINAL_INPUT_ONLY", "key": key,
            "bundle_sha256": pin, "bytes": len(restored), "files": len(manifest["files"])}
