"""Describe observed subscription renewals with incomplete follow-up."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Iterable


FOLLOW_UP_DAYS = 90


def renewal_profile(
    payments: Iterable[tuple[int | str, date]], through: date
) -> dict | None:
    """Use explicit subscription IDs, collapsing same-day payments per subscription."""
    history: dict[int | str, set[date]] = defaultdict(set)
    for subscription_id, day in payments:
        if day <= through:
            history[subscription_id].add(day)
    if not history:
        return None

    # A checkout adds one paid period. The next payment closes it if observed
    # during follow-up. A period still open at the reporting date is censored.
    exposure_changes = [0] * (FOLLOW_UP_DAYS + 2)
    events = [0] * (FOLLOW_UP_DAYS + 1)
    periods = 0
    for observed in history.values():
        dates = sorted(observed)
        for index, day in enumerate(dates):
            next_day = dates[index + 1] if index + 1 < len(dates) else None
            last_day = next_day or through
            age = (last_day - day).days
            if age == 0:
                continue
            periods += 1
            exposure_changes[1] += 1
            exposure_changes[min(age, FOLLOW_UP_DAYS) + 1] -= 1
            if next_day and age <= FOLLOW_UP_DAYS:
                events[age] += 1

    at_risk = 0
    remaining = 1.0
    points = []
    for age in range(1, FOLLOW_UP_DAYS + 1):
        at_risk += exposure_changes[age]
        if not at_risk:
            break
        remaining *= 1 - events[age] / at_risk
        points.append({
            "days_since_payment": age,
            "periods_at_risk": at_risk,
            "renewals": events[age],
            "cumulative_renewal_pct": round(100 * (1 - remaining), 1),
        })
    return {
        "subscription_count": len(history),
        "observed_periods": periods,
        "observed_renewals": sum(events),
        "max_follow_up_days": FOLLOW_UP_DAYS,
        "points": points,
    }
