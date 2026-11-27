import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from handoffctl import checkpoint
from handoffctl.bundle import freeze, unpack
from handoffctl.checkpoint import CheckpointError, create_checkpoint, verify_chain
from handoffctl.workflow import Workflow, encode, make_receipt


def descriptor(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.state = self.root / "state"
        self.source = self.root / "source"
        self.output = self.root / "output"
        self.checkpoints = self.root / "checkpoints"
        (self.source / "job").mkdir(parents=True)
        (self.source / "job/spec.md").write_bytes(b"Do not rewrite this.\r\n")
        (self.source / "job/protected.txt").write_bytes(b"keep\n")
        (self.source / "job/settings.csv").write_bytes(b"retry,17\n")
        (self.output / "result").mkdir(parents=True)
        (self.output / "result/result.txt").write_bytes(b"retry=17\n")
        (self.output / "result/artifact.bin").write_bytes(b"\x00\xffresult\n")
        self.output_bundle = self.root / "output.bundle"
        self.output_bundle.write_bytes(freeze(self.output, "result/result.txt", ["result/artifact.bin"]))
        self.flow = Workflow(self.state)

    def submit_succeeded(self, key, *, handoff=None, receipt_suffix=b""):
        files = ["job/settings.csv", "job/protected.txt"]
        if handoff:
            files.extend(handoff)
        source_bundle = self.root / f"{key}.input.bundle"
        source_bundle.write_bytes(freeze(self.source, "job/spec.md", files))
        pin = hashlib.sha256(source_bundle.read_bytes()).hexdigest()
        self.flow.submit(key, source_bundle, pin, "files")
        received = self.root / f"{key}.received"
        self.flow.checkout(key, received)
        manifest, files = unpack(source_bundle.read_bytes())
        received_prompt = self.root / f"{key}.received-prompt"
        received_prompt.write_bytes(files[manifest["prompt"]])
        receipt = make_receipt(key, pin, manifest, received, (self.source / "job/spec.md").read_bytes(),
                               f"worker-{key.lower()}")
        receipt_path = self.root / f"{key}.receipt.json"
        receipt_bytes = encode(receipt) + receipt_suffix
        receipt_path.write_bytes(receipt_bytes)
        self.flow.finish(key, receipt_path, 0)
        return source_bundle, receipt_path, received_prompt

    def add_first(self, key="TASK-1", *, chain="DEMO"):
        input_bundle, receipt, received_prompt = self.submit_succeeded(key)
        criteria = self.root / f"{key}.criteria"
        evidence = self.root / f"{key}.evidence"
        criteria.write_bytes(b"result.txt must equal retry=17\n")
        evidence.write_bytes(b"checked by operator\x00\xff")
        result = create_checkpoint(
            state=self.state, root=self.checkpoints, chain=chain, sequence=1, key=key,
            input_bundle=input_bundle, receipt=receipt, received_prompt=received_prompt,
            output_bundle=self.output_bundle,
            criteria=criteria, evidence=evidence, accepted_by="owner",
        )
        return result, input_bundle, receipt, received_prompt, criteria, evidence

    def checkpoint_request(self, key="TASK-1", *, chain="DEMO", sequence=1, accepted_by="owner", inputs=None):
        input_bundle, receipt, received_prompt = inputs or self.submit_succeeded(key)
        criteria = self.root / f"{key}.criteria"
        evidence = self.root / f"{key}.evidence"
        criteria.write_bytes(b"criteria\n")
        evidence.write_bytes(b"evidence\n")
        return dict(state=self.state, root=self.checkpoints, chain=chain, sequence=sequence, key=key,
                    input_bundle=input_bundle, receipt=receipt, received_prompt=received_prompt,
                    output_bundle=self.output_bundle, criteria=criteria, evidence=evidence, accepted_by=accepted_by)

    def assert_checkpoint_error(self, code, operation, *args, **kwargs):
        with self.assertRaises(CheckpointError) as caught:
            operation(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def build_second(self, *, chain="DEMO", key="TASK-2", parent_sequence=1, replace_parent=None, omit=()):
        prior = self.checkpoints / chain / f"{parent_sequence:06d}"
        names = {
            "handoff/previous-checkpoint.json": prior / "checkpoint.json",
            "handoff/previous-output.bundle": prior / "output.bundle",
            "handoff/previous-criteria.txt": prior / "criteria.txt",
            "handoff/previous-evidence.bin": prior / "evidence.bin",
        }
        (self.source / "handoff").mkdir(exist_ok=True)
        selected = []
        for logical, stored in names.items():
            if logical in omit:
                continue
            data = stored.read_bytes()
            if replace_parent and logical == replace_parent[0]:
                data = replace_parent[1]
            destination = self.source / logical
            destination.write_bytes(data)
            selected.append(logical)
        return self.submit_succeeded(key, handoff=selected)

    def add_second(self, key="TASK-2", *, chain="DEMO", replace_parent=None, omit=()):
        input_bundle, receipt, received_prompt = self.build_second(chain=chain, key=key,
                                                                   replace_parent=replace_parent, omit=omit)
        criteria = self.root / f"{key}.criteria"
        evidence = self.root / f"{key}.evidence"
        criteria.write_bytes(b"second-stage check\n")
        evidence.write_bytes(b"second-stage evidence\n")
        return create_checkpoint(
            state=self.state, root=self.checkpoints, chain=chain, sequence=2, key=key,
            input_bundle=input_bundle, receipt=receipt, received_prompt=received_prompt,
            output_bundle=self.output_bundle,
            criteria=criteria, evidence=evidence, accepted_by="owner",
        )

    def test_two_accepted_units_form_a_verifiable_chain(self):
        self.add_first()
        self.add_second()

        result = verify_chain(self.state, self.checkpoints, "DEMO")

        self.assertEqual((result["status"], result["checkpoint_count"]), ("PASS", 2))
        self.assertEqual(result["last_record_sha256"], hashlib.sha256(
            (self.checkpoints / "DEMO/000002/checkpoint.json").read_bytes()).hexdigest())

    def test_checkpoint_root_parent_sync_is_required_on_existing_root_retry(self):
        request = self.checkpoint_request()
        parent = self.checkpoints.parent.stat()
        original_fsync = os.fsync
        failures = 0

        def fail_parent(descriptor):
            nonlocal failures
            if os.path.samestat(os.fstat(descriptor), parent):
                failures += 1
                raise OSError(errno.EIO, "synthetic root-parent sync failure")
            return original_fsync(descriptor)

        with patch.object(checkpoint.os, "fsync", side_effect=fail_parent):
            self.assert_checkpoint_error("STORE_ERROR", create_checkpoint, **request)
            self.assertTrue(self.checkpoints.is_dir())
            self.assert_checkpoint_error("STORE_ERROR", create_checkpoint, **request)
        self.assertEqual(failures, 2)
        self.assertFalse((self.checkpoints / "DEMO/000001").exists())
        self.assertEqual(create_checkpoint(**request)["status"], "RECORDED")

    def test_complete_prefix_is_verified_before_replay_or_extension(self):
        self.add_first()
        inputs = self.build_second()
        second = self.checkpoint_request("TASK-2", sequence=2, inputs=inputs)
        create_checkpoint(**second)
        third_inputs = self.build_second(key="TASK-3", parent_sequence=2)
        third = self.checkpoint_request("TASK-3", sequence=3, inputs=third_inputs)
        status = Workflow.status

        def unreadable_first(flow, key):
            if key == "TASK-1":
                raise checkpoint.LedgerError("STORE_ERROR", "synthetic original L2 read failure")
            return status(flow, key)

        with patch.object(Workflow, "status", new=unreadable_first):
            self.assert_checkpoint_error("STORE_ERROR", create_checkpoint, **second)
            self.assert_checkpoint_error("STORE_ERROR", create_checkpoint, **third)
            self.assert_checkpoint_error("STORE_ERROR", verify_chain, self.state, self.checkpoints, "DEMO")
        self.assertFalse((self.checkpoints / "DEMO/000003").exists())

    def test_existing_chain_io_error_is_not_reported_missing(self):
        self.add_first()
        chain = (self.checkpoints / "DEMO").stat()
        listdir = os.listdir

        def fail_chain_read(folder):
            if isinstance(folder, int) and os.path.samestat(os.fstat(folder), chain):
                raise OSError(errno.EIO, "synthetic chain read failure")
            return listdir(folder)

        with patch.object(checkpoint.os, "listdir", side_effect=fail_chain_read):
            self.assert_checkpoint_error("STORE_ERROR", verify_chain, self.state, self.checkpoints, "DEMO")

    def test_readback_allows_directory_access_time_updates(self):
        self.add_first()
        chain = self.checkpoints / "DEMO"
        os.utime(chain, ns=(0, chain.stat().st_mtime_ns))
        self.assertEqual(verify_chain(self.state, self.checkpoints, "DEMO")["status"], "PASS")

    def test_legacy_empty_pending_slot_remains_unresolved(self):
        request = self.checkpoint_request()
        chain = self.checkpoints / "DEMO"
        self.checkpoints.mkdir(mode=0o700)
        chain.mkdir(mode=0o700)
        pending = chain / ".pending-000001"
        pending.mkdir(mode=0o700)
        self.assert_checkpoint_error("UNRESOLVED", create_checkpoint, **request)
        self.assert_checkpoint_error("UNRESOLVED", create_checkpoint, **{**request, "accepted_by": "other"})
        self.assertEqual(list(pending.iterdir()), [])
        self.assertFalse((chain / "000001").exists())

    def test_serialized_output_bundle_must_fit_one_next_stage_attachment(self):
        request = self.checkpoint_request()
        artifact = self.output / "result/artifact.bin"
        artifact.write_bytes(b"x" * (3 * 1024**2))
        request["output_bundle"].write_bytes(freeze(self.output, "result/result.txt", ["result/artifact.bin"]))
        self.assert_checkpoint_error("INVALID", create_checkpoint, **request)
        self.assertFalse((self.checkpoints / "DEMO/000001").exists())
        artifact.write_bytes(b"x" * (3 * 1024**2 - 1024))
        request["output_bundle"].write_bytes(freeze(self.output, "result/result.txt", ["result/artifact.bin"]))
        self.assertEqual(create_checkpoint(**request)["status"], "RECORDED")
        self.assertEqual(self.add_second()["status"], "RECORDED")
        self.assertEqual(verify_chain(self.state, self.checkpoints, "DEMO")["checkpoint_count"], 2)

    def test_setgid_private_modes_are_supported_and_enforced_on_readback(self):
        request = self.checkpoint_request()
        self.checkpoints.mkdir(mode=0o700)
        self.checkpoints.chmod(0o2700)
        self.assertEqual(create_checkpoint(**request)["status"], "RECORDED")
        for directory in (self.checkpoints, self.checkpoints / "DEMO", self.checkpoints / "DEMO/000001"):
            with self.subTest(directory=directory.name):
                directory.chmod(0o2700)
                self.assertEqual(verify_chain(self.state, self.checkpoints, "DEMO")["status"], "PASS")
                directory.chmod(0o755)
                self.assert_checkpoint_error("MISMATCH", verify_chain, self.state, self.checkpoints, "DEMO")
                directory.chmod(0o2700)

    def test_lf_terminated_receipt_pins_original_bytes(self):
        inputs = self.submit_succeeded("TASK-1", receipt_suffix=b"\n")
        request = self.checkpoint_request(inputs=inputs)
        original = request["receipt"].read_bytes()
        self.assertEqual(create_checkpoint(**request)["status"], "RECORDED")
        self.assertEqual((self.checkpoints / "DEMO/000001/receipt.json").read_bytes(), original)
        self.assertEqual(verify_chain(self.state, self.checkpoints, "DEMO")["status"], "PASS")

    def test_checkpoint_publication_uses_no_replace_payload_rename(self):
        child = """
import json, os, sys
from handoffctl import checkpoint
arguments = json.loads(sys.argv[1])
target, timing = sys.argv[2:]
rename = checkpoint._native_rename()
def hooked_factory():
    def hooked(source, old, destination, new):
        hit = new == target
        if hit and timing == 'before':
            os._exit(79)
        rename(source, old, destination, new)
        if hit and timing == 'after':
            os._exit(79)
    return hooked
checkpoint._native_rename = hooked_factory
checkpoint.create_checkpoint(**arguments)
"""
        cases = (("before-pending", ".pending-000001", "before"),
                 ("after-pending", ".pending-000001", "after"),
                 ("before-receipt", "receipt.json", "before"),
                 ("after-receipt", "receipt.json", "after"))
        for suffix, target, timing in cases:
            with self.subTest(boundary=suffix):
                request = self.checkpoint_request(f"task-{suffix}", chain=suffix)
                arguments = json.dumps(request, default=os.fspath)
                stopped = subprocess.run([sys.executable, "-B", "-c", child, arguments, target, timing],
                                         capture_output=True, text=True, check=False)
                self.assertEqual(stopped.returncode, 79, stopped.stderr)
                chain = self.checkpoints / suffix
                pending = chain / ".pending-000001"
                final = chain / "000001"
                self.assertFalse(final.exists())
                if suffix == "before-pending":
                    self.assertFalse(pending.exists())
                    preparation, = chain.glob(".preparing-*")
                    self.assertEqual(set(path.name for path in preparation.iterdir()), {".intent.json"})
                else:
                    self.assertTrue((pending / ".intent.json").is_file())
                    temporary = list(pending.glob(".checkpoint-tmp-*"))
                    if suffix == "before-receipt":
                        self.assertFalse((pending / "receipt.json").exists())
                        residue, = temporary
                        self.assertEqual(residue.read_bytes(), request["receipt"].read_bytes())
                        unknown = pending / "unknown"
                        unknown.write_bytes(b"preserve")
                        self.assert_checkpoint_error("UNRESOLVED", create_checkpoint, **request)
                        self.assertEqual(unknown.read_bytes(), b"preserve")
                        unknown.unlink()
                    elif suffix == "after-receipt":
                        self.assertEqual(temporary, [])
                        self.assertEqual((pending / "receipt.json").read_bytes(), request["receipt"].read_bytes())
                self.assert_checkpoint_error("UNRESOLVED", verify_chain, self.state, self.checkpoints, suffix)
                self.assert_checkpoint_error("CONFLICT", create_checkpoint, **{**request, "accepted_by": "other"})
                self.assert_checkpoint_error("CONFLICT", create_checkpoint, **{**request, "chain": f"alias-{suffix}"})
                independent = self.checkpoint_request(f"different-{suffix}", chain=f"other-{suffix}")
                self.assertEqual(create_checkpoint(**independent)["status"], "RECORDED")
                self.assertEqual(create_checkpoint(**request)["status"], "RECORDED")
                self.assertEqual(list(final.glob(".checkpoint-tmp-*")), [])
                self.assertEqual(verify_chain(self.state, self.checkpoints, suffix)["status"], "PASS")

    def test_unpublished_preparation_blocks_only_its_own_chain(self):
        child = """
import json, os, sys
from handoffctl import checkpoint
arguments = json.loads(sys.argv[1])
boundary = sys.argv[2]
if boundary == 'empty':
    mkdir = os.mkdir
    def stop_after_preparing(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if os.fspath(path).startswith('.preparing-'):
            os._exit(86)
    checkpoint.os.mkdir = stop_after_preparing
else:
    rename = checkpoint._native_rename()
    def hooked_factory():
        def stop_before_intent(source, old, destination, new):
            if new == '.intent.json':
                os._exit(86)
            rename(source, old, destination, new)
        return stop_before_intent
    checkpoint._native_rename = hooked_factory
checkpoint.create_checkpoint(**arguments)
"""
        for boundary in ("empty", "intent-temp"):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory(dir=self.root) as store:
                checkpoint_root = Path(store) / "checkpoints"
                request = self.checkpoint_request(f"task-{boundary}", chain="original")
                request["root"] = checkpoint_root
                other = self.checkpoint_request(f"other-{boundary}", chain="independent")
                other["root"] = checkpoint_root
                stopped = subprocess.run([sys.executable, "-B", "-c", child,
                                          json.dumps(request, default=os.fspath), boundary],
                                         capture_output=True, text=True, check=False, timeout=12)
                self.assertEqual(stopped.returncode, 86, stopped.stderr)
                chain = checkpoint_root / "original"
                preparation, = chain.iterdir()
                self.assertRegex(preparation.name, r"^\.preparing-000001-[0-9a-f]{64}-[0-9a-f]{32}$")
                residue = {path.name: path.read_bytes() for path in preparation.iterdir()}
                if boundary == "empty":
                    self.assertEqual(residue, {})
                else:
                    temporary, = residue
                    self.assertRegex(temporary, r"^\.checkpoint-tmp-\.intent\.json-[0-9a-f]{32}$")
                    self.assertEqual(json.loads(residue[temporary])["key"], request["key"])

                self.assert_checkpoint_error("UNRESOLVED", verify_chain, self.state, checkpoint_root, "original")
                self.assert_checkpoint_error("UNRESOLVED", create_checkpoint, **request)
                self.assert_checkpoint_error("UNRESOLVED", create_checkpoint, **{**request, "accepted_by": "other"})
                self.assertEqual(create_checkpoint(**other)["status"], "RECORDED")
                self.assertEqual(verify_chain(self.state, checkpoint_root, "independent")["status"], "PASS")
                self.assert_checkpoint_error("UNRESOLVED", verify_chain, self.state, checkpoint_root, "original")
                self.assert_checkpoint_error("CONFLICT", create_checkpoint,
                                             **{**request, "chain": "duplicate"})
                self.assertEqual(list(chain.iterdir()), [preparation])
                self.assertEqual({path.name: path.read_bytes() for path in preparation.iterdir()}, residue)

                if boundary == "empty":
                    unknown = preparation / "unknown"
                else:
                    unknown = preparation / temporary
                unknown.write_bytes(b"unknown residue\n")
                further = self.checkpoint_request(f"further-{boundary}", chain="further")
                further["root"] = checkpoint_root
                self.assertEqual(create_checkpoint(**further)["status"], "RECORDED")
                self.assertEqual(verify_chain(self.state, checkpoint_root, "further")["status"], "PASS")
                different = self.checkpoint_request(f"different-{boundary}", chain="original")
                different["root"] = checkpoint_root
                self.assert_checkpoint_error("UNRESOLVED", create_checkpoint, **different)
                self.assert_checkpoint_error("UNRESOLVED", verify_chain, self.state, checkpoint_root, "original")
                self.assertEqual(unknown.read_bytes(), b"unknown residue\n")

    def test_unfinished_l2_unit_cannot_be_accepted(self):
        input_bundle = self.root / "queued.bundle"
        input_bundle.write_bytes(freeze(self.source, "job/spec.md", ["job/settings.csv", "job/protected.txt"]))
        pin = hashlib.sha256(input_bundle.read_bytes()).hexdigest()
        self.flow.submit("QUEUED", input_bundle, pin, "files")
        receipt = self.root / "receipt.json"
        receipt.write_bytes(b"{}")
        criteria = self.root / "criteria"
        criteria.write_bytes(b"checked\n")
        evidence = self.root / "evidence"
        evidence.write_bytes(b"evidence\n")

        with self.assertRaises(CheckpointError):
            create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                              key="QUEUED", input_bundle=input_bundle, receipt=receipt,
                              received_prompt=self.root / "missing-prompt",
                              output_bundle=self.output_bundle, criteria=criteria, evidence=evidence,
                              accepted_by="owner")

    def test_l2_worker_receipt_must_match_the_finished_unit(self):
        _, input_bundle, receipt, received_prompt, criteria, evidence = self.add_first()
        receipt.write_bytes(receipt.read_bytes().replace(b"worker-task-1", b"worker-altered"))

        with self.assertRaises(CheckpointError):
            create_checkpoint(state=self.state, root=self.checkpoints, chain="OTHER", sequence=1,
                              key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                              received_prompt=received_prompt,
                              output_bundle=self.output_bundle, criteria=criteria, evidence=evidence,
                              accepted_by="owner")

    def test_next_unit_must_include_exact_previous_checkpoint_payloads(self):
        self.add_first()
        input_bundle, receipt, received_prompt = self.build_second(omit=("handoff/previous-evidence.bin",))
        criteria = self.root / "next.criteria"
        evidence = self.root / "next.evidence"
        criteria.write_bytes(b"criteria\n")
        evidence.write_bytes(b"evidence\n")

        with self.assertRaises(CheckpointError):
            create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=2,
                              key="TASK-2", input_bundle=input_bundle, receipt=receipt,
                              received_prompt=received_prompt,
                              output_bundle=self.output_bundle, criteria=criteria, evidence=evidence,
                              accepted_by="owner")

    def test_next_unit_rejects_modified_parent_bytes(self):
        self.add_first()
        altered_record = (self.checkpoints / "DEMO/000001/checkpoint.json").read_bytes() + b"\n"
        input_bundle, receipt, received_prompt = self.build_second(
            replace_parent=("handoff/previous-checkpoint.json", altered_record))
        criteria = self.root / "next.criteria"
        evidence = self.root / "next.evidence"
        criteria.write_bytes(b"criteria\n")
        evidence.write_bytes(b"evidence\n")

        with self.assertRaises(CheckpointError):
            create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=2,
                              key="TASK-2", input_bundle=input_bundle, receipt=receipt,
                              received_prompt=received_prompt,
                              output_bundle=self.output_bundle, criteria=criteria, evidence=evidence,
                              accepted_by="owner")

    def test_gaps_and_wrong_sequence_are_rejected(self):
        self.add_first()
        input_bundle, receipt, received_prompt = self.build_second()
        criteria = self.root / "next.criteria"
        evidence = self.root / "next.evidence"
        criteria.write_bytes(b"criteria\n")
        evidence.write_bytes(b"evidence\n")

        with self.assertRaises(CheckpointError):
            create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=3,
                              key="TASK-2", input_bundle=input_bundle, receipt=receipt,
                              received_prompt=received_prompt,
                              output_bundle=self.output_bundle, criteria=criteria, evidence=evidence,
                              accepted_by="owner")

    def test_existing_checkpoint_is_idempotent_but_immutable(self):
        first, input_bundle, receipt, received_prompt, criteria, evidence = self.add_first()

        same = create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                 key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                 received_prompt=received_prompt,
                                 output_bundle=self.output_bundle, criteria=criteria, evidence=evidence,
                                 accepted_by="owner")
        self.assertFalse(same["created"])
        self.assertEqual(first["record_sha256"], same["record_sha256"])

        evidence.write_bytes(b"different acceptance evidence\n")
        with self.assertRaises(CheckpointError):
            create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                              key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                              received_prompt=received_prompt,
                              output_bundle=self.output_bundle, criteria=criteria, evidence=evidence,
                              accepted_by="owner")

    def test_payload_tampering_is_detected(self):
        self.add_first()
        output = self.checkpoints / "DEMO/000001/output.bundle"
        output.write_bytes(output.read_bytes() + b"tampered")

        with self.assertRaises(CheckpointError):
            verify_chain(self.state, self.checkpoints, "DEMO")

    def test_committed_checkpoint_with_missing_record_stays_unresolved(self):
        _, input_bundle, receipt, received_prompt, criteria, evidence = self.add_first()
        (self.checkpoints / "DEMO/000001/checkpoint.json").unlink()

        with self.assertRaises(CheckpointError):
            verify_chain(self.state, self.checkpoints, "DEMO")

        with self.assertRaises(CheckpointError):
            create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                              key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                              received_prompt=received_prompt,
                              output_bundle=self.output_bundle, criteria=criteria,
                              evidence=evidence, accepted_by="owner")

    def test_same_l2_key_cannot_be_accepted_twice_in_store(self):
        _, input_bundle, receipt, received_prompt, criteria, evidence = self.add_first()

        with self.assertRaises(CheckpointError):
            create_checkpoint(state=self.state, root=self.checkpoints, chain="OTHER", sequence=1,
                              key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                              received_prompt=received_prompt,
                              output_bundle=self.output_bundle, criteria=criteria,
                              evidence=evidence, accepted_by="owner")

    def test_interrupted_checkpoint_is_unresolved_and_cannot_mix_changed_payloads(self):
        input_bundle, receipt, received_prompt = self.submit_succeeded("TASK-1")
        criteria = self.root / "TASK-1.criteria"
        evidence = self.root / "TASK-1.evidence"
        criteria.write_bytes(b"criteria v1\n")
        evidence.write_bytes(b"evidence v1\n")
        checkpoint_module = __import__("handoffctl.checkpoint", fromlist=["bundle"])
        real_publish = checkpoint_module._publish_checkpoint_file
        published = []

        def interrupt(parent, name, data, *args, **kwargs):
            if name == "receipt.json":
                raise OSError("synthetic interruption")
            result = real_publish(parent, name, data, *args, **kwargs)
            published.append(name)
            return result

        with patch.object(checkpoint_module, "_publish_checkpoint_file", side_effect=interrupt):
            with self.assertRaises(CheckpointError):
                create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                  key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                  received_prompt=received_prompt, output_bundle=self.output_bundle,
                                  criteria=criteria, evidence=evidence, accepted_by="owner")
        self.assertTrue(published)
        partial = self.checkpoints / "DEMO/.pending-000001"
        published = self.checkpoints / "DEMO/000001"
        self.assertTrue(partial.is_dir())
        self.assertFalse(published.exists())
        with self.assertRaises(CheckpointError):
            verify_chain(self.state, self.checkpoints, "DEMO")

        criteria.write_bytes(b"criteria v2\n")
        evidence.write_bytes(b"evidence v2\n")
        with self.assertRaises(CheckpointError):
            create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                              key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                              received_prompt=received_prompt, output_bundle=self.output_bundle,
                              criteria=criteria, evidence=evidence, accepted_by="owner")
        criteria.write_bytes(b"criteria v1\n")
        evidence.write_bytes(b"evidence v1\n")
        resumed = create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                    key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                    received_prompt=received_prompt, output_bundle=self.output_bundle,
                                    criteria=criteria, evidence=evidence, accepted_by="owner")
        self.assertEqual(resumed["status"], "RECORDED")
        self.assertTrue(published.is_dir())
        self.assertFalse(partial.exists())
        self.assertEqual(verify_chain(self.state, self.checkpoints, "DEMO")["status"], "PASS")

    def test_interrupted_checkpoint_can_resume_only_from_its_pinned_intent(self):
        input_bundle, receipt, received_prompt = self.submit_succeeded("TASK-1")
        criteria = self.root / "TASK-1.criteria"
        evidence = self.root / "TASK-1.evidence"
        criteria.write_bytes(b"criteria v1\n")
        evidence.write_bytes(b"evidence v1\n")
        checkpoint_module = __import__("handoffctl.checkpoint", fromlist=["bundle"])
        real_publish = checkpoint_module._publish_checkpoint_file
        interrupted = False

        def interrupt(parent, name, data, *args, **kwargs):
            nonlocal interrupted
            if name == "receipt.json" and not interrupted:
                interrupted = True
                raise OSError("synthetic interruption")
            return real_publish(parent, name, data, *args, **kwargs)

        with patch.object(checkpoint_module, "_publish_checkpoint_file", side_effect=interrupt):
            with self.assertRaises(CheckpointError):
                create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                  key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                  received_prompt=received_prompt, output_bundle=self.output_bundle,
                                  criteria=criteria, evidence=evidence, accepted_by="owner")

        criteria.write_bytes(b"criteria v2\n")
        with self.assertRaises(CheckpointError):
            create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                              key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                              received_prompt=received_prompt, output_bundle=self.output_bundle,
                              criteria=criteria, evidence=evidence, accepted_by="owner")

        criteria.write_bytes(b"criteria v1\n")
        resumed = create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                    key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                    received_prompt=received_prompt, output_bundle=self.output_bundle,
                                    criteria=criteria, evidence=evidence, accepted_by="owner")
        self.assertEqual(resumed["status"], "RECORDED")
        self.assertEqual(verify_chain(self.state, self.checkpoints, "DEMO")["status"], "PASS")

    def test_lock_creation_race_reopens_the_visible_lock_without_create(self):
        input_bundle, receipt, received_prompt = self.submit_succeeded("TASK-1")
        criteria = self.root / "TASK-1.criteria"
        evidence = self.root / "TASK-1.evidence"
        criteria.write_bytes(b"criteria\n")
        evidence.write_bytes(b"evidence\n")
        checkpoint_module = __import__("handoffctl.checkpoint", fromlist=["bundle"])
        real_open = os.open
        simulated = False

        def concurrent_create(name, flags, *args, **kwargs):
            nonlocal simulated
            if name == checkpoint_module._LOCK and flags & os.O_CREAT and not simulated:
                simulated = True
                real_open(name, flags, *args, **kwargs)
                raise FileNotFoundError(errno.ENOENT, "concurrent lock creation")
            return real_open(name, flags, *args, **kwargs)

        with patch.object(checkpoint_module.os, "open", side_effect=concurrent_create):
            result = create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                       key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                       received_prompt=received_prompt, output_bundle=self.output_bundle,
                                       criteria=criteria, evidence=evidence, accepted_by="owner")

        self.assertTrue(simulated)
        self.assertEqual(result["status"], "RECORDED")

    def test_published_checkpoint_retry_syncs_chain_after_parent_sync_failure(self):
        input_bundle, receipt, received_prompt = self.submit_succeeded("TASK-1")
        criteria = self.root / "TASK-1.criteria"
        evidence = self.root / "TASK-1.evidence"
        criteria.write_bytes(b"criteria\n")
        evidence.write_bytes(b"evidence\n")
        checkpoint_module = __import__("handoffctl.checkpoint", fromlist=["bundle"])
        real_rename = checkpoint_module._native_rename()
        real_fsync = os.fsync
        published = False

        def publish_then_fail(parent, old, destination, new):
            nonlocal published
            real_rename(parent, old, destination, new)
            if old == ".pending-000001" and new == "000001":
                published = True

        def fail_after_publication(descriptor):
            nonlocal published
            if published:
                published = False
                raise OSError(errno.EIO, "synthetic parent sync failure")
            return real_fsync(descriptor)

        with patch.object(checkpoint_module, "_native_rename", return_value=publish_then_fail), \
                patch.object(checkpoint_module.os, "fsync", side_effect=fail_after_publication):
            with self.assertRaises(CheckpointError):
                create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                  key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                  received_prompt=received_prompt, output_bundle=self.output_bundle,
                                  criteria=criteria, evidence=evidence, accepted_by="owner")

        self.assertTrue((self.checkpoints / "DEMO/000001").is_dir())
        chain_stat = os.stat(self.checkpoints / "DEMO")
        synced_chain = []

        def record_chain_sync(descriptor):
            info = os.fstat(descriptor)
            if (info.st_dev, info.st_ino) == (chain_stat.st_dev, chain_stat.st_ino):
                synced_chain.append(True)
            return real_fsync(descriptor)

        with patch.object(checkpoint_module.os, "fsync", side_effect=record_chain_sync):
            result = create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                       key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                       received_prompt=received_prompt, output_bundle=self.output_bundle,
                                       criteria=criteria, evidence=evidence, accepted_by="owner")

        self.assertEqual(result["status"], "RECORDED")
        self.assertTrue(synced_chain)

    def test_published_checkpoint_retry_sync_failure_is_structured_and_not_success(self):
        _, input_bundle, receipt, received_prompt, criteria, evidence = self.add_first()
        checkpoint_module = __import__("handoffctl.checkpoint", fromlist=["bundle"])
        checkpoint_stat = (self.checkpoints / "DEMO/000001").stat()
        real_fsync = os.fsync

        def fail_checkpoint_sync(descriptor):
            info = os.fstat(descriptor)
            if (info.st_dev, info.st_ino) == (checkpoint_stat.st_dev, checkpoint_stat.st_ino):
                raise OSError(errno.EIO, "synthetic sync failure")
            return real_fsync(descriptor)

        with patch.object(checkpoint_module.os, "fsync", side_effect=fail_checkpoint_sync):
            with self.assertRaises(CheckpointError) as caught:
                create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                  key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                  received_prompt=received_prompt, output_bundle=self.output_bundle,
                                  criteria=criteria, evidence=evidence, accepted_by="owner")

        self.assertEqual(caught.exception.code, "IO_ERROR")
        self.assertEqual(verify_chain(self.state, self.checkpoints, "DEMO")["status"], "PASS")

    def test_pending_record_retry_syncs_checkpoint_directory_before_publish(self):
        input_bundle, receipt, received_prompt = self.submit_succeeded("TASK-1")
        criteria = self.root / "TASK-1.criteria"
        evidence = self.root / "TASK-1.evidence"
        criteria.write_bytes(b"criteria\n")
        evidence.write_bytes(b"evidence\n")
        checkpoint_module = __import__("handoffctl.checkpoint", fromlist=["bundle"])
        real_rename = checkpoint_module._native_rename()
        real_fsync = os.fsync
        record_published = False

        def record_then_fail(parent, old, destination, new):
            nonlocal record_published
            real_rename(parent, old, destination, new)
            if old == checkpoint_module._INTENT and new == checkpoint_module._RECORD:
                record_published = True

        def fail_after_record(descriptor):
            nonlocal record_published
            if record_published:
                record_published = False
                raise OSError(errno.EIO, "synthetic checkpoint directory sync failure")
            return real_fsync(descriptor)

        with patch.object(checkpoint_module, "_native_rename", return_value=record_then_fail), \
                patch.object(checkpoint_module.os, "fsync", side_effect=fail_after_record):
            with self.assertRaises(CheckpointError):
                create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                  key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                  received_prompt=received_prompt, output_bundle=self.output_bundle,
                                  criteria=criteria, evidence=evidence, accepted_by="owner")

        pending = self.checkpoints / "DEMO/.pending-000001"
        self.assertTrue((pending / checkpoint_module._RECORD).is_file())
        pending_stat = os.stat(pending)
        synced_pending = []

        def record_pending_sync(descriptor):
            info = os.fstat(descriptor)
            if (info.st_dev, info.st_ino) == (pending_stat.st_dev, pending_stat.st_ino):
                synced_pending.append(True)
            return real_fsync(descriptor)

        with patch.object(checkpoint_module.os, "fsync", side_effect=record_pending_sync):
            result = create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                       key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                       received_prompt=received_prompt, output_bundle=self.output_bundle,
                                       criteria=criteria, evidence=evidence, accepted_by="owner")

        self.assertEqual(result["status"], "RECORDED")
        self.assertTrue(synced_pending)

    def test_chain_creation_retry_syncs_checkpoint_root_before_success(self):
        input_bundle, receipt, received_prompt = self.submit_succeeded("TASK-1")
        criteria = self.root / "TASK-1.criteria"
        evidence = self.root / "TASK-1.evidence"
        criteria.write_bytes(b"criteria\n")
        evidence.write_bytes(b"evidence\n")
        checkpoint_module = __import__("handoffctl.checkpoint", fromlist=["bundle"])
        real_fsync = os.fsync
        root_identity = None
        failed = False

        def fail_first_root_sync(descriptor):
            nonlocal root_identity, failed
            info = os.fstat(descriptor)
            if self.checkpoints.exists():
                root = self.checkpoints.stat()
                if (info.st_dev, info.st_ino) == (root.st_dev, root.st_ino):
                    root_identity = (info.st_dev, info.st_ino)
                    if not failed:
                        failed = True
                        raise OSError(errno.EIO, "synthetic chain creation sync failure")
            return real_fsync(descriptor)

        with patch.object(checkpoint_module.os, "fsync", side_effect=fail_first_root_sync):
            with self.assertRaises(CheckpointError) as caught:
                create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                  key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                  received_prompt=received_prompt, output_bundle=self.output_bundle,
                                  criteria=criteria, evidence=evidence, accepted_by="owner")

        self.assertTrue(failed)
        self.assertTrue((self.checkpoints / "DEMO").is_dir())
        self.assertEqual(caught.exception.code, "STORE_ERROR")
        root_syncs = []

        def record_root_sync(descriptor):
            info = os.fstat(descriptor)
            if (info.st_dev, info.st_ino) == root_identity:
                root_syncs.append(True)
            return real_fsync(descriptor)

        with patch.object(checkpoint_module.os, "fsync", side_effect=record_root_sync):
            result = create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                       key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                       received_prompt=received_prompt, output_bundle=self.output_bundle,
                                       criteria=criteria, evidence=evidence, accepted_by="owner")

        self.assertEqual(result["status"], "RECORDED")
        self.assertTrue(root_syncs)

    def test_concurrent_identical_checkpoint_writers_publish_one_immutable_unit(self):
        from concurrent.futures import ThreadPoolExecutor

        input_bundle, receipt, received_prompt = self.submit_succeeded("TASK-1")
        criteria = self.root / "TASK-1.criteria"
        evidence = self.root / "TASK-1.evidence"
        criteria.write_bytes(b"criteria\n")
        evidence.write_bytes(b"evidence\n")

        def write_checkpoint():
            return create_checkpoint(state=self.state, root=self.checkpoints, chain="DEMO", sequence=1,
                                     key="TASK-1", input_bundle=input_bundle, receipt=receipt,
                                     received_prompt=received_prompt, output_bundle=self.output_bundle,
                                     criteria=criteria, evidence=evidence, accepted_by="owner")

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: write_checkpoint(), range(2)))
        self.assertEqual(sorted(result["created"] for result in results), [False, True])
        self.assertEqual(verify_chain(self.state, self.checkpoints, "DEMO")["checkpoint_count"], 1)

    def test_checkpoint_cli_adds_and_read_only_verifies_a_chain(self):
        input_bundle, receipt, received_prompt = self.submit_succeeded("TASK-1")
        criteria = self.root / "TASK-1.criteria"
        evidence = self.root / "TASK-1.evidence"
        criteria.write_bytes(b"criteria\n")
        evidence.write_bytes(b"evidence\n")
        command = [sys.executable, "-B", "-m", "handoffctl", "--state", str(self.state), "checkpoint"]
        add = subprocess.run([*command, "add", "DEMO", "1", "TASK-1",
                              "--input-bundle", str(input_bundle), "--receipt", str(receipt),
                              "--received-prompt", str(received_prompt), "--output-bundle", str(self.output_bundle),
                              "--criteria", str(criteria), "--evidence", str(evidence), "--accepted-by", "owner"],
                             capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(
                                 Path(__file__).resolve().parents[1] / "src")})
        self.assertEqual(add.returncode, 0, add.stderr)
        self.assertEqual(json.loads(add.stdout)["status"], "RECORDED")
        before = {path.relative_to(self.state).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                  for path in self.state.rglob("*") if path.is_file()}
        verify = subprocess.run([*command, "verify", "DEMO"], capture_output=True, text=True,
                                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertEqual(json.loads(verify.stdout)["status"], "PASS")
        after = {path.relative_to(self.state).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in self.state.rglob("*") if path.is_file()}
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
