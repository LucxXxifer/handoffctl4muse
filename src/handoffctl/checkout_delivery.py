"""Prepare and verify one private tree before taking a files checkout claim."""

from contextlib import contextmanager, suppress
import ctypes
import errno
import fcntl
import os
from pathlib import Path
import secrets
import shutil
import stat
import sys

from . import bundle
from .ledger import LedgerError
from .workflow import WorkflowError


CONFLICT = "choose a fresh output outside state, under a real existing directory"
UNCONFIRMED = "checkout delivery unconfirmed; keep the original job and files, do not send or retry"
UNSUPPORTED = "checkout requires one supported local filesystem with atomic no-replace directory rename"
PRIVATE_MODES = (0o700, 0o2700)


class _DarwinStatFS(ctypes.Structure):
    """The 64-bit inode statfs ABI on macOS."""

    _fields_ = [("bsize", ctypes.c_uint32), ("iosize", ctypes.c_int32),
                ("counts", ctypes.c_uint64 * 5), ("fsid", ctypes.c_int32 * 2),
                ("owner", ctypes.c_uint32), ("type", ctypes.c_uint32),
                ("flags", ctypes.c_uint32), ("subtype", ctypes.c_uint32),
                ("name", ctypes.c_char * 16), ("mountpoint", ctypes.c_char * 1024),
                ("device", ctypes.c_char * 1024), ("reserved", ctypes.c_uint32 * 8)]


def _mount(fd):
    if sys.platform == "darwin" and ctypes.sizeof(ctypes.c_void_p) == 8:
        libc = ctypes.CDLL(None, use_errno=True)
        name = {"arm64": "fstatfs", "x86_64": "fstatfs$INODE64"}.get(os.uname().machine)
        function = getattr(libc, name, None) if name is not None else None
        if function is not None:
            function.argtypes = [ctypes.c_int, ctypes.POINTER(_DarwinStatFS)]
            function.restype = ctypes.c_int
            info = _DarwinStatFS()
            if function(fd, ctypes.byref(info)) == 0 and info.flags & 0x1000 and info.name == b"apfs":
                return tuple(info.fsid)
    elif sys.platform == "linux":
        with suppress(OSError):
            with open(f"/proc/self/fdinfo/{fd}", "rb") as details:
                mount_id = next((line.partition(b"\t")[2].strip() for line in details
                                 if line.startswith(b"mnt_id:\t")), None)
            with open("/proc/self/mountinfo", "rb") as mounts:
                for line in mounts:
                    if line.split(b" ", 1)[0] == mount_id:
                        _, separator, filesystem = line.partition(b" - ")
                        if separator and filesystem.split(b" ", 1)[0] in (b"ext4", b"xfs", b"tmpfs"):
                            return mount_id
                        break
    raise WorkflowError("UNSUPPORTED", UNSUPPORTED)


def _native_rename():
    names = {"darwin": ("renameatx_np", 0x4), "linux": ("renameat2", 1)}
    if sys.platform not in names:
        raise WorkflowError("UNSUPPORTED", UNSUPPORTED)
    name, flag = names[sys.platform]
    function = getattr(ctypes.CDLL(None, use_errno=True), name, None)
    if function is None:
        raise WorkflowError("UNSUPPORTED", UNSUPPORTED)
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int

    def rename(source, old, destination, new):
        if function(source, os.fsencode(old), destination, os.fsencode(new), flag) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))

    return rename


@contextmanager
def _controlled_directory(path, *, outside=None):
    if path.anchor != "/" or len(path.parts) == 1 or ".." in path.parts or "\x00" in str(path):
        raise WorkflowError("CONFLICT", CONFLICT)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    current = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=current)
            except (FileNotFoundError, NotADirectoryError):
                raise WorkflowError("CONFLICT", CONFLICT) from None
            except OSError as error:
                if error.errno == errno.ELOOP:
                    raise WorkflowError("CONFLICT", CONFLICT) from None
                raise
            os.close(current)
            current = child
            info = os.fstat(current)
            sticky_root = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
            if (info.st_uid not in (0, os.geteuid()) or (info.st_mode & 0o022 and not sticky_root)
                    or (outside is not None and os.path.samestat(info, outside))):
                raise WorkflowError("CONFLICT", CONFLICT)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) not in PRIVATE_MODES:
            raise WorkflowError("CONFLICT", "checkout requires private directories (0700 or 02700)")
        yield current
    finally:
        os.close(current)


def _absent(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise WorkflowError("CONFLICT", CONFLICT)


def _verify_tree(root, approved):
    layout = {}
    for name, contents in approved.items():
        parts = Path(name).parts
        folder = layout
        for part in parts[:-1]:
            folder = folder.setdefault(part, {})
        folder[parts[-1]] = contents

    def verify(directory, entries):
        info = os.fstat(directory)
        if (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) not in PRIVATE_MODES
                or set(os.listdir(directory)) != entries.keys()):
            raise WorkflowError("MISMATCH", "delivery directory differs from approved inputs")
        for name, expected in entries.items():
            if isinstance(expected, dict):
                with bundle._directory(Path(name), directory) as child:
                    verify(child, expected)
            else:
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                if (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600
                        or bundle._read_at(directory, name, len(expected), single_link=True) != expected):
                    raise WorkflowError("MISMATCH", "delivery file differs from approved input")

    verify(root, layout)


def _preflight_rename(rename, stage):
    os.mkdir("occupied", 0o700, dir_fd=stage)
    try:
        rename(stage, "tree", stage, "occupied")
    except FileExistsError:
        pass
    except OSError as error:
        if error.errno in (errno.ENOSYS, errno.ENOTSUP, errno.EINVAL, errno.EXDEV):
            raise WorkflowError("UNSUPPORTED", UNSUPPORTED) from None
        raise
    else:
        raise WorkflowError("UNSUPPORTED", UNSUPPORTED)
    os.rmdir("occupied", dir_fd=stage)
    try:
        rename(stage, "tree", stage, "ready")
    except OSError as error:
        if error.errno in (errno.ENOSYS, errno.ENOTSUP, errno.EINVAL, errno.EXDEV):
            raise WorkflowError("UNSUPPORTED", UNSUPPORTED) from None
        raise


def _check_inode(parent, name, opened):
    if not os.path.samestat(os.fstat(opened), os.stat(name, dir_fd=parent, follow_symlinks=False)):
        raise WorkflowError("MISMATCH", "delivery directory identity changed")


def deliver(flow, key, dest, approved):
    if sys.platform not in ("darwin", "linux"):
        raise WorkflowError("UNSUPPORTED", UNSUPPORTED)
    target = Path(dest).absolute()
    if flow.state in target.parents or not target.name or "\x00" in str(target) or len(os.fsencode(target)) > 8192:
        raise WorkflowError("CONFLICT", CONFLICT)
    retain = False
    try:
        with (_controlled_directory(flow.state) as state,
              _controlled_directory(target.parent, outside=os.fstat(state)) as output):
            _absent(output, target.name)
            if (os.fstat(state).st_dev != os.fstat(output).st_dev or _mount(state) != _mount(output)
                    or any(os.fstatvfs(fd).f_flag & os.ST_RDONLY for fd in (state, output))):
                raise WorkflowError("UNSUPPORTED", UNSUPPORTED)
            rename = _native_rename()
            attempt = ".checkout-" + secrets.token_hex(16)
            os.mkdir(attempt, 0o700, dir_fd=state)
            with bundle._directory(Path(attempt), state) as stage:
                try:
                    stage_info = os.fstat(stage)
                    if stage_info.st_uid != os.geteuid() or stat.S_IMODE(stage_info.st_mode) not in PRIVATE_MODES:
                        raise WorkflowError("INVALID", "checkout staging is not private")
                    bundle._materialize_at(stage, "tree", approved)
                    with bundle._directory(Path("tree"), stage) as tree:
                        _verify_tree(tree, approved)
                        _preflight_rename(rename, stage)
                        _check_inode(stage, "ready", tree)
                        os.fsync(stage)
                        os.fsync(state)
                        os.fsync(output)
                        try:
                            fcntl.flock(output, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            raise WorkflowError("CONFLICT", "output directory is busy; this checkout took no claim") from None
                        _absent(output, target.name)
                        token = flow._local_token(key, prepare=True)
                        with bundle._directory(Path("claims"), state) as claims:
                            os.fsync(claims)
                            os.fsync(state)
                            _absent(output, target.name)
                            retain = True
                            claim = flow.store.claim(key, prepared_token=token)
                            if not claim["acquired"]:
                                retain = False
                                return claim
                            os.fsync(state)
                            bundle._publish(claims, flow._claim_file(key, ".destination").name, os.fsencode(target))
                        rename(stage, "ready", output, target.name)
                        os.fsync(output)
                        os.fsync(stage)
                        with bundle._directory(Path(target.name), output) as published:
                            _check_inode(output, target.name, tree)
                            _check_inode(output, target.name, published)
                            _verify_tree(published, approved)
                        retain = False
                        return claim
                finally:
                    if not retain and shutil.rmtree.avoids_symlink_attacks:
                        with suppress(OSError, WorkflowError):
                            _check_inode(state, attempt, stage)
                            shutil.rmtree(attempt, dir_fd=state)
    except (OSError, LedgerError, WorkflowError, bundle.BundleError, KeyboardInterrupt) as error:
        if not retain:
            raise
        if isinstance(error, KeyboardInterrupt):
            code = "INTERRUPTED"
        elif isinstance(error, LedgerError):
            code = "STORE_ERROR"
        elif isinstance(error, FileExistsError):
            code = "CONFLICT"
        elif isinstance(error, (WorkflowError, bundle.BundleError)):
            code = "MISMATCH"
        else:
            code = "IO_ERROR"
        raise WorkflowError(code, UNCONFIRMED) from None
