"""Unit tests for DART disclosure alert helpers in main.py."""

import unittest

from main import build_message, filter_announcements, summarize_simple


class TestDartMain(unittest.TestCase):
    def test_filter_announcements_by_corp_and_keyword(self):
        anns = [
            {"corp_code": "00860332", "corp_name": "메리츠금융지주", "report_nm": "현금ㆍ현물배당결정"},
            {"corp_code": "00860332", "corp_name": "메리츠금융지주", "report_nm": "임원ㆍ주요주주특정증권등소유상황보고서"},
            {"corp_code": "00126380", "corp_name": "삼성전자", "report_nm": "현금ㆍ현물배당결정"},
        ]
        res = filter_announcements(anns, corp_codes=["00860332"], keywords=["배당"])
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["report_nm"], "현금ㆍ현물배당결정")

    def test_summarize_simple_merges_numbered_lines(self):
        raw = (
            "메리츠금융지주/현금배당/(2026.12.10)\n"
            "현금ㆍ현물배당결정\n"
            "1. 배당구분\n"
            "결산배당\n"
            "2. 1주당 배당금(원)\n"
            "2,360\n"
        )
        summary = summarize_simple(raw)
        self.assertIn("1. 배당구분: 결산배당", summary)
        self.assertIn("2. 1주당 배당금(원): 2,360", summary)

    def test_build_message_escapes_html(self):
        ann = {
            "corp_name": "A&B홀딩스",
            "report_nm": "자사주 <소각> 결정",
            "rcept_dt": "20261210",
            "rcept_no": "20261210000123",
        }
        msg = build_message(ann, summary="• 100억 <매입> & 소각")
        self.assertIn("A&amp;B홀딩스", msg)
        self.assertIn("&lt;소각&gt;", msg)
        self.assertIn("&lt;매입&gt; &amp; 소각", msg)
        self.assertIn('href="https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261210000123"', msg)


if __name__ == "__main__":
    unittest.main()
