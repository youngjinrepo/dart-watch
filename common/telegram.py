"""Telegram HTML formatting, safe tag-aware truncation, and delivery."""

import html
import re
from typing import List, Optional

import requests

from common.http import sanitize_error

_TAG_TOKEN_RE = re.compile(r"<(/?)([a-zA-Z0-9]+)(?:\s[^>]*)?>")
_HTML_STRIP_RE = re.compile(r"<[^>]+>")


def escape_href(url: str) -> str:
    """Escape a URL safely for inclusion inside an HTML href attribute."""
    return html.escape(str(url or "").strip(), quote=True)


def _close_unclosed_tags(fragment: str) -> str:
    """Close any Telegram HTML tags left open in a truncated fragment."""
    stack: List[str] = []
    for match in _TAG_TOKEN_RE.finditer(fragment):
        is_closing = bool(match.group(1))
        tag = match.group(2).lower()
        if is_closing:
            if tag in stack:
                # Pop back to the matching opening tag
                while stack:
                    popped = stack.pop()
                    if popped == tag:
                        break
        else:
            stack.append(tag)
    if not stack:
        return fragment
    closing = "".join(f"</{tag}>" for tag in reversed(stack))
    return fragment + closing


def _safe_cut_html(text: str, max_len: int) -> str:
    """Cut HTML text to at most max_len chars without broken tags or unclosed tags."""
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text

    # First try line-boundary truncation
    lines = text.splitlines()
    kept: List[str] = []
    total = 0
    for line in lines:
        add_len = len(line) + (1 if kept else 0)
        if total + add_len > max_len:
            break
        kept.append(line)
        total += add_len

    if kept:
        candidate = "\n".join(kept)
    else:
        candidate = text[:max_len]
        # Remove incomplete trailing HTML tag (e.g., '<a href="ht')
        candidate = re.sub(r"<[^>]*$", "", candidate)
        # Remove incomplete HTML entity (e.g., '&am')
        candidate = re.sub(r"&[a-zA-Z0-9#]*$", "", candidate)

    closed = _close_unclosed_tags(candidate)
    # If closing tags pushed us slightly over max_len, trim candidate and re-close
    while len(closed) > max_len and candidate:
        excess = len(closed) - max_len
        candidate = candidate[: max(0, len(candidate) - excess - 1)]
        candidate = re.sub(r"<[^>]*$", "", candidate)
        candidate = re.sub(r"&[a-zA-Z0-9#]*$", "", candidate)
        closed = _close_unclosed_tags(candidate)
    return closed


def truncate_telegram_html(
    message: str,
    limit: int = 4096,
    footer_marker: str = "\n\n🔗 ",
) -> str:
    """
    Truncate a Telegram HTML message to <= limit characters while preserving the footer
    and guaranteeing balanced HTML tags.
    """
    if len(message) <= limit:
        return message

    footer = ""
    body = message
    if footer_marker and footer_marker in message:
        body, tail = message.rsplit(footer_marker, 1)
        footer = footer_marker + tail

    suffix = "\n...(생략)" + footer
    max_body = limit - len(suffix)
    if max_body >= 100:
        cut_body = _safe_cut_html(body, max_body)
        result = cut_body + suffix
        if len(result) <= limit:
            return result

    # Fallback if footer itself is huge
    fallback_suffix = "\n...(생략)"
    return _safe_cut_html(message, limit - len(fallback_suffix)) + fallback_suffix


def _strip_html_to_plain(message: str) -> str:
    return html.unescape(_HTML_STRIP_RE.sub("", message))


def send_telegram_message(
    message: str,
    token: str,
    chat_id: str,
    footer_marker: str = "\n\n🔗 ",
    disable_web_page_preview: bool = True,
    session: Optional[requests.Session] = None,
) -> bool:
    """
    Send an HTML message via Telegram Bot API.
    Automatically truncates to 4,096 chars and falls back to plain text on HTML parse errors.
    """
    client = session or requests
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    safe_message = truncate_telegram_html(message, footer_marker=footer_marker)
    payload = {
        "chat_id": chat_id,
        "text": safe_message,
        "parse_mode": "HTML",
        "disable_web_page_preview": disable_web_page_preview,
    }

    try:
        resp = client.post(url, json=payload, timeout=10)
        if resp.status_code == 400:
            try:
                err_desc = str(resp.json().get("description", ""))
            except Exception:
                err_desc = ""
            if "parse entities" in err_desc.lower():
                print("⚠️ Telegram HTML 파싱 실패 -> 일반 텍스트로 재전송합니다.")
                plain_text = _strip_html_to_plain(safe_message)[:4096]
                fallback_payload = {
                    "chat_id": chat_id,
                    "text": plain_text,
                    "disable_web_page_preview": disable_web_page_preview,
                }
                fb_resp = client.post(url, json=fallback_payload, timeout=10)
                fb_resp.raise_for_status()
                return bool(fb_resp.json().get("ok", False))

        resp.raise_for_status()
        result = resp.json()
        if result.get("ok"):
            return True
        print(f"⚠️ Telegram 발송 실패: {result.get('description', 'Unknown error')}")
        return False
    except Exception as e:
        print(f"❌ Telegram API 호출 실패: {sanitize_error(e, secrets=[token])}")
        return False
