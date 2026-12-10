"""HTTP session factory with retries and safe credential-redacting error formatting."""

import re
from typing import Iterable, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


def create_session(
    total_retries: int = 2,
    backoff_factor: float = 0.5,
    status_forcelist: tuple = (500, 502, 503, 504),
) -> requests.Session:
    """Create a requests.Session with connection pooling and GET retry logic."""
    session = requests.Session()
    retry = Retry(
        total=total_retries,
        connect=total_retries,
        read=total_retries,
        backoff_factor=backoff_factor,
        status_forcelist=status_forcelist,
        allowed_methods=frozenset(["GET", "HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def sanitize_error(err: Exception, secrets: Optional[Iterable[str]] = None) -> str:
    """Format an exception string while redacting tokens and API keys in URLs."""
    text = str(err)
    # Redact Telegram bot tokens in URLs: /bot123456:ABC-DEF/
    text = re.sub(r"/bot[^/\s]+/", "/bot***/", text)
    # Redact DART API key query param
    text = re.sub(r"(crtfc_key=)[^&\s]+", r"\1***", text)
    if secrets:
        for secret in secrets:
            if secret and len(secret) >= 4:
                text = text.replace(secret, "***")
    return text
