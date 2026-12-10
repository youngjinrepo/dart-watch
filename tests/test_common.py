"""Unit tests for shared common modules."""

import unittest
from unittest.mock import MagicMock

from common.config import is_number, is_valid_secret
from common.http import sanitize_error
from common.telegram import escape_href, send_telegram_message, truncate_telegram_html


class TestCommonHelpers(unittest.TestCase):
    def test_is_number_excludes_booleans(self):
        self.assertTrue(is_number(0))
        self.assertTrue(is_number(42))
        self.assertTrue(is_number(3.14))
        self.assertFalse(is_number(True))
        self.assertFalse(is_number(False))
        self.assertFalse(is_number("123"))
        self.assertFalse(is_number(None))

    def test_is_valid_secret(self):
        self.assertFalse(is_valid_secret(None))
        self.assertFalse(is_valid_secret(""))
        self.assertFalse(is_valid_secret("   "))
        self.assertFalse(is_valid_secret("your-api-key"))
        self.assertTrue(is_valid_secret("real-secret-123"))

    def test_sanitize_error_redacts_tokens(self):
        err = Exception(
            "400 Client Error for url: https://api.telegram.org/bot123456:ABC_SECRET/sendMessage?crtfc_key=MYDARTKEY"
        )
        cleaned = sanitize_error(err, secrets=["CUSTOM_SECRET"])
        self.assertNotIn("123456:ABC_SECRET", cleaned)
        self.assertNotIn("MYDARTKEY", cleaned)
        self.assertIn("/bot***/", cleaned)
        self.assertIn("crtfc_key=***", cleaned)

        err2 = Exception("failed with CUSTOM_SECRET inside")
        self.assertNotIn("CUSTOM_SECRET", sanitize_error(err2, secrets=["CUSTOM_SECRET"]))

    def test_escape_href(self):
        url = 'https://news.google.com/rss/articles/abc?a=1&b=2&copy="test"'
        escaped = escape_href(url)
        self.assertIn("&amp;b=2", escaped)
        self.assertIn("&quot;test&quot;", escaped)

    def test_truncate_telegram_html_preserves_footer_and_balances_tags(self):
        body = "<b>" + ("A" * 500) + "</b>"
        footer = '\n\n🔗 <a href="https://example.com">링크</a>'
        msg = body + footer
        truncated = truncate_telegram_html(msg, limit=250, footer_marker="\n\n🔗 ")
        self.assertLessEqual(len(truncated), 250)
        self.assertIn('🔗 <a href="https://example.com">링크</a>', truncated)
        self.assertEqual(truncated.count("<b>"), truncated.count("</b>"))

    def test_send_telegram_message_falls_back_to_plain_on_html_error(self):
        mock_session = MagicMock()
        bad_resp = MagicMock()
        bad_resp.status_code = 400
        bad_resp.json.return_value = {"ok": False, "description": "Bad Request: can't parse entities"}

        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.json.return_value = {"ok": True}

        mock_session.post.side_effect = [bad_resp, ok_resp]

        sent = send_telegram_message("<b>Broken", token="123:TOKEN", chat_id="999", session=mock_session)
        self.assertTrue(sent)
        self.assertEqual(mock_session.post.call_count, 2)
        second_payload = mock_session.post.call_args_list[1].kwargs["json"]
        self.assertNotIn("parse_mode", second_payload)
        self.assertEqual(second_payload["text"], "Broken")


if __name__ == "__main__":
    unittest.main()
