"""One local ledger, immutable input packages and two explicit delivery routes."""

import csv
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

from . import bundle
from .ledger import LedgerError, Store
from .supervise import MAX_SECONDS, SupervisorError, supervise


ROUTED_FILES = "channel-files"


class WorkflowError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value):
        raise WorkflowError("INVALID", "expected a short ASCII job or worker identifier")
    return value


def _check_pin(pin):
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin):
        raise WorkflowError("INVALID", "expected the approved lowercase SHA-256")


def pinned(path, pin):
    _check_pin(pin)
    raw = bundle.read_regular(path, bundle.MAX_BUNDLE)
    if digest(raw) != pin:
        raise WorkflowError("MISMATCH", "package differs from the approved digest")
    manifest, contents = bundle.unpack(raw)
    return raw, manifest, contents


def _attachment_order(attachments, package=None):
    if not isinstance(attachments, list) or len(attachments) >= bundle._MAX_FILES:
        raise WorkflowError("INVALID", "expected an explicit ordered attachment list")
    if package is not None:
        bundle._names([package["prompt"], *attachments])
        if set(attachments) != package["files"].keys() - {package["prompt"]}:
            raise WorkflowError("INVALID", "attachment list must cover all and only the bundled attachments")
    elif attachments:
        bundle._names(attachments)


def matching_files_manifest(row_manifest, pin, package=None):
    legacy = {"adapter": "files", "bundle_sha256": pin}
    if row_manifest == legacy:
        return True
    routed = {**legacy, "adapter": ROUTED_FILES}
    if (not isinstance(row_manifest, dict) or row_manifest.keys() != legacy.keys() | {"target", "attachments"}
            or any(row_manifest[name] != value for name, value in routed.items())):
        return False
    try:
        _identifier(row_manifest["target"])
        _check_pin(pin)
        _attachment_order(row_manifest["attachments"], package)
    except (WorkflowError, bundle.BundleError):
        return False
    return True


def _require_unrouted(row):
    if {"target", "attachments"} & row["manifest"].keys():
        raise WorkflowError("CONFLICT", "this routed job requires the corresponding channel command")


def _descriptor(data):
    return {"bytes": len(data), "sha256": digest(data)}


def compare(left, right):
    first = bundle.read_regular(left, bundle.MAX_BUNDLE)
    second = bundle.read_regular(right, bundle.MAX_BUNDLE)
    return {"identical": first == second, "left": _descriptor(first), "right": _descriptor(second)}


def make_receipt(key, pin, manifest, root, received_bytes, worker_id):
    _identifier(key)
    _identifier(worker_id)
    _check_pin(pin)
    received = _descriptor(received_bytes)
    if received != manifest["files"][manifest["prompt"]]:
        raise WorkflowError("MISMATCH", "worker message differs from the approved prompt")
    actual = {}
    for name, expected in manifest["files"].items():
        try:
            data = bundle.read_regular(Path(root) / name, min(expected["bytes"] + 1, bundle.MAX_BUNDLE))
        except (FileNotFoundError, bundle.BundleError) as error:
            raise WorkflowError("MISMATCH", "a pinned input is absent, unsafe or too large") from error
        actual[name] = _descriptor(data)
        if actual[name] != expected:
            raise WorkflowError("MISMATCH", "an input at the receiver differs from the approved bytes")
    return _receipt_document(key, pin, received, actual, worker_id)


def _receipt_document(key, pin, received, files, worker_id):
    return {"version": 1, "key": key, "bundle_sha256": pin, "worker_id": worker_id,
            "observed_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
            "received_prompt": received, "files": files}


def _check_exit_code(exit_code):
    if type(exit_code) is not int or not 0 <= exit_code <= 255:
        raise WorkflowError("INVALID", "expected a process exit code from 0 to 255")


def _require_claimed(row):
    if row["state"] == "QUEUED":
        raise WorkflowError("CONFLICT", "checkout is required before closing this job")


def _check_receipt(path, key, pin, manifest):
    raw = bundle.read_regular(path, 96 * 1024)
    return _check_receipt_bytes(raw, key, pin, manifest)


def _check_receipt_bytes(raw, key, pin, manifest):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate receipt field")
        return result

    try:
        receipt = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        worker = _identifier(receipt["worker_id"])
        observed_at = receipt["observed_at"]
        if len(observed_at) > 64 or datetime.fromisoformat(observed_at).tzinfo is None:
            raise ValueError("missing receipt timezone")
        expected = {"version": 1, "key": key, "bundle_sha256": pin, "worker_id": worker,
                    "observed_at": observed_at, "received_prompt": manifest["files"][manifest["prompt"]],
                    "files": manifest["files"]}
        if encode(receipt) != encode(expected):
            raise ValueError("receipt differs")
    except (ValueError, KeyError, TypeError, WorkflowError, RecursionError) as error:
        raise WorkflowError("MISMATCH", "worker receipt does not match this job and its pinned inputs") from error
    return {"worker_id": worker, "receipt_sha256": digest(raw), "receipt_observed_at": observed_at,
            "prompt_sha256": receipt["received_prompt"]["sha256"], "verified_files": len(receipt["files"])}


def _private_dir(path, *, create=False, exclusive=False):
    """Open real components and require a private leaf; exclusive creates that leaf once."""
    path = Path(path).absolute()
    if path == Path(path.anchor) or ".." in path.parts:
        raise WorkflowError("INVALID", "choose a private state directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    try:
        for index, part in enumerate(path.parts[1:], start=1):
            if exclusive and index == len(path.parts) - 1:
                os.mkdir(part, 0o700, dir_fd=descriptor)
                os.fsync(descriptor)
            try:
                child = os.open(part, flags, dir_fd=descriptor)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, 0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
                os.fsync(descriptor)
                child = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        info = os.fstat(descriptor)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) not in (0o700, 0o2700):
            raise WorkflowError("INVALID", "private directory must be owned by you with mode 0700 or 02700")
    finally:
        os.close(descriptor)
    return path


def _existing_or_publish(parent, name, data):
    def verify_and_sync(descriptor, cached):
        if cached != data:
            raise WorkflowError("MISMATCH", "existing package cache differs from its digest") from None
        os.fsync(descriptor)

    bundle._publish(parent, name, data,
                    on_exists=lambda: bundle._read_at(parent, name, bundle.MAX_BUNDLE, on_read=verify_and_sync))


def _worker_argv(key, pin):
    options = [sys.executable, "-I", "-S", "-B"]
    archive = getattr(__loader__, "archive", None)
    if archive is not None:
        return [*options, str(Path(archive).absolute()), "--internal-probe", key, pin]
    entry = ("import sys;sys.path.insert(0,sys.argv.pop(1));"
             "from handoffctl.probe_worker import main;raise SystemExit(main())")
    return [*options, "-c", entry, str(Path(__file__).resolve().parents[1]), key, pin]


def _verify_outputs(run, approved):
    raw_csv = approved["job/settings.csv"]
    if len(raw_csv) > 65536:
        raise ValueError("settings exceed probe budget")
    with io.StringIO(raw_csv.decode("utf-8"), newline="") as stream:
        rows = list(csv.reader(stream, strict=True))
    if (len(rows) != 2 or rows[0] != ["setting", "value"] or len(rows[1]) != 2
            or rows[1][0] != "retry" or not re.fullmatch(r"[0-9]+", rows[1][1])):
        raise ValueError("invalid probe settings")
    retry = (rows[1][1].lstrip("0") or "0").encode("ascii")
    expected = {"result.txt": b"retry=" + retry + b"\n", "effects.log": b"applied\n"}
    trial = run / "trial"
    if {entry.name for entry in trial.iterdir()} != set(expected):
        raise ValueError("unexpected or missing probe output")
    for name, data in expected.items():
        if bundle.read_regular(trial / name, len(data)) != data:
            raise ValueError("probe output differs")
    for name, data in approved.items():
        if bundle.read_regular(run / "input" / name, len(data)) != data:
            raise ValueError("probe changed an input")
    return {"task_outputs": "PASS", "protected_file": "PASS", "effect_lines": 1,
            "result_sha256": digest(expected["result.txt"]), "effects_sha256": digest(expected["effects.log"])}


def _view(row, **fields):
    return {**{name: value for name, value in row.items() if name not in ("claim_token", "acquired")},
            "worker_liveness": "UNKNOWN", **fields}


class Workflow:
    def __init__(self, state):
        self.state = Path(state).absolute()
        self.store = Store(self.state / "ledger.sqlite3")

    def status(self, key, *, observe=False, local=False):
        _identifier(key)
        try:
            _private_dir(self.state)
        except FileNotFoundError:
            raise WorkflowError("NOT_FOUND", "no ledger at this state location") from None
        row = _view(self.store.observe(key) if observe else self.store.lookup(key))
        if local:
            paths = {}
            if row["state"] != "QUEUED":
                if row["manifest"]["adapter"] == "probe":
                    paths["run_dir"] = str(self.state / "runs" / digest(key.encode("ascii")))
                else:
                    try:
                        value = bundle.read_regular(self._claim_file(key, ".destination"), 8192)
                        paths["checkout_destination"] = os.fsdecode(value)
                    except FileNotFoundError:
                        paths["checkout_destination"] = None
            row["local"] = paths
        return row

    def submit(self, key, path, pin, adapter, *, target=None, attachments=None):
        _identifier(key)
        if adapter not in ("files", "probe"):
            raise WorkflowError("INVALID", "unknown adapter")
        raw, package, _ = pinned(path, pin)
        manifest = {"bundle_sha256": pin, "adapter": adapter}
        if target is not None or attachments is not None:
            if adapter != "files" or target is None or attachments is None:
                raise WorkflowError("INVALID", "routed files jobs require both target and attachments")
            _identifier(target)
            _attachment_order(attachments, package)
            manifest.update(adapter=ROUTED_FILES, target=target, attachments=list(attachments))
        _private_dir(self.state, create=True)
        try:
            prior = self.store.lookup(key)
        except LedgerError as error:
            if error.code != "NOT_FOUND":
                raise
        else:
            if prior["manifest"] != manifest:
                raise WorkflowError("CONFLICT", "job key already identifies a different handoff")
        _private_dir(self.state / "bundles", create=True)
        with (bundle._directory(self.state.parent) as parent,
              bundle._directory(self.state.name, parent) as state,
              bundle._directory("bundles", state) as cache):
            _existing_or_publish(cache, pin, raw)
            os.fsync(state)
            os.fsync(parent)
        return _view(self.store.submit(key, manifest))

    def _job(self, key, adapter):
        row = self.status(key)
        if row["manifest"].get("adapter") != adapter:
            raise WorkflowError("CONFLICT", "this job uses a different adapter")
        return row

    def _package(self, row):
        pin = row["manifest"]["bundle_sha256"]
        _check_pin(pin)
        return pinned(self.state / "bundles" / pin, pin)

    def _claim_file(self, key, suffix=""):
        return self.state / "claims" / (digest(key.encode("ascii")) + suffix)

    def _local_token(self, key, *, prepare=False):
        _private_dir(self.state / "claims", create=prepare)
        path = self._claim_file(key)
        if prepare:
            try:
                bundle.write_new(path, secrets.token_urlsafe(32).encode("ascii"))
            except FileExistsError:
                pass
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise WorkflowError("INVALID", "local claim record must be a private regular file")
        value = bundle.read_regular(path, 43)
        if not re.fullmatch(rb"[A-Za-z0-9_-]{43}", value):
            raise WorkflowError("MISMATCH", "invalid local claim record")
        return value.decode("ascii")

    def checkout(self, key, dest):
        row = self._job(key, "files")
        _require_unrouted(row)
        return self._checkout(row, dest)

    def _checkout(self, row, dest):
        if row["state"] != "QUEUED":
            return _view(row, new_delivery=False)
        from .checkout_delivery import deliver
        _, package, approved = self._package(row)
        if not matching_files_manifest(row["manifest"], row["manifest"]["bundle_sha256"], package):
            raise WorkflowError("MISMATCH", "approved files manifest does not match the retained package")
        claim = deliver(self, row["key"], dest, approved)
        return _view(claim, new_delivery=claim["acquired"])

    def finish(self, key, path, exit_code):
        _check_exit_code(exit_code)
        row = self._job(key, "files")
        _require_unrouted(row)
        _require_claimed(row)
        _, manifest, _ = self._package(row)
        proof = _check_receipt(path, key, row["manifest"]["bundle_sha256"], manifest)
        return self._operator_finish(key, exit_code, proof)

    def _operator_finish(self, key, exit_code, proof):
        evidence = {**proof, "prompt_forwarding": "MATCHED_PROVIDED_EXPORT", "task_outputs": "NOT_TESTED",
                    "outcome_source": "OPERATOR_REPORTED"}
        return _view(self.store.finish(key, exit_code, evidence, token=self._local_token(key)))

    def probe(self, key, after, timeout):
        if not 0 <= after <= MAX_SECONDS or not 0 < timeout <= MAX_SECONDS:
            raise WorkflowError("INVALID", "invalid observation or deadline budget")
        row = self._job(key, "probe")
        if row["state"] != "QUEUED":
            return _view(row, new_delivery=False)
        raw, manifest, approved = self._package(row)
        pin = row["manifest"]["bundle_sha256"]
        directory = _private_dir(self.state / "runs", create=True)
        run = directory / digest(key.encode("ascii"))
        token = self._local_token(key, prepare=True)
        claim = self.store.claim(key, prepared_token=token)
        if not claim["acquired"]:
            return _view(claim, new_delivery=False)
        _private_dir(run, exclusive=True)
        bundle.write_new(run / "input.bundle.json", raw)
        bundle.materialize(raw, run / "input")

        def record(sample):
            self.store.record_running(key, token=token, observed_at=sample["observed_at"],
                                      elapsed_seconds=sample["elapsed_seconds"])

        try:
            supervision = supervise(_worker_argv(key, pin), cwd=run, prompt=approved[manifest["prompt"]],
                                    observe_after=after, timeout=timeout, on_observation=record)
        except SupervisorError:
            raise WorkflowError("UNRESOLVED", "could not verify worker exit or group cleanup. Keep the original job.") from None
        code = supervision["exit_code"]
        proof = {"outcome_source": "LOCAL_FIXED_PROCESS", "supervision": supervision,
                 "prompt_forwarding": "UNKNOWN", "task_outputs": "NOT_TESTED"}
        try:
            proof.update(_check_receipt(run / "worker-receipt.json", key, pin, manifest))
            proof["prompt_forwarding"] = "PASS"
            if code == 0:
                proof.update(_verify_outputs(run, approved))
        except (OSError, ValueError, KeyError, csv.Error, WorkflowError):
            if code == 0:
                code = 65
                proof["task_outputs"] = "FAIL"
        outcome = {"key": key, "pin": pin, "code": code, "evidence": proof}
        tag = hmac.digest(token.encode("ascii"), encode(outcome), "sha256").hex()
        bundle.write_new(self._claim_file(key, ".outcome"), encode({"outcome": outcome, "tag": tag}))
        closed = self.store.finish(key, code, proof, token=token, timed_out=supervision["reason"] == "DEADLINE")
        return _view(closed, new_delivery=True)

    def reconcile(self, key):
        row = self._job(key, "probe")
        if row["state"] == "QUEUED":
            raise WorkflowError("CONFLICT", "job has not been claimed")
        if row["state"] != "CLAIMED":
            return _view(row, reconciled=False, new_delivery=False)
        pin = row["manifest"]["bundle_sha256"]
        _, manifest, approved = self._package(row)
        run = self.state / "runs" / digest(key.encode("ascii"))
        try:
            token = self._local_token(key)
            data = bundle.read_regular(self._claim_file(key, ".outcome"), 96 * 1024)
        except FileNotFoundError:
            raise WorkflowError("UNRESOLVED", "no durable supervisor outcome; keep this claim and inspect the original job") from None
        try:
            record = json.loads(data)
            outcome = record["outcome"]
            tag = hmac.digest(token.encode("ascii"), encode(outcome), "sha256").hex()
            if (encode(record) != data or not hmac.compare_digest(tag, record["tag"])
                    or (outcome["key"], outcome["pin"]) != (key, pin)):
                raise ValueError("outcome integrity check failed")
            proof = outcome["evidence"]
            if proof["prompt_forwarding"] == "PASS":
                receipt = _check_receipt(run / "worker-receipt.json", key, pin, manifest)
                if any(proof[field] != value for field, value in receipt.items()):
                    raise ValueError("worker receipt changed")
            if outcome["code"] == 0:
                verified = _verify_outputs(run, approved)
                if any(proof[field] != value for field, value in verified.items()):
                    raise ValueError("outputs changed")
        except (KeyError, TypeError, ValueError, OSError, WorkflowError, csv.Error, RecursionError) as error:
            raise WorkflowError("MISMATCH", "durable outcome or current artifacts failed verification") from error
        closed = self.store.finish(key, outcome["code"], proof, token=token,
                                   timed_out=proof["supervision"]["reason"] == "DEADLINE")
        return _view(closed, reconciled=True, new_delivery=False)

    def verify_probe(self, key):
        """Read the original successful probe and check its currently retained artifacts."""
        try:
            row = self._job(key, "probe")
        except (AttributeError, TypeError, ValueError, RecursionError) as error:
            raise WorkflowError("MISMATCH", "invalid saved probe record") from error
        if row["state"] != "SUCCEEDED":
            raise WorkflowError("CONFLICT", "only a previously successful probe can be verified")
        stage = "successful ledger record"
        try:
            if (row["exit_code"] != 0 or row["claim_count"] != 1
                    or datetime.fromisoformat(row["finished_at"]).tzinfo is None):
                raise ValueError("inconsistent terminal record")
            evidence = row["evidence"]
            supervision = evidence["supervision"]
            if (supervision["reason"] != "EXITED" or supervision["exit_code"] != 0
                    or supervision["child_returncode"] != 0):
                raise ValueError("unsuccessful original worker exit")

            stage = "approved package and worker copy"
            pin = row["manifest"]["bundle_sha256"]
            raw, manifest, approved = self._package(row)
            run = _private_dir(self.state / "runs" / digest(key.encode("ascii")))
            if bundle.read_regular(run / "input.bundle.json", bundle.MAX_BUNDLE) != raw:
                raise ValueError("worker package differs")
            names = {"spec.md", "settings.csv", "protected.txt"}
            if manifest["prompt"] != "job/spec.md" or set(approved) != {f"job/{name}" for name in names}:
                raise ValueError("unexpected probe inputs")

            stage = "saved supervisor outcome"
            token = self._local_token(key)
            outcome = {"key": key, "pin": pin, "code": 0, "evidence": evidence}
            tag = hmac.digest(token.encode("ascii"), encode(outcome), "sha256").hex()
            saved = bundle.read_regular(self._claim_file(key, ".outcome"), 96 * 1024)
            if not hmac.compare_digest(saved, encode({"outcome": outcome, "tag": tag})):
                raise ValueError("ledger evidence and supervisor outcome differ")

            stage = "original worker receipt"
            receipt = _check_receipt(run / "worker-receipt.json", key, pin, manifest)
            if receipt["worker_id"] != "local-probe-v1":
                raise ValueError("unexpected receipt worker")

            stage = "retained probe inputs and outputs"
            for directory, required in ((run / "input", {"job"}), (run / "input/job", names),
                                        (run / "trial", {"result.txt", "effects.log"})):
                missing = set(required)
                with os.scandir(_private_dir(directory)) as entries:
                    for entry in entries:
                        missing.remove(entry.name)
                if missing:
                    raise ValueError("missing probe files")
            outputs = _verify_outputs(run, approved)

            stage = "receipt and output evidence"
            expected = {**receipt, **outputs, "prompt_forwarding": "PASS", "outcome_source": "LOCAL_FIXED_PROCESS"}
            if any(encode(evidence[field]) != encode(value) for field, value in expected.items()):
                raise ValueError("saved evidence differs from current artifacts")
        except (KeyError, TypeError, ValueError, OSError, WorkflowError, csv.Error, RecursionError) as error:
            raise WorkflowError("MISMATCH", f"could not verify {stage} for this probe") from error
        return _view(row, new_delivery=False, artifact_check="PASS")
