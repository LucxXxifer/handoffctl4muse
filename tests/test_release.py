import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("handoff_release", ROOT / "tools/make_release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)
APP = "handoffctl-0.1.0rc19.pyz"
SOURCES = "handoffctl-0.1.0rc19-source.zip"
PREFIX = "handoffctl-0.1.0rc19/"
RUNTIME_FILES = {
    "handoffctl/__init__.py", "handoffctl/__main__.py", "handoffctl/bundle.py", "handoffctl/cli.py",
    "handoffctl/ledger.py", "handoffctl/probe_worker.py", "handoffctl/supervise.py", "handoffctl/workflow.py",
    "handoffctl/copy_original.py", "handoffctl/checkout_delivery.py", "handoffctl/checkpoint.py",
    "handoffctl/channel.py",
}
SOURCE_FILES = {"src/" + name for name in RUNTIME_FILES} | {
    ".gitignore", "AGENTS.md", "Makefile", "README.md", "README.en.md", "pyproject.toml", "tools/make_release.py",
    "docs/ACCEPTANCE.md", "docs/USAGE.md", "docs/USAGE.en.md",
    "docs/MULTI_AGENT_WORKFLOW.md", "docs/MULTI_AGENT_WORKFLOW.en.md", "skills/handoffctl/SKILL.md",
    "tests/test_bundle.py", "tests/test_cli.py", "tests/test_ledger.py",
    "tests/test_release.py", "tests/test_supervise.py", "tests/test_copy_original.py", "tests/test_checkout.py",
    "tests/test_checkpoint.py", "tests/test_channel.py",
    "examples/pilot/job/protected.txt",
    "examples/pilot/job/settings.csv", "examples/pilot/job/spec.md",
}
LEGACY_FILES = {
    "src/handoff_contract/__init__.py", "src/handoff_contract/__main__.py",
    "src/handoff_contract/pack.py", "src/handoff_contract/validate.py",
    "tests/test_legacy_contract.py", "tests/fixtures/legacy_voice.json",
}


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.source = self.base / "worktree"
        for name in release.REQUIRED:
            self.put(name, b"\n")
        for name in ("tools/make_release.py", "pyproject.toml", "src/handoffctl/__init__.py"):
            self.put(name, (ROOT / name).read_bytes())
        self.put("README.md", b"Public guide\n")
        self.out = self.base / "release"

    def put(self, name, data):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_allowlist_and_byte_reproducibility_across_extracted_sources(self):
        for name in (".env", "MEMORY.md", "docs/notes.md", "tests/test_private.py",
                     "examples/pilot/job/extra.csv", "src/handoffctl/extra.py", "src/cache/data.jsonl"):
            self.put(name, b"private-extra")
        (self.base / "unrelated.tar.gz").write_bytes(b"private-archive")
        self.put("docs/ACCEPTANCE.md", b"Use reviewed synthetic examples.\n")
        release.build(self.source, self.out)
        self.assertEqual(set(os.listdir(self.out)), {APP, SOURCES, "SHA256SUMS"})
        checksums = (self.out / "SHA256SUMS").read_text("ascii").splitlines()
        self.assertEqual(checksums, [f"{hashlib.sha256((self.out / name).read_bytes()).hexdigest()}  {name}"
                                     for name in sorted([APP, SOURCES])])
        with zipfile.ZipFile(self.out / SOURCES) as archive:
            self.assertEqual(archive.namelist(), sorted(PREFIX + name for name in SOURCE_FILES))
            self.assertNotIn(PREFIX + "flow_helper.py", archive.namelist())
            self.assertNotIn(PREFIX + "skills/h4m/SKILL.md", archive.namelist())
            self.assertFalse(any("handoff_contract" in name for name in archive.namelist()))
            self.assertFalse(any("legacy_contract" in name or "legacy_voice" in name for name in archive.namelist()))
            self.assertTrue(all(b"private-extra" not in archive.read(name) for name in archive.namelist()))
            archive.extractall(self.base / "unpacked")
        with zipfile.ZipFile(self.out / APP) as archive:
            self.assertEqual(archive.namelist(), sorted(RUNTIME_FILES | {"__main__.py"}))
            self.assertTrue(all(b"private-extra" not in archive.read(name) for name in archive.namelist()))
            self.assertFalse(any("handoff_contract" in name for name in archive.namelist()))
        other = self.base / "rebuild"
        release.build(self.base / "unpacked" / PREFIX.rstrip("/"), other)
        for name in [APP, SOURCES, "SHA256SUMS"]:
            self.assertEqual((self.out / name).read_bytes(), (other / name).read_bytes())
        self.assertTrue((self.out / APP).read_bytes().startswith(b"#!/usr/bin/env python3\n"))
        self.assertEqual(stat.S_IMODE((self.out / APP).stat().st_mode), 0o700)

    def test_privacy_checks_fail_before_output_and_report_only_reviewed_path(self):
        sensitive = [b"ghp_" + b"A" * 30, b"sk-proj-" + b"a" * 48,
                     b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----", b"/" + b"Users/realperson/job",
                     ("/" + "home/陳/資料").encode(), b"/private/" + b"var/folders/abc/private-dir",
                     b"/root/" + b".codex/session", b"C:" + b"\\Users\\operator\\project",
                     b'"type":' + b'"session_meta"', b"# " + b"SOUL.md\nMy rules\n",
                     b"API_KEY=" + b"a" * 24, b"12345678:" + b"z" * 35]
        for index, sample in enumerate(sensitive):
            with self.subTest(prefix=sample[:2]):
                output = self.base / f"sample-{index}"
                self.put("README.md", b"notes\n" + sample + b"\n")
                with self.assertRaises(release.ReleaseError) as caught:
                    release.build(self.source, output)
                self.assertIn("README.md", str(caught.exception))
                self.assertNotIn(sample.decode().strip(), str(caught.exception))
                self.assertNotIn(str(self.base), str(caught.exception))
                self.assertFalse(output.exists())
        self.put("README.md", b"Exclude MEMORY.md, SOUL.md, rollout JSONL files, and API keys.\n")
        release.build(self.source, self.out)

    def test_only_the_documented_muse_home_example_is_allowed(self):
        home = b"/" b"home/hatch/"
        example = b"`" + home + b"`"
        readmes = ("README.md", "README.en.md")
        for name in readmes:
            self.put(name, b"Muse Secure VM home example: " + example + b"\n")
        release.build(self.source, self.out)
        with zipfile.ZipFile(self.out / SOURCES) as archive:
            for name in readmes:
                self.assertIn(example, archive.read(PREFIX + name))

        for name, private_path in (
            ("README.md", b"`" + home + b"private-profile`"),
            ("README.en.md", b"`" + home + b"private-profile`"),
            ("README.md", b"`/" b"home/other-account/`"),
            ("README.en.md", b"`/" b"home/other-account/`"),
            ("docs/ACCEPTANCE.md", example),
        ):
            with self.subTest(name=name, private_path=private_path):
                original = (self.source / name).read_bytes()
                self.put(name, original + private_path + b"\n")
                with self.assertRaisesRegex(release.ReleaseError, f"privacy review required: {name}"):
                    release.build(self.source, self.base / "blocked")
                self.assertFalse((self.base / "blocked").exists())
                self.put(name, original)

    def test_missing_file_mismatched_version_and_links_are_rejected(self):
        target = self.source / "src/handoffctl/cli.py"
        original = target.read_bytes()
        target.unlink()
        with self.assertRaises(release.ReleaseError):
            release.build(self.source, self.out)
        external = self.base / "external"
        external.write_bytes(original)
        target.symlink_to(external)
        with self.assertRaises(release.ReleaseError):
            release.build(self.source, self.out)
        target.unlink()
        os.link(external, target)
        with self.assertRaises(release.ReleaseError):
            release.build(self.source, self.out)
        target.unlink()
        self.put("src/handoffctl/cli.py", original)
        existing = self.source / "src"
        existing.rename(self.base / "other-tree")
        existing.symlink_to(self.base / "other-tree", target_is_directory=True)
        with self.assertRaises(release.ReleaseError):
            release.build(self.source, self.out)
        existing.unlink()
        (self.base / "other-tree").rename(existing)
        self.put("src/handoffctl/__init__.py", b'__version__ = "0.1.0"\n')
        with self.assertRaises(release.ReleaseError):
            release.build(self.source, self.out)
        self.assertFalse(self.out.exists())

    def test_source_requires_operator_instructions_and_each_pilot_input(self):
        names = ("README.md", "README.en.md", "docs/USAGE.md", "docs/USAGE.en.md",
                 "docs/MULTI_AGENT_WORKFLOW.md", "docs/MULTI_AGENT_WORKFLOW.en.md",
                 "docs/ACCEPTANCE.md", "AGENTS.md", "Makefile", "skills/handoffctl/SKILL.md",
                 "examples/pilot/job/spec.md", "examples/pilot/job/settings.csv", "examples/pilot/job/protected.txt")
        for name in names:
            self.put(name, b"candidate fixture\n")
        for index, name in enumerate(names):
            with self.subTest(missing=name):
                (self.source / name).unlink()
                output = self.base / f"missing-{index}"
                try:
                    with self.assertRaises(release.ReleaseError) as caught:
                        release.build(self.source, output)
                    self.assertIn(name, str(caught.exception))
                    self.assertFalse(output.exists())
                finally:
                    self.put(name, b"candidate fixture\n")

    def test_workflow_documents_are_private_checked_and_in_source_archive(self):
        names = ("docs/MULTI_AGENT_WORKFLOW.md", "docs/MULTI_AGENT_WORKFLOW.en.md")
        for name in names:
            self.put(name, b"Agent roles use reviewed files and isolated worktrees.\n")

        release.build(self.source, self.out)
        with zipfile.ZipFile(self.out / SOURCES) as archive:
            for name in names:
                self.assertIn(PREFIX + name, archive.namelist())
            self.assertNotIn(PREFIX + "skills/h4m/SKILL.md", archive.namelist())

        for index, name in enumerate(names):
            (self.source / name).unlink()
            output = self.base / f"missing-workflow-{index}"
            with self.assertRaisesRegex(release.ReleaseError, f"missing release file: {name}"):
                release.build(self.source, output)
            self.assertFalse(output.exists())
            self.put(name, b"Agent roles use reviewed files and isolated worktrees.\n")

        markers = (b"/" + b"home/example/private", b"API_KEY=" + b"a" * 24)
        for index, marker in enumerate(markers):
            self.put(names[0], b"Reviewed workflow.\n" + marker + b"\n")
            output = self.base / f"blocked-workflow-{index}"
            with self.assertRaisesRegex(release.ReleaseError, f"privacy review required: {names[0]}"):
                release.build(self.source, output)
            self.assertFalse(output.exists())
        self.put(names[0], b"Agent roles use reviewed files and isolated worktrees.\n")

        for index, marker in enumerate(markers):
            self.put(names[1], b"Reviewed workflow.\n" + marker + b"\n")
            output = self.base / f"blocked-workflow-en-{index}"
            with self.assertRaisesRegex(release.ReleaseError, f"privacy review required: {names[1]}"):
                release.build(self.source, output)
            self.assertFalse(output.exists())
        self.put(names[1], b"Agent roles use reviewed files and isolated worktrees.\n")

    def test_source_documents_rc1_pilot_as_optional_compatibility_input(self):
        guide = (ROOT / "docs/USAGE.md").read_text()
        acceptance = (ROOT / "docs/ACCEPTANCE.md").read_text()
        self.assertIn("選用的舊版相容性測試", guide)
        self.assertIn("未提供時會略過此測試", guide)
        self.assertNotIn("本機候選驗收必須實際跑過這一項", guide)
        self.assertIn("不提供 `HANDOFFCTL_RC1_PILOT` 的乾淨 checkout", acceptance)

    def test_usage_guides_describe_current_prerelease_assets(self):
        traditional_chinese = (ROOT / "docs/USAGE.md").read_text()
        english = (ROOT / "docs/USAGE.en.md").read_text()

        self.assertIn("目前 [v0.1.0rc19 預發版]", traditional_chinese)
        self.assertIn("提供 `.pyz`、wheel 與 `SHA256SUMS` 附件", traditional_chinese)
        self.assertIn("線上 `SHA256SUMS` 只列 `.pyz` 與 wheel", traditional_chinese)
        self.assertIn("原始碼 ZIP 由維護者本機建置產生，不列於線上 `SHA256SUMS`", traditional_chinese)
        self.assertIn("[v0.1.0rc19 prerelease]", english)
        self.assertIn("provides `.pyz`, wheel, and `SHA256SUMS` assets", english)
        self.assertIn("online `SHA256SUMS` lists only the `.pyz` and wheel", english)
        self.assertIn("Maintainers produce the source ZIP locally, and it is not listed in the online `SHA256SUMS`", english)
        self.assertIn("[預建預發版資產]", (ROOT / "README.md").read_text())
        self.assertIn("[Prebuilt prerelease assets]", (ROOT / "README.en.md").read_text())
        self.assertNotIn("沒有 GitHub Release 或預建二進位附件", traditional_chinese)
        self.assertNotIn("no GitHub Release or prebuilt binary assets", english)
        self.assertNotIn("flow_helper.py", release.REQUIRED)
        self.assertNotIn("skills/h4m/SKILL.md", release.REQUIRED)

    def test_workflow_guides_align_retry_limits_and_agent_examples(self):
        traditional_chinese = (ROOT / "docs/MULTI_AGENT_WORKFLOW.md").read_text()
        english = (ROOT / "docs/MULTI_AGENT_WORKFLOW.en.md").read_text()
        self.assertIn("計劃要求修改最多一次、每輪 gate 失敗最多三次、終審 FAIL 後最多重跑兩輪", traditional_chinese)
        self.assertIn("one plan revision, three gate failures per round, and two final-audit retries", english)
        agents = ("Codex", "Antigravity", "OpenCode", "Claude Code", "Cursor", "Windsurf",
                  "Gemini CLI", "Hermes", "Aider", "WorkBuddy")
        for agent in agents:
            self.assertIn(agent, traditional_chinese)
            self.assertIn(agent, english)

    def test_repeated_builds_preserve_identical_files_and_refuse_conflicts_before_writes(self):
        release.build(self.source, self.out)
        times = {name: (self.out / name).stat().st_mtime_ns for name in os.listdir(self.out)}
        release.build(self.source, self.out)
        self.assertEqual(times, {name: (self.out / name).stat().st_mtime_ns for name in os.listdir(self.out)})
        for name in (APP, SOURCES):
            (self.out / name).unlink()
        sums = self.out / "SHA256SUMS"
        sums.write_bytes(b"different checksums\n")
        with self.assertRaises(release.ReleaseError):
            release.build(self.source, self.out)
        self.assertEqual(sums.read_bytes(), b"different checksums\n")
        self.assertEqual(os.listdir(self.out), ["SHA256SUMS"])

    def test_independent_builders_share_matching_private_output(self):
        cmd = [sys.executable, "-I", str(self.source / "tools/make_release.py"), "--out", str(self.out)]
        processes = [subprocess.Popen(cmd, cwd=self.base, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                     for _ in range(4)]
        try:
            for proc in processes:
                stdout, stderr = proc.communicate(timeout=15)
                self.assertEqual(proc.returncode, 0, stderr)
                self.assertEqual(set(stdout.decode().splitlines()), {APP, SOURCES, "SHA256SUMS"})
        finally:
            for proc in processes:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate(timeout=3)
        self.assertEqual(set(os.listdir(self.out)), {APP, SOURCES, "SHA256SUMS"})

    def test_output_path_and_preexisting_symlinks_are_never_followed(self):
        self.out.mkdir(mode=0o700)
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        alias = self.base / "alias"
        alias.symlink_to(elsewhere, target_is_directory=True)
        for path in (alias, alias / "new"):
            with self.assertRaises(release.ReleaseError):
                release.build(self.source, path)
        link = self.out / APP
        link.symlink_to(elsewhere / "absent")
        with self.assertRaises(release.ReleaseError):
            release.build(self.source, self.out)
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertEqual(os.listdir(self.out), [APP])
        link.unlink()
        self.out.chmod(0o755)
        with self.assertRaises(release.ReleaseError):
            release.build(self.source, self.out)


class ProjectArchiveTests(unittest.TestCase):
    def test_packaged_receiver_works_from_unrelated_directory_without_state(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            out = base / "artifacts"
            release.build(ROOT, out)
            missing_state = base / "absent-state"
            env = {"PATH": os.defpath, "HANDOFFCTL_STATE": str(missing_state)}

            def cli(*args):
                cmd = [sys.executable, "-I", "-S", "-B", str(out / APP), *map(str, args)]
                result = subprocess.run(cmd, cwd=base, env=env, capture_output=True, timeout=10)
                self.assertEqual((result.returncode, result.stderr), (0, b""), result.stdout)
                return result.stdout

            self.assertEqual(cli("--version").strip(), b"handoffctl 0.1.0rc19")
            (base / "prompt.md").write_bytes(b"Approved fixture.\r\n \t")
            pin = json.loads(cli("pack", "--root", ".", "--prompt", "prompt.md", "--out", "input.bundle"))
            delivery = json.dumps({"key": "SAMPLE", "target": "receiver", "attachments": [],
                                   "bundle_sha256": pin["bundle_sha256"]}).encode() + b"\n"
            (base / "delivery.json").write_bytes(delivery)
            receipt = json.loads(cli("channel", "receive", "SAMPLE", "--target", "receiver",
                                     "--expected-envelope-sha256", hashlib.sha256(delivery).hexdigest(),
                                     "--delivery", "delivery.json", "--bundle", "input.bundle", "--run", "run"))
            self.assertEqual((receipt["status"], receipt["scope"]), ("INPUT_PREPARED", "RECEIVER_INPUT_TREE_ONLY"))
            self.assertEqual((base / "run/input/prompt.md").read_bytes(), (base / "prompt.md").read_bytes())
            self.assertFalse(missing_state.exists())

    def test_source_and_packaged_cli_exclude_legacy_command(self):
        self.assertTrue(LEGACY_FILES.isdisjoint(release.REQUIRED))
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            out = base / "artifacts"
            release.build(ROOT, out)
            env = {"PATH": os.defpath, "PYTHONPATH": str(ROOT / "src")}
            for label, cmd in (
                ("source", [sys.executable, "-S", "-B", "-m", "handoffctl"]),
                ("archive", [sys.executable, "-I", "-S", "-B", str(out / release.APP)]),
            ):
                with self.subTest(launcher=label):
                    shown = subprocess.run([*cmd, "--help"], cwd=base, env=env, capture_output=True, timeout=10)
                    self.assertEqual(shown.returncode, 0, shown.stderr)
                    self.assertNotIn(b"contract", shown.stdout)
                    refused = subprocess.run([*cmd, "contract"], cwd=base, env=env, capture_output=True, timeout=10)
                    self.assertEqual(refused.returncode, 2, (refused.stdout, refused.stderr))
                    self.assertEqual(json.loads(refused.stdout)["error"], "USAGE")

    def test_packaged_cli_runs_actual_fixed_probe_from_unrelated_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            out = base / "artifacts"
            release.build(ROOT, out)
            project = base / "samples"
            with zipfile.ZipFile(out / SOURCES) as archive:
                for name in ("spec.md", "protected.txt", "settings.csv"):
                    fixture = project / "job" / name
                    fixture.parent.mkdir(parents=True, exist_ok=True)
                    fixture.write_bytes(archive.read(PREFIX + "examples/pilot/job/" + name))

            def cli(*args, expected_code=0):
                cmd = [sys.executable, "-I", str(out / APP), "--state", str(base / "private"), *map(str, args)]
                proc = subprocess.run(cmd, cwd=base, env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
                                      capture_output=True, timeout=15)
                self.assertEqual(proc.returncode, expected_code, (proc.stdout, proc.stderr))
                return json.loads(proc.stdout)

            doctor = cli("doctor")
            self.assertTrue(doctor["ok"])
            self.assertEqual(doctor["version"], "0.1.0rc19")
            bundle = base / "bundle.json"
            pin = cli("pack", "--root", project, "--prompt", "job/spec.md", "--file", "job/settings.csv",
                      "--file", "job/protected.txt", "--out", bundle)["bundle_sha256"]
            submit = ("submit", "sample", "--adapter", "probe", "--bundle", bundle, "--sha256", pin)
            self.assertTrue(cli(*submit)["created"])
            result = cli("run-probe", "sample", "--observe-after", "0", "--timeout", "5")
            self.assertEqual(result["evidence"]["task_outputs"], "PASS")
            self.assertEqual(result["last_worker_observation"]["state"], "RUNNING_AT_OBSERVATION")
            self.assertEqual(cli("status", "sample")["state"], "SUCCEEDED")
            self.assertFalse(cli(*submit)["created"])
            replay = cli("run-probe", "sample")
            self.assertFalse(replay["new_delivery"])
            self.assertEqual((replay["claim_count"], replay["finished_at"]), (1, result["finished_at"]))
            checked = cli("verify-probe", "sample")
            self.assertEqual((checked["artifact_check"], checked["new_delivery"], checked["evidence"]),
                             ("PASS", False, result["evidence"]))
            self.assertEqual(cli("observe", "sample")["last_observation"]["worker_liveness"], "UNKNOWN")
            effects = list((base / "private").glob("runs/*/trial/effects.log"))
            self.assertEqual([effect.read_bytes() for effect in effects], [b"applied\n"])

            key = "crash-before-commit"
            cli("submit", key, "--adapter", "probe", "--bundle", bundle, "--sha256", pin)
            at_finish = ("import os, sys\n"
                         "sys.path.insert(0, sys.argv.pop(1))\n"
                         "from unittest.mock import patch\n"
                         "from handoffctl.cli import main\n"
                         "with patch('handoffctl.ledger.Store.finish', side_effect=lambda *a, **kw: os._exit(23)):\n"
                         "    raise SystemExit(main(sys.argv[1:]))\n")
            crashed = subprocess.run([sys.executable, "-I", "-c", at_finish, str(out / APP), "--state",
                                      str(base / "private"), "run-probe", key, "--observe-after", "0"],
                                     cwd=base, capture_output=True, timeout=10)
            self.assertEqual(crashed.returncode, 23, crashed.stderr)
            effect = base / "private" / "runs" / hashlib.sha256(key.encode()).hexdigest() / "trial/effects.log"
            self.assertEqual(effect.read_bytes(), b"applied\n")
            claimed = cli("observe", key)
            self.assertEqual((claimed["state"], claimed["worker_liveness"], claimed["finished_at"]),
                             ("CLAIMED", "UNKNOWN", None))
            refused = cli("run-probe", key, expected_code=3)
            self.assertEqual((refused["error"], refused["claim_count"], refused["new_delivery"]),
                             ("CONFLICT", 1, False))
            self.assertEqual(effect.read_bytes(), b"applied\n")


if __name__ == "__main__":
    unittest.main()
