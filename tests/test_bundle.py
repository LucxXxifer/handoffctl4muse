import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from threading import Event, current_thread
import unittest
from unittest.mock import patch

from handoffctl.bundle import BundleError, MAX_BUNDLE, MAX_PROMPT, freeze, materialize, read_regular, unpack, write_new
from handoffctl.ledger import LedgerError, Store
from handoffctl.probe_worker import _empty_trial
from handoffctl.workflow import Workflow, WorkflowError, _private_dir


def encode(document):
    return json.dumps(document, separators=(",", ":"), sort_keys=True).encode("ascii")


def document(prompt, contents):
    return {
        "manifest": {
            "version": 1, "prompt": prompt,
            "files": {name: {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                      for name, raw in contents.items()},
        },
        "data": {name: base64.b64encode(raw).decode("ascii") for name, raw in contents.items()},
    }


@unittest.skipUnless(os.name == "posix", "the local filesystem operations require POSIX")
class BundleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.src = self.root / "source"
        self.src.mkdir(mode=0o700)
        self.contents = {"brief.md": "保留\r\n\n".encode(), "data/sample.bin": b"\xff\x00\n", "data/empty": b""}
        for name, data in self.contents.items():
            path = self.src / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def test_freeze_is_canonical_relocatable_and_only_uses_selected_files(self):
        (self.src / "unselected").write_bytes(b"private")
        expected = document("brief.md", self.contents)
        names = ["data/sample.bin", "data/empty"]
        raw = freeze(self.src, "brief.md", names)
        self.assertEqual(raw, encode(expected))
        self.assertEqual(unpack(raw), (expected["manifest"], self.contents))
        dest = self.root / "another-root"
        materialize(raw, dest)
        self.assertEqual(freeze(dest, "brief.md", names[::-1]), raw)
        for name, data in self.contents.items():
            self.assertEqual((dest / name).read_bytes(), data)
            self.assertEqual(stat.S_IMODE((dest / name).stat().st_mode), 0o600)
        for folder in (dest, dest / "data"):
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_duplicate_json_keys_noncanonical_spellings_and_unknown_fields_are_rejected(self):
        expected = document("a", {"a": b"f"})
        raw = encode(expected)
        inputs = [raw + b"\n", raw.replace(b'"version":1', b'"version":2,"version":1'),
                  raw.replace(b'"bytes":1', b'"bytes":1,"bytes":1'),
                  raw.replace(b'"Zg=="', b'"Zh=="'), raw.replace(b'"Zg=="', b'"??=="'),
                  raw.replace(b'"prompt"', b'"pro\\u006dpt"'), raw.replace(b'"version":1', b'"version":true'),
                  raw.replace(b'"bytes":1', b'"bytes":true'), encode({**expected, "extra": 1}),
                  encode([{}]), b"[" * 4096 + b"]" * 4096, b"\xff", b"\xef\xbb\xbf" + raw]
        for index, bad in enumerate(inputs):
            with self.subTest(index=index), self.assertRaises(BundleError):
                unpack(bad)

    def test_manifest_digest_length_prompt_and_exact_contents_are_bound(self):
        for defect in ("hash", "length", "missing", "extra", "prompt", "metadata"):
            with self.subTest(defect=defect):
                obj = document("brief", {"brief": b"x"})
                info = obj["manifest"]["files"]["brief"]
                if defect == "hash":
                    info["sha256"] = "0" * 64
                elif defect == "length":
                    info["bytes"] = 2
                elif defect == "missing":
                    del obj["data"]["brief"]
                elif defect == "extra":
                    obj["data"]["extra"] = ""
                elif defect == "prompt":
                    obj["manifest"]["prompt"] = "unknown"
                else:
                    info["name"] = "ignored"
                dest = self.root / "never-created"
                with self.assertRaises(BundleError):
                    materialize(encode(obj), dest)
                self.assertFalse(dest.exists())

    def test_both_directions_reject_unsafe_or_ambiguous_logical_names(self):
        unsafe = ("", "../a", "a/./b", "a//b", "x/", "/a", "C:/a", "p\\q", "x*.md", "p q",
                  "é", "a.", "a\x00b", ".git/config", "tree/.env", "CON.txt", "folder/Lpt9.dat", "receipt.json")
        for name in unsafe:
            with self.subTest(name=name):
                with self.assertRaises(BundleError):
                    unpack(encode(document(name, {name: b""})))
                with self.assertRaises(BundleError):
                    freeze(self.src, "brief.md", [name])
        for names in (("A", "a"), ("Dir/a", "dir/b"), ("folder", "folder/file"), ("folder/file", "folder")):
            with self.subTest(names=names):
                with self.assertRaises(BundleError):
                    unpack(encode(document(names[0], dict.fromkeys(names, b""))))
                with self.assertRaises(BundleError):
                    freeze(self.src, names[0], [names[1]])
        with self.assertRaises(BundleError):
            freeze(self.src, "brief.md", ["brief.md"])

    def test_source_symlink_leaf_directory_and_root_ancestors_are_rejected(self):
        (self.src / "leaf").symlink_to(self.src / "brief.md")
        (self.src / "alias").symlink_to(self.src / "data", target_is_directory=True)
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        for source, name in ((self.src, "leaf"), (self.src, "alias/empty"), (alias / "source", "brief.md")):
            with self.subTest(name=name):
                with self.assertRaises(BundleError):
                    freeze(source, name, [])
                with self.assertRaises(BundleError):
                    read_regular(source / name, 32)
        external = self.root / "ordinary"
        external.write_bytes(b"sensitive")
        os.link(external, self.src / "hard-link")
        with self.assertRaises(BundleError):
            freeze(self.src, "hard-link", [])

    def test_nonregulars_and_input_limits_are_rejected(self):
        fifo = self.src / "pipe"
        os.mkfifo(fifo)
        for path in (fifo, self.src / "data"):
            with self.subTest(name=path.name), self.assertRaises(BundleError):
                read_regular(path, 128)
        with self.assertRaises(BundleError):
            read_regular(self.src / "brief.md", 1)
        self.assertEqual(read_regular(self.src / "data/empty", 0), b"")
        for name in ("first", "second", "third"):
            with (self.src / name).open("wb") as output:
                output.truncate(4 * 1024**2)
        with self.assertRaises(BundleError):
            freeze(self.src, "first", [])
        with self.assertRaises(BundleError):
            freeze(self.src, "brief.md", ["first", "second", "third"])
        with self.assertRaises(BundleError):
            freeze(self.src, "brief.md", [f"f{index}" for index in range(64)])
        with self.assertRaises(BundleError):
            unpack(encode(document("a", {"a": b"x" * (MAX_PROMPT + 1)})))
        with self.assertRaises(BundleError):
            unpack(b" " * (MAX_BUNDLE + 1))

    def test_full_valid_file_count_and_byte_budget_roundtrip(self):
        files = {"a": MAX_PROMPT, "binary1": 4 * 1024**2, "binary2": 4 * 1024**2, "binary3": 3 * 1024**2}
        files.update({f"empty{index}": 0 for index in range(60)})
        for name, length in files.items():
            with (self.src / name).open("wb") as stream:
                stream.truncate(length)
        raw = freeze(self.src, "a", [name for name in files if name != "a"])
        manifest, contents = unpack(raw)
        self.assertEqual(manifest["prompt"], "a")
        self.assertEqual({name: len(value) for name, value in contents.items()}, files)

    def test_publication_race_has_one_complete_winner_and_no_staging_debris(self):
        target = self.root / "out"
        def publish(data):
            try:
                write_new(target, data)
            except FileExistsError:
                return None
            return data
        candidates = [bytes([index]) * 65536 for index in range(6)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            winners = [data for data in pool.map(publish, candidates) if data is not None]
        self.assertEqual(winners, [target.read_bytes()])
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual({entry.name for entry in self.root.iterdir()}, {"source", "out"})

    def test_publish_and_materialize_preserve_existing_entries_and_symlink_targets(self):
        raw = freeze(self.src, "brief.md", [])
        existing = self.root / "existing"
        existing.mkdir()
        link = self.root / "link"
        link.symlink_to(existing, target_is_directory=True)
        for path in (existing, link):
            with self.subTest(path=path.name):
                with self.assertRaises(FileExistsError):
                    write_new(path, b"value")
                with self.assertRaises(FileExistsError):
                    materialize(raw, path)
        for action in (lambda: write_new(link / "escape", raw), lambda: materialize(raw, link / "escape")):
            with self.assertRaises(BundleError):
                action()
        self.assertEqual(list(existing.iterdir()), [])

    def test_mid_write_cleanup_leaves_only_foreign_entries(self):
        raw = freeze(self.src, "brief.md", ["data/sample.bin"])
        actual_link = os.link
        for keep_foreign in (False, True):
            dest = self.root / f"partial-{keep_foreign}"
            calls = []
            def paused(*args, **options):
                calls.append(None)
                if len(calls) == 2:
                    if keep_foreign:
                        (dest / "foreign").write_bytes(b"preserve")
                    raise OSError("simulated storage failure")
                return actual_link(*args, **options)
            with self.subTest(keep_foreign=keep_foreign), patch("handoffctl.bundle.os.link", side_effect=paused):
                with self.assertRaises(OSError):
                    materialize(raw, dest)
                if keep_foreign:
                    self.assertEqual([item.name for item in dest.iterdir()], ["foreign"])
                    self.assertEqual((dest / "foreign").read_bytes(), b"preserve")
                else:
                    self.assertFalse(dest.exists())


@unittest.skipUnless(os.name == "posix", "POSIX directory permissions and fsync")
class StateDirectoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state = self.root / "workspace" / "state"
        self.state.parent.mkdir(mode=0o700)
        self.flow = Workflow(self.state)

    def package(self):
        source = Path(__file__).resolve().parents[1] / "examples" / "pilot"
        raw = freeze(source, "job/spec.md", ["job/protected.txt", "job/settings.csv"])
        package = self.root / "job.json"
        write_new(package, raw)
        return package, hashlib.sha256(raw).hexdigest(), raw

    def submit(self):
        package, pin, _ = self.package()
        return self.flow.submit("sample", package, pin, "probe")

    def test_visible_bundle_from_concurrent_publisher_is_synced_before_submit(self):
        package, pin, raw = self.package()
        cache = self.state / "bundles" / pin
        linked, resume = Event(), Event()
        reuser = current_thread()
        real_link, real_open, real_fsync, real_submit = os.link, os.open, os.fsync, Store.submit
        opened, barriers, entries = [], [], {}

        def link(source, target, **options):
            real_link(source, target, **options)
            if target == pin and current_thread() is not reuser:
                linked.set()
                self.assertTrue(resume.wait(timeout=10), "cache publisher was not released")

        def open_entry(path, flags, *args, **options):
            descriptor = real_open(path, flags, *args, **options)
            if path == pin and current_thread() is reuser:
                opened.append((descriptor, flags & os.O_NOFOLLOW))
            return descriptor

        def sync(descriptor):
            real_fsync(descriptor)
            if current_thread() is reuser:
                info = os.fstat(descriptor)
                for name, expected in entries.items():
                    if os.path.samestat(info, expected):
                        barriers.append(name)
                        if name == "file":
                            self.assertEqual(opened, [(descriptor, os.O_NOFOLLOW)])
                            self.assertEqual(os.pread(descriptor, len(raw) + 1, 0), raw)

        def submit(store, key, manifest):
            if key == "second":
                self.assertEqual(barriers, ["file", "bundles", "state", "parent"])
                self.assertEqual(len(opened), 1)
            return real_submit(store, key, manifest)

        with (patch.object(os, "link", link), patch.object(os, "open", open_entry),
              patch.object(os, "fsync", sync), patch.object(Store, "submit", submit),
              ThreadPoolExecutor(max_workers=1) as pool):
            first = pool.submit(self.flow.submit, "first", package, pin, "probe")
            try:
                self.assertTrue(linked.wait(timeout=10), "cache publisher did not link its output")
                entries.update(file=cache.stat(), bundles=cache.parent.stat(), state=self.state.stat(),
                               parent=self.state.parent.stat())
                self.assertEqual(entries["file"].st_nlink, 2)
                second = self.flow.submit("second", package, pin, "probe")
                self.assertTrue(second["created"])
            finally:
                resume.set()
            self.assertTrue(first.result(timeout=10)["created"])
        self.assertTrue(os.path.samestat(entries["file"], cache.stat()))
        self.assertEqual(cache.read_bytes(), raw)
        self.assertEqual(self.flow.submit("second", package, pin, "probe"), dict(second, created=False))

    def test_cache_sync_failure_prevents_a_new_row(self):
        package, pin, raw = self.package()
        real_fsync = os.fsync
        for reused in (False, True):
            for barrier in ("file", "bundles", "state", "parent"):
                with self.subTest(reused=reused, barrier=barrier):
                    flow = Workflow(self.state.parent / f"{reused}-{barrier}")
                    bundles = flow.state / "bundles"
                    flow.state.mkdir(mode=0o700)
                    bundles.mkdir(mode=0o700)
                    cache = bundles / pin
                    if reused:
                        prior = flow.submit("original", package, pin, "probe")
                        cached_inode = cache.stat()

                    def sync(descriptor):
                        paths = {"file": [cache] if reused else bundles.glob(".handoff-tmp-*"),
                                 "bundles": [bundles], "state": [flow.state], "parent": [flow.state.parent]}
                        if not ledger_submit.called and any(os.path.samestat(os.fstat(descriptor), path.stat())
                                                            for path in paths[barrier]):
                            raise OSError("synthetic cache barrier failure")
                        real_fsync(descriptor)

                    with (patch.object(os, "fsync", sync),
                          patch.object(flow.store, "submit", wraps=flow.store.submit) as ledger_submit):
                        with self.assertRaisesRegex(OSError, "synthetic cache barrier failure"):
                            flow.submit("new", package, pin, "probe")
                        ledger_submit.assert_not_called()
                    with self.assertRaises(LedgerError) as caught:
                        Store(flow.store.path).lookup("new")
                    self.assertEqual(caught.exception.code, "NOT_FOUND")
                    if reused:
                        self.assertTrue(os.path.samestat(cached_inode, cache.stat()))
                        self.assertEqual(cache.read_bytes(), raw)
                        self.assertEqual(dict(flow.status("original"), created=True), prior)

    def test_mismatched_existing_cache_is_left_untouched(self):
        package, pin, _ = self.package()
        self.state.mkdir(mode=0o700)
        cache = self.state / "bundles" / pin
        cache.parent.mkdir(mode=0o700)
        wrong = b"different synthetic input"
        write_new(cache, wrong)
        before = cache.stat()
        with self.assertRaises(WorkflowError) as caught:
            self.flow.submit("sample", package, pin, "probe")
        self.assertEqual(caught.exception.code, "MISMATCH")
        self.assertTrue(os.path.samestat(before, cache.stat()))
        self.assertEqual(cache.read_bytes(), wrong)
        self.assertFalse(self.flow.store.path.exists())

    @unittest.skipUnless(sys.platform == "linux", "Linux setgid inheritance")
    def test_first_submit_and_probe_preserve_inherited_setgid(self):
        self.state.parent.chmod(0o2700)
        witness = self.state.parent / "inheritance"
        witness.mkdir(mode=0o700)
        if stat.S_IMODE(witness.stat().st_mode) != 0o2700:
            self.skipTest("this filesystem does not inherit the setgid directory bit")
        self.assertTrue(self.submit()["created"])
        self.assertEqual(self.flow.probe("sample", 0, 5)["state"], "SUCCEEDED")
        run = self.state / "runs" / hashlib.sha256(b"sample").hexdigest()
        for path in (self.state.parent, self.state, self.state / "bundles", self.state / "claims",
                     run.parent, run, run / "trial"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o2700, path.name)
        self.assertEqual((run / "trial/effects.log").read_bytes(), b"applied\n")

    def test_private_state_rejects_nonowners_links_and_other_mode_bits(self):
        self.state.mkdir(mode=0o700)
        self.assertEqual(_private_dir(self.state), self.state)
        with patch("handoffctl.workflow.os.geteuid", return_value=os.geteuid() + 1):
            with self.assertRaises(WorkflowError):
                _private_dir(self.state)
        link = self.root / "alias"
        link.symlink_to(self.state, target_is_directory=True)
        for candidate in (link, link / "nested"):
            with self.assertRaises(OSError):
                _private_dir(candidate, create=True)
        self.assertFalse((self.state / "nested").exists())
        for mode in (0o750, 0o701, 0o2710, 0o1700, 0o4700, 0o6700):
            with self.subTest(mode=oct(mode)):
                self.state.chmod(mode)
                actual_mode = stat.S_IMODE(self.state.stat().st_mode)
                self.assertNotIn(actual_mode, (0o700, 0o2700))
                with self.assertRaises(WorkflowError):
                    _private_dir(self.state, create=True)
                self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), actual_mode)

    def test_probe_stops_at_run_parent_sync_failure_before_starting_work(self):
        self.submit()
        runs = self.state / "runs"
        runs.mkdir(mode=0o700)
        run = runs / hashlib.sha256(b"sample").hexdigest()
        original_fsync = os.fsync
        runs_info = runs.stat()

        def fail_at_run_entry(descriptor):
            if os.path.samestat(os.fstat(descriptor), runs_info) and run.exists():
                raise OSError("simulated run parent sync failure")
            original_fsync(descriptor)

        with patch("os.fsync", side_effect=fail_at_run_entry):
            with self.assertRaisesRegex(OSError, "run parent sync failure"):
                self.flow.probe("sample", 0, 5)
        self.assertEqual(list(run.iterdir()), [])
        self.assertEqual(self.flow.status("sample")["state"], "CLAIMED")
        self.assertFalse(self.flow.probe("sample", 0, 5)["new_delivery"])

    def test_preexisting_run_is_never_adopted(self):
        self.submit()
        runs = self.state / "runs"
        runs.mkdir(mode=0o700)
        run = runs / hashlib.sha256(b"sample").hexdigest()
        run.mkdir(mode=0o700)
        (run / "original").write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            self.flow.probe("sample", 0, 5)
        self.assertEqual([path.name for path in run.iterdir()], ["original"])
        self.assertEqual((run / "original").read_bytes(), b"keep")

    def test_new_trial_syncs_its_parent_and_rechecks_existing_permissions(self):
        trial = self.root / "trial"
        original_fsync = os.fsync
        parent_info = trial.parent.stat()

        def fail_at_trial_entry(descriptor):
            if os.path.samestat(os.fstat(descriptor), parent_info) and trial.exists():
                raise OSError("simulated trial parent sync failure")
            original_fsync(descriptor)

        with patch("os.fsync", side_effect=fail_at_trial_entry):
            with self.assertRaisesRegex(OSError, "trial parent sync failure"):
                _empty_trial(trial)
        self.assertEqual(list(trial.iterdir()), [])
        _empty_trial(trial)
        trial.chmod(0o710)
        with self.assertRaises(WorkflowError):
            _empty_trial(trial)
        self.assertEqual(stat.S_IMODE(trial.stat().st_mode), 0o710)
