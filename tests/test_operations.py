from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from memberops.operations import ConflictError, Operations


class OperationsTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, "operations.sqlite3")
        self.now = datetime(2026, 4, 1, 12, tzinfo=timezone.utc)
        self.operations = Operations(self.path, clock=lambda: self.now)
        self.operations.initialize()
        self.customer = self.operations.create_customer("Demo Member")
        self.plan = self.operations.create_plan("Trial studio", 30, 2500)

    def order(self, request="checkout"):
        return self.operations.create_order(self.customer["id"], self.plan["id"], request)

    def payment(self, order_id, event="receipt"):
        return self.operations.record_payment(order_id, event, self.plan["amount_minor"])

    def paid_subscription(self):
        result = self.payment(self.order()["id"])
        return result["subscription_id"]

    def test_checkout_replay_and_conflicting_payload(self):
        first = self.order()
        self.assertEqual(self.order(), first)
        self.assertEqual(len(self.operations.list_orders()), 1)
        other = self.operations.create_customer("Second member")
        with self.assertRaises(ConflictError):
            self.operations.create_order(other["id"], self.plan["id"], "checkout")

    def test_payment_checks_amount_currency_and_event_identity(self):
        order_id = self.order()["id"]
        with self.assertRaises(ValueError):
            self.operations.record_payment(order_id, "receipt", 2300)
        with self.assertRaises(ValueError):
            self.operations.record_payment(order_id, "receipt", 2500, "EUR")
        self.assertEqual(self.operations.get_order(order_id)["status"], "pending")
        self.assertFalse(self.operations.list_subscriptions())
        paid = self.payment(order_id)
        self.assertEqual(self.payment(order_id), paid)
        with self.assertRaises(ConflictError):
            self.payment(order_id, "second-receipt")
        with self.assertRaises(ConflictError):
            self.payment(self.order("another-checkout")["id"])
        self.assertEqual(self.operations.overview()["revenue_minor"], 2500)

    def test_simultaneous_payment_replays_fulfill_once(self):
        order_id = self.order()["id"]
        barrier = Barrier(7)

        def replay():
            barrier.wait(timeout=5)
            return self.payment(order_id)

        with ThreadPoolExecutor(max_workers=7) as pool:
            futures = [pool.submit(replay) for _ in range(7)]
            orders = [future.result(timeout=12) for future in futures]
        self.assertTrue(all(order == orders[0] for order in orders))
        [subscription] = self.operations.list_subscriptions()
        self.assertEqual(subscription["expires_at"], (self.now + timedelta(days=30)).isoformat())
        self.assertEqual(len(self.operations.export_sales()), 1)

    def test_second_order_extends_same_membership_from_existing_expiry(self):
        first = self.payment(self.order()["id"])
        self.now += timedelta(days=3)
        second = self.payment(self.order("checkout-two")["id"], "receipt-two")
        self.assertEqual(second["subscription_id"], first["subscription_id"])
        [subscription] = self.operations.list_subscriptions()
        self.assertEqual(subscription["expires_at"], (self.now + timedelta(days=57)).isoformat())
        [first_sale, second_sale] = self.operations.export_sales()
        self.assertEqual(first_sale["date"], "2026-04-01")
        self.assertEqual(second_sale["date"], "2026-04-04")

    def test_payment_receipt_failure_does_not_leave_an_entitlement(self):
        order_id = self.order()["id"]
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript(
                """
                CREATE TRIGGER reject_demo_receipt
                BEFORE INSERT ON payment_events
                BEGIN
                    SELECT RAISE(ABORT, 'simulated receipt failure');
                END;
                """
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.payment(order_id)
        self.assertEqual(self.operations.get_order(order_id)["status"], "pending")
        self.assertEqual(self.operations.list_subscriptions(), [])
        self.assertEqual(self.operations.export_sales(), [])
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("DROP TRIGGER reject_demo_receipt")
        self.assertEqual(self.payment(order_id)["status"], "paid")

    def test_renewal_and_expiry_can_race_without_losing_entitlement(self):
        subscription_id = self.paid_subscription()
        self.now += timedelta(days=30)
        first = self.operations.queue_renewal(subscription_id, "renew-one")
        self.assertEqual(self.operations.queue_renewal(subscription_id, "renew-one"), first)
        barrier = Barrier(2)

        def run(operation):
            barrier.wait(timeout=5)
            return operation()

        with ThreadPoolExecutor(max_workers=2) as pool:
            expire = pool.submit(run, self.operations.expire_due)
            worker = pool.submit(run, self.operations.run_worker)
            expire.result(timeout=12)
            self.assertEqual(worker.result(timeout=12)["applied"], 1)
        [subscription] = self.operations.list_subscriptions()
        self.assertEqual(subscription["status"], "active")
        self.assertEqual(subscription["expires_at"], (self.now + timedelta(days=30)).isoformat())
        self.assertEqual(self.operations.queue_renewal(subscription_id, "renew-one")["status"], "applied")
        self.assertEqual(self.operations.run_worker()["applied"], 0)

    def test_workers_apply_in_fifo_order_with_bounded_batches(self):
        subscription_id = self.paid_subscription()
        self.operations.queue_renewal(subscription_id, "first")
        self.operations.queue_renewal(subscription_id, "second")
        self.assertEqual(self.operations.run_worker(limit=1), {"expired": 0, "applied": 1, "remaining": 1})
        jobs = {job["request_id"]: job["status"] for job in self.operations.list_jobs()}
        self.assertEqual(jobs, {"first": "applied", "second": "pending"})
        self.assertEqual(self.operations.run_worker()["remaining"], 0)

    def test_failed_fulfillment_rolls_back_queue_claim_and_membership(self):
        subscription_id = self.paid_subscription()
        [before] = self.operations.list_subscriptions()
        self.operations.queue_renewal(subscription_id, "renew-one")
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript(
                """
                CREATE TRIGGER fail_queue_receipt
                BEFORE UPDATE OF finished_at ON renewal_jobs
                BEGIN
                    SELECT RAISE(ABORT, 'simulated write failure');
                END;
                """
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.operations.run_worker()
        self.assertEqual(self.operations.list_subscriptions(), [before])
        self.assertEqual(self.operations.list_jobs()[0]["status"], "pending")
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("DROP TRIGGER fail_queue_receipt")
        self.assertEqual(self.operations.run_worker()["applied"], 1)

    def test_demo_seed_and_schema_initialization_can_be_repeated(self):
        before = self.operations.seed_demo()
        self.operations.initialize()
        self.assertEqual(self.operations.seed_demo(), before)
        self.assertEqual(before["customers"], 9)
        self.assertGreater(before["paid_orders"], 30)
        self.assertEqual(before["orders"], before["paid_orders"] + 1)
        self.assertEqual(before["pending_jobs"], 1)
        [first, *_] = self.operations.list_events()
        self.assertEqual(first["kind"], "renewal_queued")
        self.assertEqual(len(self.operations.export_sales()), before["paid_orders"])


if __name__ == "__main__":
    unittest.main()
