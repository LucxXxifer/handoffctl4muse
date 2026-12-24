"""Build local, reproducible POSIX release archives using the Python standard library."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import io
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tomllib
import zipfile


VERSION = "0.1.0rc19"
PREFIX = "handoffctl-" + VERSION
APP = PREFIX + ".pyz"
SOURCE_ZIP = PREFIX + "-source.zip"
REQUIRED = frozenset({
    ".gitignore", "pyproject.toml", "tools/make_release.py",
    "src/handoffctl/__init__.py", "src/handoffctl/__main__.py", "src/handoffctl/cli.py",
    "src/handoffctl/bundle.py", "src/handoffctl/ledger.py", "src/handoffctl/supervise.py",
    "src/handoffctl/workflow.py", "src/handoffctl/probe_worker.py", "src/handoffctl/copy_original.py",
    "src/handoffctl/checkout_delivery.py",
    "src/handoffctl/checkpoint.py", "src/handoffctl/channel.py",
    "tests/test_cli.py", "tests/test_bundle.py", "tests/test_ledger.py", "tests/test_supervise.py",
    "tests/test_release.py", "tests/test_copy_original.py", "tests/test_checkout.py",
    "tests/test_checkpoint.py", "tests/test_channel.py",
    "README.md", "README.en.md", "AGENTS.md", "Makefile",
    "docs/ACCEPTANCE.md", "docs/USAGE.md", "docs/USAGE.en.md",
    "docs/MULTI_AGENT_WORKFLOW.md", "docs/MULTI_AGENT_WORKFLOW.en.md", "skills/handoffctl/SKILL.md",
    "examples/pilot/job/spec.md", "examples/pilot/job/protected.txt", "examples/pilot/job/settings.csv",
})
LIMIT = 2 * 1024 * 1024
SAFE_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SAFE_FILE = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
LAUNCHER = b"from handoffctl.cli import main\n\nif __name__ == '__main__':\n    raise SystemExit(main())\n"
MARKERS = tuple(re.compile(pattern, flags) for pattern, flags in (
    (r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----", 0),
    (r"\b(?:gh[pousr]_|github_pat_|sk-(?:proj-|ant-)?|xox[baprs]-)[A-Za-z0-9_-]{20,}", 0),
    (r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\b\d{6,14}:[A-Za-z0-9_-]{30,}\b", 0),
    (r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}|\bhttps?://[^/\s:@]+:[^/@\s]+@", re.I),
    (r'''\b(?:[A-Z0-9_]*(?:api[_-]?key|access[_-]?token|client[_-]?secret|bot[_-]?token)|password)["']?'''
     r'''\s*[:=]\s*["']?[A-Za-z0-9_+/.=-]{12,}''', re.I),
    (r"/(?:Users|home|Volumes)/[\w.-]+|[a-z]:\\Users\\[\w.-]+", re.I),
    (r"/(?:private/)?var/(?:folders|mobile)/[\w.-]+|/root/[.][\w.-]+", re.I),
    (r'''"type"\s*:\s*"(?:session_meta|event_msg|response_item|turn_context)"''', 0),
    (r"^\s*#{1,3}\s+(?:MEMORY|SOUL)\.md\b", re.I | re.M),
))


class ReleaseError(Exception):
    pass


@contextmanager
def directory(path, *, create=False):
    absolute = Path(path).absolute()
    if ".." in absolute.parts:
        raise ReleaseError("use a real directory path without parent traversal")
    descriptor = os.open(absolute.anchor, SAFE_DIR)
    try:
        for part in absolute.parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            child = os.open(part, SAFE_DIR, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def read_source(root_fd, name):
    parts = Path(name).parts
    if Path(name).is_absolute() or ".." in parts or not parts:
        raise ReleaseError("unsafe release manifest entry")
    folder = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, SAFE_DIR, dir_fd=folder)
            os.close(folder)
            folder = child
        with os.fdopen(os.open(parts[-1], SAFE_FILE, dir_fd=folder), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
                raise ReleaseError(f"expected a bounded regular source file without links: {name}")
            payload = stream.read(LIMIT + 1)
            if len(payload) != info.st_size or info.st_mtime_ns != os.fstat(stream.fileno()).st_mtime_ns:
                raise ReleaseError(f"source changed during review: {name}")
    except FileNotFoundError:
        raise ReleaseError(f"missing release file: {name}") from None
    except OSError:
        raise ReleaseError(f"unreadable source file or linked path: {name}") from None
    finally:
        os.close(folder)
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        raise ReleaseError(f"expected reviewed UTF-8 text: {name}") from None
    if name in {"README.md", "README.en.md"}:
        text = text.replace("`/" "home/hatch/`", "`$HOME/`")
    if "\0" in text or any(pattern.search(text) for pattern in MARKERS):
        raise ReleaseError(f"privacy review required: {name}")
    return payload


def zip_bytes(members, shebang=b""):
    buffer = io.BytesIO()
    buffer.write(shebang)
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for name in sorted(members):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, members[name])
    return buffer.getvalue()


def make_archives(root):
    with directory(root) as folder:
        sources = {name: read_source(folder, name) for name in sorted(REQUIRED)}
    try:
        metadata = tomllib.loads(sources["pyproject.toml"].decode())["project"]
        if metadata["name"] != "handoffctl" or metadata["version"] != VERSION:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ReleaseError("invalid release metadata: pyproject.toml") from None
    match = re.findall(rb'''(?m)^__version__\s*=\s*['"]([^'"\s]+)['"]\s*$''',
                       sources["src/handoffctl/__init__.py"])
    if match != [VERSION.encode("ascii")]:
        raise ReleaseError("release version mismatch: src/handoffctl/__init__.py")
    runtime = {name.removeprefix("src/"): payload for name, payload in sources.items() if name.startswith("src/")}
    runtime["__main__.py"] = LAUNCHER
    outputs = {APP: zip_bytes(runtime, b"#!/usr/bin/env python3\n"),
               SOURCE_ZIP: zip_bytes({PREFIX + "/" + name: payload for name, payload in sources.items()})}
    outputs["SHA256SUMS"] = "".join(f"{hashlib.sha256(outputs[name]).hexdigest()}  {name}\n"
                                    for name in sorted(outputs)).encode("ascii")
    return outputs


def check_existing(folder, name, data, mode):
    with os.fdopen(os.open(name, SAFE_FILE, dir_fd=folder), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != mode or info.st_size != len(data)
                or stream.read(len(data) + 1) != data):
            raise ReleaseError(f"existing release file differs or has unsafe metadata: {name}")


def publish(folder, name, data, mode):
    stage = ".stage-" + secrets.token_hex(16)
    stage_fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=folder)
    try:
        with os.fdopen(stage_fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.link(stage, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
    finally:
        os.unlink(stage, dir_fd=folder)


def build(source, output):
    try:
        artifacts = make_archives(source)
        with directory(output, create=True) as folder:
            info = os.fstat(folder)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ReleaseError("output must be a new or user-owned private directory (0700)")
            fcntl.flock(folder, fcntl.LOCK_EX)
            unknown = set(os.listdir(folder)) - set(artifacts)
            if unknown:
                raise ReleaseError("output contains unrelated files; choose a fresh private directory")
            missing = []
            for name, data in artifacts.items():
                mode = 0o700 if name == APP else 0o600
                try:
                    check_existing(folder, name, data, mode)
                except FileNotFoundError:
                    missing.append((name, data, mode))
                except OSError:
                    raise ReleaseError(f"unsafe preexisting release path: {name}") from None
            for name, data, mode in missing:
                publish(folder, name, data, mode)
            os.fsync(folder)
        return tuple(artifacts)
    except OSError:
        raise ReleaseError("unsafe or inaccessible path or output filesystem") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", required=True, type=Path, help="new or matching private release directory")
    args = parser.parse_args()
    try:
        names = build(Path(__file__).absolute().parents[1], args.out)
    except ReleaseError as error:
        print(error, file=sys.stderr)
        return 2
    print("\n".join(names))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
