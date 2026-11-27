"""Verify the local evidence for an operator-approved files route."""

from contextlib import ExitStack
import json
import os
import stat

from . import bundle
from .ledger import LedgerError
from .workflow import (
    ROUTED_FILES, WorkflowError, _attachment_order, _check_exit_code, _check_pin, _check_receipt_bytes,
    _descriptor, _identifier, _receipt_document, _require_claimed, digest, encode, matching_files_manifest,
)


IDENTITY_FIELDS = {"key", "target", "bundle_sha256"}
DELIVERY_FIELDS = IDENTITY_FIELDS | {"attachments"}
ROUTE_FIELDS = DELIVERY_FIELDS - {"key"}
ORDER_SCOPE = "RECEIVED_DELIVERY_ENVELOPE"
INPUT_SCOPE = "PROVIDED_INPUT_EXPORT"
INPUT_SOURCE = "OBSERVER_SUPPLIED"
DELIVERY_LIMIT = 32 * 1024
TRANSCRIPT_LIMIT = 6 * bundle.MAX_PROMPT + 16384


def approval(flow, key):
    row = flow._job(key, ROUTED_FILES)
    manifest = row["manifest"]
    if not ROUTE_FIELDS <= manifest.keys() or not matching_files_manifest(manifest, manifest["bundle_sha256"]):
        raise WorkflowError("CONFLICT", "this job has no approved channel route")
    return row, {"key": row["key"], **{name: manifest[name] for name in ROUTE_FIELDS}}


def _endpoint(flow, key, target):
    _identifier(target)
    try:
        row, approved = approval(flow, key)
    except (LedgerError, WorkflowError) as error:
        if error.code in ("NOT_FOUND", "STORE_ERROR"):
            raise WorkflowError("UNKNOWN", "approved route could not be read from the original ledger") from error
        raise
    if target != approved["target"]:
        raise WorkflowError("CONFLICT", "receiving endpoint differs from the approved target")
    return row, approved


def _directory_id(descriptor):
    info = os.fstat(descriptor)
    return info.st_dev, info.st_ino


def _read_evidence(path, limit, source_parents, input_dirs=()):
    try:
        path = bundle._leaf(path)
        with bundle._directory(path.parent) as parent:
            source = _directory_id(parent)
            if source in input_dirs:
                raise WorkflowError("MISMATCH", "input tree must be separate from metadata and evidence")
            source_parents.add(source)
            return bundle._read_at(parent, path.name, limit, single_link=True)
    except bundle.BundleError as error:
        raise WorkflowError("MISMATCH", str(error)) from error
    except OSError as error:
        raise WorkflowError("UNKNOWN", "could not read a required local evidence file") from error


def _json_document(raw, subject, *, unreadable="UNKNOWN"):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise WorkflowError("MISMATCH", f"duplicate {subject} JSON field")
        return result

    def unsupported(value):
        raise WorkflowError("MISMATCH", f"unsupported value in {subject} JSON")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=unsupported)
    except (ValueError, RecursionError) as error:
        raise WorkflowError(unreadable, f"unreadable or incomplete {subject} JSON") from error


def _fields(document, allowed, subject):
    if not isinstance(document, dict) or document.keys() - allowed:
        raise WorkflowError("MISMATCH", f"unexpected {subject} fields or format")


def _bind(document, expected):
    missing = []
    for name, value in sorted(expected.items()):
        observed = document.get(name)
        if observed is None:
            missing.append(name)
        elif observed != value:
            code = "CONFLICT" if name in ("key", "target") else "MISMATCH"
            raise WorkflowError(code, f"{name} differs from the independently approved or observed value")
    if missing:
        raise WorkflowError("UNKNOWN", f"missing evidence: {', '.join(missing)}")


def _received_bundle(path, pin, source_parents):
    raw_bundle = _read_evidence(path, bundle.MAX_BUNDLE, source_parents)
    if digest(raw_bundle) != pin:
        raise WorkflowError("MISMATCH", "received bundle differs from the approved full digest")
    try:
        package, contents = bundle.unpack(raw_bundle)
        prompt = contents[package["prompt"]].decode("utf-8")
    except (bundle.BundleError, UnicodeDecodeError) as error:
        raise WorkflowError("MISMATCH", "received package or approved UTF-8 prompt is invalid") from error
    if prompt.startswith("\ufeff") or not prompt.strip():
        raise WorkflowError("MISMATCH", "approved prompt is blank or starts with a UTF-8 BOM")
    return package, contents


def _received(approved, delivery, path, source_parents):
    raw_delivery = _read_evidence(delivery, DELIVERY_LIMIT, source_parents)
    envelope = _json_document(raw_delivery, "delivery metadata")
    _fields(envelope, DELIVERY_FIELDS, "delivery metadata")
    _bind(envelope, approved)
    package, contents = _received_bundle(path, approved["bundle_sha256"], source_parents)
    return package, contents, {"delivery_sha256": digest(raw_delivery), "attachment_order_scope": ORDER_SCOPE}


def receive(key, target, envelope_pin, delivery, path, run):
    """Validate pinned handoff bytes, then prepare a new private input tree without a ledger."""
    _identifier(key)
    _identifier(target)
    _check_pin(envelope_pin)
    source_parents = set()
    raw_delivery = _read_evidence(delivery, DELIVERY_LIMIT, source_parents)
    if digest(raw_delivery) != envelope_pin:
        raise WorkflowError("MISMATCH", "received envelope differs from the independently approved full digest")
    envelope = _json_document(raw_delivery, "delivery metadata", unreadable="MISMATCH")
    if not isinstance(envelope, dict) or envelope.keys() != DELIVERY_FIELDS:
        raise WorkflowError("MISMATCH", "expected exactly the four delivery metadata fields")
    try:
        _identifier(envelope["key"])
        _identifier(envelope["target"])
        _check_pin(envelope["bundle_sha256"])
    except WorkflowError as error:
        raise WorkflowError("MISMATCH", "received envelope has invalid identifiers or bundle digest") from error
    _bind(envelope, {"key": key, "target": target})

    pin = envelope["bundle_sha256"]
    package, contents = _received_bundle(path, pin, source_parents)
    attachments = envelope["attachments"]
    try:
        _attachment_order(attachments, package)
    except (WorkflowError, bundle.BundleError) as error:
        raise WorkflowError("MISMATCH", "received attachments must be a complete, unique ordered list") from error

    run = bundle._leaf(run)
    with bundle._directory(run.parent) as parent:
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) not in (0o700, 0o2700):
            raise WorkflowError("INVALID", "run parent must be owned by you with mode 0700 or 02700")
        os.mkdir(run.name, 0o700, dir_fd=parent)
        with bundle._directory(run.name, parent) as folder:
            bundle._materialize_at(folder, "input", contents)
        os.fsync(parent)

    prompt = package["prompt"]
    return {"status": "INPUT_PREPARED", "scope": "RECEIVER_INPUT_TREE_ONLY", "key": key, "target": target,
            "envelope_sha256": envelope_pin, "bundle_sha256": pin, "attachments": attachments, "files": len(contents),
            "prompt": prompt, "prompt_bytes": len(contents[prompt]), "prompt_sha256": digest(contents[prompt])}


def checkout(flow, key, target, delivery, path, dest):
    row, approved = _endpoint(flow, key, target)
    _, _, observed = _received(approved, delivery, path, set())
    return {**flow._checkout(row, dest), **observed}


def _verify_tree(root, contents, source_parents):
    """Read an exact tree of input files relative to open directory descriptors."""
    layout = {}
    for name, raw in contents.items():
        parts = name.split("/")
        folder = layout
        for part in parts[:-1]:
            folder = folder.setdefault(part, {})
        folder[parts[-1]] = raw

    input_dirs = set()

    def visit(parent, entries):
        before = os.fstat(parent)
        identity = before.st_dev, before.st_ino
        if identity in source_parents or identity in input_dirs:
            raise WorkflowError("MISMATCH", "input directories must be distinct and separate from evidence")
        input_dirs.add(identity)
        missing = set(entries)
        with os.scandir(parent) as actual_entries:
            for entry in actual_entries:
                if entry.name not in missing:
                    raise WorkflowError("MISMATCH", "received directory contains an unapproved path")
                missing.remove(entry.name)
        if missing:
            raise WorkflowError("MISMATCH", "received directory does not contain exactly the approved paths")
        for name, expected in entries.items():
            if isinstance(expected, dict):
                with bundle._directory(name, parent) as child:
                    visit(child, expected)
            elif bundle._read_at(parent, name, len(expected), single_link=True) != expected:
                raise WorkflowError("MISMATCH", "a received file differs from the approved bytes")
        after = os.fstat(parent)
        if (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
            raise WorkflowError("MISMATCH", "received directory changed during verification")

    try:
        with bundle._directory(root) as parent:
            try:
                visit(parent, layout)
            except FileNotFoundError as error:
                raise WorkflowError("MISMATCH", "an approved path disappeared during verification") from error
    except bundle.BundleError as error:
        raise WorkflowError("MISMATCH", str(error)) from error
    except OSError as error:
        raise WorkflowError("UNKNOWN", "could not read the complete received input directory") from error
    return input_dirs


def _field(document, name):
    value = document.get(name)
    if value is None:
        raise WorkflowError("UNKNOWN", f"missing {name} evidence")
    return value


def _single(value, subject):
    if not isinstance(value, list) or len(value) != 1:
        raise WorkflowError("MISMATCH", f"expected exactly one {subject}")
    return value[0]


def _verify_transcript(raw, approved, identities, prompt):
    transcript = _json_document(raw, "transcript")
    expected = {name: approved[name] for name in IDENTITY_FIELDS}
    expected.update(worker_id=identities["worker_id"], session_id=identities["session_id"])
    _fields(transcript, expected.keys() | {"version", "complete", "turns"}, "transcript")
    _bind(transcript, expected)
    version = _field(transcript, "version")
    if type(version) is not int or version != 1:
        raise WorkflowError("MISMATCH", "unsupported input export version")
    complete = _field(transcript, "complete")
    if complete is False:
        raise WorkflowError("UNKNOWN", "input export does not cover the full session input")
    if complete is not True:
        raise WorkflowError("MISMATCH", "invalid input export completeness indicator")
    turn = _single(_field(transcript, "turns"), "input turn")
    _fields(turn, {"turn_id", "messages"}, "turn")
    _bind(turn, {"turn_id": identities["turn_id"]})
    message = _single(_field(turn, "messages"), "input message")
    _fields(message, {"role", "content", "attachments"}, "message")
    if _field(message, "role") != "user" or _field(message, "attachments") != []:
        raise WorkflowError("MISMATCH", "expected only user text and no native attachments")
    part = _single(_field(message, "content"), "content block")
    _fields(part, {"type", "text"}, "content block")
    if _field(part, "type") != "text":
        raise WorkflowError("MISMATCH", "input content is not plaintext")
    text = _field(part, "text")
    if not isinstance(text, str):
        raise WorkflowError("MISMATCH", "input content is not plaintext")
    try:
        actual = text.encode("utf-8")
    except UnicodeEncodeError as error:
        raise WorkflowError("MISMATCH", "input text cannot be represented in strict UTF-8") from error
    if actual != prompt:
        raise WorkflowError("MISMATCH", "exported input text differs from the approved prompt bytes")
    return actual


def _verify(approved, delivery, path, root, *, transcript=None, identities=None):
    source_parents = set()
    package, contents, observed = _received(approved, delivery, path, source_parents)
    prompt = contents[package["prompt"]]
    input_dirs = _verify_tree(root, contents, source_parents)
    result = {**approved, **observed, "files": len(contents), "prompt_bytes": len(prompt),
              "prompt_sha256": digest(prompt)}
    if identities is None:
        return {**result, "status": "PREFLIGHT_VERIFIED", "scope": "RECEIVED_FILES_ONLY"}, package, None, input_dirs
    if transcript is None or any(value is None or not value.strip() for value in identities.values()):
        raise WorkflowError("UNKNOWN", "the transcript and independent worker, session and turn IDs are required")
    for value in identities.values():
        _identifier(value)
    raw = _read_evidence(transcript, TRANSCRIPT_LIMIT, source_parents, input_dirs)
    actual = _verify_transcript(raw, approved, identities, prompt)
    return ({**result, **identities, "status": "INPUT_ATTESTED", "scope": INPUT_SCOPE,
             "input_source": INPUT_SOURCE, "user_messages": 1, "transcript_sha256": digest(raw)},
            package, actual, input_dirs)


def _publish_evidence(outputs, input_dirs):
    with ExitStack() as stack:
        entries = []
        seen = set()
        for path, data in outputs:
            if path is None:
                continue
            path = bundle._leaf(path)
            parent = stack.enter_context(bundle._directory(path.parent))
            folder = _directory_id(parent)
            if folder in input_dirs:
                raise WorkflowError("CONFLICT", "evidence output must be outside the verified input tree")
            location = folder, path.name
            if location in seen:
                raise WorkflowError("CONFLICT", "evidence outputs must be separate files")
            seen.add(location)
            try:
                os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise WorkflowError("CONFLICT", "evidence output already exists")
            entries.append((parent, path.name, data))
        for parent, name, data in entries:
            bundle._publish(parent, name, data)


def verify(flow, key, target, delivery, path, root, *, transcript=None, identities=None,
           receipt_out=None, prompt_out=None):
    if identities is None and (transcript is not None or receipt_out is not None or prompt_out is not None):
        raise WorkflowError("USAGE", "transcript and evidence output require --stage attest")
    row, approved = _endpoint(flow, key, target)
    if identities is not None and row["state"] == "QUEUED":
        raise WorkflowError("UNKNOWN", "no checkout was recorded for the work in this input export")
    result, package, actual, input_dirs = _verify(approved, delivery, path, root,
                                                  transcript=transcript, identities=identities)
    if receipt_out is not None:
        document = _receipt_document(key, approved["bundle_sha256"], _descriptor(actual),
                                     package["files"], identities["worker_id"])
        raw_receipt = encode(document)
        result["receipt_sha256"] = digest(raw_receipt)
    else:
        raw_receipt = None
    if prompt_out is not None or receipt_out is not None:
        _publish_evidence(((prompt_out, actual), (receipt_out, raw_receipt)), input_dirs)
    return result


def finish(flow, key, target, delivery, path, root, *, transcript, identities, receipt, exit_code):
    _check_exit_code(exit_code)
    row, approved = _endpoint(flow, key, target)
    _require_claimed(row)
    result, package, _, input_dirs = _verify(approved, delivery, path, root,
                                             transcript=transcript, identities=identities)
    raw = _read_evidence(receipt, 96 * 1024, set(), input_dirs)
    proof = _check_receipt_bytes(raw, key, approved["bundle_sha256"], package)
    if proof["worker_id"] != identities["worker_id"]:
        raise WorkflowError("MISMATCH", "worker receipt does not match the verified input export")
    return flow._operator_finish(key, exit_code, {**proof, "channel_input": result})


def check_recorded_input(row, prompt, worker):
    capture = row["evidence"]["channel_input"]
    expected = {"key": row["key"], **{name: row["manifest"][name] for name in ROUTE_FIELDS},
                "status": "INPUT_ATTESTED", "scope": INPUT_SCOPE, "input_source": INPUT_SOURCE,
                "attachment_order_scope": ORDER_SCOPE, "user_messages": 1, "prompt_bytes": len(prompt),
                "worker_id": worker["worker_id"], "prompt_sha256": worker["prompt_sha256"],
                "files": worker["verified_files"]}
    extra = {"session_id", "turn_id", "delivery_sha256", "transcript_sha256"}
    if (not isinstance(capture, dict) or capture.keys() != expected.keys() | extra
            or encode({name: capture[name] for name in expected}) != encode(expected)):
        raise ValueError("recorded channel input does not match the accepted work")
    _identifier(capture["session_id"])
    _identifier(capture["turn_id"])
    _check_pin(capture["delivery_sha256"])
    _check_pin(capture["transcript_sha256"])
