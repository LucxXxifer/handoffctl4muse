import hashlib
import io
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
import zipfile
from contextlib import closing, redirect_stdout
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / 'src'
RC1_PILOT_NAME = 'handoffctl-0.1.0rc1-muse-pilot.zip'
sys.path.insert(0, str(SOURCE))

from handoffctl.cli import main
from handoffctl.ledger import Store


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / 'private'
        self.input = self.root / 'source'
        self.job = self.input / 'job'
        self.job.mkdir(parents=True)
        (self.job / 'spec.md').write_bytes('唔好改原檔。\r\n'.encode())
        (self.job / 'protected.txt').write_bytes(b'keep\n')
        (self.job / 'settings.csv').write_bytes(b'setting,value\nretry,17\n')
        self.bundle = self.root / 'bundle.json'

    def cli(self, *args, rc=0):
        proc = subprocess.run(
            [sys.executable, '-B', '-m', 'handoffctl', '--state', str(self.state), *map(str, args)],
            cwd=self.root, capture_output=True, timeout=12,
            env={**os.environ, 'PYTHONPATH': str(SOURCE)},
        )
        self.assertEqual(proc.returncode, rc, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def register(self, adapter='files'):
        packed = self.cli('pack', '--root', self.input, '--prompt', 'job/spec.md',
                          '--file', 'job/settings.csv', '--file', 'job/protected.txt', '--out', self.bundle)
        self.pin = packed['bundle_sha256']
        self.assertEqual(self.pin, hashlib.sha256(self.bundle.read_bytes()).hexdigest())
        self.submit = ('submit', 'SAMPLE', '--bundle', self.bundle, '--sha256', self.pin, '--adapter', adapter)
        self.assertTrue(self.cli(*self.submit)['created'])

    def run_locked_probe_to_deadline(self, key):
        import fcntl

        gate = self.root / 'hold-worker.lock'
        worker = [sys.executable, '-I', '-c',
                  'import fcntl, sys\nwith open(sys.argv[1]) as gate: fcntl.flock(gate, fcntl.LOCK_EX)', str(gate)]
        output = io.StringIO()
        with gate.open('w') as hold:
            fcntl.flock(hold, fcntl.LOCK_EX)
            with (patch('handoffctl.workflow._worker_argv', return_value=worker),
                  redirect_stdout(output)):
                code = main(['--state', str(self.state), 'run-probe', key, '--timeout', '0.5'])
        result = json.loads(output.getvalue())
        self.assertEqual(code, 124, result)
        self.assertEqual(result['state'], 'TIMED_OUT')
        return result

    def test_manual_handoff_checks_actual_bytes_before_close(self):
        self.register()
        dest = self.root / 'receiver'
        self.assertTrue(self.cli('checkout', 'SAMPLE', '--out', dest)['new_delivery'])
        self.assertEqual((dest / 'job/spec.md').read_bytes(), (self.job / 'spec.md').read_bytes())
        receipt = self.root / 'receipt.json'
        received = self.root / 'actual-prompt'
        received.write_bytes((self.job / 'spec.md').read_bytes().replace(b'\r\n', b'\n'))
        args = ('receipt', 'SAMPLE', '--bundle', self.bundle, '--sha256', self.pin, '--root', dest,
                '--received-prompt', received, '--worker-id', 'manual-1', '--out', receipt)
        self.assertEqual(self.cli(*args, rc=3)['error'], 'MISMATCH')
        self.assertFalse(receipt.exists())
        received.write_bytes((self.job / 'spec.md').read_bytes())
        (dest / 'job/protected.txt').write_bytes(b'changed\n')
        self.assertEqual(self.cli(*args, rc=3)['error'], 'MISMATCH')
        (dest / 'job/protected.txt').write_bytes(b'keep\n')
        self.cli(*args)
        close = ('finish', 'SAMPLE', '--receipt', receipt, '--exit-code', 0)
        result = self.cli(*close)
        self.assertEqual(result['state'], 'SUCCEEDED')
        self.assertEqual(self.cli(*close)['finished_at'], result['finished_at'])
        self.assertEqual(result['evidence']['outcome_source'], 'OPERATOR_REPORTED')
        self.assertEqual(result['evidence']['task_outputs'], 'NOT_TESTED')
        self.assertEqual(self.cli('verify-probe', 'SAMPLE', rc=3)['error'], 'CONFLICT')
        again = self.root / 'again'
        self.assertFalse(self.cli('checkout', 'SAMPLE', '--out', again)['new_delivery'])
        self.assertFalse(again.exists())

    def test_status_and_doctor_no_state_creation(self):
        self.assertTrue(self.cli('doctor')['ok'])
        self.assertEqual(self.cli('status', 'missing', rc=4)['error'], 'NOT_FOUND')
        self.assertFalse(self.state.exists())

    def test_compare_is_byte_exact_and_bounded(self):
        text = self.job / 'spec.md'
        self.assertTrue(self.cli('compare', text, text)['identical'])
        other = self.root / 'changed'
        other.write_bytes(text.read_bytes().rstrip(b'\r\n'))
        mismatch = self.cli('compare', text, other, rc=3)
        self.assertFalse(mismatch['identical'])
        self.assertNotIn('唔好', json.dumps(mismatch, ensure_ascii=False))

    def test_same_key_cannot_change_adapter_or_unpin_content(self):
        self.register()
        self.assertFalse(self.cli(*self.submit)['created'])
        self.assertEqual(self.cli(*self.submit[:-1], 'probe', rc=3)['error'], 'CONFLICT')
        values = list(self.submit)
        values[values.index('--sha256') + 1] = '0' * 64
        self.assertEqual(self.cli(*values, rc=3)['error'], 'MISMATCH')
        self.assertEqual(self.cli('run-probe', 'SAMPLE', rc=3)['error'], 'CONFLICT')
        self.assertEqual(self.cli('status', 'SAMPLE')['claim_count'], 0)

    def test_lost_reply_readback_does_not_repeat_effect(self):
        self.register('probe')
        result = self.cli('run-probe', 'SAMPLE', '--observe-after', '0', '--timeout', '3')
        self.assertTrue(result['new_delivery'])
        self.assertEqual(result['evidence']['prompt_forwarding'], 'PASS')
        self.assertEqual(result['evidence']['task_outputs'], 'PASS')
        self.assertEqual(result['last_worker_observation']['state'], 'RUNNING_AT_OBSERVATION')
        self.assertEqual(result['evidence']['result_sha256'], hashlib.sha256(b'retry=17\n').hexdigest())
        self.assertFalse(self.cli(*self.submit)['created'])
        found = self.cli('run-probe', 'SAMPLE')
        self.assertFalse(found['new_delivery'])
        self.assertEqual(found['claim_count'], 1)
        self.assertEqual(self.cli('observe', 'SAMPLE')['last_observation']['worker_liveness'], 'UNKNOWN')
        effects = list(self.state.glob('runs/*/trial/effects.log'))
        self.assertEqual([path.read_bytes() for path in effects], [b'applied\n'])

    def test_real_deadline_and_replayed_failure_preserve_exit(self):
        self.register('probe')
        timed = self.run_locked_probe_to_deadline('SAMPLE')
        supervision = timed['evidence']['supervision']
        self.assertEqual((supervision['reason'], supervision['child_returncode']), ('DEADLINE', -signal.SIGKILL))
        second = self.cli('run-probe', 'SAMPLE', rc=124)
        self.assertFalse(second['new_delivery'])
        self.assertEqual(second['claim_count'], 1)

    def test_worker_error_is_not_ok(self):
        (self.job / 'settings.csv').write_bytes(b'setting,value\nretry,1\nretry,3\n')
        self.register('probe')
        result = self.cli('run-probe', 'SAMPLE', rc=65)
        self.assertEqual(result['state'], 'FAILED')
        self.assertEqual(self.cli('verify-probe', 'SAMPLE', rc=3)['error'], 'CONFLICT')
        self.assertFalse((self.state / 'unused').exists())

    def test_supervisor_cleanup_failure_is_structured_unresolved_and_not_retried(self):
        self.register('probe')
        parent = os.getpid()
        worker = SimpleNamespace(pid=parent + 1, returncode=None)
        leader = f'{parent} 1 {parent} S\n{worker.pid} {parent} {worker.pid}'
        quiescent = leader + ' Z\n'
        with_helper = leader + f' S\n{worker.pid + 1} 1 {worker.pid} S\n'
        samples = [subprocess.CompletedProcess([], 0, rows, '')
                   for rows in (with_helper, quiescent, quiescent, quiescent)]
        output = io.StringIO()
        with (patch('handoffctl.supervise.subprocess.Popen', return_value=worker),
              patch('handoffctl.supervise.subprocess.run', side_effect=samples),
              patch('handoffctl.supervise.os.killpg', side_effect=PermissionError) as killpg,
              patch('handoffctl.supervise.os.waitpid', return_value=(worker.pid, 0)) as waitpid,
              redirect_stdout(output)):
            code = main(['--state', str(self.state), 'run-probe', 'SAMPLE'])
        result = json.loads(output.getvalue())
        self.assertEqual((code, result.get('error')), (3, 'UNRESOLVED'))
        self.assertEqual(result['message'], 'could not verify worker exit or group cleanup. Keep the original job.')
        killpg.assert_called_once_with(worker.pid, signal.SIGKILL)
        waitpid.assert_called_once_with(worker.pid, os.WNOHANG)
        status = self.cli('status', 'SAMPLE')
        self.assertEqual((status['state'], status['claim_count']), ('CLAIMED', 1))
        self.assertIsNone(status['exit_code'])
        self.assertFalse(list((self.state / 'claims').glob('*.outcome')))
        self.assertEqual(self.cli('reconcile', 'SAMPLE', rc=3)['error'], 'UNRESOLVED')
        replay = self.cli('run-probe', 'SAMPLE', rc=3)
        self.assertEqual(replay['error'], 'CONFLICT')
        self.assertEqual(self.cli('status', 'SAMPLE')['claim_count'], 1)

    def test_busy_worker_observation_fails_fast_and_cleans_up(self):
        self.register('probe')
        worker = [sys.executable, '-I', '-c', 'import time; time.sleep(4)']
        original_popen = subprocess.Popen
        original_record_running = Store.record_running
        attempts = []
        children = []

        def track_worker(*args, **kwargs):
            process = original_popen(*args, **kwargs)
            if args[0] == worker:
                children.append(process)
            return process

        def record_while_busy(store, *args, **kwargs):
            with closing(sqlite3.connect(self.state / 'ledger.sqlite3', isolation_level=None)) as blocker:
                blocker.execute('BEGIN IMMEDIATE')
                start = time.monotonic()
                try:
                    return original_record_running(store, *args, **kwargs)
                finally:
                    attempts.append(time.monotonic() - start)

        output = io.StringIO()
        with (patch('handoffctl.workflow._worker_argv', return_value=worker),
              patch('handoffctl.workflow.Store.record_running', new=record_while_busy),
              patch('handoffctl.supervise.subprocess.Popen', side_effect=track_worker),
              redirect_stdout(output)):
            code = main(['--state', str(self.state), 'run-probe', 'SAMPLE',
                         '--observe-after', '0', '--timeout', '2'])

        self.assertEqual((code, json.loads(output.getvalue())['error']), (74, 'STORE_ERROR'))
        elapsed, = attempts
        self.assertLess(elapsed, 1.5)
        child, = children
        self.assertEqual(child.returncode, -signal.SIGKILL)
        status = self.cli('status', 'SAMPLE')
        self.assertEqual((status['state'], status['claim_count']), ('CLAIMED', 1))
        self.assertIsNone(status['last_worker_observation'])
        self.assertFalse(list((self.state / 'claims').glob('*.outcome')))
        self.assertEqual(self.cli('run-probe', 'SAMPLE', rc=3)['error'], 'CONFLICT')

    def test_running_observation_is_queryable_before_the_worker_exits(self):
        self.register('probe')
        worker = [sys.executable, '-I', '-c',
                  "import pathlib,time\nwhile not pathlib.Path('finish-test').exists(): time.sleep(0.01)\n"
                  "raise SystemExit(23)"]
        original = Store.record_running
        live = []

        def record_and_read(store, key, **kwargs):
            saved = original(store, key, **kwargs)
            status = self.cli('status', key, '--local')
            live.append(status)
            (Path(status['local']['run_dir']) / 'finish-test').touch()
            return saved

        output = io.StringIO()
        with (patch('handoffctl.workflow._worker_argv', return_value=worker),
              patch('handoffctl.workflow.Store.record_running', new=record_and_read),
              redirect_stdout(output)):
            code = main(['--state', str(self.state), 'run-probe', 'SAMPLE',
                         '--observe-after', '0', '--timeout', '3'])

        status, = live
        finished = json.loads(output.getvalue())
        self.assertEqual((status['state'], status['claim_count']), ('CLAIMED', 1))
        self.assertEqual(status['last_worker_observation']['state'], 'RUNNING_AT_OBSERVATION')
        self.assertEqual((code, finished.get('state')), (23, 'FAILED'), finished)
        self.assertEqual(finished['last_worker_observation'], status['last_worker_observation'])

    def test_held_delivery_cannot_be_claimed_again(self):
        self.register()
        self.cli('checkout', 'SAMPLE', '--out', self.root / 'first')
        refused = self.cli('checkout', 'SAMPLE', '--out', self.root / 'second', rc=3)
        self.assertFalse(refused['new_delivery'])
        self.assertEqual(refused['worker_liveness'], 'UNKNOWN')
        self.assertFalse((self.root / 'second').exists())

    def test_worker_digest_is_bound_to_key_and_bundle(self):
        self.register()
        self.cli('checkout', 'SAMPLE', '--out', self.root / 'recv')
        receipt = self.root / 'receipt'
        self.cli('receipt', 'OTHER', '--bundle', self.bundle, '--sha256', self.pin,
                 '--root', self.root / 'recv', '--received-prompt', self.job / 'spec.md',
                 '--worker-id', 'r1', '--out', receipt)
        self.assertEqual(self.cli('finish', 'SAMPLE', '--receipt', receipt, '--exit-code', 0, rc=3)['error'], 'MISMATCH')
        self.assertEqual(self.cli('status', 'SAMPLE')['state'], 'CLAIMED')

    def test_global_arguments_return_structured_errors(self):
        self.assertEqual(self.cli('run-probe', 'x', '--timeout', 'bad', rc=2)['error'], 'USAGE')

    def test_private_lookup_can_find_the_delivery_after_a_lost_response(self):
        self.register()
        dest = self.root / 'delivery'
        self.cli('checkout', 'SAMPLE', '--out', dest)
        self.assertNotIn(str(dest), json.dumps(self.cli('status', 'SAMPLE')))
        self.assertEqual(self.cli('status', 'SAMPLE', '--local')['local']['checkout_destination'], str(dest))

    def stop_before_finish(self):
        from unittest.mock import patch
        from handoffctl.workflow import Workflow
        with patch('handoffctl.ledger.Store.finish', side_effect=InterruptedError()):
            with self.assertRaises(InterruptedError):
                Workflow(self.state).probe('SAMPLE', 0, 3)
        run = self.state / 'runs' / hashlib.sha256(b'SAMPLE').hexdigest()
        self.assertEqual((run / 'trial/effects.log').read_bytes(), b'applied\n')
        return run

    def test_reconcile_commits_verified_exit_after_crash_without_reexecuting(self):
        self.register('probe')
        run = self.stop_before_finish()
        self.assertEqual(self.cli('status', 'SAMPLE', '--local')['local']['run_dir'], str(run))
        self.assertEqual(self.cli('run-probe', 'SAMPLE', rc=3)['state'], 'CLAIMED')
        result = self.cli('reconcile', 'SAMPLE')
        self.assertTrue(result['reconciled'])
        self.assertFalse(result['new_delivery'])
        self.assertEqual((result['claim_count'], result['state'], result['evidence']['effect_lines']),
                         (1, 'SUCCEEDED', 1))
        self.assertEqual(self.cli('reconcile', 'SAMPLE')['finished_at'], result['finished_at'])
        self.assertEqual((run / 'trial/effects.log').read_bytes(), b'applied\n')

    def test_reconcile_refuses_missing_exit_or_changed_output(self):
        self.register('probe')
        run = self.stop_before_finish()
        (run / 'trial/result.txt').write_bytes(b'retry=18\n')
        self.assertEqual(self.cli('reconcile', 'SAMPLE', rc=3)['error'], 'MISMATCH')
        (run / 'trial/result.txt').write_bytes(b'retry=17\n')
        stamp, = (self.state / 'claims').glob('*.outcome')
        original = stamp.read_bytes()
        stamp.write_bytes(original.replace(b'LOCAL_FIXED_PROCESS', b'OTHER_PROCESS'))
        self.assertEqual(self.cli('reconcile', 'SAMPLE', rc=3)['error'], 'MISMATCH')
        stamp.unlink()
        self.assertEqual(self.cli('reconcile', 'SAMPLE', rc=3)['error'], 'UNRESOLVED')
        self.assertEqual(self.cli('status', 'SAMPLE')['state'], 'CLAIMED')
        self.assertEqual((run / 'trial/effects.log').read_bytes(), b'applied\n')


    def test_verify_probe_detects_lost_receipt_on_original_succeeded_key(self):
        self.register('probe')
        first = self.cli('run-probe', 'SAMPLE', '--observe-after', '0')
        state = self.cli('status', 'SAMPLE')
        run = Path(self.cli('status', 'SAMPLE', '--local')['local']['run_dir'])
        receipt = run / 'worker-receipt.json'
        saved = self.root / 'saved-receipt'
        receipt.rename(saved)
        self.assertEqual(self.cli('status', 'SAMPLE')['state'], 'SUCCEEDED')
        self.assertEqual(self.cli('run-probe', 'SAMPLE')['evidence'], first['evidence'])
        self.assertEqual(self.cli('verify-probe', 'SAMPLE', rc=3)['error'], 'MISMATCH')
        self.assertFalse(receipt.exists())
        saved.rename(receipt)
        ledger = self.state / 'ledger.sqlite3'
        before = ledger.stat().st_mtime_ns, ledger.read_bytes()
        checked = self.cli('verify-probe', 'SAMPLE')
        self.assertEqual(checked, {**state, 'new_delivery': False, 'artifact_check': 'PASS'})
        self.assertEqual((checked['key'], checked['claim_count'], checked['finished_at']),
                         ('SAMPLE', 1, first['finished_at']))
        self.assertEqual(checked['evidence'], first['evidence'])
        self.assertEqual(self.cli('status', 'SAMPLE'), state)
        self.assertEqual((ledger.stat().st_mtime_ns, ledger.read_bytes()), before)
        self.assertEqual((run / 'trial/effects.log').read_bytes(), b'applied\n')

    def test_verify_probe_reads_rc1_ledger_without_mutating_it(self):
        configured = os.environ.get('HANDOFFCTL_RC1_PILOT')
        if configured is None:
            self.skipTest('supply the immutable RC1 pilot via HANDOFFCTL_RC1_PILOT')
        pilot = Path(configured)
        self.assertTrue(pilot.is_file(), 'HANDOFFCTL_RC1_PILOT must identify the immutable RC1 pilot ZIP')
        with pilot.open('rb') as stream:
            pilot_bytes = stream.read(89466 + 1)
        self.assertEqual(hashlib.sha256(pilot_bytes).hexdigest(),
                         'dc41179eabbda410068fbcdc45c170483f01f94475bd9cac97aa6a83bfad0924')
        with zipfile.ZipFile(io.BytesIO(pilot_bytes)) as archive:
            app_bytes = archive.read('handoffctl.pyz')
            bundle_bytes = archive.read('job.bundle.json')
        self.assertEqual(hashlib.sha256(app_bytes).hexdigest(),
                         '270b1a5d8c74b2b1f4f1c2fe6f3eac8a34de7442e399d4b0e3c821f18ccab9b4')
        bundle_pin = hashlib.sha256(bundle_bytes).hexdigest()
        self.assertEqual(bundle_pin, '37f8e7c40c091ca15c5f869376b3b0036f8b745f785099f0ec74b21cfafa4921')
        app_path = self.root / 'old-handoffctl.pyz'
        app_path.write_bytes(app_bytes)
        bundle_path = self.root / 'old-job.bundle.json'
        bundle_path.write_bytes(bundle_bytes)

        def rc1(*args):
            proc = subprocess.run(
                [sys.executable, '-I', '-B', str(app_path), '--state', str(self.state), *args],
                cwd=self.root, capture_output=True, timeout=12,
            )
            self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
            return json.loads(proc.stdout)

        key = 'RC1_COMPAT'
        submitted = rc1('submit', key, '--adapter', 'probe', '--bundle', str(bundle_path),
                        '--sha256', bundle_pin)
        self.assertTrue(submitted['created'])
        first = rc1('run-probe', key, '--observe-after', '0', '--timeout', '5')
        self.assertEqual((first['state'], first['claim_count'], first['evidence']['task_outputs']),
                         ('SUCCEEDED', 1, 'PASS'))

        ledger = self.state / 'ledger.sqlite3'
        before = ledger.stat().st_mtime_ns, ledger.read_bytes()
        checked = self.cli('verify-probe', key)
        self.assertEqual(checked['artifact_check'], 'PASS')
        self.assertEqual((checked['key'], checked['state'], checked['claim_count'], checked['new_delivery']),
                         (key, 'SUCCEEDED', 1, False))
        self.assertEqual((checked['finished_at'], checked['evidence']), (first['finished_at'], first['evidence']))
        self.assertEqual((ledger.stat().st_mtime_ns, ledger.read_bytes()), before)
        self.assertEqual(rc1('run-probe', key)['claim_count'], 1)

    def test_verify_probe_checks_retained_inputs_outputs_and_receipt_bytes(self):
        self.register('probe')
        self.cli('run-probe', 'SAMPLE')
        run = Path(self.cli('status', 'SAMPLE', '--local')['local']['run_dir'])
        stamp, = (self.state / 'claims').glob('*.outcome')
        for path in (self.state / 'bundles' / self.pin, run / 'input.bundle.json', stamp,
                     run / 'worker-receipt.json', run / 'input/job/spec.md', run / 'input/job/settings.csv',
                     run / 'input/job/protected.txt', run / 'trial/result.txt', run / 'trial/effects.log'):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_bytes(original + b'\n')
                self.assertEqual(self.cli('verify-probe', 'SAMPLE', rc=3)['error'], 'MISMATCH')
                self.assertEqual(path.read_bytes(), original + b'\n')
                path.write_bytes(original)
        for folder in (run / 'input', run / 'input/job', run / 'trial'):
            with self.subTest(folder=folder.name):
                extra = folder / 'unexpected'
                extra.touch()
                self.assertEqual(self.cli('verify-probe', 'SAMPLE', rc=3)['error'], 'MISMATCH')
                extra.unlink()
        self.assertEqual(self.cli('verify-probe', 'SAMPLE')['claim_count'], 1)

    def test_verify_probe_checks_ledger_evidence_against_retained_proof(self):
        import sqlite3
        from contextlib import closing
        self.register('probe')
        result = self.cli('run-probe', 'SAMPLE')
        altered = {**result['evidence'], 'receipt_sha256': '0' * 64}
        with closing(sqlite3.connect(self.state / 'ledger.sqlite3')) as db:
            db.execute('UPDATE jobs SET evidence = ? WHERE key = ?', (json.dumps(altered), 'SAMPLE'))
            db.commit()
        self.assertEqual(self.cli('verify-probe', 'SAMPLE', rc=3)['error'], 'MISMATCH')
        self.assertEqual(self.cli('status', 'SAMPLE')['evidence'], altered)

    def test_verify_probe_refuses_absent_queued_claimed_and_failed(self):
        self.assertEqual(self.cli('verify-probe', 'SAMPLE', rc=4)['error'], 'NOT_FOUND')
        self.assertFalse(self.state.exists())
        self.state.mkdir(mode=0o700)
        self.assertEqual(self.cli('verify-probe', 'SAMPLE', rc=4)['error'], 'NOT_FOUND')
        self.assertEqual(list(self.state.iterdir()), [])
        self.register('probe')
        self.assertEqual(self.cli('verify-probe', 'UNKNOWN', rc=4)['error'], 'NOT_FOUND')
        self.assertEqual(self.cli('verify-probe', 'SAMPLE', rc=3)['error'], 'CONFLICT')
        self.assertEqual(self.cli('status', 'SAMPLE')['claim_count'], 0)
        self.stop_before_finish()
        self.assertEqual(self.cli('verify-probe', 'SAMPLE', rc=3)['error'], 'CONFLICT')
        self.assertEqual(self.cli('status', 'SAMPLE')['state'], 'CLAIMED')
        self.cli('submit', 'LATE', '--bundle', self.bundle, '--sha256', self.pin, '--adapter', 'probe')
        self.run_locked_probe_to_deadline('LATE')
        self.assertEqual(self.cli('verify-probe', 'LATE', rc=3)['error'], 'CONFLICT')
        self.cli('submit', 'MANUAL', '--bundle', self.bundle, '--sha256', self.pin, '--adapter', 'files')
        self.assertEqual(self.cli('verify-probe', 'MANUAL', rc=3)['error'], 'CONFLICT')

    def test_rc1_compatibility_test_skips_without_explicit_pilot_even_when_neighbor_exists(self):
        with tempfile.TemporaryDirectory() as temporary:
            candidate = Path(temporary) / 'checkout' / 'src'
            candidate.mkdir(parents=True)
            fallback = candidate.parent.parent / RC1_PILOT_NAME
            fallback.write_bytes(b'private historical pilot')
            with patch.object(sys.modules[__name__], 'SOURCE', candidate), patch.dict(os.environ):
                os.environ.pop('HANDOFFCTL_RC1_PILOT', None)
                case = WorkflowTests('test_verify_probe_reads_rc1_ledger_without_mutating_it')
                suite = unittest.TestSuite([case])
                result = unittest.TestResult()
                suite.run(result)
            self.assertEqual(len(result.skipped), 1)
            self.assertFalse(result.failures)
            self.assertFalse(result.errors)


class DirectProbeTests(unittest.TestCase):
    def prepare(self, csv_data=b'setting,value\nretry,000\n'):
        from handoffctl.bundle import freeze, materialize, write_new

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        private = Path(temporary.name).resolve()
        source = private / 'source'
        job = source / 'job'
        job.mkdir(parents=True)
        self.prompt = '保留原文\r\n\n'.encode()
        (job / 'spec.md').write_bytes(self.prompt)
        (job / 'settings.csv').write_bytes(csv_data)
        (job / 'protected.txt').write_bytes(b'\x00keep\n')
        self.run_dir = private / 'run'
        self.run_dir.mkdir(mode=0o700)
        raw = freeze(source, 'job/spec.md', ['job/protected.txt', 'job/settings.csv'])
        materialize(raw, self.run_dir / 'input')
        write_new(self.run_dir / 'input.bundle.json', raw)
        self.pin = hashlib.sha256(raw).hexdigest()

    def execute(self, message):
        return subprocess.run(
            [sys.executable, '-B', '-m', 'handoffctl.probe_worker', 'OFFLINE', self.pin],
            input=message, cwd=self.run_dir, capture_output=True, timeout=6,
            env={**os.environ, 'PYTHONPATH': str(SOURCE)},
        )

    def test_normalizes_decimal_zero_and_refuses_replay_in_same_directory(self):
        self.prepare(b'setting,value\r\nretry,000\r\n')
        (self.run_dir / 'trial').mkdir(mode=0o700)
        proc = self.execute(self.prompt)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.run_dir / 'worker-receipt.json').is_file())
        original = {path: path.read_bytes() for path in (self.run_dir / 'trial').iterdir()}
        self.assertEqual({path.name: data for path, data in original.items()},
                         {'effects.log': b'applied\n', 'result.txt': b'retry=0\n'})
        self.assertEqual(self.execute(self.prompt).returncode, 65)
        for path, data in original.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertEqual((self.run_dir / 'input/job/protected.txt').read_bytes(), b'\x00keep\n')

    def test_changed_prompt_or_pinned_input_cannot_produce_receipt_or_effect(self):
        for changed in ('prompt', 'attachment', 'pin'):
            with self.subTest(changed=changed):
                self.prepare()
                delivered = self.prompt
                if changed == 'prompt':
                    delivered = self.prompt.replace(b'\r\n', b'\n')
                elif changed == 'attachment':
                    (self.run_dir / 'input/job/settings.csv').write_bytes(b'setting,value\nretry,7\n')
                else:
                    self.pin = '0' * 64
                self.assertEqual(self.execute(delivered).returncode, 65)
                self.assertFalse((self.run_dir / 'worker-receipt.json').exists())
                self.assertFalse((self.run_dir / 'trial/effects.log').exists())

    def test_malformed_csv_leaves_receipt_and_zero_task_effects(self):
        for csv_data in (b'setting,value\nretry,-3\n', b'setting,value\nother,1\n',
                         b'setting,value\nretry,0\nretry,1\n', b'wrong,column\nretry,1\n'):
            with self.subTest(csv_data=csv_data):
                self.prepare(csv_data)
                proc = self.execute(self.prompt)
                self.assertEqual(proc.returncode, 65, proc.stderr)
                self.assertTrue((self.run_dir / 'worker-receipt.json').is_file())
                self.assertFalse((self.run_dir / 'trial/result.txt').exists())
                self.assertFalse((self.run_dir / 'trial/effects.log').exists())
