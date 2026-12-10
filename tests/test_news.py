"""Unit tests for US news radar deduplication, holidays, HTML escaping, and multi-ticker state."""

import unittest
from datetime import date, datetime, timedelta, timezone

from news_main import (
    _get_ticker_history,
    _is_similar_to_existing,
    _normalize_gemini_json_object,
    build_briefing_message,
    detect_current_market_session,
    is_us_market_holiday,
)


class TestNewsRadar(unittest.TestCase):
    def test_us_market_holidays(self):
        self.assertTrue(is_us_market_holiday(date(2026, 1, 1)))   # New Year's Day (Thu)
        self.assertTrue(is_us_market_holiday(date(2026, 1, 19)))  # MLK Day
        self.assertTrue(is_us_market_holiday(date(2026, 4, 3)))   # Good Friday 2026
        self.assertTrue(is_us_market_holiday(date(2026, 7, 3)))   # Independence Day observed (Jul 4 is Sat)
        self.assertTrue(is_us_market_holiday(date(2026, 11, 26))) # Thanksgiving 2026
        self.assertTrue(is_us_market_holiday(date(2026, 12, 25))) # Christmas
        self.assertFalse(is_us_market_holiday(date(2026, 12, 10)))

    def test_detect_current_market_session_skips_holidays_and_weekends(self):
        est = timezone(timedelta(hours=-5))
        # Normal weekday 09:00 / 16:00 / 20:00 ET
        self.assertEqual(detect_current_market_session(datetime(2026, 12, 10, 9, 5, tzinfo=est)), ("pre", "2026-12-10_pre"))
        self.assertEqual(
            detect_current_market_session(datetime(2026, 12, 10, 16, 5, tzinfo=est)), ("regular", "2026-12-10_regular")
        )
        self.assertEqual(
            detect_current_market_session(datetime(2026, 12, 10, 20, 5, tzinfo=est)), ("after", "2026-12-10_after")
        )
        # Christmas (Friday) -> skipped
        self.assertIsNone(detect_current_market_session(datetime(2026, 12, 25, 16, 0, tzinfo=est)))
        # Saturday -> skipped
        self.assertIsNone(detect_current_market_session(datetime(2026, 12, 12, 16, 0, tzinfo=est)))

    def test_similar_headline_deduplication(self):
        existing = ["Credo Technology beats Q3 earnings estimates on strong AI cable demand"]
        dup = "Credo Technology beats Q3 earnings estimates amid strong AI cable demand"
        distinct = "Broadcom unveils next generation optical transceiver roadmap for hyperscalers"
        self.assertTrue(_is_similar_to_existing(dup, existing))
        self.assertFalse(_is_similar_to_existing(distinct, existing))

    def test_multi_ticker_history_isolation(self):
        state = {
            "seen_articles": ["legacy_crdo_key"],
            "seen_articles_by_ticker": {},
            "recent_sent_topics": ["Legacy CRDO topic"],
            "recent_sent_topics_by_ticker": {},
        }
        # Multi-ticker mode does NOT leak one ticker's seen keys to another
        crdo_seen, _ = _get_ticker_history(state, "CRDO", is_single_legacy_ticker=False)
        nvda_seen, _ = _get_ticker_history(state, "NVDA", is_single_legacy_ticker=False)
        crdo_seen.append("shared_hyperscaler_capex_article")
        self.assertNotIn("shared_hyperscaler_capex_article", nvda_seen)

    def test_build_briefing_message_escapes_html_and_tracks_included_items(self):
        profile = {"ticker": "CRDO", "company_name": "Credo & Co", "sec_cik": "0001807794"}
        analysis = {
            "overall_sentiment": "🟢 호재 우세",
            "executive_summary": "요약 테스트",
            "sec_alerts": [
                {
                    "form": "8-K",
                    "filing_date": "2026-12-10",
                    "impact_signal": "🟢 호재",
                    "korean_title": "실적 발표",
                    "summary": "매출 급증",
                    "link": "https://www.sec.gov/Archives/test?a=1&b=2",
                    "accession_number": "0001-26-000001",
                }
            ],
            "selected_news": [
                {
                    "layer_badge": "🎯 직접 이슈",
                    "impact_signal": "🟢 호재",
                    "korean_headline": f"헤드라인 {i}",
                    "why_it_matters": "중요 내용 " + ("가" * 600),
                    "publisher": "Reuters",
                    "link": f"https://news.google.com/articles/{i}?x=1&y=2",
                    "norm_key": f"key_{i}",
                    "orig_title": f"Orig {i}",
                }
                for i in range(1, 6)
            ],
        }
        msg, included_sec, included_news = build_briefing_message(profile, analysis, max_len=2500)
        self.assertLessEqual(len(msg), 2500)
        self.assertIn("밸류체인 &amp; SEC 레이더", msg)
        self.assertIn("a=1&amp;b=2", msg)
        self.assertEqual(len(included_sec), 1)
        self.assertLess(len(included_news), 5)

    def test_normalize_gemini_json_object(self):
        norm = _normalize_gemini_json_object([{"article_id": 1, "korean_headline": "Test"}])
        self.assertEqual(len(norm["selected_news"]), 1)
        self.assertEqual(norm["sec_alerts"], [])


if __name__ == "__main__":
    unittest.main()
