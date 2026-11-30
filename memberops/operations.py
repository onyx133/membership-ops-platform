"""SQLite-backed checkout, sample payment receipts, and membership lifecycle."""

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from . import renewal_queue


class ConflictError(ValueError):
    """A request or payment identifier was reused with different data."""


CURRENCY = "USD"
SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")

ORDER_VIEW = """
    SELECT o.id, o.request_id, o.customer_id, c.name AS customer_name,
           o.plan_id, p.name AS plan_name, o.amount_minor, o.currency,
           o.duration_days, o.status, o.subscription_id, o.created_at, o.paid_at
    FROM orders o
    JOIN customers c ON c.id = o.customer_id
    JOIN plans p ON p.id = o.plan_id
"""
SUBSCRIPTION_VIEW = """
    SELECT s.id, s.customer_id, c.name AS customer_name,
           s.plan_id, p.name AS plan_name, s.status, s.starts_at, s.expires_at
    FROM subscriptions s
    JOIN customers c ON c.id = s.customer_id
    JOIN plans p ON p.id = s.plan_id
"""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: str, name: str, limit: int = 100) -> str:
    if not isinstance(value, str) or not (1 <= len(value.strip()) <= limit):
        raise ValueError(f"{name} must contain 1 to {limit} characters.")
    return value.strip()


def _integer(value: int, name: str, limit: int = 2**63 - 1) -> int:
    if type(value) is not int or not 1 <= value <= limit:
        raise ValueError(f"{name} must be an integer from 1 to {limit}.")
    return value


def _required(row: sqlite3.Row | None, resource: str) -> sqlite3.Row:
    if row is None:
        raise KeyError(f"{resource} was not found.")
    return row


class Operations:
    def __init__(self, db_path: str | Path, *, clock: Callable[[], datetime] = _utc_now):
        self.db_path = Path(db_path)
        self.clock = clock

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, isolation_level=None, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            # Closing the connection rolls back any uncommitted work.
            yield connection
            connection.commit()

    def _now(self) -> str:
        return self.clock().astimezone(timezone.utc).isoformat(timespec="seconds")

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")

    def _read(self, query: str, parameters: tuple = ()) -> list[dict]:
        with closing(self._connect()) as connection:
            return [dict(row) for row in connection.execute(query, parameters)]

    def list_plans(self) -> list[dict]:
        return self._read("SELECT * FROM plans ORDER BY id")

    def list_customers(self) -> list[dict]:
        return self._read("SELECT * FROM customers ORDER BY name, id")

    def list_orders(self) -> list[dict]:
        return self._read(ORDER_VIEW + "ORDER BY o.created_at DESC, o.id DESC")

    def list_subscriptions(self) -> list[dict]:
        return self._read(SUBSCRIPTION_VIEW + "ORDER BY s.expires_at DESC, s.id DESC")

    def list_jobs(self) -> list[dict]:
        return self._read(
            "SELECT " + renewal_queue.JOB_FIELDS + " FROM renewal_jobs ORDER BY id DESC"
        )

    def list_events(self) -> list[dict]:
        return self._read(
            "SELECT * FROM activity_events ORDER BY created_at DESC, id DESC LIMIT 100"
        )

    def overview(self) -> dict:
        [totals] = self._read(
            """
            SELECT (SELECT COUNT(*) FROM customers) AS customers,
                   (SELECT COUNT(*) FROM plans) AS plans,
                   (SELECT COUNT(*) FROM orders) AS orders,
                   (SELECT COUNT(*) FROM orders WHERE status = 'paid') AS paid_orders,
                   (SELECT COALESCE(SUM(amount_minor), 0) FROM orders
                    WHERE status = 'paid') AS revenue_minor,
                   (SELECT COUNT(*) FROM subscriptions
                    WHERE status = 'active' AND expires_at > ?) AS active_subscriptions,
                   (SELECT COUNT(*) FROM renewal_jobs WHERE finished_at IS NULL) AS pending_jobs
            """,
            (self._now(),),
        )
        return {**totals, "currency": CURRENCY}

    def export_sales(self) -> list[dict]:
        return self._read(
            """
            SELECT SUBSTR(paid_at, 1, 10) AS date, amount_minor, customer_id,
                   id AS order_id, plan_id, duration_days, subscription_id
            FROM orders
            WHERE status = 'paid'
            ORDER BY paid_at, id
            """
        )

    @staticmethod
    def _activity(connection: sqlite3.Connection, kind: str, message: str, now: str) -> None:
        connection.execute(
            "INSERT INTO activity_events (kind, message, created_at) VALUES (?, ?, ?)",
            (kind, message, now),
        )

    def create_customer(self, name: str) -> dict:
        name = _text(name, "Name")
        with self._write() as connection:
            return self._create_customer(connection, name, self._now())

    def _create_customer(self, connection: sqlite3.Connection, name: str, now: str) -> dict:
        row = connection.execute(
            "INSERT INTO customers (name, created_at) VALUES (?, ?) RETURNING *",
            (name, now),
        ).fetchone()
        self._activity(connection, "customer_created", f"Customer #{row['id']} joined.", now)
        return dict(row)

    def create_plan(self, name: str, duration_days: int, amount_minor: int) -> dict:
        name = _text(name, "Plan name")
        duration_days = _integer(duration_days, "Duration", 3660)
        amount_minor = _integer(amount_minor, "Amount", 1_000_000_000)
        with self._write() as connection:
            plan = connection.execute(
                """
                INSERT INTO plans (name, duration_days, amount_minor, currency)
                VALUES (?, ?, ?, ?) ON CONFLICT (name) DO NOTHING RETURNING *
                """,
                (name, duration_days, amount_minor, CURRENCY),
            ).fetchone()
            if plan is None:
                raise ConflictError("A plan with that name already exists.")
            self._activity(connection, "plan_created", f"Plan #{plan['id']} created.", self._now())
            return dict(plan)

    def get_order(self, order_id: int) -> dict:
        _integer(order_id, "Order ID")
        rows = self._read(ORDER_VIEW + "WHERE o.id = ?", (order_id,))
        if not rows:
            raise KeyError("Order was not found.")
        return rows[0]

    def create_order(self, customer_id: int, plan_id: int, request_id: str) -> dict:
        _integer(customer_id, "Customer ID")
        _integer(plan_id, "Plan ID")
        request_id = _text(request_id, "Request ID")
        with self._write() as connection:
            return self._create_order(connection, customer_id, plan_id, request_id, self._now())

    def _create_order(
        self, connection: sqlite3.Connection, customer_id: int, plan_id: int, request_id: str, now: str
    ) -> dict:
        prior = connection.execute(ORDER_VIEW + "WHERE o.request_id = ?", (request_id,)).fetchone()
        if prior is not None:
            if (prior["customer_id"], prior["plan_id"]) != (customer_id, plan_id):
                raise ConflictError("This request ID belongs to a different checkout.")
            return dict(prior)
        _required(connection.execute("SELECT id FROM customers WHERE id = ?", (customer_id,)).fetchone(), "Customer")
        plan = _required(connection.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone(), "Plan")
        cursor = connection.execute(
            """
            INSERT INTO orders (request_id, customer_id, plan_id, amount_minor,
                                currency, duration_days, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (request_id, customer_id, plan_id, plan["amount_minor"], plan["currency"], plan["duration_days"], now),
        )
        order_id = cursor.lastrowid
        self._activity(connection, "order_created", f"Order #{order_id} opened.", now)
        return dict(connection.execute(ORDER_VIEW + "WHERE o.id = ?", (order_id,)).fetchone())

    def record_payment(
        self, order_id: int, event_id: str, amount_minor: int, currency: str = CURRENCY
    ) -> dict:
        _integer(order_id, "Order ID")
        _integer(amount_minor, "Amount")
        event_id = _text(event_id, "Event ID")
        currency = _text(currency, "Currency", 3)
        with self._write() as connection:
            return self._record_payment(connection, order_id, event_id, amount_minor, currency, self._now())

    def _record_payment(
        self, connection: sqlite3.Connection, order_id: int, event_id: str,
        amount_minor: int, currency: str, now: str
    ) -> dict:
        order = _required(connection.execute(ORDER_VIEW + "WHERE o.id = ?", (order_id,)).fetchone(), "Order")
        previous = connection.execute(
            "SELECT order_id, amount_minor, currency FROM payment_events WHERE event_id = ?", (event_id,)
        ).fetchone()
        if previous is not None:
            if tuple(previous) != (order_id, amount_minor, currency):
                raise ConflictError("This event ID belongs to a different payment.")
            return dict(order)
        if (order["amount_minor"], order["currency"]) != (amount_minor, currency):
            raise ValueError("The payment amount and currency must match the order.")
        if order["status"] != "pending":
            raise ConflictError("This order already has a payment receipt.")

        subscription_id = self._fulfill(connection, order, now)
        transitioned = connection.execute(
            """
            UPDATE orders SET status = 'paid', paid_at = ?, subscription_id = ?
            WHERE id = ? AND status = 'pending'
            """,
            (now, subscription_id, order_id),
        )
        if transitioned.rowcount != 1:
            raise ConflictError("This order already has a payment receipt.")
        connection.execute(
            """
            INSERT INTO payment_events (event_id, order_id, amount_minor, currency, received_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (event_id, order_id, amount_minor, currency, now),
        )
        self._activity(connection, "order_paid", f"Order #{order_id} fulfilled.", now)
        return dict(connection.execute(ORDER_VIEW + "WHERE o.id = ?", (order_id,)).fetchone())

    def _fulfill(self, connection: sqlite3.Connection, order: sqlite3.Row, now: str) -> int:
        current = connection.execute(
            "SELECT id, expires_at FROM subscriptions WHERE customer_id = ? AND plan_id = ?",
            (order["customer_id"], order["plan_id"]),
        ).fetchone()
        if current is not None:
            self._extend(connection, current, order["duration_days"], now)
            return current["id"]
        expiry = self._new_expiry(now, now, order["duration_days"])
        cursor = connection.execute(
            """
            INSERT INTO subscriptions (customer_id, plan_id, status, starts_at, expires_at)
            VALUES (?, ?, 'active', ?, ?)
            """,
            (order["customer_id"], order["plan_id"], now, expiry),
        )
        return cursor.lastrowid

    @staticmethod
    def _new_expiry(now: str, old_expiry: str, duration_days: int) -> str:
        return (datetime.fromisoformat(max(now, old_expiry)) + timedelta(days=duration_days)).isoformat()

    def _extend(
        self, connection: sqlite3.Connection, current: sqlite3.Row, duration_days: int, now: str
    ) -> None:
        expiry = self._new_expiry(now, current["expires_at"], duration_days)
        connection.execute(
            "UPDATE subscriptions SET expires_at = ?, status = 'active' WHERE id = ?",
            (expiry, current["id"]),
        )

    def queue_renewal(self, subscription_id: int, request_id: str) -> dict:
        _integer(subscription_id, "Subscription ID")
        request_id = _text(request_id, "Request ID")
        with self._write() as connection:
            return self._queue_renewal(connection, subscription_id, request_id, self._now())

    def _queue_renewal(
        self, connection: sqlite3.Connection, subscription_id: int, request_id: str, now: str
    ) -> dict:
        job_query = "SELECT " + renewal_queue.JOB_FIELDS + " FROM renewal_jobs WHERE request_id = ?"
        prior = connection.execute(job_query, (request_id,)).fetchone()
        if prior is not None:
            if prior["subscription_id"] != subscription_id:
                raise ConflictError("This request ID belongs to a different renewal.")
            return dict(prior)
        plan = _required(
            connection.execute(
                "SELECT p.duration_days FROM subscriptions s JOIN plans p ON p.id = s.plan_id WHERE s.id = ?",
                (subscription_id,),
            ).fetchone(),
            "Subscription",
        )
        connection.execute(
            """
            INSERT INTO renewal_jobs (subscription_id, request_id, duration_days, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (subscription_id, request_id, plan["duration_days"], now),
        )
        self._activity(connection, "renewal_queued", f"Renewal queued for subscription #{subscription_id}.", now)
        return dict(connection.execute(job_query, (request_id,)).fetchone())

    def expire_due(self) -> int:
        with self._write() as connection:
            return self._expire_due(connection, self._now())

    def _expire_due(self, connection: sqlite3.Connection, now: str) -> int:
        expired = connection.execute(
            """
            UPDATE subscriptions SET status = 'expired'
            WHERE status = 'active' AND expires_at <= ?
            """,
            (now,),
        ).rowcount
        if expired:
            self._activity(connection, "subscriptions_expired", f"{expired} subscriptions expired.", now)
        return expired

    def run_worker(self, *, limit: int = 32) -> dict:
        _integer(limit, "Batch size", 100)
        with self._write() as connection:
            now = self._now()
            applied = 0
            for _ in range(limit):
                job = renewal_queue.claim_next(connection, now)
                if job is None:
                    break
                subscription_id = job["subscription_id"]
                current = connection.execute(
                    "SELECT id, expires_at FROM subscriptions WHERE id = ?", (subscription_id,)
                ).fetchone()
                self._extend(connection, current, job["duration_days"], now)
                renewal_queue.finish(connection, job["id"], now)
                self._activity(connection, "renewal_applied", f"Subscription #{subscription_id} extended.", now)
                applied += 1
            expired = self._expire_due(connection, now)
            remaining = connection.execute(
                "SELECT COUNT(*) FROM renewal_jobs WHERE finished_at IS NULL"
            ).fetchone()[0]
            return {"expired": expired, "applied": applied, "remaining": remaining}

    def seed_demo(self) -> dict:
        """Create a dated synthetic ledger and an actionable order and queue."""
        with self._write() as connection:
            marker = connection.execute(
                "INSERT OR IGNORE INTO setup_markers VALUES ('demo')"
            )
            if marker.rowcount == 1:
                self._seed_demo(connection)
        return self.overview()

    def _seed_demo(self, connection: sqlite3.Connection) -> None:
        now = self._now()
        anchor = datetime.fromisoformat(now)
        plans = (
            ("Studio Monthly", 30, 2400),
            ("Studio Plus", 30, 4200),
            ("Studio Annual", 365, 24800),
        )
        plan_rows = [
            connection.execute(
                """
                INSERT INTO plans (name, duration_days, amount_minor, currency)
                VALUES (?, ?, ?, ?) ON CONFLICT (name) DO UPDATE SET name = excluded.name
                RETURNING id, amount_minor, currency
                """,
                (*plan, CURRENCY),
            ).fetchone()
            for plan in plans
        ]
        joined_at = (anchor - timedelta(days=60)).isoformat()
        customers = [
            self._create_customer(connection, name, joined_at)["id"]
            for name in ("Avery Reed", "Morgan Bell", "Casey Brooks", "Jordan Patel",
                         "Sam Rivera", "Rowan Ellis", "Taylor Chen", "Drew Cole")
        ]
        for days_ago in range(55, -1, -1):
            if days_ago % 7 in (1, 2):
                continue
            date = (anchor - timedelta(days=days_ago)).isoformat()
            customer = customers[days_ago % len(customers)]
            plan = plan_rows[2 if days_ago % 13 == 0 else days_ago % 2]
            order = self._create_order(connection, customer, plan["id"], f"demo-order-{days_ago}", date)
            self._record_payment(
                connection, order["id"], f"demo-payment-{days_ago}",
                plan["amount_minor"], plan["currency"], date
            )
        self._create_order(connection, customers[1], plan_rows[0]["id"], "demo-open-order", now)
        self._expire_due(connection, now)
        subscription = connection.execute(
            "SELECT id FROM subscriptions WHERE customer_id = ? ORDER BY expires_at DESC LIMIT 1",
            (customers[0],),
        ).fetchone()
        self._queue_renewal(connection, subscription["id"], "demo-open-renewal", now)
