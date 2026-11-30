# MemberOps

[![Verification](https://github.com/onyx133/membership-ops-platform/actions/workflows/verify.yml/badge.svg)](https://github.com/onyx133/membership-ops-platform/actions/workflows/verify.yml)

MemberOps is a Python platform for running a membership business. It covers the customer storefront and checkout, payment intake, membership fulfillment, renewals, and the operator dashboard. Its revenue model and renewal pipeline are adapted from production software to a standalone membership domain.

**Stack** · Python 3.12+ · Flask · Waitress · SQLite · Jinja · Docker Compose

![MemberOps operations dashboard](docs/dashboard.png)

<details>
<summary>View the storefront</summary>

![MemberOps storefront and checkout](docs/storefront.png)

</details>

## Run the demo

```sh
docker compose up --build --wait
```

Open [Operations](http://127.0.0.1:8000/) or the [Storefront](http://127.0.0.1:8000/store). A clean database starts with fictional customers, several weeks of receipts, and an example pending order and renewal. The named volume retains changes between runs.

To run without containers:

```sh
python -m pip install -r requirements.txt
python -m memberops serve
```

1. In **Storefront**, add a customer, select a plan, and create an order.
2. Choose **Simulate payment** to activate the membership and write a receipt.
3. In **Operations**, queue a renewal and run the worker. Watch the queue, subscription expiration and activity update together.
4. Use the sales export and revenue forecast to review the ledger.

The customer console offers the same workflow with `python -m memberops chat`. Use `/help` for the command list. `python -m memberops worker` runs one expiry and renewal pass and prints a JSON summary. Both commands use the same database as the local server.

## Architecture

```mermaid
flowchart LR
    UI["Dashboard and storefront"] --> HTTP["Flask forms and JSON API"]
    Console["Local customer console"] --> Domain["Operations"]
    HTTP --> Domain
    Worker["Renewal and expiry worker"] --> Domain
    Domain --> DB[("SQLite orders, receipts, memberships and queue")]
    DB --> Ledger["Settled sales ledger"]
    Ledger --> Analytics["Revenue forecast and renewal analysis"]
    Analytics --> UI
```

| Area | Implementation |
| --- | --- |
| Catalog and checkout | Catalog management and customer registration. An order snapshots its price, currency and term. The same request ID reuses an existing order, and a changed payload conflicts. |
| Receipt and entitlement | Payment amount and currency must match the order. Fulfillment, receipt storage and the pending-to-paid transition commit in one transaction. Concurrent duplicates reuse the result. |
| Renewal and expiry | The worker claims the oldest pending renewal and records completion in the same write transaction that extends membership. A failed transaction leaves the job available for retry. Expiry rechecks current state as it writes. |
| Analytics | Settled receipts drive the daily ledger, repeat purchase metrics, a seven-day revenue forecast and chronological backtests against a simple baseline. Paid renewal observations are tracked by membership ID. |

## HTTP API

Read JSON at `GET /api/summary`, `/api/plans`, `/api/customers`, `/api/orders`, `/api/subscriptions`, `/api/jobs`, `/api/activity` and `/api/insights`. The sales export is **GET /reports/sales.csv**.

Obtain a token and a session cookie from `GET /api/session`. Send the cookie, JSON request body and `X-CSRF-Token` on writes.

| Write | JSON fields |
| --- | --- |
| `POST /plans` | `name`, `duration_days`, `amount_minor` |
| `POST /customers` | `name` |
| `POST /orders` | `customer_id`, `plan_id`, `request_id` |
| `POST /orders/{id}/payment` | `event_id`, `amount_minor`, `currency` |
| `POST /subscriptions/{id}/renew` | `request_id` |
| `POST /jobs/run` | Empty object |

Amounts are USD cents. Replay-safe writes return the existing resource. Reusing an identifier for another payload returns **409 Conflict**.

## Tests and demo boundaries

```sh
python -m unittest discover -s tests -v
python scripts/smoke.py
```

The second command exercises the actual HTTP server and writes synthetic records to the running demo. CI verifies Python 3.12 and 3.13 and runs the full checkout-to-renewal flow against the Compose service.

The default workspace is local, single-tenant and loopback-bound. The payment action simulates a verified receipt using fictional data. Set `MEMBEROPS_DB` to choose a SQLite file and `MEMBEROPS_SEED=0` to start without demo records. Forecasting requires at least 14 calendar days and the backtest reports historical error over known sales. Renewal curves describe observed paid periods.
