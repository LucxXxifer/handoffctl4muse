import datetime
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from handoffctl.supervise import SupervisorError, _stop_group, supervise


@unittest.skipUnless(os.name == "posix", "the local fixture uses POSIX process groups")
class SupervisorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cwd = Path(folder.name)

    def worker(self, program, **options):
        kwargs = {"prompt": b"", "observe_after": 3.0, "timeout": 3.0, **options}
        return supervise([sys.executable, "-I", "-c", program], cwd=self.cwd, **kwargs)

    def mock_worker(self):
        return SimpleNamespace(pid=os.getpid() + 1, returncode=None, wait=Mock(return_value=0))

    def process_table(self, process, leader="Z", helper=None):
        parent = os.getpid()
        rows = f"{parent} 1 {parent} S\n"
        if leader is not None:
            rows += f"{process.pid} {parent} {process.pid} {leader}\n"
        if helper is not None:
            rows += f"{process.pid + 1} 1 {process.pid} {helper}\n"
        return subprocess.CompletedProcess([], 0, rows, "")

    def test_group_is_signalled_once_before_leader_is_reaped(self):
        process = self.mock_worker()
        calls = Mock()
        calls.scan.side_effect = [self.process_table(process, helper="S"),
                                  self.process_table(process, helper="S"),
                                  self.process_table(process, helper="Z+")]
        calls.wait.return_value = (process.pid, 19 << 8)
        with (patch("handoffctl.supervise.subprocess.run", calls.scan),
              patch("handoffctl.supervise.os.killpg", calls.signal),
              patch("handoffctl.supervise.os.waitpid", calls.wait)):
            _stop_group(process)
        self.assertEqual([entry[0] for entry in calls.mock_calls],
                         ["scan", "signal", "scan", "scan", "wait"])
        calls.signal.assert_called_once_with(process.pid, signal.SIGKILL)
        calls.wait.assert_called_once_with(process.pid, os.WNOHANG)
        process.wait.assert_not_called()
        self.assertEqual(process.returncode, 19)

    def test_transient_unknown_leader_rechecks_fresh_snapshot_before_reaping(self):
        process = self.mock_worker()
        states = ["Rs", "?s", "Zs", "Zs", "Zs"]
        events = []

        def scan(*_args, **_kwargs):
            state = states.pop(0)
            events.append("scan:" + state)
            return self.process_table(process, leader=state)

        clock = [0.0]
        observations = []
        with (patch("handoffctl.supervise.time.monotonic", side_effect=lambda: clock[0]),
              patch("handoffctl.supervise.time.sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)),
              patch("handoffctl.supervise.subprocess.Popen", return_value=process),
              patch("handoffctl.supervise.subprocess.run", side_effect=scan) as run,
              patch("handoffctl.supervise.os.killpg", side_effect=lambda *_args: events.append("signal")) as killpg,
              patch("handoffctl.supervise.os.waitpid",
                    side_effect=lambda *_args: (events.append("wait"), (process.pid, 23 << 8))[1]) as waitpid):
            report = self.worker("raise SystemExit(23)", observe_after=0.05, timeout=1,
                                 on_observation=observations.append)

        self.assertEqual((report["reason"], report["exit_code"], report["child_returncode"]),
                         ("EXITED", 23, 23))
        self.assertIsNone(report["observation"])
        self.assertEqual(observations, [])
        self.assertEqual(run.call_count, 5)
        self.assertEqual(events, ["scan:Rs", "scan:?s", "scan:Zs", "scan:Zs", "signal", "scan:Zs", "wait"])
        killpg.assert_called_once_with(process.pid, signal.SIGKILL)
        waitpid.assert_called_once_with(process.pid, os.WNOHANG)

    def test_retry_sample_not_unknown_sample_can_establish_checkpoint(self):
        process = self.mock_worker()
        states = ["Rs", "?s", "Rs", "Rs", "Zs", "Zs", "Zs"]
        seen = []

        def scan(*_args, **_kwargs):
            state = states.pop(0)
            seen.append(state)
            return self.process_table(process, leader=state)

        clock = [0.0]
        callbacks = []

        def observe(sample):
            callbacks.append((sample, seen[-1]))

        with (patch("handoffctl.supervise.time.monotonic", side_effect=lambda: clock[0]),
              patch("handoffctl.supervise.time.sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)),
              patch("handoffctl.supervise.subprocess.Popen", return_value=process),
              patch("handoffctl.supervise.subprocess.run", side_effect=scan),
              patch("handoffctl.supervise.os.killpg"),
              patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 0))):
            report = self.worker("pass", observe_after=0.075, timeout=1, on_observation=observe)

        self.assertEqual(report["observation"]["state"], "RUNNING_AT_OBSERVATION")
        self.assertGreaterEqual(report["observation"]["elapsed_seconds"], 0.075)
        self.assertEqual(callbacks, [(report["observation"], "Rs")])

    def test_persistent_unknown_monitor_sample_stays_unresolved_after_cleanup(self):
        process = self.mock_worker()
        states = ["S", "?s", "?s", "Zs", "Zs"]

        def scan(*_args, **_kwargs):
            return self.process_table(process, leader=states.pop(0))

        clock = [0.0]
        with (patch("handoffctl.supervise.time.monotonic", side_effect=lambda: clock[0]),
              patch("handoffctl.supervise.time.sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)),
              patch("handoffctl.supervise.subprocess.Popen", return_value=process),
              patch("handoffctl.supervise.subprocess.run", side_effect=scan) as run,
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, signal.SIGKILL)) as waitpid):
            with self.assertRaises(SupervisorError):
                self.worker("pass", observe_after=1, timeout=1)

        self.assertEqual(run.call_count, 5)
        killpg.assert_called_once_with(process.pid, signal.SIGKILL)
        waitpid.assert_called_once_with(process.pid, os.WNOHANG)
        self.assertEqual(process.returncode, -signal.SIGKILL)

    def test_retry_snapshot_after_deadline_cannot_report_success(self):
        process = self.mock_worker()
        states = ["S", "?s", "Zs", "Zs", "Zs"]
        clock = [0.0]

        def scan(*_args, **_kwargs):
            state = states.pop(0)
            if state == "Zs" and len(states) == 2:
                clock[0] = 0.6
            return self.process_table(process, leader=state)

        with (patch("handoffctl.supervise.time.monotonic", side_effect=lambda: clock[0]),
              patch("handoffctl.supervise.time.sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)),
              patch("handoffctl.supervise.subprocess.Popen", return_value=process),
              patch("handoffctl.supervise.subprocess.run", side_effect=scan),
              patch("handoffctl.supervise.os.killpg"),
              patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 23 << 8))):
            with self.assertRaisesRegex(SupervisorError, "worker exit was not observed before the deadline"):
                self.worker("raise SystemExit(23)", observe_after=1, timeout=0.5)

    def test_retry_custody_mismatch_prevents_signal_and_reap(self):
        process = self.mock_worker()
        changed = self.process_table(process, leader="?s")
        changed.stdout = changed.stdout.replace(f"{process.pid} {os.getpid()} {process.pid}",
                                                f"{process.pid} {os.getpid() + 7} {process.pid}")
        clock = [0.0]
        with (patch("handoffctl.supervise.time.monotonic", side_effect=lambda: clock[0]),
              patch("handoffctl.supervise.time.sleep", side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)),
              patch("handoffctl.supervise.subprocess.Popen", return_value=process),
              patch("handoffctl.supervise.subprocess.run",
                    side_effect=[self.process_table(process, leader="S"),
                                 self.process_table(process, leader="?s"), changed]) as run,
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid") as waitpid):
            with self.assertRaises(SupervisorError):
                self.worker("pass", observe_after=1, timeout=1)

        self.assertEqual(run.call_count, 3)
        killpg.assert_not_called()
        waitpid.assert_not_called()

    def test_cleanup_rechecks_one_transient_unknown_leader(self):
        process = self.mock_worker()
        states = ["?s", "Zs", "Zs"]
        with (patch("handoffctl.supervise.subprocess.run",
                    side_effect=lambda *_args, **_kwargs: self.process_table(process, leader=states.pop(0))) as run,
              patch("handoffctl.supervise.time.sleep") as sleep,
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 23 << 8)) as waitpid):
            _stop_group(process)

        self.assertEqual(run.call_count, 3)
        sleep.assert_called_once_with(0.05)
        killpg.assert_called_once_with(process.pid, signal.SIGKILL)
        waitpid.assert_called_once_with(process.pid, os.WNOHANG)
        self.assertEqual(process.returncode, 23)

    def test_cleanup_persistent_unknown_never_signals_or_reports_success(self):
        process = self.mock_worker()
        with (patch("handoffctl.supervise.subprocess.run",
                    side_effect=[self.process_table(process, leader="?s"),
                                 self.process_table(process, leader="?s")]) as run,
              patch("handoffctl.supervise.time.sleep") as sleep,
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 23 << 8)) as waitpid):
            with self.assertRaises(SupervisorError):
                _stop_group(process)

        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(0.05)
        killpg.assert_not_called()
        waitpid.assert_called_once_with(process.pid, os.WNOHANG)
        self.assertEqual(process.returncode, 23)

    def test_cleanup_retry_custody_mismatch_never_signals_or_reaps(self):
        process = self.mock_worker()
        changed = self.process_table(process, leader="?s")
        changed.stdout = changed.stdout.replace(f"{process.pid} {os.getpid()} {process.pid}",
                                                f"{process.pid} {os.getpid() + 7} {process.pid}")
        with (patch("handoffctl.supervise.subprocess.run",
                    side_effect=[self.process_table(process, leader="?s"), changed]) as run,
              patch("handoffctl.supervise.time.sleep") as sleep,
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid") as waitpid):
            with self.assertRaises(SupervisorError):
                _stop_group(process)

        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(0.05)
        killpg.assert_not_called()
        waitpid.assert_not_called()

    def test_unknown_leader_with_live_helper_is_not_retryable(self):
        process = self.mock_worker()
        states = [("?s", "S"), ("Zs", None), ("Zs", None)]
        with (patch("handoffctl.supervise.subprocess.Popen", return_value=process),
              patch("handoffctl.supervise.subprocess.run",
                    side_effect=lambda *_args, **_kwargs: self.process_table(
                        process, leader=states[0][0], helper=states.pop(0)[1])) as run,
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, signal.SIGKILL))):
            with self.assertRaises(SupervisorError):
                self.worker("pass", observe_after=1, timeout=1)

        self.assertEqual(run.call_count, 3)
        killpg.assert_called_once_with(process.pid, signal.SIGKILL)

    def test_already_reaped_leader_prevents_any_group_signal(self):
        process = self.mock_worker()
        process.returncode = 0
        with (patch("handoffctl.supervise.subprocess.run") as scan,
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid") as waitpid):
            with self.assertRaises(SupervisorError):
                _stop_group(process)
        scan.assert_not_called()
        killpg.assert_not_called()
        waitpid.assert_not_called()

    def test_missing_or_mismatched_direct_leader_prevents_any_group_signal(self):
        process = self.mock_worker()
        missing = self.process_table(process, leader=None, helper="S")
        changed = self.process_table(process, helper="S")
        changed.stdout = changed.stdout.replace(f"{process.pid} {os.getpid()} {process.pid} Z",
                                                f"{process.pid} {os.getpid() + 7} {process.pid} Z")
        with (patch("handoffctl.supervise.subprocess.run", side_effect=[missing, changed]),
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid") as waitpid):
            for sample in (missing, changed):
                with self.subTest(snapshot=sample.stdout), self.assertRaises(SupervisorError):
                    _stop_group(process)
        killpg.assert_not_called()
        waitpid.assert_not_called()

    def test_echild_is_not_synthetic_success_or_a_reason_to_resignal(self):
        process = self.mock_worker()
        with (patch("handoffctl.supervise.subprocess.run", return_value=self.process_table(process)),
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid", side_effect=ChildProcessError) as waitpid):
            with self.assertRaises(SupervisorError):
                _stop_group(process)
        killpg.assert_called_once_with(process.pid, signal.SIGKILL)
        waitpid.assert_called_once_with(process.pid, os.WNOHANG)
        self.assertIsNone(process.returncode)

    def test_lost_anchor_after_signalling_cannot_become_terminal(self):
        process = self.mock_worker()
        with (patch("handoffctl.supervise.subprocess.run", side_effect=[
                self.process_table(process, leader="S"), self.process_table(process, leader=None)]),
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid") as waitpid):
            with self.assertRaises(SupervisorError):
                _stop_group(process)
        killpg.assert_called_once_with(process.pid, signal.SIGKILL)
        waitpid.assert_not_called()

    def test_unsuccessful_group_signal_after_live_sample_stays_unresolved(self):
        for signal_error in (PermissionError, ProcessLookupError):
            for member_state in (None, "Z", "S"):
                with self.subTest(signal_error=signal_error, member_state=member_state):
                    process = self.mock_worker()
                    with (patch("handoffctl.supervise.subprocess.run", side_effect=[
                            self.process_table(process, helper="S"),
                            self.process_table(process, helper=member_state)]),
                          patch("handoffctl.supervise.os.killpg", side_effect=signal_error) as killpg,
                          patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 0)) as waitpid):
                        with self.assertRaises(SupervisorError):
                            _stop_group(process)
                    killpg.assert_called_once_with(process.pid, signal.SIGKILL)
                    waitpid.assert_called_once_with(process.pid, os.WNOHANG)

    def test_prior_live_helper_requires_successful_group_signal(self):
        for signal_error in (PermissionError, ProcessLookupError, None):
            with self.subTest(signal_error=signal_error):
                process = self.mock_worker()
                samples = [self.process_table(process, leader="S", helper="S"),
                           self.process_table(process, leader="S"),
                           self.process_table(process), self.process_table(process),
                           self.process_table(process)]
                with (patch("handoffctl.supervise.subprocess.Popen", return_value=process),
                      patch("handoffctl.supervise.subprocess.run", side_effect=samples),
                      patch("handoffctl.supervise.os.killpg", side_effect=signal_error) as killpg,
                      patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 19 << 8)) as waitpid):
                    if signal_error is not None:
                        with self.assertRaises(SupervisorError):
                            self.worker("pass")
                    else:
                        report = self.worker("pass")
                        self.assertEqual((report["reason"], report["exit_code"]), ("EXITED", 19))
                killpg.assert_called_once_with(process.pid, signal.SIGKILL)
                waitpid.assert_called_once_with(process.pid, os.WNOHANG)

    def test_unsuccessful_group_signal_accepts_only_quiescent_samples(self):
        for member_state in (None, "S"):
            with self.subTest(member_state=member_state):
                process = self.mock_worker()
                with (patch("handoffctl.supervise.subprocess.run", side_effect=[
                        self.process_table(process),
                        self.process_table(process, helper=member_state)]),
                      patch("handoffctl.supervise.os.killpg", side_effect=PermissionError) as killpg,
                      patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 19 << 8))):
                    if member_state is None:
                        _stop_group(process)
                        self.assertEqual(process.returncode, 19)
                    else:
                        with self.assertRaises(SupervisorError):
                            _stop_group(process)
                killpg.assert_called_once_with(process.pid, signal.SIGKILL)

    def test_unknown_state_matters_only_inside_the_owned_group(self):
        process = self.mock_worker()
        outside = self.process_table(process)
        outside.stdout += f"{process.pid + 1} 1 {process.pid + 1} ?\n"
        with (patch("handoffctl.supervise.subprocess.run", return_value=outside),
              patch("handoffctl.supervise.os.killpg"),
              patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 0))):
            _stop_group(process)
        self.assertEqual(process.returncode, 0)

        process.returncode = None
        with (patch("handoffctl.supervise.subprocess.run", side_effect=[
                self.process_table(process), self.process_table(process, helper="?")]),
              patch("handoffctl.supervise.os.killpg"),
              patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 0))):
            with self.assertRaises(SupervisorError):
                _stop_group(process)

    def test_untrustworthy_group_snapshots_are_bounded_and_never_success(self):
        process = self.mock_worker()
        good = self.process_table(process)
        badly_formed = subprocess.CompletedProcess([], 0, good.stdout + "x\n", "")
        truncated = subprocess.CompletedProcess([], 0, good.stdout + "1 0", "")
        incomplete = subprocess.CompletedProcess([], 0, good.stdout.splitlines(keepends=True)[1], "")
        empty = subprocess.CompletedProcess([], 0, "", "")
        partial = subprocess.CompletedProcess([], 0, good.stdout, "process listing incomplete\n")
        failed = subprocess.CompletedProcess([], 1, good.stdout, "")
        timeout = subprocess.TimeoutExpired(["/bin/ps"], 0.25)
        for snapshot in (badly_formed, truncated, incomplete, empty, partial, failed, timeout):
            with self.subTest(snapshot=snapshot):
                with (patch("handoffctl.supervise.subprocess.run", side_effect=[good, snapshot]) as run,
                      patch("handoffctl.supervise.os.killpg") as killpg,
                      patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 0))):
                    with self.assertRaises(SupervisorError):
                        _stop_group(process)
                killpg.assert_called_once_with(process.pid, signal.SIGKILL)
                self.assertEqual(run.call_count, 2)
                self.assertLessEqual(run.call_args.kwargs["timeout"], 0.25)
                process.returncode = None

    def test_incomplete_monitoring_sample_preserves_error_even_if_cleanup_succeeds(self):
        process = self.mock_worker()
        failed = subprocess.TimeoutExpired(["/bin/ps"], 0.25)
        with (patch("handoffctl.supervise.subprocess.Popen", return_value=process),
              patch("handoffctl.supervise.subprocess.run", side_effect=[
                  failed, self.process_table(process, leader="S"), self.process_table(process)]),
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, signal.SIGKILL))):
            with self.assertRaises(SupervisorError):
                self.worker("pass")
        killpg.assert_called_once_with(process.pid, signal.SIGKILL)
        self.assertEqual(process.returncode, -signal.SIGKILL)

    def test_lost_anchor_during_monitoring_prevents_cleanup_signal(self):
        process = self.mock_worker()
        with (patch("handoffctl.supervise.subprocess.Popen", return_value=process),
              patch("handoffctl.supervise.subprocess.run", side_effect=[
                  self.process_table(process, leader=None), self.process_table(process)]) as scan,
              patch("handoffctl.supervise.os.killpg") as killpg,
              patch("handoffctl.supervise.os.waitpid") as waitpid):
            with self.assertRaises(SupervisorError):
                self.worker("pass")
        self.assertEqual(scan.call_count, 1)
        killpg.assert_not_called()
        waitpid.assert_not_called()

    def test_callback_crossing_deadline_cannot_turn_unknown_exit_into_success(self):
        def occupy_observer(_sample):
            (self.cwd / "exit-worker").touch()
            time.sleep(0.65)

        with self.assertRaises(SupervisorError):
            self.worker("import pathlib,time\n"
                        "while not pathlib.Path('exit-worker').exists(): time.sleep(0.005)\n",
                        observe_after=0, timeout=0.5, on_observation=occupy_observer)

    def test_callback_crossing_deadline_still_cancels_an_observed_live_worker(self):
        def occupy_observer(_sample):
            time.sleep(0.65)

        report = self.worker("import time; time.sleep(3)", observe_after=0, timeout=0.5,
                             on_observation=occupy_observer)
        self.assertEqual((report["reason"], report["exit_code"], report["child_returncode"]),
                         ("DEADLINE", 124, -signal.SIGKILL))

    def test_snapshot_crossing_deadline_cannot_establish_an_on_time_exit(self):
        process = self.mock_worker()
        sample = self.process_table(process)
        now = 0.0

        def slow_sample(*args, **kwargs):
            nonlocal now
            now = 0.6
            return sample

        with (patch("handoffctl.supervise.time.monotonic", side_effect=lambda: now),
              patch("handoffctl.supervise.subprocess.Popen", return_value=process),
              patch("handoffctl.supervise.subprocess.run", side_effect=slow_sample),
              patch("handoffctl.supervise.os.killpg"),
              patch("handoffctl.supervise.os.waitpid", return_value=(process.pid, 0))):
            with self.assertRaisesRegex(SupervisorError, "exit was not observed before"):
                self.worker("pass", timeout=0.5)

    def test_receiver_hashes_raw_input_and_flooded_stderr_cannot_deadlock(self):
        prompt = ("\u5514\u597d\u6539\r\n\n" * 20_000).encode("utf-8") + b"\x00\n"
        program = (
            "import hashlib,json,pathlib,sys; "
            "sys.stderr.buffer.write(b'x'*1024**2); sys.stdout.buffer.write(b'y'*1024**2); "
            "raw=sys.stdin.buffer.read(); "
            "pathlib.Path('receipt.json').write_text(json.dumps([len(raw),hashlib.sha256(raw).hexdigest()]))"
        )
        report = self.worker(program, prompt=prompt)
        self.assertEqual(json.loads((self.cwd / "receipt.json").read_bytes()),
                         [len(prompt), hashlib.sha256(prompt).hexdigest()])
        self.assertEqual((report["exit_code"], report["child_returncode"], report["reason"]),
                         (0, 0, "EXITED"))
        self.assertIsNone(report["observation"])
        self.assertLess(len(json.dumps(report)), 1_000)
        self.assertLessEqual(datetime.datetime.fromisoformat(report["started_at"]),
                             datetime.datetime.fromisoformat(report["finished_at"]))

    def test_nonzero_and_worker_124_stay_worker_exit_codes(self):
        for code in (19, 124):
            with self.subTest(code=code):
                report = self.worker(f"import sys; sys.exit({code})")
                self.assertEqual((report["reason"], report["exit_code"], report["child_returncode"]),
                                 ("EXITED", code, code))

    def test_signalled_child_preserves_signal_and_shell_style_exit(self):
        report = self.worker("import os,signal; os.kill(os.getpid(), signal.SIGTERM)")
        self.assertEqual(report["reason"], "EXITED")
        self.assertEqual(report["exit_code"], 128 + signal.SIGTERM)
        self.assertEqual(report["child_returncode"], -signal.SIGTERM)

    def test_environment_does_not_copy_operator_values(self):
        with patch.dict(os.environ, {"HANDOFF_TEST_VALUE": "local-only"}):
            report = self.worker("import os,sys; sys.exit(int('HANDOFF_TEST_VALUE' in os.environ))")
        self.assertEqual(report["exit_code"], 0)

    def test_one_actual_observation_reaches_callback_and_is_timestamped(self):
        samples = []
        before = datetime.datetime.now(datetime.timezone.utc)
        report = self.worker("import time; time.sleep(0.18)", observe_after=0.04,
                             on_observation=samples.append)
        after = datetime.datetime.now(datetime.timezone.utc)
        self.assertEqual(samples, [report["observation"]])
        self.assertEqual(samples[0]["state"], "RUNNING_AT_OBSERVATION")
        self.assertGreaterEqual(samples[0]["elapsed_seconds"], 0.04)
        when = datetime.datetime.fromisoformat(samples[0]["observed_at"])
        self.assertEqual(when.utcoffset(), datetime.timedelta(0))
        self.assertLessEqual(before, when)
        self.assertLessEqual(when, after)

    def test_delay_past_checkpoint_does_not_invent_a_running_observation(self):
        actual_popen = subprocess.Popen

        def parent_resumes_after_exit(*args, **kwargs):
            proc = actual_popen(*args, **kwargs)
            if args[0][0] != sys.executable:
                return proc
            deadline = time.monotonic() + 3
            while True:
                result = subprocess.run(["/bin/ps", "-e", "-o", "pid=,stat="],
                                        capture_output=True, text=True, check=True, timeout=0.25)
                if any(pid == str(proc.pid) and state.startswith("Z")
                       for pid, state in map(str.split, result.stdout.splitlines())):
                    return proc
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(args[0], 3)
                time.sleep(0.001)

        with patch("handoffctl.supervise.subprocess.Popen", side_effect=parent_resumes_after_exit):
            samples = []
            report = self.worker("import time; time.sleep(0.04)", observe_after=0.01,
                                 on_observation=samples.append)
        self.assertGreaterEqual(report["elapsed_seconds"], 0.04)
        self.assertEqual(report["exit_code"], 0)
        self.assertIsNone(report["observation"])
        self.assertEqual(samples, [])

    def test_deadline_stops_the_work_group_including_its_local_helper(self):
        import fcntl

        program = """\
import fcntl, os, pathlib, time
if os.fork() == 0:
    with pathlib.Path('helper.lock').open('w') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        pathlib.Path('helper.ready').touch()
        time.sleep(4)
else:
    time.sleep(4)
"""
        samples = []
        report = self.worker(program, observe_after=0.04, timeout=0.4, on_observation=samples.append)
        self.assertEqual((report["reason"], report["exit_code"]), ("DEADLINE", 124))
        self.assertGreaterEqual(report["elapsed_seconds"], 0.4)
        self.assertLess(report["elapsed_seconds"], 3)
        self.assertEqual(len(samples), 1)
        self.assertTrue((self.cwd / "helper.ready").exists())
        with (self.cwd / "helper.lock").open("r") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_worker_exit_stops_a_background_helper_before_reporting_completion(self):
        import fcntl

        program = """\
import fcntl, os, pathlib, time
if os.fork() == 0:
    with pathlib.Path('helper.lock').open('w') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        pathlib.Path('helper.ready').touch()
        time.sleep(5)
else:
    until = time.monotonic() + 2
    while not pathlib.Path('helper.ready').exists():
        if time.monotonic() >= until:
            raise SystemExit('helper did not become ready')
        time.sleep(0.01)
"""
        started = time.monotonic()
        report = self.worker(program, observe_after=0, timeout=2)
        self.assertEqual((report["reason"], report["exit_code"], report["child_returncode"]),
                         ("EXITED", 0, 0))
        self.assertLess(time.monotonic() - started, 2)
        with (self.cwd / "helper.lock").open("r") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.fail("a background helper survived worker completion")

    def test_observer_interrupt_reaps_the_child_and_surfaces_error(self):
        actual_popen = subprocess.Popen
        children = []

        def track_child(*args, **kwargs):
            proc = actual_popen(*args, **kwargs)
            if args[0][0] == sys.executable:
                children.append(proc)
            return proc

        def stopped(_sample):
            raise KeyboardInterrupt()

        with patch("handoffctl.supervise.subprocess.Popen", side_effect=track_child):
            with self.assertRaises(KeyboardInterrupt):
                self.worker("import time; time.sleep(3)", observe_after=0,
                            on_observation=stopped)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)

    def test_invalid_budget_or_relative_executable_does_not_spawn(self):
        with patch("handoffctl.supervise.subprocess.Popen") as popen:
            for observe_after, timeout in ((float("nan"), 1), (-1, 1), (1, float("inf")), (1, 0)):
                with self.subTest(observe_after=observe_after, timeout=timeout):
                    with self.assertRaises(ValueError):
                        self.worker("pass", observe_after=observe_after, timeout=timeout)
            with self.assertRaises(ValueError):
                supervise(["python3", "-c", "pass"], cwd=self.cwd, prompt=b"",
                          observe_after=1, timeout=1)
            popen.assert_not_called()

    def test_missing_worker_is_not_reported_as_success(self):
        with self.assertRaises(FileNotFoundError):
            supervise([str(self.cwd / "absent")], cwd=self.cwd, prompt=b"",
                      observe_after=1, timeout=2)
