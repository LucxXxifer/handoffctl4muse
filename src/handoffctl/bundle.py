"""Portable v1 packages for explicitly enumerated files on local POSIX storage.

Use a local, trusted filesystem and private, owner-controlled output directories.
The operator controls their ancestors. Path traversal opens each directory without
following links. A receiver starts work only after materialize() returns. A power
loss may leave a private partial directory, which a retry will refuse to reuse.
The caller obtains the package ID with hashlib.sha256(raw).hexdigest(). Anyone
holding the raw package can read its contents.
"""

import base64
import binascii
from contextlib import contextmanager, suppress
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat


MAX_PROMPT = 1024**2
MAX_BUNDLE = 24 * 1024**2
_MAX_FILE = 4 * 1024**2
_MAX_TOTAL = 12 * 1024**2
_MAX_FILES = 64
_COMPONENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?")
_RESERVED = {"receipt.json", "worker-receipt.json", "__pycache__", "sitecustomize.py", "usercustomize.py"}


class BundleError(ValueError):
    """The input or its filesystem representation violates the package contract."""


def _names(names):
    if not 1 <= len(names) <= _MAX_FILES:
        raise BundleError("expected 1 to 64 files including the prompt")
    seen = {}
    for name in names:
        if not isinstance(name, str) or not 1 <= len(name) <= 256:
            raise BundleError("expected a short relative file name")
        parts = name.split("/")
        if len(parts) > 16:
            raise BundleError("logical path too deep")
        for index, part in enumerate(parts, start=1):
            lower = part.lower()
            if (not _COMPONENT.fullmatch(part) or part.endswith(".")
                    or _DEVICE.fullmatch(lower) or lower in _RESERVED):
                raise BundleError("unsafe or reserved logical file name")
            prefix = "/".join(parts[:index])
            is_file = index == len(parts)
            previous = seen.get(prefix.lower())
            if previous is not None and (is_file or previous != (prefix, False)):
                raise BundleError("duplicate, case collision or file/directory collision")
            seen[prefix.lower()] = (prefix, is_file)


@contextmanager
def _directory(path, base_fd=None):
    if os.name != "posix":
        raise BundleError("local file operations require POSIX")
    path = Path(path)
    if (path.anchor not in ("/", "") or ".." in path.parts or "\x00" in str(path)
            or (base_fd is not None and path.anchor)):
        raise BundleError("invalid local directory path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    current = os.dup(base_fd) if base_fd is not None else os.open(path.anchor or ".", flags)
    try:
        for part in (path.parts[1:] if path.anchor else path.parts):
            try:
                child = os.open(part, flags, dir_fd=current)
            except OSError as error:
                if error.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise BundleError("a directory path component is a link or is not a directory") from error
                raise
            os.close(current)
            current = child
        yield current
    finally:
        os.close(current)


def _leaf(path):
    path = Path(path)
    if path.name in ("", "..") or "\x00" in path.name:
        raise BundleError("expected a named local path")
    return path


def _read_at(parent, name, limit, single_link=False, *, on_read=None):
    def check(info):
        if not stat.S_ISREG(info.st_mode) or (single_link and info.st_nlink != 1):
            raise BundleError("expected a plain file without unsafe links")
        if info.st_size > limit:
            raise BundleError("file exceeds its size budget")

    first = os.stat(name, dir_fd=parent, follow_symlinks=False)
    check(first)
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise BundleError("source changed to a link") from error
        raise
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(descriptor)
        check(opened)
        if not os.path.samestat(first, opened):
            raise BundleError("source changed while opening")
        raw = stream.read(opened.st_size + 1)
        after = os.fstat(descriptor)
        check(after)
        if (len(raw) != opened.st_size or after.st_size != opened.st_size
                or after.st_mtime_ns != opened.st_mtime_ns
                or (single_link and after.st_ctime_ns != opened.st_ctime_ns)):
            raise BundleError("source changed during read")
        if on_read is not None:
            on_read(descriptor, raw)
    return raw


def read_regular(path: Path, limit: int) -> bytes:
    """Read one bounded regular file. Reject symlinks, FIFOs and special files."""
    if type(limit) is not int or not 0 <= limit <= MAX_BUNDLE:
        raise BundleError("invalid read limit")
    path = _leaf(path)
    with _directory(path.parent) as parent:
        return _read_at(parent, path.name, limit)


def _canonical(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def freeze(root: Path, prompt: str, files: list[str]) -> bytes:
    """Package exact source bytes. Order, absolute paths and metadata are excluded."""
    if not isinstance(files, list) or len(files) >= _MAX_FILES:
        raise BundleError("expected an explicit list of up to 63 attachments")
    names = [prompt, *files]
    _names(names)
    data, metadata = {}, {}
    remaining = _MAX_TOTAL
    with _directory(root) as folder:
        for name in names:
            path = Path(name)
            limit = min(MAX_PROMPT if name == prompt else _MAX_FILE, remaining)
            with _directory(path.parent, folder) as parent:
                raw = _read_at(parent, path.name, limit, single_link=True)
            remaining -= len(raw)
            metadata[name] = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
            data[name] = base64.b64encode(raw).decode("ascii")
    return _canonical({"manifest": {"version": 1, "prompt": prompt, "files": metadata}, "data": data})


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise BundleError("duplicate JSON key")
    return result


def _keys(value, required):
    if not isinstance(value, dict) or value.keys() != required:
        raise BundleError("missing or unexpected package fields")


def unpack(raw: bytes) -> tuple[dict, dict[str, bytes]]:
    """Verify canonical encoding, complete byte coverage, all names, sizes and digests."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BUNDLE:
        raise BundleError("invalid serialized bundle size")
    if b"[" in raw or raw.count(b"{") > _MAX_FILES + 4 or raw.count(b",") > 3 * _MAX_FILES + 1:
        raise BundleError("excessive or unsupported JSON structure")
    try:
        document = json.loads(raw.decode("ascii"), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as error:
        raise BundleError("invalid package JSON") from error
    _keys(document, {"manifest", "data"})
    manifest, data = document["manifest"], document["data"]
    _keys(manifest, {"version", "prompt", "files"})
    metadata, prompt = manifest["files"], manifest["prompt"]
    if type(manifest["version"]) is not int or manifest["version"] != 1 or not isinstance(metadata, dict):
        raise BundleError("invalid manifest or unsupported version")
    _names(metadata)
    _keys(data, metadata.keys())
    if not isinstance(prompt, str) or prompt not in metadata:
        raise BundleError("prompt is missing from package files")
    contents = {}
    remaining = _MAX_TOTAL
    for name, info in metadata.items():
        _keys(info, {"bytes", "sha256"})
        length, text = info["bytes"], data[name]
        limit = min(MAX_PROMPT if name == prompt else _MAX_FILE, remaining)
        if type(length) is not int or not 0 <= length <= limit:
            raise BundleError("file exceeds its size budget")
        if not isinstance(text, str) or len(text) != 4 * ((length + 2) // 3):
            raise BundleError("length mismatch")
        try:
            payload = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError) as error:
            raise BundleError("invalid base64 data") from error
        if (len(payload) != length or base64.b64encode(payload).decode("ascii") != text
                or hashlib.sha256(payload).hexdigest() != info["sha256"]):
            raise BundleError("file content, hash or encoding mismatch")
        remaining -= length
        contents[name] = payload
    if _canonical(document) != raw:
        raise BundleError("noncanonical package JSON")
    return manifest, contents


def _publish(parent, name, data, on_link=None, *, on_exists=None):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    for _ in range(8):
        tmp = ".handoff-tmp-" + secrets.token_hex(16)
        if tmp == name:
            continue
        try:
            descriptor = os.open(tmp, flags, 0o600, dir_fd=parent)
            break
        except FileExistsError:
            continue
    else:
        raise BundleError("could not allocate a private temporary file")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(descriptor, 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(descriptor)
            info = os.fstat(descriptor)
        try:
            os.link(tmp, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
        except FileExistsError:
            if on_exists is None:
                raise
            on_exists()
        else:
            if on_link is not None:
                on_link(info)
    finally:
        os.unlink(tmp, dir_fd=parent)
    os.fsync(parent)


def write_new(path: Path, data: bytes) -> None:
    """Publish one complete private file, raising FileExistsError on any existing entry."""
    if not isinstance(data, bytes) or len(data) > MAX_BUNDLE:
        raise BundleError("invalid file data or size")
    path = _leaf(path)
    with _directory(path.parent) as parent:
        _publish(parent, path.name, data)


def _rollback(parent, entries):
    """Only remove recorded inodes, leaving replaced entries and nonempty directories."""
    for path, expected in reversed(entries):
        with suppress(OSError, BundleError), _directory(path.parent, parent) as folder:
            current = os.stat(path.name, dir_fd=folder, follow_symlinks=False)
            if os.path.samestat(expected, current):
                remove = os.rmdir if stat.S_ISDIR(expected.st_mode) else os.unlink
                remove(path.name, dir_fd=folder)


def _materialize_at(parent, name, contents):
    """Materialize previously verified contents under a held private directory descriptor."""
    os.mkdir(name, 0o700, dir_fd=parent)
    root_info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    try:
        with _directory(Path(name), parent) as root:
            created = []
            try:
                paths = [Path(path) for path in contents]
                dirs = {folder for path in paths for folder in path.parents if folder.parts}
                for folder in sorted(dirs, key=lambda item: (len(item.parts), item.parts)):
                    with _directory(folder.parent, root) as outer:
                        os.mkdir(folder.name, 0o700, dir_fd=outer)
                        created.append((folder, os.stat(folder.name, dir_fd=outer, follow_symlinks=False)))
                        os.fsync(outer)
                for path in paths:
                    with _directory(path.parent, root) as outer:
                        _publish(outer, path.name, contents[path.as_posix()],
                                 lambda info: created.append((path, info)))
                os.fsync(root)
                os.fsync(parent)
            except BaseException:
                _rollback(root, created)
                raise
    except BaseException:
        _rollback(parent, [(Path(name), root_info)])
        raise


def materialize(raw: bytes, dest: Path) -> None:
    """Verify first, exclusively create dest, and return only after all files are durable."""
    _, contents = unpack(raw)
    dest = _leaf(dest)
    with _directory(dest.parent) as parent:
        _materialize_at(parent, dest.name, contents)
