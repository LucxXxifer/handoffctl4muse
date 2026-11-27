from contextlib import redirect_stdout
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
import unicodedata
from unittest.mock import patch

from handoffctl import checkpoint
from handoffctl.bundle import freeze
from handoffctl.checkpoint import CheckpointError, create_checkpoint
from handoffctl.cli import main


SOURCE = Path(__file__).resolve().parents[1] / "src"
PROMPT = "唔好改原檔。\r\nCafe\u0301 😀\r\n \t\r\n".encode("utf-8")
PROMPT_NAME = "job/spec.md"
ATTACHMENTS = ["job/z.bin", "job/a.txt"]
TARGET = "codex-cli"


class ChannelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state = self.root / "state"
        self.source = self.root / "source"
        self.source.joinpath("job").mkdir(parents=True)
        self.source.joinpath(PROMPT_NAME).write_bytes(PROMPT)
        self.source.joinpath(ATTACHMENTS[0]).write_bytes(b"\x00\xff\r\n")
        self.source.joinpath(ATTACHMENTS[1]).write_bytes(b"retry=17\n")
        self.bundle = self.root / "input.bundle"
        raw = freeze(self.source, PROMPT_NAME, ATTACHMENTS)
        self.bundle.write_bytes(raw)
        self.pin = hashlib.sha256(raw).hexdigest()
        self.dest = self.root / "receiver"
        self.delivery = self.root / "delivery.json"
        self.transcript = self.root / "export.json"
        self.receipt = self.root / "receipt.json"
        self.received_prompt = self.root / "received-prompt.bin"

    def args(self, *args, with_state=True):
        state_args = ["--state", str(self.state)] if with_state else []
        return [sys.executable, "-B", "-m", "handoffctl", *state_args, *map(str, args)]

    def env(self):
        return {**os.environ, "PYTHONPATH": str(SOURCE)}

    def cli(self, *args, rc=0, with_state=True):
        process = subprocess.run(self.args(*args, with_state=with_state), cwd=self.root, capture_output=True, timeout=12,
                                 env=self.env())
        self.assertEqual(process.returncode, rc, (process.stdout, process.stderr))
        self.assertEqual(process.stderr, b"")
        return json.loads(process.stdout)

    def submit_args(self, key="TASK", *, target=TARGET, attachments=ATTACHMENTS, path=None, pin=None,
                    adapter="files"):
        flags = ["submit", key, "--bundle", path or self.bundle, "--sha256", pin or self.pin,
                 "--adapter", adapter]
        if target is not None:
            flags.extend(("--target", target))
        if attachments is not None:
            flags.extend(("--attachments", *attachments))
        return flags

    def envelope(self, key="TASK", **changes):
        return {"key": key, "target": TARGET, "bundle_sha256": self.pin, "attachments": ATTACHMENTS, **changes}

    def register(self):
        result = self.cli(*self.submit_args())
        self.delivery.write_text(json.dumps(self.envelope()), encoding="utf-8")
        return result

    def checkout_args(self, *, key="TASK", target=TARGET, dest=None, path=None):
        return ["channel", "checkout", key, "--target", target, "--delivery", self.delivery,
                "--bundle", path or self.bundle, "--out", dest or self.dest]

    def capture(self, *, key="TASK", text=PROMPT.decode(), worker="worker-01"):
        identity = self.envelope(key)
        del identity["attachments"]
        return {**identity, "version": 1, "complete": True, "worker_id": worker, "session_id": "session-01",
                "turns": [{"turn_id": "turn-01", "messages": [{"role": "user", "attachments": [],
                                                              "content": [{"type": "text", "text": text}]}]}]}

    def write_capture(self, capture=None):
        self.transcript.write_text(json.dumps(capture or self.capture(), ensure_ascii=True), encoding="utf-8")

    def received_args(self, *, key="TASK", root=None, path=None, delivery=None):
        return [key, "--target", TARGET, "--delivery", delivery or self.delivery,
                "--bundle", path or self.bundle, "--input-root", root or self.dest]

    def input_ids(self, *, worker="worker-01", session="session-01", turn="turn-01", transcript=None):
        return ["--worker-id", worker, "--session-id", session, "--turn-id", turn,
                "--transcript", transcript or self.transcript]

    def set_up_receipt(self):
        self.register()
        self.cli(*self.checkout_args())
        self.write_capture()
        return self.cli("channel", "verify", *self.received_args(), "--stage", "attest", *self.input_ids(),
                        "--receipt-out", self.receipt, "--prompt-out", self.received_prompt)

    def race(self, left, right, *, with_state=True):
        with (subprocess.Popen(self.args(*left, with_state=with_state), cwd=self.root, env=self.env(),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE) as first,
              subprocess.Popen(self.args(*right, with_state=with_state), cwd=self.root, env=self.env(),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE) as second):
            results = []
            for process in (first, second):
                out, err = process.communicate(timeout=12)
                self.assertEqual(err, b"")
                results.append((process.returncode, json.loads(out)))
        return results

    def assert_state(self, state, claim_count):
        result = self.cli("status", "TASK")
        self.assertEqual((result["state"], result["claim_count"]), (state, claim_count))

    def receive_args(self, *, key="TASK", target=TARGET, pin=None, delivery=None, path=None, run=None):
        return ["channel", "receive", key, "--target", target, "--expected-envelope-sha256",
                pin if pin is not None else hashlib.sha256(self.delivery.read_bytes()).hexdigest(),
                "--delivery", delivery or self.delivery, "--bundle", path or self.bundle, "--run", run or self.dest]

    def assert_receive_tree(self, names):
        input_root = self.dest / "input"
        self.assertEqual(list(self.dest.iterdir()), [input_root])
        self.assertEqual({path.relative_to(input_root).as_posix() for path in input_root.rglob("*") if path.is_file()},
                         set(names))
        for name in names:
            path = input_root / name
            self.assertEqual(path.read_bytes(), (self.source / name).read_bytes())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        for path in (self.dest, input_root):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)

    def test_receive_prepares_exact_tree_and_scoped_json_without_state(self):
        raw_delivery = json.dumps(self.envelope(), indent=2).encode("utf-8") + b"\r\n"
        self.delivery.write_bytes(raw_delivery)
        encoded = io.StringIO()
        with (patch("handoffctl.cli.Path.home", side_effect=AssertionError("home is not needed")),
              patch("handoffctl.cli.Workflow", side_effect=AssertionError("ledger is not needed")),
              patch.dict(os.environ, {"HANDOFFCTL_STATE": ""}, clear=True), redirect_stdout(encoded)):
            self.assertEqual(main(list(map(str, self.receive_args()))), 0)
        self.assertEqual(json.loads(encoded.getvalue()), {
            "status": "INPUT_PREPARED", "scope": "RECEIVER_INPUT_TREE_ONLY", "key": "TASK", "target": TARGET,
            "envelope_sha256": hashlib.sha256(raw_delivery).hexdigest(), "bundle_sha256": self.pin,
            "attachments": ATTACHMENTS, "files": 3, "prompt": PROMPT_NAME, "prompt_bytes": len(PROMPT),
            "prompt_sha256": hashlib.sha256(PROMPT).hexdigest(),
        })
        self.assert_receive_tree([PROMPT_NAME, *ATTACHMENTS])
        self.assertFalse(self.state.exists())

    def test_receive_rejects_unpinned_envelope_including_reordered_attachments(self):
        approved = json.dumps(self.envelope()).encode()
        pin = hashlib.sha256(approved).hexdigest()
        for received in (approved + b"\n", json.dumps(self.envelope(attachments=ATTACHMENTS[::-1])).encode()):
            with self.subTest(received=received):
                self.delivery.write_bytes(received)
                result = self.cli(*self.receive_args(pin=pin), rc=3, with_state=False)
                self.assertEqual(result["error"], "MISMATCH")
                self.assertFalse(self.dest.exists())

    def test_receive_rejects_wrong_identity_and_malformed_independent_approval(self):
        self.delivery.write_bytes(json.dumps(self.envelope()).encode())
        for changed, code, error in (({"key": "OTHER"}, 3, "CONFLICT"),
                                     ({"target": "different-agent"}, 3, "CONFLICT"),
                                     ({"key": "../TASK"}, 2, "INVALID"),
                                     ({"target": "../receiver"}, 2, "INVALID"),
                                     ({"pin": "0" * 63}, 2, "INVALID")):
            with self.subTest(changed=changed):
                self.assertEqual(self.cli(*self.receive_args(**changed), rc=code, with_state=False)["error"], error)
                self.assertFalse(self.dest.exists())

    def test_receive_rejects_malformed_envelope_or_inexact_attachment_list_even_with_matching_hash(self):
        required = self.envelope()
        del required["attachments"]
        invalid = [b"[]", b"\xff", b'{"partial":', b'{"attachments":NaN}',
                   b'{"key": "TASK",' + json.dumps(self.envelope()).encode()[1:]]
        invalid += [json.dumps(envelope).encode() for envelope in (
            required, self.envelope(extra="unexpected"), self.envelope(attachments={}),
            self.envelope(attachments=[ATTACHMENTS[0], False]), self.envelope(attachments=ATTACHMENTS[:1]),
            self.envelope(attachments=ATTACHMENTS[:1] * 2), self.envelope(attachments=[*ATTACHMENTS, PROMPT_NAME]),
            self.envelope(attachments=[ATTACHMENTS[0], "../bad.txt"]),
        )]
        for received in invalid:
            with self.subTest(received=received):
                self.delivery.write_bytes(received)
                self.assertEqual(self.cli(*self.receive_args(), rc=3, with_state=False)["error"], "MISMATCH")
                self.assertFalse(self.dest.exists())

    def test_receive_rejects_corrupt_bundle_and_bad_prompt_before_creating_run(self):
        good = self.bundle.read_bytes()
        damaged = good.replace(hashlib.sha256(PROMPT).hexdigest().encode(), b"0" * 64)
        cases = [(good + b"\n", self.pin), (damaged, hashlib.sha256(damaged).hexdigest())]
        for prompt in (b"\xff", b"\xef\xbb\xbfbytes", b"\r\n\t ", b""):
            self.source.joinpath(PROMPT_NAME).write_bytes(prompt)
            raw = freeze(self.source, PROMPT_NAME, ATTACHMENTS)
            cases.append((raw, hashlib.sha256(raw).hexdigest()))
        for received, pin in cases:
            with self.subTest(bundle_sha256=pin):
                self.bundle.write_bytes(received)
                self.delivery.write_bytes(json.dumps(self.envelope(bundle_sha256=pin)).encode())
                self.assertEqual(self.cli(*self.receive_args(), rc=3, with_state=False)["error"], "MISMATCH")
                self.assertFalse(self.dest.exists())

    def test_receive_rejects_linked_sources_and_nonprivate_or_linked_run_parent(self):
        self.delivery.write_bytes(json.dumps(self.envelope()).encode())
        linked = self.root / "linked-envelope"
        linked.symlink_to(self.delivery)
        self.assertEqual(self.cli(*self.receive_args(delivery=linked), rc=3, with_state=False)["error"], "MISMATCH")
        os.link(self.bundle, self.root / "second-bundle-name")
        self.assertEqual(self.cli(*self.receive_args(), rc=3, with_state=False)["error"], "MISMATCH")
        (self.root / "second-bundle-name").unlink()
        self.assertFalse(self.dest.exists())
        parent = self.root / "parent"
        parent.mkdir(mode=0o700)
        parent.chmod(0o755)
        symlink = self.root / "linked-parent"
        symlink.symlink_to(parent)
        for run in (parent / "run", symlink / "run"):
            self.assertEqual(self.cli(*self.receive_args(run=run), rc=2, with_state=False)["error"], "INVALID")
        self.assertEqual(list(parent.iterdir()), [])

    def test_receive_races_for_one_new_run_and_never_mutates_existing_run(self):
        raw = freeze(self.source, PROMPT_NAME, [])
        self.bundle.write_bytes(raw)
        self.delivery.write_bytes(json.dumps(self.envelope(attachments=[], bundle_sha256=hashlib.sha256(raw).hexdigest()))
                                  .encode())
        args = self.receive_args()
        results = sorted(self.race(args, args, with_state=False))
        self.assertEqual([code for code, _ in results], [0, 3])
        self.assertEqual(results[0][1]["attachments"], [])
        self.assertEqual(results[1][1]["error"], "CONFLICT")
        self.assert_receive_tree([PROMPT_NAME])
        marker = self.dest / "untouched"
        marker.write_bytes(b"operator evidence")
        prompt = self.dest / "input" / PROMPT_NAME
        prompt.write_bytes(b"also preserve this change")
        self.assertEqual(self.cli(*args, rc=3, with_state=False)["error"], "CONFLICT")
        self.assertEqual((marker.read_bytes(), prompt.read_bytes()), (b"operator evidence", b"also preserve this change"))

    def test_receive_mid_write_error_has_no_success_and_requires_manual_recovery(self):
        self.delivery.write_bytes(json.dumps(self.envelope()).encode())
        args = self.receive_args()
        encoded = io.StringIO()
        with (patch("handoffctl.bundle._publish", side_effect=OSError(errno.EIO, "synthetic write failure")),
              redirect_stdout(encoded)):
            self.assertEqual(main(list(map(str, args))), 74)
        self.assertEqual(json.loads(encoded.getvalue())["error"], "IO_ERROR")
        self.assertNotIn("INPUT_PREPARED", encoded.getvalue())
        self.assertTrue(self.dest.is_dir())
        self.assertEqual(self.cli(*args, rc=3, with_state=False)["error"], "CONFLICT")

    def assert_receive_unconfirmed(self, output, error, **details):
        result = json.loads(output)
        message = result.pop("message")
        self.assertEqual(result, {"error": error, **details})
        for text in ("input preparation unconfirmed", "preserve the original run", "do not use it even if complete",
                     "do not retry or resend", "including with a new run", "give the original key to the operator"):
            self.assertIn(text, message)
        self.assertNotIn(str(self.dest), message)
        self.assertNotIn(PROMPT.decode(), message)

    def test_receive_interrupt_retains_empty_run_and_reports_unconfirmed(self):
        self.delivery.write_bytes(json.dumps(self.envelope()).encode())
        args = self.receive_args()
        encoded = io.StringIO()
        with (patch("handoffctl.bundle._materialize_at", side_effect=KeyboardInterrupt(str(self.dest))),
              redirect_stdout(encoded)):
            self.assertEqual(main(list(map(str, args))), 130)
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertEqual(self.cli(*args, rc=3, with_state=False)["error"], "CONFLICT")
        self.assert_receive_unconfirmed(encoded.getvalue(), "INTERRUPTED")

    def test_receive_final_parent_sync_failure_retains_complete_tree_but_reports_unconfirmed(self):
        self.delivery.write_bytes(json.dumps(self.envelope()).encode())
        args = self.receive_args()
        parent_info = self.root.stat()
        fsync = os.fsync

        def fail_final_sync(descriptor):
            if os.path.samestat(os.fstat(descriptor), parent_info):
                raise OSError(errno.EIO, PROMPT.decode(), str(self.dest))
            fsync(descriptor)

        encoded = io.StringIO()
        with patch("handoffctl.channel.os.fsync", side_effect=fail_final_sync), redirect_stdout(encoded):
            self.assertEqual(main(list(map(str, args))), 74)
        self.assert_receive_tree([PROMPT_NAME, *ATTACHMENTS])
        self.assertEqual(self.cli(*args, rc=3, with_state=False)["error"], "CONFLICT")
        self.assert_receive_unconfirmed(encoded.getvalue(), "IO_ERROR", errno=errno.EIO)

    def test_approval_is_ordered_while_v1_bundle_is_byte_identical(self):
        reversed_bundle = freeze(self.source, PROMPT_NAME, ATTACHMENTS[::-1])
        self.assertEqual(reversed_bundle, self.bundle.read_bytes())
        result = self.register()
        self.assertTrue(result["created"])
        self.assertEqual(result["manifest"]["adapter"], "channel-files")
        self.assertEqual(self.cli("channel", "show", "TASK"), self.envelope())
        self.assertFalse(self.cli(*self.submit_args())["created"])
        path = self.root / "another-valid.bundle"
        path.write_bytes(freeze(self.source, ATTACHMENTS[1], [PROMPT_NAME, ATTACHMENTS[0]]))
        for args in (self.submit_args(target="another-agent"), self.submit_args(attachments=ATTACHMENTS[::-1]),
                     self.submit_args(target=None, attachments=None),
                     self.submit_args(path=path, pin=hashlib.sha256(path.read_bytes()).hexdigest(),
                                      attachments=[PROMPT_NAME, ATTACHMENTS[0]])):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args, rc=3)["error"], "CONFLICT")
        self.assertEqual(self.cli("channel", "show", "TASK"), self.envelope())
        self.assert_state("QUEUED", 0)

    def test_routed_submit_requires_both_target_and_complete_unique_attachment_list(self):
        for args in (self.submit_args(target=None), self.submit_args(attachments=None),
                     self.submit_args(attachments=[]), self.submit_args(attachments=ATTACHMENTS[:1]),
                     self.submit_args(attachments=[*ATTACHMENTS, PROMPT_NAME]),
                     self.submit_args(attachments=[ATTACHMENTS[0]] * 2),
                     self.submit_args(attachments=["../z.bin", ATTACHMENTS[1]]),
                     self.submit_args(target="../wrong"), self.submit_args(adapter="probe")):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args, rc=2)["error"], "INVALID")
        self.assertFalse(self.state.exists())
        prompt_only = self.root / "prompt-only.bundle"
        prompt_only.write_bytes(freeze(self.source, PROMPT_NAME, []))
        pin = hashlib.sha256(prompt_only.read_bytes()).hexdigest()
        result = self.cli(*self.submit_args(path=prompt_only, pin=pin, attachments=[]))
        self.assertEqual(result["manifest"]["attachments"], [])
        self.assertEqual(self.cli("channel", "show", "TASK"), self.envelope(attachments=[], bundle_sha256=pin))

    def test_concurrent_submits_cannot_replace_the_winning_target(self):
        results = self.race(self.submit_args(), self.submit_args(target="another-agent"))
        self.assertEqual(sorted(code for code, _ in results), [0, 3])
        winner = next(result for code, result in results if code == 0)
        self.assertTrue(winner["created"])
        self.assertEqual(self.cli("channel", "show", "TASK")["target"], winner["manifest"]["target"])
        self.assert_state("QUEUED", 0)

    def test_checkout_checks_endpoint_received_metadata_and_raw_bundle_before_claim(self):
        self.register()
        self.assertEqual(self.cli("checkout", "TASK", "--out", self.dest, rc=3)["error"], "CONFLICT")
        self.assertEqual(self.cli(*self.checkout_args(target="another-agent"), rc=3)["error"], "CONFLICT")
        for changed, expected in (({"target": "another-agent"}, "CONFLICT"),
                                  ({"key": "OTHER"}, "CONFLICT"),
                                  ({"bundle_sha256": "0" * 64}, "MISMATCH"),
                                  ({"attachments": ATTACHMENTS[::-1]}, "MISMATCH"),
                                  ({"attachments": ATTACHMENTS[:1]}, "MISMATCH")):
            with self.subTest(changed=changed):
                self.delivery.write_text(json.dumps(self.envelope(**changed)), encoding="utf-8")
                self.assertEqual(self.cli(*self.checkout_args(), rc=3)["error"], expected)
        envelope = self.envelope()
        del envelope["attachments"]
        self.delivery.write_text(json.dumps(envelope), encoding="utf-8")
        self.assertEqual(self.cli(*self.checkout_args(), rc=3)["error"], "UNKNOWN")
        self.delivery.write_text(json.dumps(self.envelope()), encoding="utf-8")
        changed_bundle = self.root / "changed.bundle"
        changed_bundle.write_bytes(self.bundle.read_bytes() + b"\n")
        self.assertEqual(self.cli(*self.checkout_args(path=changed_bundle), rc=3)["error"], "MISMATCH")
        self.assert_state("QUEUED", 0)
        self.assertFalse(self.dest.exists())
        self.assertFalse((self.state / "claims").exists())

    def test_concurrent_checkout_and_fresh_process_replay_claim_once(self):
        self.register()
        other_parent = self.root / "other-parent"
        other_parent.mkdir(mode=0o700)
        other = other_parent / "other-receiver"
        later = self.root / "later-receiver"
        results = self.race(self.checkout_args(), self.checkout_args(dest=other))
        self.assertEqual(sorted(code for code, _ in results), [0, 3])
        self.assertEqual(sorted(result["new_delivery"] for _, result in results), [False, True])
        self.assertEqual(sum(path.is_dir() for path in (self.dest, other)), 1)
        self.assertFalse(self.cli(*self.submit_args())["created"])
        result = self.cli(*self.checkout_args(dest=later), rc=3)
        self.assertEqual((result["error"], result["new_delivery"], result["claim_count"]), ("CONFLICT", False, 1))
        self.assertFalse(later.exists())
        self.assert_state("CLAIMED", 1)

    def test_exact_received_tree_and_scope_labelled_complete_text(self):
        attested = self.set_up_receipt()
        preflight = self.cli("channel", "verify", *self.received_args())
        self.assertEqual((preflight["status"], preflight["scope"]), ("PREFLIGHT_VERIFIED", "RECEIVED_FILES_ONLY"))
        self.assertEqual((attested["status"], attested["scope"], attested["input_source"], attested["user_messages"]),
                         ("INPUT_ATTESTED", "PROVIDED_INPUT_EXPORT", "OBSERVER_SUPPLIED", 1))
        self.assertEqual(attested["attachment_order_scope"], "RECEIVED_DELIVERY_ENVELOPE")
        self.assertEqual(attested["delivery_sha256"], hashlib.sha256(self.delivery.read_bytes()).hexdigest())
        self.assertEqual(attested["transcript_sha256"], hashlib.sha256(self.transcript.read_bytes()).hexdigest())
        self.assertEqual(attested["prompt_sha256"], hashlib.sha256(PROMPT).hexdigest())
        self.assertEqual(self.received_prompt.read_bytes(), PROMPT)
        receipt = json.loads(self.receipt.read_bytes())
        self.assertEqual(set(receipt), {"version", "key", "bundle_sha256", "worker_id", "observed_at",
                                        "received_prompt", "files"})
        self.assertEqual((receipt["version"], receipt["key"], receipt["worker_id"]), (1, "TASK", "worker-01"))
        self.assertEqual(set(receipt["files"]), {PROMPT_NAME, *ATTACHMENTS})
        self.assert_state("CLAIMED", 1)

    def test_file_tree_rejects_additions_missing_changes_and_links(self):
        self.register()
        self.cli(*self.checkout_args())
        preflight = ["channel", "verify", *self.received_args()]
        extra = self.dest / "extra-directory"
        extra.mkdir()
        self.assertEqual(self.cli(*preflight, rc=3)["error"], "MISMATCH")
        extra.rmdir()
        added = self.dest / "job/extra.txt"
        added.write_bytes(b"extra")
        self.assertEqual(self.cli(*preflight, rc=3)["error"], "MISMATCH")
        added.unlink()
        target = self.dest / ATTACHMENTS[0]
        original = target.read_bytes()
        target.write_bytes(b"different")
        self.assertEqual(self.cli(*preflight, rc=3)["error"], "MISMATCH")
        target.unlink()
        self.assertEqual(self.cli(*preflight, rc=3)["error"], "MISMATCH")
        target.symlink_to(self.source / ATTACHMENTS[0])
        self.assertEqual(self.cli(*preflight, rc=3)["error"], "MISMATCH")
        target.unlink()
        os.link(self.source / ATTACHMENTS[0], target)
        self.assertEqual(self.cli(*preflight, rc=3)["error"], "MISMATCH")
        target.unlink()
        target.write_bytes(original)
        self.assertEqual(self.cli(*preflight)["files"], 3)
        self.assertEqual(self.cli("channel", "verify", *self.received_args(root=self.root / "absent"), rc=3)["error"],
                         "UNKNOWN")

    def test_transcript_rejects_changed_bytes_wrong_identity_or_extra_input(self):
        self.register()
        self.cli(*self.checkout_args())
        attest = ["channel", "verify", *self.received_args(), "--stage", "attest", *self.input_ids(),
                  "--receipt-out", self.receipt]
        for text in (PROMPT.decode().replace("\r\n", "\n"), unicodedata.normalize("NFC", PROMPT.decode()),
                     "prefix\n" + PROMPT.decode(), "\ud800"):
            self.write_capture(self.capture(text=text))
            self.assertEqual(self.cli(*attest, rc=3)["error"], "MISMATCH")
        for field, value, expected in (("worker_id", "worker-02", "MISMATCH"),
                                       ("session_id", "other-session", "MISMATCH"), ("key", "OTHER", "CONFLICT"),
                                       ("target", "another-agent", "CONFLICT"), ("bundle_sha256", "0" * 64, "MISMATCH"),
                                       ("complete", False, "UNKNOWN"), ("version", True, "MISMATCH")):
            self.write_capture({**self.capture(), field: value})
            self.assertEqual(self.cli(*attest, rc=3)["error"], expected)
        for target, key, extra in (("turns", "turns", {"turn_id": "other-turn", "messages": []}),
                                   ("turn", "messages", {"role": "user"}),
                                   ("message", "content", {"type": "text", "text": "extra"}),
                                   ("message", "attachments", "job/a.txt")):
            capture = self.capture()
            turn = capture["turns"][0]
            {"turns": capture, "turn": turn, "message": turn["messages"][0]}[target][key].append(extra)
            self.write_capture(capture)
            self.assertEqual(self.cli(*attest, rc=3)["error"], "MISMATCH")
        capture = self.capture()
        capture["turns"][0]["turn_id"] = "other-turn"
        self.write_capture(capture)
        self.assertEqual(self.cli(*attest, rc=3)["error"], "MISMATCH")
        self.assertFalse(self.receipt.exists())
        self.assert_state("CLAIMED", 1)

    def test_content_without_text_distinguishes_nontext_from_missing_evidence(self):
        self.register()
        self.cli(*self.checkout_args())
        attest = ["channel", "verify", *self.received_args(), "--stage", "attest", *self.input_ids(),
                  "--receipt-out", self.receipt]
        for content_type, expected in (("image", "MISMATCH"), ("text", "UNKNOWN")):
            with self.subTest(content_type=content_type):
                capture = self.capture()
                capture["turns"][0]["messages"][0]["content"] = [{"type": content_type}]
                self.write_capture(capture)
                self.assertEqual(self.cli(*attest, rc=3)["error"], expected)
        self.assertFalse(self.receipt.exists())
        self.assert_state("CLAIMED", 1)

    def test_missing_or_unreadable_evidence_is_unknown_and_duplicate_keys_reject(self):
        self.register()
        self.cli(*self.checkout_args())
        base = ["channel", "verify", *self.received_args(), "--stage", "attest"]
        self.assertEqual(self.cli(*base, rc=3)["error"], "UNKNOWN")
        attest = [*base, *self.input_ids(), "--receipt-out", self.receipt]
        self.assertEqual(self.cli(*attest, rc=3)["error"], "UNKNOWN")
        for raw in (b"{", b"\xff"):
            self.transcript.write_bytes(raw)
            self.assertEqual(self.cli(*attest, rc=3)["error"], "UNKNOWN")
        for field in ("turn_id", "attachments"):
            capture = self.capture()
            turn = capture["turns"][0]
            del (turn if field == "turn_id" else turn["messages"][0])[field]
            self.write_capture(capture)
            self.assertEqual(self.cli(*attest, rc=3)["error"], "UNKNOWN")
        self.transcript.write_bytes(b'{"complete":false,"complete":true}')
        self.assertEqual(self.cli(*attest, rc=3)["error"], "MISMATCH")
        self.assertFalse(self.receipt.exists())
        self.assert_state("CLAIMED", 1)

    def test_legacy_finish_cannot_close_a_routed_job_with_a_valid_v1_receipt(self):
        self.register()
        self.cli(*self.checkout_args())
        self.received_prompt.write_bytes(PROMPT)
        self.cli("receipt", "TASK", "--bundle", self.bundle, "--sha256", self.pin, "--root", self.dest,
                 "--received-prompt", self.received_prompt, "--worker-id", "worker-01", "--out", self.receipt)
        result = self.cli("finish", "TASK", "--receipt", self.receipt, "--exit-code", 0, rc=3)
        self.assertEqual(result["error"], "CONFLICT")
        self.assert_state("CLAIMED", 1)

    def test_only_channel_finish_can_record_routed_operator_outcome(self):
        self.set_up_receipt()
        other_receipt = self.root / "other-receipt"
        self.cli("receipt", "TASK", "--bundle", self.bundle, "--sha256", self.pin, "--root", self.dest,
                 "--received-prompt", self.received_prompt, "--worker-id", "worker-02", "--out", other_receipt)
        close = ["channel", "finish", *self.received_args(), *self.input_ids(), "--receipt"]
        self.assertEqual(self.cli(*close, other_receipt, "--exit-code", 0, rc=3)["error"], "MISMATCH")
        input_path = self.dest / ATTACHMENTS[1]
        original = input_path.read_bytes()
        input_path.write_bytes(b"changed")
        self.assertEqual(self.cli(*close, self.receipt, "--exit-code", 0, rc=3)["error"], "MISMATCH")
        self.assert_state("CLAIMED", 1)
        input_path.write_bytes(original)
        finished = self.cli(*close, self.receipt, "--exit-code", 0)
        self.assertEqual(self.cli(*close, self.receipt, "--exit-code", 0), finished)
        evidence = finished["evidence"]
        self.assertEqual((finished["state"], evidence["outcome_source"], evidence["task_outputs"]),
                         ("SUCCEEDED", "OPERATOR_REPORTED", "NOT_TESTED"))
        self.assertEqual(evidence["channel_input"]["scope"], "PROVIDED_INPUT_EXPORT")
        self.assertEqual(evidence["channel_input"]["turn_id"], "turn-01")
        self.assertEqual(self.cli(*close, self.receipt, "--exit-code", 1, rc=3)["error"], "CONFLICT")
        self.assert_state("SUCCEEDED", 1)

    def checkpoint_request(self, key, sequence, attachments):
        self.bundle = self.root / f"{key}.input.bundle"
        self.dest = self.root / f"{key}.input"
        self.delivery = self.root / f"{key}.delivery.json"
        self.transcript = self.root / f"{key}.export.json"
        self.receipt = self.root / f"{key}.receipt.json"
        self.received_prompt = self.root / f"{key}.prompt.bin"
        raw = freeze(self.source, PROMPT_NAME, attachments)
        self.bundle.write_bytes(raw)
        self.pin = hashlib.sha256(raw).hexdigest()
        self.cli(*self.submit_args(key=key, attachments=attachments))
        self.delivery.write_text(json.dumps(self.envelope(key=key, attachments=attachments)), encoding="utf-8")
        self.cli(*self.checkout_args(key=key))
        self.write_capture(self.capture(key=key))
        common = [*self.received_args(key=key), *self.input_ids()]
        self.cli("channel", "verify", *common, "--stage", "attest", "--receipt-out", self.receipt,
                 "--prompt-out", self.received_prompt)
        with self.receipt.open("ab") as stream:
            stream.write(b"\n")
        self.cli("channel", "finish", *common, "--receipt", self.receipt, "--exit-code", 0)
        output = self.root / f"{key}.output.bundle"
        output.write_bytes(freeze(self.source, ATTACHMENTS[1], ATTACHMENTS[:1]))
        criteria = self.root / f"{key}.criteria.txt"
        criteria.write_bytes(b"Verify retry=17\n")
        evidence = self.root / f"{key}.evidence.bin"
        evidence.write_bytes(b"Operator checked the synthetic values\r\n")
        return dict(state=self.state, root=self.state / "checkpoints", chain="DEMO", sequence=sequence,
                    key=key, input_bundle=self.bundle, receipt=self.receipt, received_prompt=self.received_prompt,
                    output_bundle=output, criteria=criteria, evidence=evidence, accepted_by="owner")

    def test_two_routed_checkpoints_preserve_parent_digest_and_resume_interrupted_write(self):
        first = self.checkpoint_request("STAGE1", 1, ATTACHMENTS)
        add = ["checkpoint", "add", "DEMO", 1, "STAGE1"]
        for field in ("input_bundle", "receipt", "received_prompt", "output_bundle", "criteria", "evidence",
                      "accepted_by"):
            add.extend(("--" + field.replace("_", "-"), first[field]))
        one = self.cli(*add)
        prior = first["root"] / "DEMO/000001"
        prior_record = prior.joinpath("checkpoint.json").read_bytes()
        self.assertEqual(one["record_sha256"], hashlib.sha256(prior_record).hexdigest())
        self.assertIsNone(json.loads(prior_record)["parent_record_sha256"])
        self.assertEqual(prior.joinpath("receipt.json").read_bytes(), first["receipt"].read_bytes())
        names = {
            "handoff/previous-evidence.bin": "evidence.bin",
            "handoff/previous-output.bundle": "output.bundle",
            "handoff/previous-criteria.txt": "criteria.txt",
            "handoff/previous-checkpoint.json": "checkpoint.json",
        }
        self.source.joinpath("handoff").mkdir()
        for logical, saved in names.items():
            self.source.joinpath(logical).write_bytes(prior.joinpath(saved).read_bytes())
        ordered = [*names, *ATTACHMENTS]

        bad = self.source / "handoff/previous-checkpoint.json"
        bad.write_bytes(prior_record + b"\n")
        wrong = self.checkpoint_request("STAGE-WRONG", 2, ordered)
        with self.assertRaises(CheckpointError) as mismatch:
            create_checkpoint(**wrong)
        self.assertEqual(mismatch.exception.code, "MISMATCH")
        self.assertFalse(prior.with_name("000002").exists())
        bad.write_bytes(prior_record)
        second = self.checkpoint_request("STAGE2", 2, ordered)

        publish = checkpoint._publish_checkpoint_file

        def interrupt(parent, name, data, rename):
            if name == "receipt.json":
                raise OSError("synthetic interrupted publication")
            return publish(parent, name, data, rename)

        with patch.object(checkpoint, "_publish_checkpoint_file", side_effect=interrupt):
            with self.assertRaises(CheckpointError) as interrupted:
                create_checkpoint(**second)
        self.assertEqual(interrupted.exception.code, "IO_ERROR")
        self.assertEqual(self.cli("checkpoint", "verify", "DEMO", rc=3)["error"], "UNRESOLVED")

        add = ["checkpoint", "add", "DEMO", 2, "STAGE2"]
        for field in ("input_bundle", "receipt", "received_prompt", "output_bundle", "criteria", "evidence",
                      "accepted_by"):
            add.extend(("--" + field.replace("_", "-"), second[field]))
        two = self.cli(*add)
        self.assertTrue(two["created"])
        self.assertFalse(self.cli(*add)["created"])
        final = prior.with_name("000002")
        record_raw = final.joinpath("checkpoint.json").read_bytes()
        record = json.loads(record_raw)
        self.assertEqual(record["version"], 1)
        self.assertEqual(record["parent_record_sha256"], one["record_sha256"])
        self.assertEqual(record["receipt_sha256"], hashlib.sha256(second["receipt"].read_bytes()).hexdigest())
        self.assertEqual(final.joinpath("receipt.json").read_bytes(), second["receipt"].read_bytes())
        found = self.cli("checkpoint", "verify", "DEMO")
        self.assertEqual((found["status"], found["checkpoint_count"], found["last_record_sha256"]),
                         ("PASS", 2, hashlib.sha256(record_raw).hexdigest()))
        for key in ("STAGE1", "STAGE2"):
            job = self.cli("status", key)
            self.assertEqual((job["state"], job["claim_count"], job["exit_code"]), ("SUCCEEDED", 1, 0))

    def test_routed_checkpoint_requires_channel_input_bound_to_original_work(self):
        request = self.checkpoint_request("STAGE1", 1, ATTACHMENTS)
        row = self.cli("status", "STAGE1")
        proof = row["evidence"]
        original = proof["channel_input"]
        for change in (None, {"key": "other"}, {"worker_id": "other"}, {"target": "other"},
                       {"attachments": ATTACHMENTS[::-1]}, {"transcript_sha256": ""}):
            with self.subTest(change=change):
                if change is None:
                    proof.pop("channel_input", None)
                else:
                    proof["channel_input"] = {**original, **change}
                with patch.object(checkpoint.Workflow, "status", return_value=row):
                    with self.assertRaises(CheckpointError) as caught:
                        create_checkpoint(**request)
                self.assertEqual(caught.exception.code, "MISMATCH")
        self.assertFalse(request["root"].joinpath("DEMO/000001").exists())
