from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path


SERVER_DIR = Path(__file__).resolve().parents[1] / "src" / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import async_keyed_lock  # noqa: E402
import database  # noqa: E402
import launch_intents  # noqa: E402
import runtime_auth  # noqa: E402
import service_watchdog  # noqa: E402
import visual_matcher  # noqa: E402


class LaunchIntentPersistenceTests(unittest.TestCase):
    def test_surviving_placeholder_can_restore_expired_intent(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_path = launch_intents._STATE_FILE
            launch_intents._STATE_FILE = Path(tmp) / "launch_intents.json"
            launch_intents._intents.clear()
            launch_intents._loaded = False
            try:
                launch_id = launch_intents.register(
                    "acc_001",
                    "https://www.goofish.com/search?q=old",
                    profile_id=1,
                )
                launch_intents._intents[launch_id]["expires_at"] = time.time() - 1
                with launch_intents._lock:
                    launch_intents._persist_locked()
                launch_intents._intents.clear()
                launch_intents._loaded = False

                recovered = launch_intents.ensure_recoverable(
                    launch_id,
                    "acc_001",
                    profile_id=1,
                    fallback_url="https://www.goofish.com/",
                )
                self.assertIsNotNone(recovered)
                self.assertEqual(recovered["launch_id"], launch_id)
                self.assertGreater(recovered["expires_at"], time.time())
                self.assertEqual(launch_intents.get(launch_id)["url"], "https://www.goofish.com/search?q=old")
            finally:
                launch_intents._STATE_FILE = old_path
                launch_intents._intents.clear()
                launch_intents._loaded = False


class DatabaseRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db = database.DB_FILE
        self.old_import_profiles = database.import_profile_accounts_from_disk
        database.DB_FILE = Path(self.temp_dir.name) / "test.db"
        database.import_profile_accounts_from_disk = lambda: 0
        database.init_db()

    def tearDown(self):
        database.DB_FILE = self.old_db
        database.import_profile_accounts_from_disk = self.old_import_profiles
        self.temp_dir.cleanup()

    def test_item_dedupe_and_notification_are_atomic(self):
        payload = {
            "action": "new_item",
            "data": {"item_id": "123456", "title": "test", "price": 10},
        }
        first = database.commit_item_processing(
            rule_seen_key="keyword::rule::123456",
            title="test",
            price=10,
            keyword="keyword",
            is_match=True,
            notification_key="keyword::123456",
            notification_payload=payload,
        )
        second = database.commit_item_processing(
            rule_seen_key="keyword::rule::123456",
            title="test",
            price=10,
            keyword="keyword",
            is_match=True,
            notification_key="keyword::123456",
            notification_payload=payload,
        )
        self.assertEqual(first["status"], "committed")
        self.assertGreater(first["notification_id"], 0)
        self.assertEqual(second["status"], "duplicate_seen")
        self.assertEqual(database.get_keyword_stats("keyword")["total_scraped"], 1)
        self.assertEqual(database.get_pending_notification_count(), 1)

    def test_runtime_owner_is_persisted(self):
        database.set_runtime_profile_owner(7, "acc_007", "test")
        self.assertEqual(database.get_runtime_profile_owner()["account_no"], 7)
        self.assertTrue(database.clear_runtime_profile_owner(expected_account_no=7))
        self.assertIsNone(database.get_runtime_profile_owner())

    def test_runtime_owner_first_claim_is_atomic(self):
        barrier = threading.Barrier(2)

        def claim(account_no):
            barrier.wait()
            return database.claim_runtime_profile_owner(account_no, f"acc_{account_no:03d}", "test")

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(claim, (1, 2)))
        winners = [result for result in results if result]
        self.assertEqual(len(winners), 1)
        self.assertEqual(database.get_runtime_profile_owner()["account_no"], winners[0]["account_no"])

    def test_next_profile_lease_is_ordered_and_atomic(self):
        for account_no in (1, 2, 3):
            cookie_id = database.add_profile_account(f"acc_{account_no:03d}", account_no=account_no)
            database.update_profile_checkin(cookie_id, "https://www.goofish.com/", "READY|normal|test|1")

        second = database.lease_next_profile_account(1)
        self.assertEqual(second["account_no"], 2)
        database.clear_profile_lease_by_account_no(2)
        wrapped = database.lease_next_profile_account(3)
        self.assertEqual(wrapped["account_no"], 1)
        database.clear_profile_lease_by_account_no(1)

        barrier = threading.Barrier(2)

        def lease_one():
            barrier.wait()
            return database.lease_next_profile_account()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            leased = list(executor.map(lambda _: lease_one(), range(2)))
        leased_numbers = {int(profile["account_no"]) for profile in leased if profile}
        self.assertEqual(len(leased_numbers), 2)

    def test_cookie_schema_check_is_cached_per_database(self):
        schema_key = str(database.DB_FILE.resolve())
        database._COOKIE_POOL_SCHEMA_READY.discard(schema_key)
        statements = []
        with database.get_db_conn() as conn:
            conn.set_trace_callback(statements.append)
            cursor = conn.cursor()
            database._ensure_cookie_pool_columns(cursor)
            database._ensure_cookie_pool_columns(cursor)
        table_info_calls = [sql for sql in statements if "PRAGMA table_info(cookie_pool)" in sql]
        self.assertEqual(len(table_info_calls), 1)

    def test_cookie_batch_insert_is_atomic_and_ordered(self):
        imported = database.add_cookies_batch(
            [
                ("cookie-a", "01", "first", ""),
                ("", "02", "second", "acc_002"),
            ]
        )
        self.assertEqual(imported, 2)
        accounts = database.get_all_cookies()
        self.assertEqual([row["account_no"] for row in accounts], [1, 2])

    def test_audit_log_failure_is_reported_without_raising(self):
        with (
            mock.patch.object(database, "get_db_conn", side_effect=RuntimeError("disk unavailable")),
            self.assertLogs(level="ERROR") as captured,
        ):
            database.add_audit_log("ERROR", "test audit")
        self.assertIn("写入审计日志失败", "\n".join(captured.output))


class RuntimeAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db_env = os.environ.get("HUNTER_DB_FILE")
        self.old_token_env = os.environ.get("HUNTER_ADMIN_TOKEN")
        os.environ["HUNTER_DB_FILE"] = str(Path(self.temp_dir.name) / "auth-test.db")
        os.environ.pop("HUNTER_ADMIN_TOKEN", None)
        runtime_auth._STATE_CACHE = None
        runtime_auth._PAIR_FAILURES.clear()

    def tearDown(self):
        if self.old_db_env is None:
            os.environ.pop("HUNTER_DB_FILE", None)
        else:
            os.environ["HUNTER_DB_FILE"] = self.old_db_env
        if self.old_token_env is None:
            os.environ.pop("HUNTER_ADMIN_TOKEN", None)
        else:
            os.environ["HUNTER_ADMIN_TOKEN"] = self.old_token_env
        runtime_auth._STATE_CACHE = None
        runtime_auth._PAIR_FAILURES.clear()
        self.temp_dir.cleanup()

    def test_master_token_persists_and_corrupt_state_recovers(self):
        first = runtime_auth.master_token()
        self.assertGreaterEqual(len(first), 32)
        runtime_auth._STATE_CACHE = None
        self.assertEqual(runtime_auth.master_token(), first)

        state_file = runtime_auth._state_file()
        state_file.write_text("not-json", encoding="utf-8")
        runtime_auth._STATE_CACHE = None
        recovered = runtime_auth.master_token()
        self.assertNotEqual(recovered, first)
        state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["master_token"], recovered)

    def test_pairing_issues_verifiable_non_master_token(self):
        code = runtime_auth.pairing_snapshot()["code"]
        client_token = runtime_auth.issue_client_token(code, "test-client", "127.0.0.1")
        self.assertTrue(runtime_auth.verify_token(client_token))
        self.assertNotEqual(client_token, runtime_auth.master_token())
        self.assertFalse(runtime_auth.verify_token("wrong-token"))

    def test_pairing_rate_limit_blocks_repeated_failures(self):
        for _ in range(runtime_auth.PAIRING_MAX_FAILURES):
            with self.assertRaises(ValueError):
                runtime_auth.issue_client_token("0000000", "test-client", "10.0.0.2")
        with self.assertRaises(PermissionError):
            runtime_auth.issue_client_token("0000000", "test-client", "10.0.0.2")


class VisualMatcherRuntimeTests(unittest.TestCase):
    def setUp(self):
        visual_matcher.clear_runtime_caches(include_session=False)
        with visual_matcher._INFERENCE_CIRCUIT_LOCK:
            visual_matcher._INFERENCE_CIRCUIT.update(
                failures=0,
                disabled_until=0.0,
                reason="",
                last_failure_at=0.0,
            )
        with visual_matcher._IMAGE_INPUT_FAILURE_LOCK:
            visual_matcher._IMAGE_INPUT_FAILURES.update(
                failures=0,
                reason="",
                last_failure_at=0.0,
            )

    def tearDown(self):
        self.setUp()

    def test_embedding_cache_revision_changes_with_model_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            model_path = Path(tmp) / "model.onnx"
            model_path.write_bytes(b"first-model")
            config = {
                "model_key": "same-key",
                "model_path": str(model_path),
                "input_size": 224,
                "max_threads": 1,
            }
            first_revision = visual_matcher._embedding_model_key(config)
            first_cache_key = visual_matcher._cache_key(first_revision, "https://example.com/item.jpg")

            old_stat = model_path.stat()
            model_path.write_bytes(b"other-model")
            os.utime(model_path, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns + 1_000_000))

            second_revision = visual_matcher._embedding_model_key(config)
            second_cache_key = visual_matcher._cache_key(second_revision, "https://example.com/item.jpg")
            self.assertNotEqual(first_revision, second_revision)
            self.assertNotEqual(first_cache_key, second_cache_key)

    def test_stale_rule_embedding_is_recomputed_for_model_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            model_path = Path(tmp) / "model.onnx"
            model_path.write_bytes(b"model")
            image_path = Path(tmp) / "reference.png"
            visual_matcher.Image.new("RGB", (8, 8), (40, 80, 120)).save(image_path)
            config = {
                "model_key": "same-key",
                "model_path": str(model_path),
                "input_size": 224,
                "max_threads": 1,
            }
            image_ref = {
                "id": 7,
                "image_path": str(image_path),
                "image_hash": "abc",
                "embedding_json": visual_matcher._embedding_to_json([0.125] * 64),
                "model_key": "same-key@old-revision",
            }
            rule = {"keyword": "camera", "visual": {"images": [image_ref]}}
            fresh_vector = [0.125] * 64

            with (
                mock.patch.object(database, "resolve_rule_visual_image_path", return_value=image_path),
                mock.patch.object(database, "update_rule_visual_image_embedding") as update_embedding,
                mock.patch.object(visual_matcher, "encode_image", return_value=fresh_vector) as encode_image,
            ):
                result = visual_matcher.ensure_rule_image_embedding(rule, image_ref, config)

            self.assertEqual(result, fresh_vector)
            encode_image.assert_called_once()
            update_embedding.assert_called_once_with(
                7,
                visual_matcher._embedding_to_json(fresh_vector),
                visual_matcher._embedding_model_key(config),
            )

    def test_image_input_failures_do_not_open_model_circuit(self):
        for _ in range(visual_matcher.VISUAL_CIRCUIT_FAILURE_LIMIT + 2):
            visual_matcher._record_circuit_result(
                visual_matcher._pass_result("image_input_failed:http 404", fail_open=True)
            )

        self.assertFalse(visual_matcher.circuit_diagnostics()["open"])
        self.assertEqual(visual_matcher.circuit_diagnostics()["failures"], 0)
        self.assertEqual(
            visual_matcher.image_input_failure_diagnostics()["failures"],
            visual_matcher.VISUAL_CIRCUIT_FAILURE_LIMIT + 2,
        )

        for _ in range(visual_matcher.VISUAL_CIRCUIT_FAILURE_LIMIT):
            visual_matcher._record_circuit_result(
                visual_matcher._pass_result("visual_model_failure:onnx error", fail_open=True)
            )
        self.assertTrue(visual_matcher.circuit_diagnostics()["open"])


class VisualMatcherQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_waits_for_slot_and_rejects_overflow(self):
        semaphore = threading.BoundedSemaphore(1)
        self.assertTrue(semaphore.acquire(blocking=False))
        policy = {"queue_limit": 1, "queue_timeout_ms": 500, "max_concurrency": 1}
        with visual_matcher._INFERENCE_QUEUE_LOCK:
            visual_matcher._INFERENCE_QUEUE_WAITERS = 0

        waiter = asyncio.create_task(visual_matcher._acquire_inference_slot_async(semaphore, policy))
        for _ in range(40):
            if visual_matcher.inference_queue_diagnostics(policy)["waiters"] == 1:
                break
            await asyncio.sleep(0.005)
        self.assertEqual(visual_matcher.inference_queue_diagnostics(policy)["waiters"], 1)
        self.assertEqual(
            await visual_matcher._acquire_inference_slot_async(semaphore, policy),
            "queue_full",
        )

        semaphore.release()
        self.assertEqual(await waiter, "acquired")
        semaphore.release()
        self.assertEqual(visual_matcher.inference_queue_diagnostics(policy)["waiters"], 0)


class KeyedLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_idle_key_is_removed_after_work_finishes(self):
        locks = async_keyed_lock.AsyncKeyedLock()
        async with locks.hold("item-1"):
            self.assertEqual(len(locks), 1)
        self.assertEqual(len(locks), 0)

    async def test_waiter_keeps_key_until_both_tasks_finish(self):
        locks = async_keyed_lock.AsyncKeyedLock()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def first():
            async with locks.hold("item-1"):
                entered.set()
                await release.wait()

        async def second():
            await entered.wait()
            async with locks.hold("item-1"):
                return True

        first_task = asyncio.create_task(first())
        second_task = asyncio.create_task(second())
        await entered.wait()
        self.assertEqual(len(locks), 1)
        release.set()
        self.assertTrue(await second_task)
        await first_task
        self.assertEqual(len(locks), 0)


class WatchdogAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_periodic_run_does_not_block_event_loop(self):
        started = threading.Event()
        finished = threading.Event()

        def slow_run(_reason):
            started.set()
            time.sleep(0.2)
            finished.set()

        with (
            mock.patch.object(service_watchdog, "_resolve_watchdog_interval", return_value=0),
            mock.patch.object(service_watchdog, "run_once", side_effect=slow_run),
        ):
            task = asyncio.create_task(service_watchdog.watchdog_loop())
            try:
                for _ in range(20):
                    if started.is_set():
                        break
                    await asyncio.sleep(0.005)
                self.assertTrue(started.is_set())
                before = time.perf_counter()
                await asyncio.sleep(0.02)
                self.assertLess(time.perf_counter() - before, 0.1)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await asyncio.to_thread(finished.wait, 1)


if __name__ == "__main__":
    unittest.main()
