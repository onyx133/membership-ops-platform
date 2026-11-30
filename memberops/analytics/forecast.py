"""Revenue forecasts and rolling-origin evaluation over complete days."""

from __future__ import annotations

from datetime import date, timedelta
from statistics import mean, median
from typing import Sequence


WINDOW = 28
MIN_HISTORY = 14
BASELINE = "recent_daily_mean"
DEFAULT_MODEL = "weekly_basket_blend"
CANDIDATES = (DEFAULT_MODEL, "weekly_level", "weekday_basket", "seasonal_median")
MAX_BACKTEST_WINDOWS = 8
MIN_SELECTION_WINDOWS = 3
MIN_RELATIVE_GAIN = 0.08


def _winsorize(values: Sequence[int]) -> list[float]:
    positive = [value for value in values if value > 0]
    if not positive:
        return list(values)
    cap = median(positive) * 3
    return [min(value, cap) for value in values]


def _weekday_factors(counts: Sequence[int], days: Sequence[date]) -> list[float]:
    """Redistribute a weekly level across weekdays while preserving the total."""
    positive = [count for count in counts if count > 0]
    base = median(positive) if positive else 1
    buckets: list[list[float]] = [[] for _ in range(7)]
    for count, day in zip(counts, days):
        buckets[day.weekday()].append(count / base)
    observed = {
        weekday: median(bucket)
        for weekday, bucket in enumerate(buckets)
        if len(bucket) >= 2
    }
    if not observed or not any(observed.values()):
        return [1.0] * 7
    level = mean(observed.values())
    return [observed[weekday] / level if weekday in observed else 1.0
            for weekday in range(7)]


def _trimmed_basket(revenue: Sequence[int], counts: Sequence[int]) -> float:
    """Average value per order with the extremes of daily baskets removed."""
    baskets = sorted(amount / count for amount, count in zip(revenue, counts) if count)
    if not baskets:
        return 0.0
    cut = len(baskets) // 5
    return mean(baskets[cut:len(baskets) - cut])


def _weekly_level(revenue: Sequence[int]) -> float:
    """Use the median daily revenue across the last four complete weeks."""
    weeks = min(4, len(revenue) // 7)
    recent = _winsorize(revenue[-7 * weeks:])
    return median(mean(recent[start:start + 7]) for start in range(0, len(recent), 7))


def _candidate(
    revenue: Sequence[int],
    counts: Sequence[int],
    days: Sequence[date],
    horizon: int,
    model: str,
) -> list[float]:
    recent_revenue = revenue[-WINDOW:]
    if model == BASELINE:
        return [mean(recent_revenue)] * horizon

    target_days = [(days[-1] + timedelta(days=offset)).weekday()
                   for offset in range(1, horizon + 1)]
    if model == "seasonal_median":
        weekday_revenue = [[] for _ in range(7)]
        for day, amount in zip(days[-WINDOW:], recent_revenue):
            weekday_revenue[day.weekday()].append(amount)
        return [median(weekday_revenue[weekday]) for weekday in target_days]

    recent_counts = counts[-WINDOW:]
    factors = _weekday_factors(recent_counts, days[-WINDOW:])
    if model == "weekly_level":
        level = _weekly_level(revenue)
    elif model == "weekday_basket":
        level = mean(recent_counts) * _trimmed_basket(recent_revenue, recent_counts)
    else:
        # The blend is less sensitive to unusually busy weeks or large baskets.
        basket_level = mean(recent_counts) * _trimmed_basket(recent_revenue, recent_counts)
        level = (_weekly_level(revenue) + basket_level) / 2
    return [level * factors[weekday] for weekday in target_days]


def _symmetric_error(actual: int, predicted: int) -> float:
    scale = abs(actual) + abs(predicted)
    return 2 * abs(actual - predicted) / scale if scale else 0.0


class _Evaluation:
    """Cache model forecasts by cutoff. Every prediction sees only its prefix."""

    def __init__(
        self, revenue: Sequence[int], counts: Sequence[int], days: Sequence[date], horizon: int
    ):
        self.revenue = revenue
        self.counts = counts
        self.days = days
        self.horizon = horizon
        self.cache: dict[tuple[int, str], list[int]] = {}

    def predict(self, cut: int, model: str) -> list[int]:
        key = (cut, model)
        if key not in self.cache:
            raw = _candidate(self.revenue[:cut], self.counts[:cut], self.days[:cut],
                             self.horizon, model)
            self.cache[key] = [round(value) for value in raw]
        return self.cache[key]

    def _origins(self, through: int) -> list[int]:
        # Each target interval has ended by 'through', and targets never overlap.
        first = max(MIN_HISTORY, through - MAX_BACKTEST_WINDOWS * self.horizon)
        return list(reversed(range(through - self.horizon, first - 1, -self.horizon)))

    def select(self, cut: int) -> str:
        origins = self._origins(cut)
        if len(origins) < MIN_SELECTION_WINDOWS:
            return DEFAULT_MODEL
        actuals = [sum(self.revenue[origin:origin + self.horizon]) for origin in origins]
        losses = {
            model: [_symmetric_error(actual, sum(self.predict(origin, model)))
                    for origin, actual in zip(origins, actuals)]
            for model in CANDIDATES
        }
        weights = [0.97 ** age for age in reversed(range(len(origins)))]
        scores = {model: sum(loss * weight for loss, weight in zip(errors, weights))
                  for model, errors in losses.items()}
        selected = min(CANDIDATES, key=scores.__getitem__)
        wins = sum(score < base for score, base in zip(losses[selected], losses[DEFAULT_MODEL]))
        if (
            scores[selected] < scores[DEFAULT_MODEL] * (1 - MIN_RELATIVE_GAIN)
            and wins / len(origins) >= 0.55
        ):
            return selected
        return DEFAULT_MODEL

    def report(self) -> dict | None:
        windows = []
        for cut in self._origins(len(self.days)):
            actual = sum(self.revenue[cut:cut + self.horizon])
            model = self.select(cut)
            windows.append({
                "trained_through": self.days[cut - 1].isoformat(),
                "target_end": self.days[cut + self.horizon - 1].isoformat(),
                "actual_revenue_minor": actual,
                "projected_revenue_minor": sum(self.predict(cut, model)),
                "baseline_revenue_minor": sum(self.predict(cut, BASELINE)),
                "model": model,
            })
        if not windows:
            return None

        total_actual = sum(window["actual_revenue_minor"] for window in windows)
        projected_error = [
            abs(window["actual_revenue_minor"] - window["projected_revenue_minor"])
            for window in windows
        ]
        baseline_error = [
            abs(window["actual_revenue_minor"] - window["baseline_revenue_minor"])
            for window in windows
        ]
        return {
            "windows": len(windows),
            "horizon": self.horizon,
            "mae_minor": round(mean(projected_error)),
            "baseline_mae_minor": round(mean(baseline_error)),
            "wape_pct": round(100 * sum(projected_error) / total_actual, 1) if total_actual else None,
            "baseline_wape_pct": round(100 * sum(baseline_error) / total_actual, 1)
            if total_actual else None,
            "folds": windows,
        }


def forecast_series(
    revenue: Sequence[int], counts: Sequence[int], days: Sequence[date], horizon: int
) -> tuple[dict | None, dict | None]:
    """Forecast consecutive complete days. A forecast requires two weeks of history."""
    if type(horizon) is not int or not 1 <= horizon <= 90:
        raise ValueError("horizon must be an integer between 1 and 90")
    if len(days) < MIN_HISTORY:
        return None, None

    evaluation = _Evaluation(revenue, counts, days, horizon)
    selected = evaluation.select(len(days))
    forecast = evaluation.predict(len(days), selected)
    return {
        "model": selected,
        "horizon": horizon,
        "trained_through": days[-1].isoformat(),
        "projected_revenue_minor": sum(forecast),
        "points": [
            {"date": (days[-1] + timedelta(days=offset)).isoformat(), "revenue_minor": amount}
            for offset, amount in enumerate(forecast, start=1)
        ],
    }, evaluation.report()
