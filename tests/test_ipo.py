"""Unit tests for IPO scoring, contrarian scalp logic, and weekly calendar parsers."""

import unittest
from datetime import date

from ipo_main import (
    _extract_calendar_summary_fields,
    _is_offering_terminated,
    _parse_subscription_period,
    evaluate_contrarian_scalp,
    score_ipo_data,
)


def _make_full_a_grade_ipo():
    return {
        "corp_name": "테스트테크",
        "band_low": 10000,
        "band_high": 12000,
        "confirmed_price": 12000,
        "evaluated_price_per_share": 18000,
        "discount_rate_pct": 33.3,
        "is_overvalued": False,
        "tradable_ratio_pct": 14.2,
        "tradable_shares": 1_500_000,
        "tradable_amount_eok": 180.0,
        "competition_rate": 1250.5,
        "price_at_or_above_confirmed_ratio_pct": 95.0,
        "lockup_ratio_pct": 55.0,
        "long_term_lockup_share_pct": 60.0,
        "new_share_ratio_pct": 100.0,
        "rev_profit_growth_score": 6,
        "cashflow_health_score": 4,
        "customer_diversification_score": 5,
        "peer_multiple_score": 12,
        "valuation_basis_score": 5,
        "fund_usage_score": 5,
        "audit_or_accounting_risk": False,
        "customer_concentration_over_80": False,
        "earnings_deteriorating": False,
    }


class TestIpoScoring(unittest.TestCase):
    def test_perfect_a_grade_score(self):
        res = score_ipo_data(_make_full_a_grade_ipo())
        self.assertEqual(res["normalized_score"], 100)
        self.assertEqual(res["completeness_pct"], 100)
        self.assertEqual(res["final_grade"], "A")
        self.assertIn("적극 청약 검토 (A등급)", res["verdict_label"])

    def test_low_completeness_holds_analysis(self):
        sparse = {"competition_rate": 1200.0, "lockup_ratio_pct": 50.0}
        res = score_ipo_data(sparse)
        self.assertLess(res["completeness_pct"], 80)
        self.assertIn("분석 보류", res["verdict_label"])

    def test_boolean_values_not_counted_as_numeric_scores(self):
        data = _make_full_a_grade_ipo()
        data["rev_profit_growth_score"] = True
        data["tradable_ratio_pct"] = False
        res = score_ipo_data(data)
        # 6 pts (growth) + 15 pts (tradable ratio) should not be counted in available_max
        self.assertEqual(res["available_max"], 79)

    def test_compound_risk_cap_limits_grade_to_c(self):
        data = _make_full_a_grade_ipo()
        data["tradable_ratio_pct"] = 42.0
        data["lockup_ratio_pct"] = 2.5
        res = score_ipo_data(data)
        self.assertEqual(res["final_grade"], "C")
        self.assertTrue(any("복합위험" in w for w in res["warnings_triggered"]))

    def test_audit_risk_caps_grade_to_e(self):
        data = _make_full_a_grade_ipo()
        data["audit_or_accounting_risk"] = True
        res = score_ipo_data(data)
        self.assertEqual(res["final_grade"], "E")

    def test_contrarian_scalp_detects_light_discounted_theme(self):
        data = {
            "tradable_amount_eok": 250.0,
            "band_low": 10000,
            "confirmed_price": 8000,
            "hot_theme_tags": ["AI", "로봇"],
            "has_putback_option": True,
        }
        scalp = evaluate_contrarian_scalp(data, {"final_grade": "D"})
        self.assertGreaterEqual(scalp["scalp_score"], 8)
        self.assertIn("역발상 균등 단타 유력", scalp["scalp_verdict"])

    def test_parse_subscription_period_formats_and_year_rollover(self):
        kr = "1. 공모개요 일반청약자 청약일 2026년 12월 14일(월) ~ 15일(화)"
        self.assertEqual(_parse_subscription_period(kr), (date(2026, 12, 14), date(2026, 12, 15), "12.14~12.15"))

        rollover = "청약기일: 2026.12.30(수) ~ 01.02(토)"
        self.assertEqual(_parse_subscription_period(rollover), (date(2026, 12, 30), date(2027, 1, 2), "12.30~01.02"))

    def test_extract_calendar_summary_captures_low_float_under_15_pct(self):
        text = (
            "1. 공모개요 대표주관회사: 미래에셋증권, KB증권 청약기일: 2026.12.21 ~ 2026.12.22 "
            "확정공모가액은 15,000원입니다. "
            "상장 직후 유통 가능 물량은 1,000,000주 (공모 후 기준 12.34%)입니다."
        )
        parsed = _extract_calendar_summary_fields(text)
        self.assertEqual(parsed["brokers"], ["미래에셋증권", "KB증권"])
        self.assertEqual(parsed["price_str"], "15,000원(확정)")
        self.assertAlmostEqual(parsed["tradable_pct"], 12.34, places=2)

    def test_is_offering_terminated_respects_filing_order(self):
        # Older withdrawal followed by a brand-new filing -> NOT terminated
        refiled = [
            {"rcept_no": "20261205000010", "report_nm": "증권신고서(지분증권)"},
            {"rcept_no": "20261101000005", "report_nm": "철회신고서"},
        ]
        self.assertFalse(_is_offering_terminated(refiled))

        # Newer withdrawal after filing -> terminated
        withdrawn = [
            {"rcept_no": "20261206000020", "report_nm": "철회신고서"},
            {"rcept_no": "20261201000010", "report_nm": "증권신고서(지분증권)"},
        ]
        self.assertTrue(_is_offering_terminated(withdrawn))


if __name__ == "__main__":
    unittest.main()
