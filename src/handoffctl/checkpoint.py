"""Immutable, single-host checkpoints for accepted file-handoff units."""

from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from . import bundle
from .checkout_delivery import _native_rename
from .ledger import LedgerError
from .channel import check_recorded_input
from .workflow import (
    ROUTED_FILES, Workflow, WorkflowError, _check_receipt_bytes, _identifier as _workflow_identifier, encode,
    matching_files_manifest,
)


_CHAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_FILES = {
    "input.bundle": 24 * 1024**2,
    "receipt.json": 96 * 1024,
    "received-prompt.bin": bundle.MAX_PROMPT,
    "output.bundle": 24 * 1024**2,
    "criteria.txt": 1024**2,
    "evidence.bin": 1024**2,
}
_RECORD = "checkpoint.json"
_INTENT = ".intent.json"
_LOCK = ".checkpoint.lock"
_PREPARING = re.compile(r"\.preparing-([0-9]{6})-([0-9a-f]{64})-([0-9a-f]{32})\Z")
_TEMP = re.compile(r"\.checkpoint-tmp-([A-Za-z0-9._-]{1,128})-([0-9a-f]{32})\Z")


class CheckpointError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _chain(value):
    if not isinstance(value, str) or not _CHAIN.fullmatch(value):
        raise CheckpointError("INVALID", "chain must be a short ASCII identifier")
    return value


def _sequence(value):
    if type(value) is not int or not 1 <= value <= 999999:
        raise CheckpointError("INVALID", "sequence must be between 1 and 999999")
    return value


def _identifier(value, name):
    try:
        return _workflow_identifier(value)
    except WorkflowError as error:
        raise CheckpointError("INVALID", f"invalid {name}") from error


def _read_source(path, name):
    try:
        return bundle.read_regular(Path(path), _FILES[name])
    except (OSError, bundle.BundleError) as error:
        raise CheckpointError("INVALID", f"checkpoint source is missing or unsafe: {name}") from error


def _unpack(name, raw):
    try:
        return bundle.unpack(raw)
    except bundle.BundleError as error:
        raise CheckpointError("MISMATCH", f"checkpoint {name} is not a valid pinned package") from error


def _private_file(directory, name, limit, *, sync=False):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise CheckpointError("MISMATCH", f"checkpoint payload type or permissions are unsafe: {name}")
    def confirm(descriptor, raw):
        os.fsync(descriptor)

    return bundle._read_at(directory, name, limit, single_link=True, on_read=confirm if sync else None)


def _private_directory(info):
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) not in (0o700, 0o2700)):
        raise CheckpointError("MISMATCH", "checkpoint directory is not owned and owner-private")


def _directory_identity(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


def _record(raw):
    try:
        value = json.loads(raw.decode("ascii"))
        fields = {"version", "chain_id", "sequence", "key", "parent_record_sha256", "input_bundle_sha256",
                  "receipt_sha256", "received_prompt_sha256", "output_bundle_sha256", "criteria_sha256",
                  "evidence_sha256", "worker_id", "accepted_by", "accepted_at"}
        if not isinstance(value, dict) or value.keys() != fields or encode(value) != raw or value["version"] != 1:
            raise ValueError
        _chain(value["chain_id"])
        _sequence(value["sequence"])
        _identifier(value["key"], "task key")
        _identifier(value["worker_id"], "worker id")
        _identifier(value["accepted_by"], "acceptance actor")
        if value["parent_record_sha256"] is not None and not re.fullmatch(
                r"[0-9a-f]{64}", value["parent_record_sha256"]):
            raise ValueError
        for name in fields - {"version", "chain_id", "sequence", "key", "parent_record_sha256", "worker_id",
                             "accepted_by", "accepted_at"}:
            if not isinstance(value[name], str) or not re.fullmatch(r"[0-9a-f]{64}", value[name]):
                raise ValueError
        if type(value["version"]) is not int or datetime.fromisoformat(value["accepted_at"]).tzinfo is None:
            raise ValueError
        return value
    except (UnicodeDecodeError, ValueError, TypeError, KeyError, WorkflowError, RecursionError) as error:
        raise CheckpointError("MISMATCH", "checkpoint record is invalid or non-canonical") from error


def _receipt(key, manifest, input_bytes, receipt_bytes, prompt_bytes, expected_digest=None):
    try:
        proof = _check_receipt_bytes(receipt_bytes, key, _digest(input_bytes), manifest)
        if (bundle.MAX_PROMPT < len(prompt_bytes)
                or hashlib.sha256(prompt_bytes).hexdigest() != manifest["files"][manifest["prompt"]]["sha256"]
                or len(prompt_bytes) != manifest["files"][manifest["prompt"]]["bytes"]
                or (expected_digest is not None and proof["receipt_sha256"] != expected_digest)):
            raise ValueError
        return {"worker_id": proof["worker_id"], "observed_at": proof["receipt_observed_at"],
                "prompt_sha256": proof["prompt_sha256"], "verified_files": proof["verified_files"]}
    except (ValueError, TypeError, KeyError, WorkflowError) as error:
        raise CheckpointError("MISMATCH", "checkpoint receipt does not match its exact L2 input") from error


def _verify_task(state, key, input_bytes, package, receipt_bytes, prompt_bytes, worker):
    try:
        row = Workflow(state).status(key)
    except (WorkflowError, LedgerError) as error:
        raise CheckpointError(error.code, "checkpoint L2 task cannot be read from its original ledger") from error
    pin = _digest(input_bytes)
    if (not matching_files_manifest(row["manifest"], pin, package)
            or row["state"] != "SUCCEEDED" or row["exit_code"] != 0 or row["claim_count"] != 1):
        raise CheckpointError("CONFLICT", "checkpoint requires the matching completed L2 files task")
    try:
        proof = row["evidence"]
        if (proof["outcome_source"] != "OPERATOR_REPORTED"
                or proof["prompt_forwarding"] != "MATCHED_PROVIDED_EXPORT"
                or proof["task_outputs"] != "NOT_TESTED"
                or proof["receipt_sha256"] != _digest(receipt_bytes)
                or proof["worker_id"] != worker["worker_id"]
                or proof["receipt_observed_at"] != worker["observed_at"]
                or proof["prompt_sha256"] != worker["prompt_sha256"]
                or proof["verified_files"] != worker["verified_files"]):
            raise ValueError
        if row["manifest"]["adapter"] == ROUTED_FILES:
            check_recorded_input(row, prompt_bytes, worker)
    except (ValueError, KeyError, TypeError, RecursionError, WorkflowError) as error:
        raise CheckpointError("MISMATCH", "receipt differs from the original L2 terminal evidence") from error


def _read_checkpoint(root, chain, sequence):
    folder = Path(root) / chain / f"{sequence:06d}"
    try:
        with bundle._directory(folder) as directory:
            _private_directory(os.fstat(directory))
            expected = {*_FILES, _RECORD}
            if set(os.listdir(directory)) != expected:
                raise CheckpointError("UNRESOLVED", "checkpoint record or payload set is incomplete")
            before = _directory_identity(os.fstat(directory))
            payloads = {name: _private_file(directory, name, limit) for name, limit in _FILES.items()}
            record_bytes = _private_file(directory, _RECORD, 64 * 1024)
            if (_directory_identity(os.fstat(directory)) != before or set(os.listdir(directory)) != expected):
                raise CheckpointError("UNRESOLVED", "checkpoint changed during readback")
    except CheckpointError:
        raise
    except (OSError, bundle.BundleError) as error:
        raise CheckpointError("UNRESOLVED", "checkpoint directory or payload cannot be read") from error
    record = _record(record_bytes)
    if (record["chain_id"], record["sequence"]) != (chain, sequence):
        raise CheckpointError("MISMATCH", "checkpoint directory does not match its immutable record")
    for name, field in (("input.bundle", "input_bundle_sha256"), ("receipt.json", "receipt_sha256"),
                        ("received-prompt.bin", "received_prompt_sha256"),
                        ("output.bundle", "output_bundle_sha256"), ("criteria.txt", "criteria_sha256"),
                        ("evidence.bin", "evidence_sha256")):
        if _digest(payloads[name]) != record[field]:
            raise CheckpointError("MISMATCH", f"checkpoint payload digest differs: {name}")
    input_manifest, _ = _unpack("input", payloads["input.bundle"])
    output_manifest, _ = _unpack("output", payloads["output.bundle"])
    if len(output_manifest["files"]) < 2:
        raise CheckpointError("MISMATCH", "checkpoint output package has no output attachment")
    if len(payloads["output.bundle"]) > bundle._MAX_FILE:
        raise CheckpointError("MISMATCH", "checkpoint output bundle cannot be carried as a next-stage attachment")
    worker = _receipt(record["key"], input_manifest, payloads["input.bundle"], payloads["receipt.json"],
                      payloads["received-prompt.bin"], record["receipt_sha256"])
    if worker["worker_id"] != record["worker_id"]:
        raise CheckpointError("MISMATCH", "checkpoint worker identity differs from the original receipt")
    return record, payloads


def _chain_layout(root, chain, *, allow_unfinished=False):
    try:
        with bundle._directory(root) as root_fd:
            _private_directory(os.fstat(root_fd))
            with bundle._directory(Path(chain), root_fd) as folder:
                return _read_chain_layout(folder, allow_unfinished=allow_unfinished)
    except CheckpointError:
        raise
    except FileNotFoundError as error:
        raise CheckpointError("NOT_FOUND", "checkpoint chain does not exist") from error
    except (OSError, bundle.BundleError) as error:
        raise CheckpointError("STORE_ERROR", "checkpoint chain cannot be read") from error


def _read_chain_layout(folder, *, allow_unfinished):
    try:
        before = os.fstat(folder)
        _private_directory(before)
        names = set(os.listdir(folder))
        completed = {name for name in names if re.fullmatch(r"[0-9]{6}", name)}
        sequences = sorted(int(name) for name in completed)
        if sequences != list(range(1, len(sequences) + 1)):
            raise CheckpointError("UNRESOLVED", "checkpoint chain has a sequence gap")
        if _LOCK in names:
            _private_file(folder, _LOCK, 0)
        unfinished = names - completed - {_LOCK}
        slot = None
        if unfinished:
            if len(unfinished) != 1:
                raise CheckpointError("UNRESOLVED", "checkpoint chain contains multiple unfinished or unknown entries")
            slot = next(iter(unfinished))
            next_sequence = len(sequences) + 1
            preparing = _PREPARING.fullmatch(slot)
            if (slot != f".pending-{next_sequence:06d}"
                    and not (preparing and int(preparing[1]) == next_sequence)):
                raise CheckpointError("UNRESOLVED", "checkpoint chain contains an unrelated or unknown entry")
            _private_directory(os.stat(slot, dir_fd=folder, follow_symlinks=False))
            if not allow_unfinished:
                raise CheckpointError("UNRESOLVED", "checkpoint chain has an unfinished publication")
        if _directory_identity(os.fstat(folder)) != _directory_identity(before) or set(os.listdir(folder)) != names:
            raise CheckpointError("UNRESOLVED", "checkpoint chain changed during readback")
        return sequences, slot
    except FileNotFoundError as error:
        raise CheckpointError("UNRESOLVED", "checkpoint chain changed during readback") from error


def _root_entries(root):
    try:
        with bundle._directory(root) as folder:
            _private_directory(os.fstat(folder))
            names = os.listdir(folder)
            before = os.fstat(folder)
            entries = {}
            for name in names:
                if name == _LOCK:
                    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                        raise CheckpointError("MISMATCH", "checkpoint lock file is unsafe")
                    continue
                _chain(name)
                info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                _private_directory(info)
                entries[name] = _directory_identity(info)
            if (_directory_identity(os.fstat(folder)) != _directory_identity(before)
                    or set(os.listdir(folder)) != set(names)):
                raise CheckpointError("UNRESOLVED", "checkpoint root changed during readback")
            return entries
    except CheckpointError:
        raise
    except (OSError, bundle.BundleError) as error:
        raise CheckpointError("STORE_ERROR", "checkpoint root is unavailable") from error


def _verify_handoff(parent, input_files):
    if parent is None:
        if any(name.startswith("handoff/") for name in input_files):
            raise CheckpointError("MISMATCH", "first checkpoint cannot claim an earlier handoff")
        return None
    record, payloads = parent
    expected = {
        "handoff/previous-checkpoint.json": encode(record),
        "handoff/previous-output.bundle": payloads["output.bundle"],
        "handoff/previous-criteria.txt": payloads["criteria.txt"],
        "handoff/previous-evidence.bin": payloads["evidence.bin"],
    }
    if any(input_files.get(name) != value for name, value in expected.items()):
        raise CheckpointError("MISMATCH", "next L2 input is missing or changes a prior accepted payload")
    return _digest(expected["handoff/previous-checkpoint.json"])


def _verify_prefix(state, root, chain, sequences, *, selected=None):
    parent = None
    selected_result = None
    for sequence in sequences:
        record, payloads = _read_checkpoint(root, chain, sequence)
        _verify_unit(state, record, payloads)
        _, input_files = _unpack("input", payloads["input.bundle"])
        if record["parent_record_sha256"] != _verify_handoff(parent, input_files):
            raise CheckpointError("MISMATCH", "checkpoint prefix has a broken parent reference")
        parent = record, payloads
        if sequence == selected:
            selected_result = parent
    return parent, selected_result


def _verify_key_uniqueness(root, key, *, requested_chain):
    entries = _root_entries(root)
    for chain, before in entries.items():
        try:
            with bundle._directory(Path(root) / chain) as folder:
                sequences, unfinished = _read_chain_layout(folder, allow_unfinished=True)
                for sequence in sequences:
                    record, _ = _read_checkpoint(root, chain, sequence)
                    if record["key"] == key:
                        raise CheckpointError("CONFLICT", "one L2 task key can appear in only one checkpoint")
                if unfinished:
                    with bundle._directory(Path(unfinished), folder) as stage:
                        _private_directory(os.fstat(stage))
                        names = set(os.listdir(stage))
                        record_names = names & {_INTENT, _RECORD}
                        sequence = len(sequences) + 1
                        preparing = _PREPARING.fullmatch(unfinished)
                        if preparing is not None and int(preparing[1]) != sequence:
                            raise CheckpointError("MISMATCH", "unfinished checkpoint sequence differs from its slot")
                        if len(record_names) == 1:
                            intent = _record(_private_file(stage, next(iter(record_names)), 64 * 1024))
                            if (intent["chain_id"], intent["sequence"]) != (chain, sequence):
                                raise CheckpointError("MISMATCH", "unfinished checkpoint identity differs from its slot")
                            if preparing is not None and preparing[2] != _digest(intent["key"].encode("utf-8")):
                                raise CheckpointError("MISMATCH", "unfinished checkpoint key differs from its slot")
                            if intent["key"] == key and chain != requested_chain:
                                raise CheckpointError("CONFLICT", "L2 key is reserved by another checkpoint")
                        elif chain == requested_chain or preparing is None:
                            raise CheckpointError("UNRESOLVED", "unfinished checkpoint has no pinned identity")
                        elif preparing[2] == _digest(key.encode("utf-8")):
                            raise CheckpointError("CONFLICT", "L2 key is reserved by another checkpoint")
                current = os.fstat(folder)
        except CheckpointError:
            raise
        except (OSError, bundle.BundleError) as error:
            raise CheckpointError("STORE_ERROR", "checkpoint chain could not be checked for key conflicts") from error
        if _directory_identity(current) != before:
            raise CheckpointError("UNRESOLVED", "checkpoint chain changed during key uniqueness check")
    if _root_entries(root) != entries:
        raise CheckpointError("UNRESOLVED", "checkpoint root changed during key uniqueness check")


def _create_root(root):
    root = Path(root).absolute()
    if root == root.parent:
        raise CheckpointError("INVALID", "choose a private checkpoint root with an existing parent")
    try:
        with bundle._directory(root.parent) as parent:
            try:
                os.mkdir(root.name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
            with bundle._directory(Path(root.name), parent) as folder:
                _private_directory(os.fstat(folder))
            os.fsync(parent)
    except (OSError, bundle.BundleError) as error:
        raise CheckpointError("STORE_ERROR", "checkpoint root or its parent could not be confirmed") from error
    return root


def _verify_unit(state, record, payloads):
    package, _ = _unpack("input", payloads["input.bundle"])
    worker = _receipt(record["key"], package,
                      payloads["input.bundle"], payloads["receipt.json"], payloads["received-prompt.bin"],
                      record["receipt_sha256"])
    try:
        _verify_task(state, record["key"], payloads["input.bundle"], package, payloads["receipt.json"],
                     payloads["received-prompt.bin"], worker)
    except CheckpointError as error:
        if error.code == "NOT_FOUND":
            raise CheckpointError("UNRESOLVED", "checkpoint has no readable original L2 evidence") from error
        raise


@contextmanager
def _lock(root):
    try:
        with bundle._directory(root) as folder:
            _private_directory(os.fstat(folder))
            try:
                descriptor = os.open(_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=folder)
            except OSError as error:
                if error.errno != errno.ENOENT:
                    raise CheckpointError("STORE_ERROR", "cannot open checkpoint lock") from error
                try:
                    descriptor = os.open(_LOCK, os.O_RDWR | os.O_NOFOLLOW, dir_fd=folder)
                except OSError as retry_error:
                    raise CheckpointError("STORE_ERROR", "cannot open checkpoint lock") from retry_error
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or info.st_size != 0
                    or not os.path.samestat(info, os.stat(_LOCK, dir_fd=folder, follow_symlinks=False))):
                os.close(descriptor)
                raise CheckpointError("STORE_ERROR", "checkpoint lock is unsafe")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                yield
            finally:
                os.close(descriptor)
    except CheckpointError:
        raise
    except (OSError, bundle.BundleError) as error:
        raise CheckpointError("STORE_ERROR", "checkpoint root cannot be locked") from error


def _same_intent(existing, proposed):
    return ({name: value for name, value in existing.items() if name != "accepted_at"}
            == {name: value for name, value in proposed.items() if name != "accepted_at"})


def _publish_checkpoint_file(parent, name, data, rename):
    temporary = f".checkpoint-tmp-{name}-{os.urandom(16).hex()}"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                         dir_fd=parent)
    with os.fdopen(descriptor, "wb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    rename(parent, temporary, parent, name)
    os.fsync(parent)


def _write_checkpoint(root, chain, sequence, payloads, proposed_record, unfinished):
    pending_name = f".pending-{sequence:06d}"
    final_name = f"{sequence:06d}"
    record_name = _RECORD
    try:
        rename = _native_rename()
        with bundle._directory(Path(root) / chain) as chain_fd:
            stage_name = unfinished or (
                f".preparing-{sequence:06d}-{_digest(proposed_record['key'].encode('utf-8'))}-{os.urandom(16).hex()}"
            )
            if unfinished is None:
                os.mkdir(stage_name, 0o700, dir_fd=chain_fd)
            with bundle._directory(Path(stage_name), chain_fd) as stage:
                _private_directory(os.fstat(stage))
                existing = set(os.listdir(stage))
                if unfinished is not None and not existing:
                    raise CheckpointError("UNRESOLVED", "unfinished checkpoint has no recoverable intent")
                if stage_name.startswith(".preparing-") and existing and existing != {_INTENT}:
                    raise CheckpointError("UNRESOLVED", "preparation contains unexpected entries")
                if not existing:
                    pinned_record = proposed_record
                    pinned_bytes = encode(pinned_record)
                    _publish_checkpoint_file(stage, _INTENT, pinned_bytes, rename)
                    existing.add(_INTENT)
                    record_name = _INTENT
                elif _INTENT in existing and _RECORD not in existing:
                    record_name = _INTENT
                    pinned_bytes = _private_file(stage, record_name, 64 * 1024)
                    pinned_record = _record(pinned_bytes)
                elif _RECORD in existing and _INTENT not in existing:
                    record_name = _RECORD
                    pinned_bytes = _private_file(stage, record_name, 64 * 1024)
                    pinned_record = _record(pinned_bytes)
                else:
                    raise CheckpointError("UNRESOLVED", "pending checkpoint has conflicting records")
                if not _same_intent(pinned_record, proposed_record):
                    raise CheckpointError("CONFLICT", "pending checkpoint is pinned to different content")
                allowed = {*payloads, _INTENT, _RECORD}
                residues = existing - allowed
                if len(residues) > 1:
                    raise CheckpointError("UNRESOLVED", "pending checkpoint has unexpected entries")
                residue_name = next(iter(residues), None)
                residue_field = None
                complete_residue = False
                if residue_name is not None:
                    match = _TEMP.fullmatch(residue_name)
                    if match is None:
                        raise CheckpointError("UNRESOLVED", "pending checkpoint has unknown temporary residue")
                    residue_field = match[1]
                    if residue_field not in payloads or residue_field in existing:
                        raise CheckpointError("UNRESOLVED", "pending checkpoint temporary name conflicts")
                    partial = _private_file(stage, residue_name, _FILES[residue_field], sync=True)
                    if not payloads[residue_field].startswith(partial):
                        raise CheckpointError("MISMATCH", "temporary residue differs from its pinned intent")
                    complete_residue = partial == payloads[residue_field]
                for field in existing & payloads.keys():
                    if _private_file(stage, field, _FILES[field]) != payloads[field]:
                        raise CheckpointError("MISMATCH", "partial checkpoint payload differs; preserving it")
                if stage_name.startswith(".preparing-"):
                    os.fsync(stage)
                    rename(chain_fd, stage_name, chain_fd, pending_name)
                    stage_name = pending_name
                os.fsync(chain_fd)
                if record_name == _RECORD:
                    if existing != {*payloads, _RECORD}:
                        raise CheckpointError("UNRESOLVED", "published record has incomplete payloads")
                    for field, raw in payloads.items():
                        if _private_file(stage, field, _FILES[field]) != raw:
                            raise CheckpointError("MISMATCH", "published checkpoint payload differs")
                else:
                    for field, raw in payloads.items():
                        if field in existing:
                            continue
                        if field == residue_field and complete_residue:
                            rename(stage, residue_name, stage, field)
                            os.fsync(stage)
                        else:
                            if field == residue_field:
                                os.unlink(residue_name, dir_fd=stage)
                            _publish_checkpoint_file(stage, field, raw, rename)
                    os.fsync(stage)
                    rename(stage, _INTENT, stage, _RECORD)
                os.fsync(stage)
                record_bytes = pinned_bytes
            rename(chain_fd, pending_name, chain_fd, final_name)
            os.fsync(chain_fd)
            return record_bytes
    except CheckpointError:
        raise
    except WorkflowError as error:
        raise CheckpointError(error.code, "atomic no-replace checkpoint publication is unavailable") from error
    except FileExistsError:
        raise CheckpointError("CONFLICT", "checkpoint path already exists") from None
    except (OSError, bundle.BundleError) as error:
        raise CheckpointError("IO_ERROR", "checkpoint publication was interrupted; verify before retrying") from error


def create_checkpoint(*, state, root, chain, sequence, key, input_bundle, receipt, received_prompt,
                      output_bundle, criteria, evidence, accepted_by):
    chain = _chain(chain)
    sequence = _sequence(sequence)
    key = _identifier(key, "task key")
    accepted_by = _identifier(accepted_by, "acceptance actor")
    root = _create_root(root)
    payloads = {"input.bundle": _read_source(input_bundle, "input.bundle"),
                "receipt.json": _read_source(receipt, "receipt.json"),
                "received-prompt.bin": _read_source(received_prompt, "received-prompt.bin"),
                "output.bundle": _read_source(output_bundle, "output.bundle"),
                "criteria.txt": _read_source(criteria, "criteria.txt"),
                "evidence.bin": _read_source(evidence, "evidence.bin")}
    input_manifest, input_files = _unpack("input", payloads["input.bundle"])
    output_manifest, _ = _unpack("output", payloads["output.bundle"])
    if len(output_manifest["files"]) < 2:
        raise CheckpointError("INVALID", "output bundle must contain at least one output attachment")
    if len(payloads["output.bundle"]) > bundle._MAX_FILE:
        raise CheckpointError("INVALID", "output bundle exceeds the next-stage attachment limit")
    worker = _receipt(key, input_manifest, payloads["input.bundle"], payloads["receipt.json"],
                      payloads["received-prompt.bin"])
    _verify_task(state, key, payloads["input.bundle"], input_manifest, payloads["receipt.json"],
                 payloads["received-prompt.bin"], worker)
    chain_dir = root / chain
    with _lock(root):
        try:
            try:
                chain_dir.mkdir(mode=0o700)
            except FileExistsError:
                pass
            with bundle._directory(chain_dir.parent) as parent:
                os.fsync(parent)
        except (OSError, bundle.BundleError) as error:
            raise CheckpointError("STORE_ERROR", "checkpoint chain directory could not be confirmed durable") from error
        sequences, unfinished = _chain_layout(root, chain, allow_unfinished=True)
        if unfinished is not None and sequence != len(sequences) + 1:
            raise CheckpointError("UNRESOLVED", "checkpoint chain has a different unfinished publication")
        parent, selected = _verify_prefix(state, root, chain, sequences, selected=sequence)
        if sequence <= len(sequences):
            existing, old_payloads = selected
            if (existing["key"] == key and existing["accepted_by"] == accepted_by
                    and all(old_payloads[name] == value for name, value in payloads.items())):
                try:
                    with bundle._directory(chain_dir / f"{sequence:06d}") as checkpoint:
                        os.fsync(checkpoint)
                    with bundle._directory(chain_dir) as chain_fd:
                        os.fsync(chain_fd)
                except (OSError, bundle.BundleError) as error:
                    raise CheckpointError("IO_ERROR", "checkpoint retry could not confirm directory sync") from error
                return {"status": "RECORDED", "created": False, "chain_id": chain,
                        "sequence": sequence, "key": key, "record_sha256": _digest(encode(existing))}
            raise CheckpointError("CONFLICT", "checkpoint sequence already identifies different content")
        if sequence != len(sequences) + 1:
            raise CheckpointError("CONFLICT", "checkpoint sequence must continue the chain without gaps")
        parent_digest = _verify_handoff(parent, input_files)
        _verify_key_uniqueness(root, key, requested_chain=chain)
        record = {"version": 1, "chain_id": chain, "sequence": sequence, "key": key,
                  "parent_record_sha256": parent_digest,
                  "input_bundle_sha256": _digest(payloads["input.bundle"]),
                  "receipt_sha256": _digest(payloads["receipt.json"]),
                  "received_prompt_sha256": _digest(payloads["received-prompt.bin"]),
                  "output_bundle_sha256": _digest(payloads["output.bundle"]),
                  "criteria_sha256": _digest(payloads["criteria.txt"]),
                  "evidence_sha256": _digest(payloads["evidence.bin"]),
                  "worker_id": worker["worker_id"], "accepted_by": accepted_by,
                  "accepted_at": datetime.now(timezone.utc).isoformat(timespec="microseconds")}
        record_bytes = _write_checkpoint(root, chain, sequence, payloads, record, unfinished)
        verified, saved = _read_checkpoint(root, chain, sequence)
        _verify_unit(state, verified, saved)
        if verified != _record(record_bytes):
            raise CheckpointError("MISMATCH", "checkpoint readback differs from the proposed record")
        return {"status": "RECORDED", "created": True, "chain_id": chain,
                "sequence": sequence, "key": key, "record_sha256": _digest(record_bytes)}


def verify_chain(state, root, chain):
    chain = _chain(chain)
    sequences, _ = _chain_layout(root, chain)
    if not sequences:
        raise CheckpointError("UNRESOLVED", "checkpoint chain has no accepted units")
    last = _verify_prefix(state, root, chain, sequences)[0][0]
    if _chain_layout(root, chain) != (sequences, None):
        raise CheckpointError("UNRESOLVED", "checkpoint chain changed during verification")
    return {"status": "PASS", "chain_id": chain, "checkpoint_count": len(sequences),
            "last_sequence": last["sequence"], "last_record_sha256": _digest(encode(last))}
