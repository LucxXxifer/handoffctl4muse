"""Offline receiver for the fixed three-file handoff probe."""

import csv
import io
import json
import os
from pathlib import Path
import re
import sys

from . import bundle


_PROMPT = "job/spec.md"
_SETTINGS = "job/settings.csv"
_INPUTS = {_PROMPT, _SETTINGS, "job/protected.txt"}
_SETTINGS_LIMIT = 64 * 1024


def _parse_retry(raw: bytes) -> bytes:
    with io.StringIO(raw.decode("utf-8"), newline="") as stream:
        rows = csv.reader(stream, strict=True)
        if next(rows, None) != ["setting", "value"]:
            raise ValueError("invalid fixture header")
        row = next(rows, None)
        if (row is None or len(row) != 2 or row[0] != "retry" or next(rows, None) is not None
                or re.fullmatch(r"[0-9]+", row[1]) is None):
            raise ValueError("expected one nonnegative decimal retry setting")
    return (row[1].lstrip("0") or "0").encode("ascii")


def _empty_trial(trial: Path) -> None:
    from .workflow import _private_dir

    _private_dir(trial, create=True)
    descriptor = os.open(trial, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with os.scandir(descriptor) as entries:
            if next(entries, None) is not None:
                raise ValueError("probe trial directory must start empty")
    finally:
        os.close(descriptor)


def main(argv=None) -> int:
    from . import workflow

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        return 64
    key, pin = args
    try:
        run = Path.cwd()
        source = run / "input"
        _, manifest, approved = workflow.pinned(run / "input.bundle.json", pin)
        if manifest["prompt"] != _PROMPT or manifest["files"].keys() != _INPUTS:
            return 65
        received = sys.stdin.buffer.read(bundle.MAX_PROMPT + 1)
        if len(received) > bundle.MAX_PROMPT:
            return 65
        receipt = workflow.make_receipt(key, pin, manifest, source, received, "local-probe-v1")
        encoded = json.dumps(receipt, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        bundle.write_new(run / "worker-receipt.json", encoded)
        actual = bundle.read_regular(source / _SETTINGS, _SETTINGS_LIMIT)
        if actual != approved[_SETTINGS]:
            return 65
        retry = _parse_retry(actual)
        trial = run / "trial"
        _empty_trial(trial)
        bundle.write_new(trial / "result.txt", b"retry=" + retry + b"\n")
        bundle.write_new(trial / "effects.log", b"applied\n")
        return 0
    except (workflow.WorkflowError, OSError, ValueError, csv.Error):
        return 65


if __name__ == "__main__":
    raise SystemExit(main())
