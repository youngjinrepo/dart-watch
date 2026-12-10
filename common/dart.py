"""DART Open API list pagination and document XML/HTML extraction helpers."""

import io
import warnings
import zipfile
from typing import Any, Dict, List, Optional

import requests
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

from common.http import sanitize_error

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

DART_LIST_URL = "https://opendart.fss.or.kr/api/list.json"
DART_DOCUMENT_URL = "https://opendart.fss.or.kr/api/document.xml"


def extract_clean_text(raw_bytes: bytes) -> str:
    """Strip script/style tags and extract clean newline-separated text from HTML/XML bytes."""
    soup = BeautifulSoup(raw_bytes, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    return soup.get_text(separator="\n", strip=True)


def fetch_dart_list_paginated(
    api_key: str,
    bgn_de: str,
    end_de: str,
    base_url: str = DART_LIST_URL,
    page_count: int = 100,
    max_pages: int = 30,
    extra_params: Optional[Dict[str, Any]] = None,
    timeout: int = 10,
    session: Optional[requests.Session] = None,
) -> List[Dict[str, Any]]:
    """Fetch paginated filing lists from DART Open API list.json."""
    client = session or requests
    results: List[Dict[str, Any]] = []
    page_no = 1
    capped_count = min(max(1, page_count), 100)

    while page_no <= max_pages:
        params: Dict[str, Any] = {
            "crtfc_key": api_key,
            "bgn_de": bgn_de,
            "end_de": end_de,
            "page_no": page_no,
            "page_count": capped_count,
        }
        if extra_params:
            params.update(extra_params)

        resp = client.get(base_url, params=params, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        status = data.get("status")

        # 013: 조회된 데이터가 없음
        if status == "013":
            break
        if status != "000":
            print(f"⚠️ DART API 에러 (page {page_no}): {data.get('message', 'Unknown error')}")
            break

        page_list = data.get("list", [])
        results.extend(page_list)

        total_page = data.get("total_page", 1)
        if page_no >= total_page or not page_list:
            break
        page_no += 1

    return results


def download_dart_document_text(
    rcept_no: str,
    api_key: str,
    timeout: int = 25,
    max_chars: Optional[int] = None,
    session: Optional[requests.Session] = None,
) -> Optional[str]:
    """Download DART document.xml ZIP and extract text from the largest XML/HTML entry."""
    client = session or requests
    try:
        resp = client.get(
            DART_DOCUMENT_URL,
            params={"crtfc_key": api_key, "rcept_no": rcept_no},
            timeout=timeout,
        )
        resp.raise_for_status()
        if resp.content[:2] != b"PK":
            return None

        with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
            all_names = z.namelist()
            if not all_names:
                return None
            doc_names = [n for n in all_names if n.lower().endswith((".xml", ".html", ".htm"))]
            ordered_names = sorted(
                doc_names if doc_names else all_names,
                key=lambda n: z.getinfo(n).file_size,
                reverse=True,
            )
            for name in ordered_names:
                text = extract_clean_text(z.read(name))
                if text:
                    return text[:max_chars] if max_chars is not None else text
    except Exception as e:
        print(f"⚠️ DART 문서 다운로드 실패 ({rcept_no}): {sanitize_error(e, secrets=[api_key])}")
    return None
