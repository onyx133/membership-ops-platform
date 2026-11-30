import json
import unittest
from datetime import date, timedelta

from memberops.analytics import build_insights


DAY = date(2026, 1, 5)


def sale(offset, amount, customer_id=1, subscription_id=None):
    return {
        "date": (DAY + timedelta(days=offset)).isoformat(),
        "amount_minor": amount,
        "customer_id": customer_id,
        "subscription_id": subscription_id,
    }


class AnalyticsTests(unittest.TestCase):
    def test_empty_ledger_and_invalid_horizon(self):
        result = build_insights([], as_of=DAY)
        self.assertEqual(result["as_of"], DAY.isoformat())
        self.assertEqual(result["series"], [])
        self.assertEqual(result["summary"]["revenue_minor"], 0)
        self.assertIsNone(result["forecast"])
        self.assertIsNone(result["backtest"])
        self.assertIsNone(result["renewals"])
        with self.assertRaisesRegex(ValueError, "horizon"):
            build_insights([], horizon=0)

    def test_summary_fills_gaps_and_counts_repeat_orders(self):
        result = build_insights([sale(2, 600, 4), sale(0, 200, 1),
                                 sale(2, 400, 1), sale(0, 300, 1)], as_of="2026-01-08")
        self.assertEqual(result["summary"], {
            "revenue_minor": 1500,
            "order_count": 4,
            "customer_count": 2,
            "repeat_customer_count": 1,
            "average_order_minor": 375,
        })
        self.assertEqual([row["revenue_minor"] for row in result["series"]], [500, 0, 1000, 0])
        self.assertEqual([row["new_customer_count"] for row in result["series"]], [1, 0, 1, 0])
        self.assertEqual([row["repeat_order_count"] for row in result["series"]], [1, 0, 1, 0])
        self.assertIsNone(result["forecast"])

    def test_weekday_pattern_and_integer_forecast(self):
        ledger = [sale(offset, 1000) for offset in range(70) if offset % 7 < 5]
        end = DAY + timedelta(days=69)
        result = build_insights(ledger, as_of=end)
        forecast = result["forecast"]
        self.assertEqual(forecast["trained_through"], end.isoformat())
        self.assertEqual([point["revenue_minor"] for point in forecast["points"]],
                         [1000, 1000, 1000, 1000, 1000, 0, 0])
        self.assertEqual(forecast["projected_revenue_minor"], 5000)
        self.assertEqual(result["backtest"]["mae_minor"], 0)
        json.dumps(result, allow_nan=False)

    def test_future_sales_cannot_change_historical_insights(self):
        ledger = [sale(offset, 10 * (offset % 7), subscription_id=12) for offset in range(90)]
        end = DAY + timedelta(days=69)
        self.assertEqual(build_insights(ledger[:70], as_of=end),
                         build_insights(ledger, as_of=end))

    def test_backtest_folds_match_causal_cutoffs_and_do_not_overlap(self):
        ledger = [sale(offset, 5 * offset + 10) for offset in range(70)]
        result = build_insights(ledger)
        backtest = result["backtest"]
        previous_end = DAY
        self.assertEqual(backtest["windows"], len(backtest["folds"]))
        for fold in backtest["folds"]:
            cutoff = date.fromisoformat(fold["trained_through"])
            target_end = date.fromisoformat(fold["target_end"])
            self.assertLessEqual(previous_end, cutoff)
            self.assertEqual((target_end - cutoff).days, 7)
            before = build_insights(ledger, as_of=cutoff)["forecast"]
            self.assertEqual(fold["model"], before["model"])
            self.assertEqual(fold["projected_revenue_minor"], before["projected_revenue_minor"])
            previous_end = target_end

    def test_no_percentage_error_when_actual_amount_is_zero(self):
        ledger = [sale(offset, 0) for offset in range(40)]
        result = build_insights(ledger)
        self.assertEqual(result["forecast"]["projected_revenue_minor"], 0)
        self.assertEqual(result["backtest"]["mae_minor"], 0)
        self.assertIsNone(result["backtest"]["wape_pct"])

    def test_renewal_profile_uses_subscription_id_and_censors_open_periods(self):
        ledger = [
            sale(0, 500, 1, 40), sale(3, 500, 1, 40), sale(3, 500, 1, 40),
            sale(0, 600, 1, 42), sale(6, 600, 2, 43), sale(2, 600, 2),
        ]
        report = build_insights(ledger, as_of=DAY + timedelta(days=7))["renewals"]
        self.assertEqual(report["subscription_count"], 3)
        self.assertEqual(report["observed_periods"], 4)
        self.assertEqual(report["observed_renewals"], 1)
        self.assertEqual(report["points"][2], {
            "days_since_payment": 3,
            "periods_at_risk": 3,
            "renewals": 1,
            "cumulative_renewal_pct": 33.3,
        })

    def test_negative_or_non_integer_payment_amount_is_rejected(self):
        for amount in (-1, 1.5, True):
            with self.subTest(amount=amount), self.assertRaisesRegex(ValueError, "amount"):
                build_insights([sale(0, amount)])


if __name__ == "__main__":
    unittest.main()
