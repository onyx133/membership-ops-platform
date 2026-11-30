"""Revenue, customer and renewal metrics from completed membership payments."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Mapping

from .forecast import forecast_series
from .renewals import renewal_profile


def _day(value: date | str) -> date:
    if type(value) is date:
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise ValueError("Dates must be calendar dates or ISO date strings")


def build_insights(
    sales: Iterable[Mapping],
    as_of: date | str | None = None,
    *,
    horizon: int = 7,
) -> dict:
    """Summarize a single-currency ledger through the last complete day.

    Each sale has a date, amount_minor and customer_id. An optional stable
    subscription_id supports renewal analysis. The caller supplies settled
    payments from one currency and excludes an unfinished day with as_of.
    Without as_of, the latest ledger date is treated as complete.
    """
    daily: dict[date, list[tuple[int, int, int | str | None]]] = defaultdict(list)
    through = _day(as_of) if as_of is not None else None
    for sale in sales:
        day = _day(sale["date"])
        if through is not None and day > through:
            continue
        amount = sale["amount_minor"]
        customer = sale["customer_id"]
        if type(amount) is not int or amount < 0 or type(customer) is not int:
            raise ValueError("Sales require an integer customer ID and a nonnegative integer amount")
        subscription = sale.get("subscription_id")
        if subscription is not None and type(subscription) not in (int, str):
            raise ValueError("Subscription IDs must be integers or strings")
        daily[day].append((amount, customer, subscription))

    if through is None:
        through = max(daily) if daily else datetime.now(timezone.utc).date()
    first = min(daily, default=None)
    days = [] if first is None else [
        first + timedelta(days=offset) for offset in range((through - first).days + 1)
    ]

    orders_by_customer: dict[int, int] = defaultdict(int)
    subscriptions = []
    series = []
    for day in days:
        orders = daily.get(day, [])
        new_customers = 0
        for _, customer, subscription in orders:
            new_customers += orders_by_customer[customer] == 0
            orders_by_customer[customer] += 1
            if subscription is not None:
                subscriptions.append((subscription, day))
        series.append({
            "date": day.isoformat(),
            "revenue_minor": sum(amount for amount, _, _ in orders),
            "order_count": len(orders),
            "new_customer_count": new_customers,
            "repeat_order_count": len(orders) - new_customers,
        })

    revenue = [row["revenue_minor"] for row in series]
    counts = [row["order_count"] for row in series]
    forecast, backtest = forecast_series(revenue, counts, days, horizon)
    total = sum(revenue)
    orders = sum(counts)
    return {
        "as_of": through.isoformat(),
        "summary": {
            "revenue_minor": total,
            "order_count": orders,
            "customer_count": len(orders_by_customer),
            "repeat_customer_count": sum(count > 1 for count in orders_by_customer.values()),
            "average_order_minor": round(total / orders) if orders else 0,
        },
        "series": series,
        "forecast": forecast,
        "backtest": backtest,
        "renewals": renewal_profile(subscriptions, through),
    }
