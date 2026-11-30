CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    duration_days INTEGER NOT NULL CHECK (duration_days > 0),
    amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
    currency TEXT NOT NULL CHECK (currency = 'USD')
);

CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    plan_id INTEGER NOT NULL REFERENCES plans(id),
    status TEXT NOT NULL CHECK (status IN ('active', 'expired')),
    starts_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    UNIQUE (customer_id, plan_id)
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    plan_id INTEGER NOT NULL REFERENCES plans(id),
    amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
    currency TEXT NOT NULL CHECK (currency = 'USD'),
    duration_days INTEGER NOT NULL CHECK (duration_days > 0),
    status TEXT NOT NULL CHECK (status IN ('pending', 'paid')),
    subscription_id INTEGER REFERENCES subscriptions(id),
    created_at TEXT NOT NULL,
    paid_at TEXT,
    CHECK (
        (status = 'pending' AND paid_at IS NULL AND subscription_id IS NULL)
        OR (status = 'paid' AND paid_at IS NOT NULL AND subscription_id IS NOT NULL)
    )
);

CREATE TABLE IF NOT EXISTS payment_events (
    event_id TEXT PRIMARY KEY,
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
    amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
    currency TEXT NOT NULL CHECK (currency = 'USD'),
    received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS renewal_jobs (
    id INTEGER PRIMARY KEY,
    subscription_id INTEGER NOT NULL REFERENCES subscriptions(id),
    request_id TEXT NOT NULL UNIQUE,
    duration_days INTEGER NOT NULL CHECK (duration_days > 0),
    created_at TEXT NOT NULL,
    claimed_at TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS activity_events (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS setup_markers (
    name TEXT PRIMARY KEY
);

CREATE INDEX IF NOT EXISTS active_subscriptions_due
    ON subscriptions (expires_at) WHERE status = 'active';

CREATE INDEX IF NOT EXISTS renewal_jobs_pending
    ON renewal_jobs (id) WHERE finished_at IS NULL;

CREATE INDEX IF NOT EXISTS paid_orders_by_date
    ON orders (paid_at, id) WHERE status = 'paid';
