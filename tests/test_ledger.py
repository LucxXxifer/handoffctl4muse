import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from handoffctl.ledger import LedgerError, Store


def race_for_work(path, start, results):
    try:
        start.wait(timeout=15)
        store = Store(Path(path))
        submitted = store.submit("shared", {"prompt_digest": "abc"})
        claimed = store.claim("shared")
        results.put((submitted["created"], claimed["acquired"], "claim_token" in claimed))
    except Exception as error:
        results.put(("error", type(error).__name__, str(error)))


def stop_after_worker_poll(path):
    store = Store(Path(path))
    claim = store.claim("one")
    store.record_running("one", token=claim["claim_token"],
                         observed_at=datetime.now(timezone.utc).isoformat(), elapsed_seconds=0.1)
    os._exit(23)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "state" / "jobs.sqlite3"
        self.store = Store(self.path)

    def assertCode(self, code, action, *args, **kwargs):
        with self.assertRaises(LedgerError) as caught:
            action(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def test_missing_key_operations_do_not_create_state(self):
        for action in (self.store.lookup, self.store.claim, self.store.observe):
            self.assertCode("NOT_FOUND", action, "missing")
        self.assertFalse(self.path.parent.exists())
        self.store.submit("one", {})
        self.assertCode("NOT_FOUND", self.store.lookup, "another")

    def test_same_manifest_replays_original_key_changed_manifest_conflicts(self):
        first = self.store.submit("one", {"b": [2], "a": 1})
        self.assertTrue(first["created"])
        self.assertEqual(first["state"], "QUEUED")
        replay = self.store.submit("one", {"a": 1, "b": [2]})
        self.assertFalse(replay["created"])
        self.assertEqual(replay["created_at"], first["created_at"])
        self.assertCode("CONFLICT", self.store.submit, "one", {"a": 1, "b": [3]})
        self.assertEqual(self.store.lookup("one")["manifest"], first["manifest"])
        if os.name == "posix":
            self.assertEqual(self.path.stat().st_mode & 0o077, 0)
            self.assertEqual(self.path.parent.stat().st_mode & 0o077, 0)

    def test_concurrent_processes_only_one_submit_and_one_claim(self):
        context = multiprocessing.get_context("spawn")
        count = 4
        start = context.Barrier(count)
        results = context.Queue()
        self.addCleanup(results.close)
        workers = [context.Process(target=race_for_work, args=(str(self.path), start, results))
                   for _ in range(count)]
        for worker in workers:
            worker.start()
        try:
            replies = [results.get(timeout=25) for _ in workers]
        finally:
            for worker in workers:
                worker.join(timeout=2)
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=2)
        self.assertTrue(all(type(created) is bool for created, _, _ in replies), replies)
        self.assertEqual(sum(created for created, _, _ in replies), 1)
        self.assertEqual(sum(acquired for _, acquired, _ in replies), 1)
        self.assertTrue(all(acquired == has_token for _, acquired, has_token in replies))
        self.assertEqual(self.store.lookup("shared")["claim_count"], 1)

    def test_write_durability_requires_delete_journal_and_extra_sync(self):
        settings, journal_checks = [], []
        connect = sqlite3.connect

        class RecordedConnection(sqlite3.Connection):
            def record_settings(self):
                mode = super().execute("PRAGMA journal_mode").fetchone()[0]
                sync = super().execute("PRAGMA synchronous").fetchone()[0]
                settings.append((mode, sync))

            def execute(self, sql, *parameters):
                result = super().execute(sql, *parameters)
                if sql.upper() == "BEGIN IMMEDIATE":
                    self.record_settings()
                elif sql.upper() == "PRAGMA JOURNAL_MODE":
                    journal_checks.append(self.in_transaction)
                return result

            def executescript(self, sql):
                self.record_settings()
                return super().executescript(sql)

        with patch.object(sqlite3, "connect", side_effect=lambda *args, **options:
                          connect(*args, factory=RecordedConnection, **options)):
            self.store.submit("one", {})
            token = self.store.claim("one")["claim_token"]
            self.store.observe("one")
            self.store.record_running("one", token=token, observed_at="2026-11-20T12:00:00+00:00",
                                      elapsed_seconds=1)
            self.store.finish("one", 0, {}, token=token)
        self.assertEqual(settings, [("delete", 3)] * 6)
        self.assertEqual(journal_checks, [True] * 6)

    def test_unavailable_extra_sync_refuses_schema_initialization_and_writes(self):
        connect = sqlite3.connect

        class WithoutExtra(sqlite3.Connection):
            def execute(self, sql, *parameters):
                if sql.upper() == "PRAGMA SYNCHRONOUS=EXTRA":
                    sql = "PRAGMA synchronous=FULL"
                return super().execute(sql, *parameters)

        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    self.store.submit("existing", {})
                with patch.object(sqlite3, "connect", side_effect=lambda *args, **options:
                                  connect(*args, factory=WithoutExtra, **options)):
                    self.assertCode("STORE_ERROR", self.store.submit, "new", {})
                self.assertEqual(self.path.exists(), existing)
                self.assertCode("NOT_FOUND", self.store.lookup, "new")

    def test_wal_ledger_refuses_new_writes(self):
        self.store.submit("existing", {})
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower(), "wal")
        self.assertEqual(self.store.lookup("existing")["state"], "QUEUED")
        self.assertCode("STORE_ERROR", self.store.submit, "new", {})
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone(), ("wal",))
        self.assertCode("NOT_FOUND", self.store.lookup, "new")

    def test_crash_after_claim_is_not_a_timed_retry_or_proof_of_liveness(self):
        self.store.submit("one", {})
        claim = self.store.claim("one")
        token = claim["claim_token"]
        reopened = Store(self.path)
        self.assertEqual(reopened.lookup("one")["last_observation"], None)
        self.assertFalse(reopened.claim("one")["acquired"])
        self.assertNotIn(token, json.dumps(reopened.submit("one", {})))
        before = datetime.now(timezone.utc)
        observed = reopened.observe("one")
        after = datetime.now(timezone.utc)
        last = observed["last_observation"]
        self.assertEqual((observed["state"], last["recorded_state"], last["worker_liveness"]),
                         ("CLAIMED", "CLAIMED", "UNKNOWN"))
        self.assertLessEqual(before, datetime.fromisoformat(last["observed_at"]))
        self.assertLessEqual(datetime.fromisoformat(last["observed_at"]), after)
        self.assertNotIn(token, json.dumps(reopened.lookup("one")))
        self.assertNotIn(token.encode(), self.path.read_bytes())

    def test_finish_requires_claim_and_winning_token_including_on_replay(self):
        self.store.submit("one", {})
        evidence = {"digest": "abc"}
        self.assertCode("CONFLICT", self.store.finish, "one", 0, evidence, token="wrong")
        claimed = self.store.claim("one")
        token = claimed["claim_token"]
        self.assertCode("CONFLICT", self.store.finish, "one", 0, evidence, token="wrong")
        self.assertEqual(self.store.lookup("one")["state"], "CLAIMED")
        done = self.store.finish("one", 0, evidence, token=token)
        self.assertEqual((done["state"], done["exit_code"], done["evidence"]),
                         ("SUCCEEDED", 0, evidence))
        replay = Store(self.path).finish("one", 0, evidence, token=token)
        self.assertEqual(done, replay)
        self.assertFalse(self.store.claim("one")["acquired"])
        self.assertCode("CONFLICT", self.store.finish, "one", 1, evidence, token=token)
        self.assertCode("CONFLICT", self.store.finish, "one", 0, {}, token=token)
        self.assertCode("CONFLICT", self.store.finish, "one", 0, evidence, token="wrong")

    def test_child_error_and_timeout_are_terminal_with_original_exit_code(self):
        for code, state in ((7, "FAILED"), (124, "FAILED"), (-15, "FAILED")):
            key = f"exit-{code}"
            self.store.submit(key, {})
            claim = self.store.claim(key)
            result = self.store.finish(key, code, {}, token=claim["claim_token"])
            self.assertEqual((result["state"], result["exit_code"]), (state, code))
            self.assertFalse(self.store.claim(key)["acquired"])

    def test_deadline_is_explicit_and_part_of_replayed_receipt(self):
        for key, timed_out in (("child-exit", False), ("supervisor-deadline", True)):
            self.store.submit(key, {})
            token = self.store.claim(key)["claim_token"]
            self.assertCode("INVALID", self.store.finish, key, 7, {}, token=token, timed_out=True)
            self.assertCode("INVALID", self.store.finish, key, 124, {}, token=token, timed_out=1)
            done = self.store.finish(key, 124, {}, token=token, timed_out=timed_out)
            self.assertEqual(done["state"], "TIMED_OUT" if timed_out else "FAILED")
            self.assertEqual(self.store.finish(key, 124, {}, token=token, timed_out=timed_out), done)
            self.assertCode("CONFLICT", self.store.finish, key, 124, {}, token=token,
                            timed_out=not timed_out)

    def test_worker_observation_survives_queries_and_terminal_receipt(self):
        self.assertIsNone(self.store.submit("one", {})["last_worker_observation"])
        token = self.store.claim("one")["claim_token"]
        sample = datetime.now(timezone.utc)
        running = self.store.record_running("one", token=token, observed_at=sample.isoformat(),
                                            elapsed_seconds=0.25)
        poll = running["last_worker_observation"]
        self.assertEqual(poll["state"], "RUNNING_AT_OBSERVATION")
        self.assertEqual(datetime.fromisoformat(poll["observed_at"]), sample)
        self.assertEqual(poll["elapsed_seconds"], 0.25)
        self.assertLessEqual(sample, datetime.fromisoformat(poll["recorded_at"]))
        self.assertIsNone(running["last_observation"])
        queried = Store(self.path).observe("one")
        self.assertEqual(queried["last_observation"]["worker_liveness"], "UNKNOWN")
        self.assertEqual(queried["last_worker_observation"], poll)
        self.assertEqual(queried["state"], "CLAIMED")
        self.store.finish("one", 0, {}, token=token)
        self.assertEqual(self.store.observe("one")["last_worker_observation"], poll)
        self.assertCode("CONFLICT", self.store.record_running, "one", token=token,
                        observed_at=datetime.now(timezone.utc).isoformat(), elapsed_seconds=0.5)

    def test_worker_samples_require_claim_and_valid_inputs(self):
        self.store.submit("one", {})
        stamp = datetime.now(timezone.utc).isoformat()
        self.assertCode("CONFLICT", self.store.record_running, "one", token="unused",
                        observed_at=stamp, elapsed_seconds=1)
        token = self.store.claim("one")["claim_token"]
        self.assertCode("CONFLICT", self.store.record_running, "one", token="wrong",
                        observed_at=stamp, elapsed_seconds=1)
        for invalid_time, invalid_elapsed in ((stamp, float("nan")), (stamp, -1), (stamp, None),
                                              (stamp, True), (stamp, float("inf")),
                                              ("no date", 1), ("2026-11-20T12:00:00", 1)):
            with self.subTest(observed_at=invalid_time, elapsed_seconds=invalid_elapsed):
                self.assertCode("INVALID", self.store.record_running, "one", token=token,
                                observed_at=invalid_time, elapsed_seconds=invalid_elapsed)
        self.assertIsNone(self.store.lookup("one")["last_worker_observation"])

    def test_adjusted_wall_clock_preserves_sample_and_monotonic_order(self):
        self.store.submit("one", {})
        token = self.store.claim("one")["claim_token"]
        original_clock = datetime.now(timezone.utc)
        earlier = original_clock - timedelta(seconds=1)
        with patch("handoffctl.ledger._now", return_value=earlier.isoformat(timespec="microseconds")):
            late = self.store.record_running("one", token=token, observed_at=earlier.isoformat(),
                                             elapsed_seconds=2)["last_worker_observation"]
            self.store.record_running("one", token=token, observed_at=original_clock.isoformat(),
                                      elapsed_seconds=1)
            replay = self.store.record_running("one", token=token, observed_at=earlier.isoformat(),
                                               elapsed_seconds=2)["last_worker_observation"]
            self.assertEqual(late, replay)
            self.assertCode("CONFLICT", self.store.record_running, "one", token=token,
                            observed_at=original_clock.isoformat(), elapsed_seconds=2)
        self.assertEqual(self.store.lookup("one")["last_worker_observation"], late)

    def test_worker_observation_is_durable_after_observing_process_stops(self):
        self.store.submit("one", {})
        context = multiprocessing.get_context("spawn")
        worker = context.Process(target=stop_after_worker_poll, args=(str(self.path),))
        worker.start()
        try:
            worker.join(timeout=15)
            self.assertEqual(worker.exitcode, 23)
        finally:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=3)
        reopened = Store(self.path)
        self.assertFalse(reopened.claim("one")["acquired"])
        result = reopened.observe("one")
        self.assertEqual(result["last_worker_observation"]["state"], "RUNNING_AT_OBSERVATION")
        self.assertEqual(result["last_observation"]["worker_liveness"], "UNKNOWN")

    def test_earlier_observation_survives_later_final_observation(self):
        self.store.submit("one", {})
        token = self.store.claim("one")["claim_token"]
        early = self.store.observe("one")["last_observation"]
        self.store.finish("one", 0, {}, token=token)
        latest = self.store.observe("one")
        self.assertEqual(latest["observation_count"], 2)
        self.assertEqual(Store(self.path).observations("one"), [latest["last_observation"], early])

    def test_rejects_unrelated_db_and_unsupported_ledger_version(self):
        self.path.parent.mkdir()
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("create table other(value)")
            connection.execute("insert into other values ('preserve')")
        self.path.chmod(0o600)
        self.assertCode("STORE_ERROR", self.store.submit, "one", {})
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("select * from other").fetchall(), [("preserve",)])
        alternate = Store(self.path.with_name("versioned.db"))
        alternate.submit("one", {})
        with closing(sqlite3.connect(alternate.path)) as connection:
            connection.execute("pragma user_version=42")
        self.assertCode("STORE_ERROR", alternate.lookup, "one")

    def test_validation_precedes_store_creation(self):
        for key, manifest in (("../bad", {}), ("bad\n", {}), ("ok", {"x": float("nan")}),
                              ("ok", {"x": (1, 2)}), ("ok", {"x": {2: "v"}})):
            with self.subTest(key=key, manifest=manifest):
                self.assertCode("INVALID", self.store.submit, key, manifest)
                self.assertFalse(self.path.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions")
    def test_refuses_public_or_linked_database(self):
        self.store.submit("one", {})
        self.path.chmod(0o644)
        self.assertCode("STORE_ERROR", self.store.lookup, "one")
        self.path.chmod(0o600)
        alias = self.path.with_name("other.db")
        alias.symlink_to(self.path)
        self.assertCode("STORE_ERROR", Store(alias).lookup, "one")


if __name__ == "__main__":
    unittest.main()
