from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import sys
import tempfile
import unittest

from test_release import ROOT, release


KEY = "files-1"
PIN = "b870312d6cf462ab5644b28afdb27485e00a27c44f56a963b1fe52b1b7a26daf"
FAULT_DRIVER = """\
import errno
import os
from pathlib import Path
import stat
import sys
from unittest.mock import patch

archive, fault, *command = sys.argv[1:]
sys.path.insert(0, archive)
from handoffctl import bundle, checkout_delivery
from handoffctl.cli import main
from handoffctl.ledger import LedgerError, Store

target = Path(command[command.index('--out') + 1])
real_publish = bundle._publish
real_read = bundle._read_at
real_fsync = os.fsync
real_claim = Store.claim
real_verify = checkout_delivery._verify_tree
real_mount = checkout_delivery._mount
real_native = checkout_delivery._native_rename
acquired = False
state_path = Path(command[command.index('--state') + 1])

def eio():
    raise OSError(errno.EIO, 'synthetic I/O fault', str(target))

def pause():
    print(fault, file=sys.stderr, flush=True)
    if sys.stdin.readline() != 'continue\\n':
        raise RuntimeError('test controller did not release the checkout')

def publish(parent, name, data, on_link=None):
    if name == 'settings.csv' and on_link is not None:
        if fault == 'stage-write':
            eio()
        if fault == 'pause-staging':
            pause()
    if fault == 'hint-write' and name.endswith('.destination'):
        eio()
    return real_publish(parent, name, data, on_link)

def read(parent, name, limit, **kwargs):
    if name == 'settings.csv' and kwargs.get('single_link'):
        if fault == 'stage-read' and not target.exists():
            eio()
        if fault == 'published-read' and target.is_dir():
            eio()
        if fault == 'published-byte-mismatch' and target.is_dir():
            return b'ordinary synthetic readback mismatch'
    return real_read(parent, name, limit, **kwargs)

def same_dir(fd, path):
    return os.path.samestat(os.fstat(fd), path.stat())

def sync(fd):
    if fault == 'stage-sync' and stat.S_ISREG(os.fstat(fd).st_mode):
        eio()
    if fault == 'claim-directory-sync' and acquired and same_dir(fd, state_path):
        eio()
    if target.is_dir():
        if fault == 'output-sync' and same_dir(fd, target.parent):
            eio()
        if fault == 'staging-parent-sync' and not same_dir(fd, target.parent):
            eio()
    return real_fsync(fd)

def claim(store, key, **kwargs):
    global acquired
    if fault == 'must-not-stage':
        raise AssertionError('an existing job tried to take a second claim')
    if fault == 'claim-before-commit':
        raise LedgerError('STORE_ERROR', 'synthetic ledger failure ' + str(target))
    result = real_claim(store, key, **kwargs)
    acquired = result['acquired']
    if fault == 'claim-after-commit':
        raise LedgerError('STORE_ERROR', 'synthetic lost commit reply ' + str(target))
    if fault == 'pause-claimed':
        pause()
    return result

def verify(root, approved):
    real_verify(root, approved)
    if fault == 'pause-verified' and not target.exists():
        pause()

def mount(fd):
    if fault == 'different-mount' and same_dir(fd, target.parent):
        return 'synthetic other mount'
    return real_mount(fd)

def native():
    if fault == 'must-not-stage':
        raise AssertionError('an existing job entered checkout staging')
    real_rename = real_native()

    def rename(source, old, destination, new):
        if fault == 'rename-unavailable':
            raise OSError(errno.ENOTSUP, 'synthetic unavailable rename')
        if new == target.name:
            if fault == 'late-occupant':
                os.mkdir(new, mode=0o700, dir_fd=destination)
            if fault == 'publish-rename':
                eio()
        real_rename(source, old, destination, new)
        if new == target.name and fault == 'pause-published':
            pause()

    return rename

with (patch.object(bundle, '_publish', publish), patch.object(bundle, '_read_at', read),
      patch.object(os, 'fsync', sync), patch.object(Store, 'claim', claim),
      patch.object(checkout_delivery, '_verify_tree', verify), patch.object(checkout_delivery, '_mount', mount),
      patch.object(checkout_delivery, '_native_rename', native)):
    raise SystemExit(main(command))
"""


class CheckoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        out = Path(temp.name).resolve() / "artifacts"
        release.build(ROOT, out)
        cls.app = out / release.APP

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / "state"
        self.target = self.root / "delivery"
        self.second_target = self.root / "other-parent" / "other-delivery"
        self.second_target.parent.mkdir(mode=0o700)
        self.package = self.root / "approved.bundle"
        packed = self.run_cli("pack", "--root", ROOT / "examples/pilot", "--prompt", "job/spec.md",
                              "--file", "job/settings.csv", "--file", "job/protected.txt", "--out", self.package)
        self.assertEqual(packed["bundle_sha256"], PIN)
        self.register(KEY)

    def command(self, *args, fault=None):
        launcher = [str(self.app)] if fault is None else ["-c", FAULT_DRIVER, str(self.app), fault]
        return [sys.executable, "-I", "-S", "-B", *launcher, "--state", str(self.state), *map(str, args)]

    def run_cli(self, *args, rc=0, fault=None):
        process = subprocess.run(self.command(*args, fault=fault), cwd=self.root, capture_output=True, timeout=10)
        self.assertEqual((process.returncode, process.stderr), (rc, b""), process.stdout)
        return json.loads(process.stdout)

    def register(self, key):
        result = self.run_cli("submit", key, "--adapter", "files", "--bundle", self.package, "--sha256", PIN)
        self.assertEqual((result["state"], result["claim_count"]), ("QUEUED", 0))

    def status(self, key=KEY):
        return self.run_cli("status", key, "--local")

    def assert_queued(self, key=KEY):
        row = self.status(key)
        self.assertEqual((row["state"], row["claim_count"], row["local"]), ("QUEUED", 0, {}))
        self.assertIsNone(row["claimed_at"])

    def assert_claimed(self, hint, key=KEY):
        row = self.status(key)
        self.assertEqual((row["state"], row["claim_count"], row["worker_liveness"]), ("CLAIMED", 1, "UNKNOWN"))
        self.assertEqual(row["local"], {"checkout_destination": str(hint) if hint is not None else None})
        self.assertTrue(row["claimed_at"])
        self.assertTrue(all(row[name] is None for name in ("evidence", "exit_code", "finished_at")))

    def assert_no_publish(self):
        self.assertFalse(os.path.lexists(self.target))
        self.assertEqual(list((self.state / "claims").glob("*.destination")), [])

    def assert_complete(self, target):
        self.assertEqual(set(path.relative_to(target).as_posix() for path in target.rglob("*")),
                         {"job", "job/spec.md", "job/protected.txt", "job/settings.csv"})
        for name in ("spec.md", "protected.txt", "settings.csv"):
            path = target / "job" / name
            info = path.lstat()
            self.assertEqual((info.st_mode, info.st_nlink), (stat.S_IFREG | 0o600, 1))
            self.assertEqual(path.read_bytes(), (ROOT / "examples/pilot/job" / name).read_bytes())

    @contextmanager
    def paused(self, fault, *, key=KEY, target=None):
        command = self.command("checkout", key, "--out", target or self.target, fault=fault)
        with subprocess.Popen(command, cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as process:
            try:
                self.assertTrue(select.select([process.stderr], [], [], 8)[0], fault)
                self.assertEqual(process.stderr.readline(), (fault + "\n").encode())
                yield process
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=5)

    def release(self, process, rc):
        stdout, stderr = process.communicate(b"continue\n", timeout=10)
        self.assertEqual((process.returncode, stderr), (rc, b""), stdout)
        return json.loads(stdout)

    def interrupt(self, fault):
        with self.paused(fault) as process:
            process.kill()
            self.assertEqual(process.communicate(timeout=5), (b"", b""))
            self.assertEqual(process.returncode, -signal.SIGKILL)

    def test_stage_write_error_never_takes_claim(self):
        error = self.run_cli("checkout", KEY, "--out", self.target, rc=74, fault="stage-write")
        self.assertEqual(error["error"], "IO_ERROR")
        self.assert_queued()
        self.assert_no_publish()
        self.assertEqual(list(self.state.glob(".checkout-*")), [])

    def test_stage_sync_and_read_errors_never_take_claim(self):
        for fault in ("stage-sync", "stage-read"):
            with self.subTest(fault=fault):
                self.assertEqual(self.run_cli("checkout", KEY, "--out", self.target, rc=74, fault=fault)["error"],
                                 "IO_ERROR")
                self.assert_queued()
                self.assert_no_publish()
                self.assertEqual(list(self.state.glob(".checkout-*")), [])

    def test_destination_must_not_already_exist(self):
        inert = self.root / "inert"
        for kind in ("file", "empty-directory", "dangling-link"):
            with self.subTest(kind=kind):
                if kind == "file":
                    self.target.write_bytes(b"preserve this file")
                elif kind == "empty-directory":
                    self.target.mkdir(mode=0o700)
                else:
                    self.target.symlink_to(inert)
                before = self.target.lstat()
                self.assertEqual(self.run_cli("checkout", KEY, "--out", self.target, rc=3)["error"], "CONFLICT")
                after = self.target.lstat()
                self.assertEqual((before.st_ino, before.st_mode, before.st_mtime_ns),
                                 (after.st_ino, after.st_mode, after.st_mtime_ns))
                self.assert_queued()
                self.assertEqual(list(self.state.glob(".checkout-*")), [])
                if kind == "file":
                    self.assertEqual(self.target.read_bytes(), b"preserve this file")
                if kind == "empty-directory":
                    self.target.rmdir()
                else:
                    self.target.unlink()
        self.assertFalse(inert.exists())

    def test_cross_mount_and_unsupported_rename_fail_before_claim(self):
        for fault in ("different-mount", "rename-unavailable"):
            with self.subTest(fault=fault):
                self.assertEqual(self.run_cli("checkout", KEY, "--out", self.target, rc=69, fault=fault)["error"],
                                 "UNSUPPORTED")
                self.assert_queued()
                self.assert_no_publish()

    @unittest.skipUnless(sys.platform == "linux" and Path("/dev/shm").is_dir(), "requires Linux shared-memory mount")
    def test_actual_cross_filesystem_is_refused(self):
        with tempfile.TemporaryDirectory(dir="/dev/shm") as raw:
            target = Path(raw) / "delivery"
            if target.parent.stat().st_dev == self.state.stat().st_dev:
                self.skipTest("no separate filesystem available")
            self.assertEqual(self.run_cli("checkout", KEY, "--out", target, rc=69)["error"], "UNSUPPORTED")
            self.assertFalse(target.exists())
        self.assert_queued()
        self.assert_no_publish()

    def test_late_occupant_is_not_replaced(self):
        error = self.run_cli("checkout", KEY, "--out", self.target, rc=3, fault="late-occupant")
        self.assertEqual(error["error"], "CONFLICT")
        self.assertIn("unconfirmed", error["message"])
        self.assertTrue(self.target.is_dir())
        self.assertEqual(list(self.target.iterdir()), [])
        self.assert_claimed(self.target)
        attempt, = self.state.glob(".checkout-*")
        self.assert_complete(attempt / "ready")

    def test_same_key_different_outputs_only_one_claims(self):
        with self.paused("pause-verified") as slower:
            self.assert_queued()
            self.assert_no_publish()
            winner = self.run_cli("checkout", KEY, "--out", self.second_target)
            self.assertEqual((winner["state"], winner["claim_count"], winner["new_delivery"]), ("CLAIMED", 1, True))
            slower_result = self.release(slower, 3)
            self.assertEqual((slower_result["claim_count"], slower_result["new_delivery"]), (1, False))
        self.assertFalse(self.target.exists())
        self.assert_claimed(self.second_target)
        self.assert_complete(self.second_target)
        self.assertEqual(list(self.state.glob(".checkout-*")), [])

    def test_different_keys_same_output_leaves_loser_queued(self):
        other = "files-2"
        self.register(other)
        with self.paused("pause-claimed") as first:
            self.assert_claimed(None)
            self.assert_no_publish()
            busy = self.run_cli("checkout", other, "--out", self.target, rc=3)
            self.assertIn("busy", busy["message"])
            self.assert_queued(other)
            self.assert_no_publish()
            self.assertTrue(self.release(first, 0)["new_delivery"])
        self.assert_claimed(self.target)
        self.assert_complete(self.target)
        self.assert_queued(other)
        self.assertEqual(list(self.state.glob(".checkout-*")), [])

    def test_interrupt_during_partial_staging_keeps_queued(self):
        self.interrupt("pause-staging")
        self.assert_queued()
        self.assert_no_publish()
        orphan, = self.state.glob(".checkout-*")
        self.assertEqual(list((orphan / "tree/job").iterdir()), [orphan / "tree/job/protected.txt"])
        result = self.run_cli("checkout", KEY, "--out", self.target)
        self.assertTrue(result["new_delivery"])
        self.assert_complete(self.target)
        self.assertEqual(list(self.state.glob(".checkout-*")), [orphan])

    def test_interrupt_after_claim_never_publishes(self):
        self.interrupt("pause-claimed")
        self.assert_claimed(None)
        self.assert_no_publish()
        attempt, = self.state.glob(".checkout-*")
        self.assert_complete(attempt / "ready")
        self.assertFalse(self.run_cli("checkout", KEY, "--out", self.target, rc=3,
                                      fault="must-not-stage")["new_delivery"])

    def test_interrupt_after_rename_preserves_complete_tree(self):
        self.interrupt("pause-published")
        self.assert_claimed(self.target)
        self.assert_complete(self.target)
        self.assertFalse(self.run_cli("checkout", KEY, "--out", self.second_target, rc=3,
                                      fault="must-not-stage")["new_delivery"])
        self.assertFalse(self.second_target.exists())

    def test_uncertain_claim_before_commit_preserves_stage(self):
        error = self.run_cli("checkout", KEY, "--out", self.target, rc=74, fault="claim-before-commit")
        self.assertEqual(error["error"], "STORE_ERROR")
        self.assertIn("unconfirmed", error["message"])
        self.assert_queued()
        self.assert_no_publish()
        attempt, = self.state.glob(".checkout-*")
        self.assert_complete(attempt / "ready")

    def assert_late_failure(self, fault, error="IO_ERROR", *, hint, published, rc=74, key=KEY, target=None):
        target = target or self.target
        result = self.run_cli("checkout", key, "--out", target, rc=rc, fault=fault)
        self.assertEqual(set(result), {"error", "message"})
        self.assertEqual(result["error"], error)
        self.assertEqual(result["message"],
                         "checkout delivery unconfirmed; keep the original job and files, do not send or retry")
        self.assertNotIn(str(self.root), result["message"])
        self.assert_claimed(target if hint else None, key)
        if published:
            self.assert_complete(target)
        else:
            self.assertFalse(os.path.lexists(target))

    def test_commit_reply_loss_keeps_claim_without_hint_or_output(self):
        self.assert_late_failure("claim-after-commit", "STORE_ERROR", hint=False, published=False)
        attempt, = self.state.glob(".checkout-*")
        self.assert_complete(attempt / "ready")

    def test_claim_directory_sync_failure_does_not_publish(self):
        self.assert_late_failure("claim-directory-sync", hint=False, published=False)
        self.assert_no_publish()
        attempt, = self.state.glob(".checkout-*")
        self.assert_complete(attempt / "ready")
        self.assertFalse(self.run_cli("checkout", KEY, "--out", self.second_target, rc=3,
                                      fault="must-not-stage")["new_delivery"])
        self.assertFalse(self.second_target.exists())
        self.assert_claimed(None)
        self.assertEqual(list(self.state.glob(".checkout-*")), [attempt])

    def test_failed_hint_does_not_publish(self):
        self.assert_late_failure("hint-write", hint=False, published=False)

    def test_final_rename_failure_retains_hint_and_never_publishes(self):
        self.assert_late_failure("publish-rename", hint=True, published=False)
        attempt, = self.state.glob(".checkout-*")
        self.assert_complete(attempt / "ready")

    def test_sync_or_readback_failure_never_deletes_published_tree(self):
        for fault in ("output-sync", "staging-parent-sync", "published-read", "published-byte-mismatch"):
            with self.subTest(fault=fault):
                self.register(fault)
                target = self.root / fault
                mismatch = fault == "published-byte-mismatch"
                self.assert_late_failure(fault, "MISMATCH" if mismatch else "IO_ERROR", hint=True, published=True,
                                         rc=3 if mismatch else 74, key=fault, target=target)

    def test_claimed_and_terminal_checks_keep_original_exit_and_do_not_stage(self):
        self.assertTrue(self.run_cli("checkout", KEY, "--out", self.target)["new_delivery"])
        self.assert_complete(self.target)
        result = self.run_cli("checkout", KEY, "--out", self.second_target, rc=3, fault="must-not-stage")
        self.assertEqual((result["error"], result["state"], result["claim_count"], result["new_delivery"]),
                         ("CONFLICT", "CLAIMED", 1, False))
        receipt = self.root / "synthetic-receipt.json"
        self.run_cli("receipt", KEY, "--bundle", self.package, "--sha256", PIN, "--root", self.target,
                     "--received-prompt", self.target / "job/spec.md", "--worker-id", "fixture", "--out", receipt)
        self.run_cli("finish", KEY, "--receipt", receipt, "--exit-code", "7", rc=7)
        result = self.run_cli("checkout", KEY, "--out", self.second_target, rc=7, fault="must-not-stage")
        self.assertEqual((result["state"], result["claim_count"], result["new_delivery"], result["exit_code"]),
                         ("FAILED", 1, False, 7))
        self.assertFalse(self.second_target.exists())
        self.assertEqual(list(self.state.glob(".checkout-*")), [])


if __name__ == "__main__":
    unittest.main()
