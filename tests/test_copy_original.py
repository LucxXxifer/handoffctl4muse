from contextlib import closing
import json
import os
from pathlib import Path
import select
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

from test_release import ROOT, release


PIN = "b870312d6cf462ab5644b28afdb27485e00a27c44f56a963b1fe52b1b7a26daf"
KEY = "synthetic-original"
FAULT_DRIVER = """\
import errno
import os
from pathlib import Path
import stat
import sys
from unittest.mock import patch

archive, fault, *command = sys.argv[1:]
sys.path.insert(0, archive)
from handoffctl import bundle
from handoffctl.cli import main
from handoffctl.workflow import Workflow

workspace = Path(command[command.index('--workspace') + 1])
target = workspace / 'recovered' / 'original.bundle'
real_read = bundle.read_regular
real_fsync = os.fsync
real_status = Workflow.status

def read(path, limit):
    if path != target:
        return real_read(path, limit)
    if fault == 'readback-missing':
        raise FileNotFoundError(errno.ENOENT, 'synthetic I/O fault', str(path))
    return b'ordinary synthetic read-back damage'

def sync(fd):
    if fault == 'hold' and not stat.S_ISDIR(os.fstat(fd).st_mode):
        print('staged', file=sys.stderr, flush=True)
        if sys.stdin.readline() != 'continue\\n':
            raise RuntimeError('test driver did not release writer')
    if fault == 'fsync-before' and not stat.S_ISDIR(os.fstat(fd).st_mode):
        assert not target.exists()
        raise OSError(errno.EIO, 'synthetic I/O fault', str(target))
    if fault == 'fsync-after' and stat.S_ISDIR(os.fstat(fd).st_mode):
        assert target.is_file()
        raise OSError(errno.EIO, 'synthetic I/O fault', str(target))
    return real_fsync(fd)

def status(workflow, key):
    row = real_status(workflow, key)
    ledger = workspace / 'state' / 'ledger.sqlite3'
    info = ledger.stat()
    os.utime(ledger, ns=(info.st_atime_ns, info.st_mtime_ns + 10**9))
    return row

if fault.startswith('readback-'):
    hook = patch.object(bundle, 'read_regular', read)
elif fault == 'ledger-change':
    hook = patch.object(Workflow, 'status', status)
else:
    hook = patch.object(os, 'fsync', sync)
with hook:
    raise SystemExit(main(command))
"""


def tree_stamp(root):
    def describe(path):
        info = path.lstat()
        return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
                info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                path.read_bytes() if stat.S_ISREG(info.st_mode) else None)

    return {path.relative_to(root): describe(path) for path in (root, *sorted(root.rglob("*")))}


class CopyOriginalTests(unittest.TestCase):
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
        self.base = Path(temp.name).resolve()
        self.workspace = self.base / "offline"
        self.state = self.workspace / "state"
        self.recovered = self.workspace / "recovered"
        self.original = self.recovered / "original.bundle"
        self.source_bundle = self.base / "approved.bundle"
        for path in (self.workspace, self.state, self.recovered):
            path.mkdir(mode=0o700)

    def command(self, *args, fault=None):
        runner = [] if fault is None else ["-c", FAULT_DRIVER]
        return [sys.executable, "-I", "-S", "-B", *runner, str(self.app),
                *([] if fault is None else [fault]), *map(str, args)]

    def cli(self, *args, rc=0, fault=None, env=None):
        proc = subprocess.run(self.command(*args, fault=fault), cwd=self.base, capture_output=True,
                              timeout=10, env=env)
        self.assertEqual(proc.returncode, rc, (proc.stdout, proc.stderr))
        self.assertEqual(proc.stderr, b"")
        return json.loads(proc.stdout)

    def register(self, adapter="files", *route):
        args = ("--state", self.state)
        packed = self.cli(*args, "pack", "--root", ROOT / "examples/pilot", "--prompt", "job/spec.md",
                          "--file", "job/settings.csv", "--file", "job/protected.txt", "--out", self.source_bundle)
        self.assertEqual(packed["bundle_sha256"], PIN)
        self.cli(*args, "submit", KEY, "--adapter", adapter, "--bundle", self.source_bundle, "--sha256", PIN, *route)

    def copy_args(self, *, key=KEY, pin=PIN, workspace=None):
        return ("copy-original", key, "--sha256", pin, "--workspace",
                self.workspace if workspace is None else workspace, "--offline-snapshot")

    def assert_original(self):
        self.assertEqual(list(self.recovered.iterdir()), [self.original])
        self.assertEqual(self.original.read_bytes(), self.source_bundle.read_bytes())
        info = self.original.lstat()
        self.assertEqual((stat.S_IMODE(info.st_mode), info.st_nlink), (0o600, 1))
        self.assertNotEqual(info.st_ino, (self.state / "bundles" / PIN).stat().st_ino)

    def assert_copy(self, state, claims):
        status_args = ("--state", self.state, "status", KEY, "--local")
        before = self.cli(*status_args)
        state_before = tree_stamp(self.state)
        absent = self.base / "ignored-state-and-home"
        found = self.cli(*self.copy_args(), env={**os.environ, "HANDOFFCTL_STATE": str(absent), "HOME": str(absent)})
        self.assertEqual(found, {"status": "INPUT_COPY_VERIFIED", "scope": "ORIGINAL_INPUT_ONLY", "key": KEY,
                                 "bundle_sha256": PIN, "bytes": 1719, "files": 3})
        self.assertEqual((before["state"], before["claim_count"]), (state, claims))
        self.assertEqual(self.cli(*status_args), before)
        self.assertEqual(tree_stamp(self.state), state_before)
        self.assertFalse(absent.exists())
        self.assert_original()

    def test_queued_original_copy_from_new_working_directory(self):
        self.register()
        self.assert_copy("QUEUED", 0)

    def test_routed_original_copy_is_also_exact_readonly_and_takes_no_claim(self):
        self.register("files", "--target", "codex-cli", "--attachments", "job/protected.txt", "job/settings.csv")
        self.assert_copy("QUEUED", 0)

    def test_claimed_original_copy_without_access_to_checkout_artifacts(self):
        self.register()
        receiver = self.base / "synthetic-receiver"
        issued = self.cli("--state", self.state, "checkout", KEY, "--out", receiver)
        self.assertEqual((issued["state"], issued["claim_count"]), ("CLAIMED", 1))
        receiver_before = tree_stamp(receiver)
        (self.state / "claims").rename(self.base / "not-in-the-snapshot")
        for path in (self.state / "ledger.sqlite3", self.state / "bundles" / PIN):
            path.chmod(0o400)
        self.assert_copy("CLAIMED", 1)
        self.assertEqual(tree_stamp(receiver), receiver_before)

    def test_requires_explicit_workspace_confirmation_and_rejects_state_flag(self):
        self.assertEqual(self.cli(*self.copy_args()[:-1], rc=2)["error"], "USAGE")
        self.assertEqual(self.cli("--state", self.state, *self.copy_args(), rc=2)["error"], "USAGE")
        self.assertEqual(list(self.recovered.iterdir()), [])

    def test_wrong_key_even_when_the_same_digest_is_present(self):
        self.register()
        self.assertEqual(self.cli(*self.copy_args(key="not-the-job"), rc=4)["error"], "NOT_FOUND")
        self.assertEqual(list(self.recovered.iterdir()), [])

    def test_wrong_pin_and_missing_cache(self):
        self.register()
        (self.state / "bundles" / PIN).unlink()
        self.assertEqual(self.cli(*self.copy_args(pin="0" * 64), rc=3)["error"], "MISMATCH")
        self.assertEqual(self.cli(*self.copy_args(), rc=4)["error"], "NOT_FOUND")
        self.assertEqual(list(self.recovered.iterdir()), [])

    def test_wrong_adapter(self):
        self.register("probe")
        self.assertEqual(self.cli(*self.copy_args(), rc=3)["error"], "MISMATCH")
        self.assertEqual(list(self.recovered.iterdir()), [])

    def test_nonempty_recovery_directory_is_left_intact(self):
        self.register()
        for path in (self.original, self.recovered / ".handoff-tmp-inert"):
            with self.subTest(name=path.name):
                path.write_bytes(b"keep the existing file")
                before = tree_stamp(self.recovered)
                self.assertEqual(self.cli(*self.copy_args(), rc=3)["error"], "CONFLICT")
                self.assertEqual(tree_stamp(self.recovered), before)
                path.unlink()

    def test_bad_workspace_or_cache_type(self):
        inert = self.base / "inert"
        inert.mkdir(mode=0o700)
        link = self.base / "link"
        link.symlink_to(inert, target_is_directory=True)
        self.assertEqual(self.cli(*self.copy_args(workspace=link / "unused"), rc=2)["error"], "INVALID")
        self.assertEqual(list(inert.iterdir()), [])
        self.recovered.chmod(0o755)
        self.assertEqual(self.cli(*self.copy_args(), rc=2)["error"], "INVALID")
        self.recovered.chmod(0o700)
        self.register()
        cache = self.state / "bundles" / PIN
        cache.unlink()
        cache.mkdir(mode=0o700)
        self.assertEqual(self.cli(*self.copy_args(), rc=2)["error"], "INVALID")
        self.assertEqual(list(self.recovered.iterdir()), [])

    def test_required_workspace_children_must_already_exist(self):
        self.recovered.rmdir()
        self.assertEqual(self.cli(*self.copy_args(), rc=2)["error"], "INVALID")
        self.assertFalse(self.recovered.exists())
        self.recovered.mkdir(mode=0o700)
        self.state.rmdir()
        self.assertEqual(self.cli(*self.copy_args(), rc=2)["error"], "INVALID")
        self.assertFalse(self.state.exists())

    def test_sqlite_sidecars_and_wal_mode_are_refused(self):
        self.register()
        ledger = self.state / "ledger.sqlite3"
        for suffix in ("-journal", "-wal", "-shm"):
            with self.subTest(suffix=suffix):
                path = ledger.with_name(ledger.name + suffix)
                path.touch(mode=0o600, exist_ok=False)
                self.assertEqual(self.cli(*self.copy_args(), rc=2)["error"], "INVALID")
                path.unlink()
        with closing(sqlite3.connect(ledger)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        self.assertEqual(self.cli(*self.copy_args(), rc=2)["error"], "INVALID")
        self.assertEqual(list(self.recovered.iterdir()), [])

    def test_changed_ledger_evidence_is_refused_before_publication(self):
        self.register()
        found = self.cli(*self.copy_args(), rc=2, fault="ledger-change")
        self.assertEqual(found["error"], "INVALID")
        self.assertEqual(list(self.recovered.iterdir()), [])

    def test_two_processes_do_not_both_publish(self):
        self.register()
        with subprocess.Popen(self.command(*self.copy_args(), fault="hold"), cwd=self.base,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as writer:
            try:
                self.assertTrue(select.select([writer.stderr], [], [], 5)[0])
                self.assertEqual(writer.stderr.readline(), b"staged\n")
                self.assertFalse(self.original.exists())
                staged = tree_stamp(self.recovered)
                self.assertEqual(len(staged), 2)
                self.assertEqual(self.cli(*self.copy_args(), rc=3)["error"], "CONFLICT")
                self.assertEqual(tree_stamp(self.recovered), staged)
                stdout, stderr = writer.communicate(b"continue\n", timeout=10)
                self.assertEqual((writer.returncode, stderr), (0, b""))
                self.assertEqual(json.loads(stdout)["status"], "INPUT_COPY_VERIFIED")
            finally:
                if writer.poll() is None:
                    writer.kill()
                    writer.communicate(timeout=5)
        self.assert_original()

    def test_write_and_readback_faults_do_not_report_verified(self):
        self.register()
        for fault, code, error, published in (("fsync-before", 74, "IO_ERROR", False),
                                               ("fsync-after", 74, "IO_ERROR", True),
                                               ("readback-missing", 74, "IO_ERROR", True),
                                               ("readback-damage", 3, "MISMATCH", True)):
            with self.subTest(fault=fault):
                found = self.cli(*self.copy_args(), rc=code, fault=fault)
                self.assertEqual(set(found), {"status", "error", "message"})
                self.assertEqual((found["status"], found["error"]), ("INPUT_COPY_UNCONFIRMED", error))
                self.assertNotIn(str(self.base), json.dumps(found))
                if published:
                    self.assert_original()
                    before = tree_stamp(self.recovered)
                    self.assertEqual(self.cli(*self.copy_args(), rc=3)["error"], "CONFLICT")
                    self.assertEqual(tree_stamp(self.recovered), before)
                    self.original.unlink()
                else:
                    self.assertEqual(list(self.recovered.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
