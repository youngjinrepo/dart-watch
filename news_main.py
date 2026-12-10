"""
미국 주식 밸류체인 & SEC EDGAR 공시 인텔리전스 레이더 (1시간 주기 실시간 감시)
- config.json의 news.us_tickers (예: ["CRDO"])에 티커만 넣으면:
  1) [AI 프로파일러] 100% 영문 추론(Thinking)으로 해당 기업의 핵심 제품 용어, 주요 고객사,
     구조적 병목·리스크, 경쟁사를 도출해 3계층(Layer 1~3) 영문 검색 쿼리 자동 생성 및 캐싱
  2) [미국 SEC EDGAR 실시간 공시] API 키 없이 SEC 공식 서버(data.sec.gov)에서
     핵심 공시(8-K, 10-Q/10-K, Form 4, SC 13D/G) 실시간 감지 및 원문 파싱
  3) [미국 현지 3계층 뉴스 수집] Google News US (영문 RSS)에서 직접 이슈 / 전방 수요·CapEx / 생태계·경쟁사 뉴스 수집
  4) [스마트 이력 관리]
     - 티커별 독립 이력으로 다중 티커 감시 시 공통 거시/경쟁사 기사 충돌 방지
     - 텔레그램 발송 실패 시에는 seen_articles에 기록하지 않아 다음 주기에 안전하게 재시도
     - 미국 증시 휴장일에는 장전/장후/애프터 시세 브리핑을 자동 생략
"""

import argparse
import html
import os
import re
import sys
import time
import urllib.parse
import warnings
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from dotenv import load_dotenv

from common.config import (
    CONFIG_FILE,
    KST,
    is_number,
    is_valid_secret,
    load_config,
    load_json_file,
    save_json_file,
)
from common.gemini import call_gemini_json as _call_gemini_json_raw
from common.http import create_session, sanitize_error
from common.telegram import escape_href, send_telegram_message, truncate_telegram_html

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.getenv("CHAT_ID", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

# SEC EDGAR 공식 API 필수 User-Agent 헤더 (형식: AppName/Version (ContactEmail))
_DEFAULT_SEC_UA = "DartWatchIntelligenceBot/2.0 (contact@dartwatch.local)"
SEC_HEADERS = {
    "User-Agent": os.getenv("SEC_USER_AGENT", "").strip() or _DEFAULT_SEC_UA,
    "Accept-Encoding": "gzip, deflate",
}

# 감시할 핵심 SEC 공시 양식
TARGET_SEC_FORMS = {"8-K", "8-K/A", "10-Q", "10-K", "4", "SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A"}

_STOPWORDS = {
    "the", "a", "an", "in", "on", "at", "to", "for", "of", "and", "or", "is", "are",
    "was", "were", "be", "been", "with", "by", "as", "from", "that", "this", "it",
    "its", "after", "amid", "over", "into", "why", "how", "what", "stock", "shares",
    "inc", "corp", "ltd", "group", "holding", "technology", "technologies",
}

# 하위 호환 별칭
_truncate_telegram_html = truncate_telegram_html


def load_news_state(path: Path) -> Dict[str, Any]:
    """
    뉴스, SEC 공시 및 장전/장후/애프터 시세 발송/검토 이력 로드 (하위 호환 지원).
    - seen_articles_by_ticker: 티커별 검토 완료 기사 키
    - recent_sent_topics_by_ticker: 티커별 최근 발송 뉴스 제목 (타 언론사 재탕·유사 기사 차단용)
    - sent_articles: 실제로 텔레그램 발송된 기사 키
    - seen_sec_filings: 이미 확인·발송한 SEC EDGAR 공시 고유번호(accessionNumber)
    - seeded_sec_tickers: 초기 SEC 시드 완료 티커 목록
    - sent_market_sessions: 이미 발송한 미국 증시 세션 키 (예: 2026-11-20_pre)
    """
    raw = load_json_file(path, {})
    if isinstance(raw, list):
        return {
            "seen_articles": list(raw),
            "seen_articles_by_ticker": {},
            "sent_articles": list(raw),
            "recent_sent_topics": [],
            "recent_sent_topics_by_ticker": {},
            "seen_sec_filings": [],
            "seeded_sec_tickers": [],
            "sent_market_sessions": [],
        }
    if not isinstance(raw, dict):
        raw = {}

    seen_by_ticker = raw.get("seen_articles_by_ticker")
    if not isinstance(seen_by_ticker, dict):
        seen_by_ticker = {}
    topics_by_ticker = raw.get("recent_sent_topics_by_ticker")
    if not isinstance(topics_by_ticker, dict):
        topics_by_ticker = {}

    return {
        "seen_articles": list(raw.get("seen_articles", [])),
        "seen_articles_by_ticker": {str(k): list(v) for k, v in seen_by_ticker.items() if isinstance(v, list)},
        "sent_articles": list(raw.get("sent_articles", [])),
        "recent_sent_topics": list(raw.get("recent_sent_topics", [])),
        "recent_sent_topics_by_ticker": {str(k): list(v) for k, v in topics_by_ticker.items() if isinstance(v, list)},
        "seen_sec_filings": list(raw.get("seen_sec_filings", [])),
        "seeded_sec_tickers": list(raw.get("seeded_sec_tickers", [])),
        "sent_market_sessions": list(raw.get("sent_market_sessions", [])),
    }


def save_news_state(path: Path, state: Dict[str, Any], max_history: int = 500) -> None:
    seen_by_ticker = {
        k: list(dict.fromkeys(v))[-max_history:]
        for k, v in (state.get("seen_articles_by_ticker") or {}).items()
        if isinstance(v, list)
    }
    topics_by_ticker = {
        k: list(dict.fromkeys(v))[-40:]
        for k, v in (state.get("recent_sent_topics_by_ticker") or {}).items()
        if isinstance(v, list)
    }
    cleaned = {
        "seen_articles": list(dict.fromkeys(state.get("seen_articles", [])))[-max_history:],
        "seen_articles_by_ticker": seen_by_ticker,
        "sent_articles": list(dict.fromkeys(state.get("sent_articles", [])))[-max_history:],
        "recent_sent_topics": list(dict.fromkeys(state.get("recent_sent_topics", [])))[-40:],
        "recent_sent_topics_by_ticker": topics_by_ticker,
        "seen_sec_filings": list(dict.fromkeys(state.get("seen_sec_filings", [])))[-max_history:],
        "seeded_sec_tickers": list(dict.fromkeys(state.get("seeded_sec_tickers", []))),
        "sent_market_sessions": list(dict.fromkeys(state.get("sent_market_sessions", [])))[-60:],
    }
    save_json_file(path, cleaned)


def _get_ticker_history(state: Dict[str, Any], ticker: str, is_single_legacy_ticker: bool) -> Tuple[List[str], List[str]]:
    """티커별 seen_articles 및 recent_sent_topics 조회 (레거시 단일 티커 데이터 자동 승계)."""
    seen_map: Dict[str, List[str]] = state["seen_articles_by_ticker"]
    topics_map: Dict[str, List[str]] = state["recent_sent_topics_by_ticker"]

    if ticker not in seen_map:
        if is_single_legacy_ticker and not seen_map and state["seen_articles"]:
            seen_map[ticker] = list(state["seen_articles"])
        else:
            seen_map[ticker] = []

    if ticker not in topics_map:
        if is_single_legacy_ticker and not topics_map and state["recent_sent_topics"]:
            topics_map[ticker] = list(state["recent_sent_topics"])
        else:
            topics_map[ticker] = []

    return seen_map[ticker], topics_map[ticker]


def _normalize_gemini_json_object(parsed: Any) -> Dict[str, Any]:
    """Gemini가 JSON 객체 대신 리스트로 응답한 경우에도 안전하게 dict로 정규화."""
    if isinstance(parsed, list):
        if not parsed:
            return {
                "overall_sentiment": "🟡 혼조/관망",
                "executive_summary": "",
                "sec_alerts": [],
                "selected_news": [],
            }
        dict_items = [x for x in parsed if isinstance(x, dict)]
        if any("article_id" in x for x in dict_items):
            return {
                "overall_sentiment": "🟡 혼조/관망",
                "executive_summary": "",
                "sec_alerts": [],
                "selected_news": dict_items,
            }
        if any("sec_id" in x for x in dict_items):
            return {
                "overall_sentiment": "🟡 혼조/관망",
                "executive_summary": "",
                "sec_alerts": dict_items,
                "selected_news": [],
            }
        if len(parsed) == 1 and isinstance(parsed[0], dict):
            parsed = parsed[0]
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object")
    return parsed


def call_gemini_json(
    prompt: str,
    max_tokens: int = 2048,
    temperature: float = 0.1,
    thinking_budget: int = 0,
    session: Optional[requests.Session] = None,
) -> Optional[Dict[str, Any]]:
    """Gemini REST API 호출 (JSON 스키마 응답 + 모델 폴백 + dict 정규화)."""
    parsed = _call_gemini_json_raw(
        prompt=prompt,
        api_key=GEMINI_API_KEY,
        max_tokens=max_tokens,
        temperature=temperature,
        thinking_budget=thinking_budget,
        timeout=60,
        session=session,
    )
    if parsed is None:
        return None
    try:
        return _normalize_gemini_json_object(parsed)
    except ValueError:
        return None


def resolve_sec_cik(
    ticker: str,
    profile: Dict[str, Any],
    session: Optional[requests.Session] = None,
) -> Optional[str]:
    """티커(예: CRDO)에 해당하는 미국 SEC 10자리 CIK 번호 조회."""
    if profile.get("sec_cik"):
        return str(profile["sec_cik"]).zfill(10)
    client = session or requests
    try:
        resp = client.get("https://www.sec.gov/files/company_tickers.json", headers=SEC_HEADERS, timeout=12)
        resp.raise_for_status()
        tickers_map = resp.json()
        target = ticker.upper().strip()
        for item in tickers_map.values():
            if str(item.get("ticker", "")).upper() == target:
                cik = str(item.get("cik_str", "")).zfill(10)
                profile["sec_cik"] = cik
                return cik
    except Exception as e:
        print(f"⚠️ [{ticker}] SEC CIK 번호 조회 실패: {sanitize_error(e)}")
    return None


def _parse_sec_form4_summary(
    cik_int: int,
    acc_no_clean: str,
    primary_doc: str,
    session: Optional[requests.Session] = None,
) -> str:
    """SEC Form 4 (임원/내부자 지분 매매) XML에서 보고자, 직책, 매수/매도 수량 및 단가 요약 추출."""
    client = session or requests
    raw_xml_name = primary_doc.split("/")[-1]
    xml_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_no_clean}/{raw_xml_name}"
    try:
        resp = client.get(xml_url, headers=SEC_HEADERS, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.content, "html.parser")

        owner = soup.find("rptownername").get_text(strip=True) if soup.find("rptownername") else "Insider"
        title_tag = soup.find("officertitle")
        is_dir = soup.find("isdirector")
        role = (
            title_tag.get_text(strip=True)
            if title_tag and title_tag.get_text(strip=True)
            else ("Director" if is_dir and is_dir.get_text(strip=True) in ("1", "true") else "Insider")
        )

        tx_summaries: List[str] = []
        code_map = {
            "P": "Open-Market Purchase (장내매수)",
            "S": "Open-Market Sale (장내매도)",
            "M": "Option Exercise (스톡옵션 행사)",
            "A": "Grant/Award (주식 보상 부여)",
            "F": "Tax Withholding (세금납부용 처분)",
            "G": "Gift (증여)",
        }
        for tx in soup.find_all("nonderivativetransaction")[:4]:
            code_tag = tx.find("transactioncode")
            shares_tag = tx.find("transactionshares")
            price_tag = tx.find("transactionpricepershare")

            code = code_tag.get_text(strip=True) if code_tag else "?"
            shares_val = shares_tag.find("value").get_text(strip=True) if (shares_tag and shares_tag.find("value")) else "?"
            price_val = price_tag.find("value").get_text(strip=True) if (price_tag and price_tag.find("value")) else ""

            code_desc = code_map.get(code, f"Code {code}")
            price_str = f" @ ${price_val}" if price_val else ""
            tx_summaries.append(f"{code_desc}: {shares_val} shares{price_str}")

        tx_text = "; ".join(tx_summaries) if tx_summaries else "Insider equity transaction"
        return f"Insider: {owner} ({role}) | {tx_text}"
    except Exception:
        return "Form 4 Insider Transaction Report"


def _parse_sec_doc_snippet(
    cik_int: int,
    acc_no_clean: str,
    primary_doc: str,
    max_chars: int = 1200,
    session: Optional[requests.Session] = None,
) -> str:
    """8-K, 10-Q, 10-K 등 SEC 공시 원문 앞부분 핵심 텍스트 추출."""
    client = session or requests
    doc_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_no_clean}/{primary_doc}"
    try:
        resp = client.get(doc_url, headers=SEC_HEADERS, timeout=12)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.content, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        text = re.sub(r"\s+", " ", soup.get_text(separator=" ", strip=True))
        return text[:max_chars]
    except Exception:
        return ""


def fetch_sec_edgar_filings(
    ticker: str,
    profile: Dict[str, Any],
    seen_filings: Set[str],
    lookback_days: int = 7,
    session: Optional[requests.Session] = None,
) -> Tuple[List[Dict[str, str]], List[str]]:
    """
    SEC EDGAR 공식 API에서 최근 핵심 공시(8-K, 10-Q, 10-K, Form 4, SC 13D/G) 조회.
    - 반환값: (신규 공시 리스트, 현재 존재하는 전체 최근 공시 번호 리스트[초기 시드용])
    """
    cik = resolve_sec_cik(ticker, profile, session=session)
    if not cik:
        return [], []

    client = session or requests
    cik_int = int(cik)
    sub_url = f"https://data.sec.gov/submissions/CIK{cik}.json"
    try:
        resp = client.get(sub_url, headers=SEC_HEADERS, timeout=12)
        resp.raise_for_status()
        recent = resp.json().get("filings", {}).get("recent", {})

        forms = recent.get("form", [])
        filing_dates = recent.get("filingDate", [])
        acc_nums = recent.get("accessionNumber", [])
        prim_docs = recent.get("primaryDocument", [])
        items_list = recent.get("items", [])

        cutoff_date = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        new_filings: List[Dict[str, str]] = []
        all_recent_acc: List[str] = []

        for i in range(min(len(forms), 40)):
            form = str(forms[i]).strip()
            f_date = str(filing_dates[i]).strip()
            acc_no = str(acc_nums[i]).strip()
            prim_doc = str(prim_docs[i]).strip()
            items_str = str(items_list[i]).strip() if i < len(items_list) else ""

            if form not in TARGET_SEC_FORMS:
                continue

            all_recent_acc.append(acc_no)

            if acc_no in seen_filings or f_date < cutoff_date:
                continue

            acc_clean = acc_no.replace("-", "")
            filing_link = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_clean}/{prim_doc}"

            # SEC 초당 요청 제한 준수를 위한 짧은 간격
            time.sleep(0.15)
            if form == "4":
                detail = _parse_sec_form4_summary(cik_int, acc_clean, prim_doc, session=session)
            else:
                snippet = _parse_sec_doc_snippet(cik_int, acc_clean, prim_doc, max_chars=900, session=session)
                detail = f"Items: {items_str} | Excerpt: {snippet}" if items_str else f"Excerpt: {snippet}"

            new_filings.append(
                {
                    "accession_number": acc_no,
                    "form": form,
                    "filing_date": f_date,
                    "link": filing_link,
                    "detail": detail,
                }
            )

            if len(new_filings) >= 5:
                break

        return new_filings, all_recent_acc[:30]
    except Exception as e:
        print(f"⚠️ [{ticker}] SEC EDGAR 공시 조회 실패: {sanitize_error(e)}")
        return [], []


def get_or_build_ticker_profile(
    ticker: str,
    cache_file: Path,
    force_refresh: bool = False,
    session: Optional[requests.Session] = None,
) -> Optional[Dict[str, Any]]:
    """
    종목 티커(예: CRDO)에 대한 3계층 밸류체인 검색 프로필을 로드하거나,
    캐시에 없으면 100% 영문 추론(Thinking)을 통해 자동 생성하여 저장.
    """
    ticker = ticker.upper().strip()
    profiles = load_json_file(cache_file, {})

    if not force_refresh and ticker in profiles:
        if not profiles[ticker].get("sec_cik"):
            cik = resolve_sec_cik(ticker, profiles[ticker], session=session)
            if cik:
                save_json_file(cache_file, profiles)
        return profiles[ticker]

    print(f"🧠 [{ticker}] 영문 딥리서치(Thinking)로 밸류체인 & 연관 키워드 자동 도출 중...")
    prompt = f"""You are a Senior Wall Street Equity Research Analyst covering US-listed equities.
Your task is to build a comprehensive 3-Layer Intelligence & Search Profile for the US stock ticker: "{ticker}".

Do NOT rely on generic industry clichés. Think deeply from first principles (10-K revenue breakdown, unit economics, customer concentration, upstream bottlenecks, and technological substitution risks) for "{ticker}":
1. What are the exact products/services that drive "{ticker}"'s revenue and margins? What niche technical terms or acronyms do industry insiders use?
2. Who are the actual buyers/customers, and what financial or operational indicators signal that those buyers are accelerating or slowing down their spending/orders?
3. What are the physical, financial, regulatory, or architectural bottlenecks and substitute threats that could disrupt "{ticker}"'s growth thesis?
4. Who are the direct competitors and supply-chain peers whose earnings or product announcements act as leading indicators for "{ticker}"?

Design highly targeted English search queries for Google News US RSS.
IMPORTANT:
- Keep each query concise (using 2 to 4 key English terms) so Google News RSS returns actual recent articles.
- Do NOT include year numbers (e.g., 2024, 2025) in search queries because recency is already filtered automatically.

Return ONLY valid JSON matching this exact schema:
{{
  "ticker": "{ticker}",
  "company_name": "Full official English company name",
  "korean_summary": "2-sentence Korean summary of the core business model and primary stock price drivers",
  "key_products_and_terms": ["Exact product/tech term 1", "Exact product/tech term 2", "Exact product/tech term 3"],
  "key_customers": ["Major customer or buyer segment 1", "Major customer or buyer segment 2"],
  "key_competitors": ["Competitor 1 (Ticker)", "Competitor 2 (Ticker)", "Competitor 3 (Ticker)"],
  "hidden_risks_and_bottlenecks": [
    "Key demand slowdown or budget exhaustion risk (in English)",
    "Key technological substitution or bottleneck risk (in English)"
  ],
  "queries": {{
    "layer1_direct": [
      "Direct company/ticker query 1",
      "Direct company/ticker + product or earnings query 2"
    ],
    "layer2_macro_capex": [
      "Downstream customer spending / budget expansion or slowdown query 1",
      "Customer financial health / ROI / financing / bottleneck query 2",
      "Macro or sector-wide demand cycle query 3"
    ],
    "layer3_ecosystem": [
      "Core niche product / technology adoption or substitution query 1",
      "Key competitor or peer group catalyst query 2",
      "Supply chain / industry standard / architecture shift query 3"
    ]
  }}
}}
"""
    profile = call_gemini_json(prompt, max_tokens=2048, temperature=0.1, thinking_budget=1024, session=session)
    if profile and "queries" in profile:
        resolve_sec_cik(ticker, profile, session=session)
        profiles[ticker] = profile
        save_json_file(cache_file, profiles)
        print(f"✅ [{ticker}] 밸류체인 프로필 생성 및 캐싱 완료 ({cache_file})")
        return profile
    return None


def fetch_us_google_news(
    query: str,
    lookback_days: int = 2,
    limit: int = 8,
    session: Optional[requests.Session] = None,
) -> List[Dict[str, str]]:
    """Google News US (영문) RSS에서 검색어로 최신 미국 현지 기사 수집."""
    client = session or requests
    encoded_q = urllib.parse.quote(f"{query} when:{lookback_days}d")
    url = f"https://news.google.com/rss/search?q={encoded_q}&hl=en-US&gl=US&ceid=US:en"

    try:
        resp = client.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.content, "html.parser")
        items = soup.find_all("item")

        results: List[Dict[str, str]] = []
        for item in items[:limit]:
            raw_title = item.find("title").get_text(strip=True) if item.find("title") else ""
            link = item.find("link").get_text(strip=True) if item.find("link") else ""
            if not link and item.find("link") and item.find("link").next_sibling:
                link = str(item.find("link").next_sibling).strip()
            pub_date = item.find("pubdate").get_text(strip=True) if item.find("pubdate") else ""
            source_tag = item.find("source")
            publisher = source_tag.get_text(strip=True) if source_tag else ""

            clean_title = raw_title
            if publisher and clean_title.endswith(f" - {publisher}"):
                clean_title = clean_title[: -len(f" - {publisher}")].strip()
            elif " - " in clean_title:
                base_title, tail_pub = clean_title.rsplit(" - ", 1)
                if 1 < len(tail_pub) <= 40:
                    clean_title = base_title.strip()
                    if not publisher:
                        publisher = tail_pub.strip()

            if clean_title:
                results.append(
                    {
                        "title": clean_title,
                        "publisher": publisher or "US Media",
                        "pub_date": pub_date,
                        "link": link,
                        "query": query,
                    }
                )
        return results
    except Exception as e:
        print(f"⚠️ 미국 뉴스 RSS 조회 실패 ({query}): {sanitize_error(e)}")
        return []


def _extract_title_tokens(title: str) -> Set[str]:
    words = re.findall(r"[a-z0-9]+", title.lower())
    return {w for w in words if len(w) >= 3 and w not in _STOPWORDS}


def _is_similar_to_existing(title: str, existing_titles: List[str], threshold: float = 0.55) -> bool:
    """단어 집합 유사도(Overlap Coefficient)로 타 언론사 재탕·복제 기사를 사전 차단."""
    tokens_a = _extract_title_tokens(title)
    if len(tokens_a) < 3:
        return False
    for prev in existing_titles:
        tokens_b = _extract_title_tokens(prev)
        if len(tokens_b) < 3:
            continue
        overlap = len(tokens_a & tokens_b) / float(min(len(tokens_a), len(tokens_b)))
        if overlap >= threshold:
            return True
    return False


def collect_layered_articles(
    profile: Dict[str, Any],
    seen_keys: Set[str],
    recent_topics: List[str],
    lookback_days: int = 2,
    max_per_layer: int = 8,
    session: Optional[requests.Session] = None,
) -> Tuple[Dict[str, List[Dict[str, str]]], List[str]]:
    """
    3계층 쿼리를 순회하며 신규 미국 기사 수집 (이미 검토한 seen_keys 및 유사 제목 제외).
    - 반환값: (계층별 신규 기사 dict, 이번 실행에서 수집된 모든 신규 기사 norm_key 리스트)
    """
    queries_cfg = profile.get("queries", {})
    collected: Dict[str, List[Dict[str, str]]] = {
        "layer1_direct": [],
        "layer2_macro_capex": [],
        "layer3_ecosystem": [],
    }
    batch_keys: List[str] = []
    batch_seen: Set[str] = set()
    accepted_titles: List[str] = list(recent_topics)

    for layer_name in ["layer1_direct", "layer2_macro_capex", "layer3_ecosystem"]:
        q_list = queries_cfg.get(layer_name, [])
        layer_items: List[Dict[str, str]] = []
        for q in q_list:
            fetched = fetch_us_google_news(q, lookback_days=lookback_days, limit=max_per_layer, session=session)
            for art in fetched:
                norm_title = re.sub(r"\W+", "", art["title"].lower())[:60]
                if not norm_title or norm_title in batch_seen or norm_title in seen_keys:
                    continue
                batch_seen.add(norm_title)
                batch_keys.append(norm_title)

                if _is_similar_to_existing(art["title"], accepted_titles):
                    continue

                accepted_titles.append(art["title"])
                art["norm_key"] = norm_title
                layer_items.append(art)
                if len(layer_items) >= max_per_layer:
                    break
            if len(layer_items) >= max_per_layer:
                break
        collected[layer_name] = layer_items

    return collected, batch_keys


def _easter_sunday(year: int) -> date:
    """Gregorian Easter Sunday (Anonymous/Meeus algorithm)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th occurrence (1-indexed) of weekday (0=Mon..6=Sun) in year/month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of weekday (0=Mon..6=Sun) in year/month."""
    next_month = date(year + (month // 12), (month % 12) + 1, 1)
    last_day = next_month - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def _observed_holiday(d: date) -> date:
    """NYSE/NASDAQ observed rule: Saturday -> Friday, Sunday -> Monday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def is_us_market_holiday(d: date) -> bool:
    """NYSE/NASDAQ 정규 휴장일 판별 (고정 공휴일 대체휴일 + 이동 공휴일 + 성금요일)."""
    year = d.year
    holidays: Set[date] = set()

    # New Year's Day (Jan 1 — NYSE does not close Dec 31 if Jan 1 is Saturday)
    nyd = date(year, 1, 1)
    if nyd.weekday() == 6:
        holidays.add(date(year, 1, 2))
    elif nyd.weekday() < 5:
        holidays.add(nyd)

    holidays.add(_nth_weekday(year, 1, 0, 3))  # MLK Day
    holidays.add(_nth_weekday(year, 2, 0, 3))  # Presidents' Day
    holidays.add(_easter_sunday(year) - timedelta(days=2))  # Good Friday
    holidays.add(_last_weekday(year, 5, 0))  # Memorial Day
    if year >= 2022:
        holidays.add(_observed_holiday(date(year, 6, 19)))  # Juneteenth
    holidays.add(_observed_holiday(date(year, 7, 4)))  # Independence Day
    holidays.add(_nth_weekday(year, 9, 0, 1))  # Labor Day
    holidays.add(_nth_weekday(year, 11, 3, 4))  # Thanksgiving Day
    holidays.add(_observed_holiday(date(year, 12, 25)))  # Christmas Day

    return d in holidays


def _get_us_eastern_now(now_utc: Optional[datetime] = None) -> datetime:
    """미국 동부시간(ET) 계산 — zoneinfo 우선 사용, Windows tzdata 미설치 시 자동 폴백."""
    ref_utc = now_utc or datetime.now(timezone.utc)
    try:
        return ref_utc.astimezone(ZoneInfo("America/New_York"))
    except ZoneInfoNotFoundError:
        year = ref_utc.year
        march1 = datetime(year, 3, 1, tzinfo=timezone.utc)
        march_second_sun = 1 + ((6 - march1.weekday()) % 7) + 7
        dst_start_utc = datetime(year, 3, march_second_sun, 7, 0, tzinfo=timezone.utc)

        nov1 = datetime(year, 11, 1, tzinfo=timezone.utc)
        nov_first_sun = 1 + ((6 - nov1.weekday()) % 7)
        dst_end_utc = datetime(year, 11, nov_first_sun, 6, 0, tzinfo=timezone.utc)

        offset_hours = -4 if dst_start_utc <= ref_utc < dst_end_utc else -5
        return ref_utc.astimezone(timezone(timedelta(hours=offset_hours)))


def detect_current_market_session(et_now: datetime) -> Optional[Tuple[str, str]]:
    """
    현재 미국 동부시간(ET)이 장전(09시)/장후(16시)/애프터 장후(20시) 브리핑 슬롯인지 판별.
    주말 및 미국 증시 정규 휴장일은 자동 생략.
    """
    if et_now.weekday() > 4 or is_us_market_holiday(et_now.date()):
        return None
    et_date = et_now.strftime("%Y-%m-%d")
    if et_now.hour == 9:
        return "pre", f"{et_date}_pre"
    if et_now.hour == 16:
        return "regular", f"{et_date}_regular"
    if et_now.hour == 20:
        return "after", f"{et_date}_after"
    return None


def fetch_yahoo_quote(
    symbol: str,
    session: Optional[requests.Session] = None,
) -> Optional[Dict[str, Any]]:
    """Yahoo Finance Chart API로 정규장/프리/애프터 시세 및 전일 대비 등락률 조회."""
    client = session or requests
    encoded_sym = urllib.parse.quote(symbol, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded_sym}?interval=5m&range=1d&includePrePost=true"
    try:
        resp = client.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
        resp.raise_for_status()
        results = resp.json().get("chart", {}).get("result", [])
        if not results:
            return None

        res = results[0]
        meta = res.get("meta", {})
        reg_price = meta.get("regularMarketPrice")
        if not is_number(reg_price):
            return None

        prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
        reg_chg_pct: Optional[float] = None
        if is_number(prev_close) and prev_close > 0:
            reg_chg_pct = ((reg_price - prev_close) / prev_close) * 100.0

        day_high = meta.get("regularMarketDayHigh")
        day_low = meta.get("regularMarketDayLow")

        timestamps = res.get("timestamp") or []
        quote_list = res.get("indicators", {}).get("quote") or [{}]
        closes = quote_list[0].get("close") or []
        valid_points = [(t, c) for t, c in zip(timestamps, closes) if is_number(c)]

        periods = meta.get("currentTradingPeriod") or {}
        reg_period = periods.get("regular") or {}
        pre_period = periods.get("pre") or {}
        reg_start = reg_period.get("start", 0)
        reg_end = reg_period.get("end", 0)
        pre_start = pre_period.get("start", 0)

        pre_points = [float(c) for t, c in valid_points if reg_start and pre_start <= t < reg_start]
        reg_points = [float(c) for t, c in valid_points if reg_start and reg_end and reg_start <= t < reg_end]
        post_points = [float(c) for t, c in valid_points if reg_end and t >= reg_end]

        pre_price = pre_points[-1] if pre_points else None
        post_price = post_points[-1] if post_points else None

        pre_chg_pct: Optional[float] = None
        if pre_price is not None:
            pre_base = float(reg_price) if not reg_points else prev_close
            if is_number(pre_base) and pre_base > 0:
                pre_chg_pct = ((pre_price - pre_base) / pre_base) * 100.0

        post_chg_pct: Optional[float] = None
        if post_price is not None and reg_price > 0:
            post_chg_pct = ((post_price - float(reg_price)) / float(reg_price)) * 100.0

        ext_label: Optional[str] = None
        ext_price: Optional[float] = None
        ext_chg_pct: Optional[float] = None
        if post_price is not None and abs(post_price - float(reg_price)) >= 0.005:
            ext_label = "애프터"
            ext_price = post_price
            ext_chg_pct = post_chg_pct
        elif pre_price is not None and not reg_points and abs(pre_price - float(reg_price)) >= 0.005:
            ext_label = "프리"
            ext_price = pre_price
            ext_chg_pct = pre_chg_pct

        return {
            "symbol": symbol,
            "reg_price": float(reg_price),
            "reg_chg_pct": reg_chg_pct,
            "day_high": float(day_high) if is_number(day_high) else None,
            "day_low": float(day_low) if is_number(day_low) else None,
            "pre_price": pre_price,
            "pre_chg_pct": pre_chg_pct,
            "post_price": post_price,
            "post_chg_pct": post_chg_pct,
            "ext_label": ext_label,
            "ext_price": ext_price,
            "ext_chg_pct": ext_chg_pct,
        }
    except Exception as e:
        print(f"⚠️ [{symbol}] 시세 조회 실패: {sanitize_error(e)}")
        return None


def fetch_us_market_snapshot_all(
    tickers: List[str],
    session: Optional[requests.Session] = None,
) -> Dict[str, Any]:
    """감시 티커 전체 및 나스닥/S&P500 현물·선물 시세 스냅샷 조회."""
    ticker_quotes: Dict[str, Optional[Dict[str, Any]]] = {}
    for tk in tickers:
        ticker_quotes[tk] = fetch_yahoo_quote(tk, session=session)

    return {
        "tickers": ticker_quotes,
        "nasdaq": fetch_yahoo_quote("^IXIC", session=session),
        "sp500": fetch_yahoo_quote("^GSPC", session=session),
        "nasdaq_fut": fetch_yahoo_quote("NQ=F", session=session),
        "sp500_fut": fetch_yahoo_quote("ES=F", session=session),
    }


def _format_pct(chg_pct: Optional[float]) -> str:
    if not is_number(chg_pct):
        return ""
    sign = "+" if chg_pct > 0 else ""
    return f" ({sign}{chg_pct:.2f}%)"


def _format_quote_change(quote: Dict[str, Any], currency: str = "$") -> str:
    reg_p = quote["reg_price"]
    price_str = f"{currency}{reg_p:,.2f}"
    return f"{price_str}{_format_pct(quote.get('reg_chg_pct'))}"


def build_market_session_message(
    session_type: str,
    snapshot: Dict[str, Any],
    et_now: Optional[datetime] = None,
) -> str:
    """미국 장전 / 장후 / 애프터 장후 분리 시세·지수 전용 텔레그램 브리핑 생성."""
    et_ref = et_now or _get_us_eastern_now()
    kst_ref = datetime.now(KST)
    time_label = f"{et_ref.strftime('%Y.%m.%d %H:%M')} ET ({kst_ref.strftime('%m.%d %H:%M')} KST)"

    session_titles = {
        "pre": "🌅 <b>[미국 증시 장전 브리핑 · 프리마켓]</b>",
        "regular": "🔔 <b>[미국 증시 장후 브리핑 · 정규장 마감]</b>",
        "after": "🌙 <b>[미국 증시 애프터 장후 브리핑 · 시간외 마감]</b>",
    }
    header = session_titles.get(session_type, "📈 <b>[미국 증시 시세 브리핑]</b>")

    lines = [
        header,
        f"🕒 기준: {html.escape(time_label)}",
        "",
        "📊 <b>미국 주요 지수</b>",
    ]

    nq = snapshot.get("nasdaq")
    sq = snapshot.get("sp500")
    nq_fut = snapshot.get("nasdaq_fut")
    sq_fut = snapshot.get("sp500_fut")

    if session_type == "pre":
        if nq_fut:
            lines.append(f"• 나스닥100 선물: <b>{_format_quote_change(nq_fut, '')}</b>")
        if sq_fut:
            lines.append(f"• S&amp;P500 선물: <b>{_format_quote_change(sq_fut, '')}</b>")
        if nq:
            lines.append(f"• 전일 나스닥 종합: {_format_quote_change(nq, '')}")
        if sq:
            lines.append(f"• 전일 S&amp;P500: {_format_quote_change(sq, '')}")
    elif session_type == "regular":
        if nq:
            lines.append(f"• 나스닥 종합: <b>{_format_quote_change(nq, '')}</b>")
        if sq:
            lines.append(f"• S&amp;P500: <b>{_format_quote_change(sq, '')}</b>")
    else:
        if nq:
            lines.append(f"• 나스닥 종합(마감): <b>{_format_quote_change(nq, '')}</b>")
        if sq:
            lines.append(f"• S&amp;P500(마감): <b>{_format_quote_change(sq, '')}</b>")
        fut_parts: List[str] = []
        if nq_fut:
            fut_parts.append(f"NQ선물 {_format_quote_change(nq_fut, '')}")
        if sq_fut:
            fut_parts.append(f"ES선물 {_format_quote_change(sq_fut, '')}")
        if fut_parts:
            lines.append(f"• 시간외 선물: {' | '.join(fut_parts)}")

    lines.extend(["", "💵 <b>관심 종목 등락</b>"])
    ticker_map = snapshot.get("tickers") or {}
    for tk, tq in ticker_map.items():
        safe_tk = html.escape(tk)
        if not tq:
            lines.append(f"• <b>{safe_tk}</b>: 시세 조회 실패")
            continue

        reg_str = _format_quote_change(tq, "$")
        if session_type == "pre":
            pre_p = tq.get("pre_price")
            if is_number(pre_p):
                pre_str = f"${pre_p:,.2f}{_format_pct(tq.get('pre_chg_pct'))}"
                lines.append(f"• <b>{safe_tk}</b> 프리: <b>{pre_str}</b> (전일 종가 {reg_str})")
            else:
                lines.append(f"• <b>{safe_tk}</b> 전일 종가: <b>{reg_str}</b> (프리마켓 거래 없음)")
        elif session_type == "regular":
            low_p = tq.get("day_low")
            high_p = tq.get("day_high")
            range_str = (
                f" | 저~고 ${low_p:,.2f}~${high_p:,.2f}"
                if is_number(low_p) and is_number(high_p)
                else ""
            )
            lines.append(f"• <b>{safe_tk}</b> 정규장 마감: <b>{reg_str}</b>{range_str}")
        else:
            post_p = tq.get("post_price")
            if is_number(post_p):
                post_str = f"${post_p:,.2f}{_format_pct(tq.get('post_chg_pct'))}"
                lines.append(f"• <b>{safe_tk}</b> 애프터: <b>{post_str}</b> (정규장 {reg_str})")
            else:
                lines.append(f"• <b>{safe_tk}</b> 정규장: <b>{reg_str}</b> (애프터 거래 없음)")

    if ticker_map:
        ticker_links = []
        for tk in list(ticker_map.keys())[:3]:
            tk_url = escape_href(f"https://finance.yahoo.com/quote/{tk}")
            ticker_links.append(f'<a href="{tk_url}">{html.escape(tk)}</a>')
        lines.extend(
            [
                "",
                "📊 "
                + " | ".join(ticker_links)
                + ' | <a href="https://finance.yahoo.com/quote/%5EIXIC">NASDAQ</a>'
                + ' | <a href="https://finance.yahoo.com/quote/%5EGSPC">S&amp;P500</a>',
            ]
        )

    return "\n".join(lines)


def analyze_intelligence_for_ticker(
    profile: Dict[str, Any],
    sec_filings: List[Dict[str, str]],
    layered_articles: Dict[str, List[Dict[str, str]]],
    recent_sent_topics: List[str],
    session: Optional[requests.Session] = None,
) -> Optional[Dict[str, Any]]:
    """신규 SEC EDGAR 공시 및 1~3계층 영문 기사들을 바탕으로 종목 관점의 영향도와 연결고리 분석."""
    ticker = profile.get("ticker", "")
    company_name = profile.get("company_name", ticker)
    kr_summary = profile.get("korean_summary", "")
    products = ", ".join(profile.get("key_products_and_terms", []))
    customers = ", ".join(profile.get("key_customers", []))
    competitors = ", ".join(profile.get("key_competitors", []))
    risks = " / ".join(profile.get("hidden_risks_and_bottlenecks", []))

    sec_lines: List[str] = []
    sec_map: Dict[int, Dict[str, str]] = {}
    if sec_filings:
        for s_idx, sf in enumerate(sec_filings, 1):
            sec_map[s_idx] = sf
            sec_lines.append(f"  [SEC #{s_idx}] Form {sf['form']} ({sf['filing_date']}) | {sf['detail']}")
    else:
        sec_lines.append("  (No new SEC filings in this window)")

    article_lines: List[str] = []
    idx_map: Dict[int, Dict[str, str]] = {}
    counter = 1

    layer_titles = {
        "layer1_direct": "Layer 1: Direct Company Mentions",
        "layer2_macro_capex": "Layer 2: Downstream Customer Budget, Macro & Bottlenecks",
        "layer3_ecosystem": "Layer 3: Core Tech, Supply Chain & Competitors",
    }

    for layer_key, header in layer_titles.items():
        arts = layered_articles.get(layer_key, [])
        article_lines.append(f"\n[{header}]")
        if not arts:
            article_lines.append("  (No new articles)")
            continue
        for a in arts:
            idx_map[counter] = a
            article_lines.append(f"  #{counter} [{a['publisher']}] {a['title']} ({a['pub_date']})")
            counter += 1

    if not sec_map and not idx_map:
        return None

    sec_block = "\n".join(sec_lines)
    articles_block = "\n".join(article_lines)
    recent_topics_block = (
        "\n".join(f"  - {t}" for t in recent_sent_topics[-25:]) if recent_sent_topics else "  (None)"
    )

    prompt = f"""You are a Senior Wall Street Equity Research Analyst.
Target Stock: {ticker} ({company_name})
- Business Summary: {kr_summary}
- Core Products & Niche Terms: {products}
- Key Customers / Buyers: {customers}
- Key Competitors / Peers: {competitors}
- Key Structural Risks & Bottlenecks to Watch: {risks}

Below are the newly detected US SEC EDGAR filings and US English news articles from the latest monitoring cycle.

CRITICAL RULES:
1. SEC FILINGS: If any SEC filings (`[SEC #1]`, etc.) are listed, analyze EVERY ONE of them in `sec_alerts`.
   - For `Form 4` (Insider Transactions): Clearly state who (Name & Title) bought (`P`), sold (`S`), or exercised/withheld (`M`/`F`) how many shares and whether it is a meaningful open-market signal or routine tax/compensation activity.
   - For `8-K`, `10-Q`, `10-K`, `SC 13D/G`: Summarize the exact material event or financial update.
2. STRICT DEDUPLICATION & QUALITY GATE (Hourly Monitoring):
   - Check `[Recently Sent Topics]` below. Do NOT select any article that covers the same underlying event, analyst note, or topic already sent (even if published by a different media outlet with a different headline).
   - Also do NOT select multiple articles in the same batch that cover the same story.
   - Do NOT try to force-fill 5 articles! Select ONLY genuinely new, high-signal articles (1 to 5 items). If only 1 new story is meaningful, return just 1 item in `selected_news`.
   - If all newly collected articles are repeats of `[Recently Sent Topics]`, trivial clickbait, or generic stock-mover recaps, return an empty list `[]` for `selected_news` so we do NOT spam the user.
3. SECOND-ORDER REASONING:
   - Even if a Layer 2 or Layer 3 article does NOT mention "{ticker}" by name, explain the exact second-order causal chain connecting that news to "{ticker}"'s future revenue, orders, margins, or valuation multiples.
   - Do NOT blindly label "record customer spending" as bullish (`🟢 호재`) if the article warns that customer spending is outpacing operating cash flow, relying on debt financing, facing ROI skepticism, or hitting physical bottlenecks. Recognize those as **leading warning signals of future demand/budget slowdown** and classify them as `🟡 주의/체크` or `🔴 악재`.
4. Write all final JSON text fields in natural, institutional-grade Korean.

Return ONLY valid JSON matching this schema:
{{
  "overall_sentiment": "🟢 호재 우세 | 🟡 혼조/관망 | 🔴 수요·업황 주의 중 택 1",
  "executive_summary": "{ticker} 투자자를 위한 핵심 풍향계 2줄 종합 요약 (한국어)",
  "sec_alerts": [
    {{
      "sec_id": SEC 공시 번호(정수, 예: 1),
      "impact_signal": "🟢 호재 | 🟡 주의/체크 | 🔴 악재 | ⚪ 중립 중 택 1",
      "korean_title": "공시 핵심 제목 (예: CTO 장내 매도 15,000주 / 8-K 주주총회 결과 공시)",
      "summary": "투자자 관점의 공시 핵심 내용 및 시사점 1~2문장 설명 (한국어)"
    }}
  ],
  "selected_news": [
    {{
      "article_id": 선택한 기사 번호(정수, 예: 1),
      "layer_badge": "🎯 직접 이슈 | 💰 전방 수요·자본 | 🔗 밸류체인·경쟁사 중 택 1",
      "impact_signal": "🟢 호재 | 🟡 주의/체크 | 🔴 악재 | ⚪ 중립 중 택 1",
      "korean_headline": "미국 기사 핵심 제목 한국어 번역",
      "why_it_matters": "필수 작성(빈 문자열 금지): {ticker} 주주 관점의 핵심 내용 및 2차 연결고리(인과관계) 2문장 설명 (한국어)"
    }}
  ]
}}

[Recently Sent Topics (DO NOT REPEAT THESE STORIES)]
{recent_topics_block}

[Newly Detected US SEC EDGAR Filings]
{sec_block}

[Newly Collected US News Articles]
{articles_block}
"""

    result = call_gemini_json(prompt, max_tokens=3500, temperature=0.1, thinking_budget=1024, session=session)
    if not isinstance(result, dict) or not result:
        return None

    enriched_sec = []
    for s_item in result.get("sec_alerts") or []:
        if not isinstance(s_item, dict):
            continue
        sid = s_item.get("sec_id")
        orig_s = sec_map.get(sid)
        if not orig_s:
            continue
        s_item["form"] = orig_s["form"]
        s_item["filing_date"] = orig_s["filing_date"]
        s_item["link"] = orig_s["link"]
        s_item["accession_number"] = orig_s["accession_number"]
        enriched_sec.append(s_item)
    result["sec_alerts"] = enriched_sec

    enriched_news = []
    for item in result.get("selected_news") or []:
        if not isinstance(item, dict):
            continue
        aid = item.get("article_id")
        orig = idx_map.get(aid)
        if not orig:
            continue
        item["publisher"] = orig.get("publisher", "US Media")
        item["link"] = orig.get("link", "")
        item["norm_key"] = orig.get("norm_key", "")
        item["orig_title"] = orig.get("title", "")
        enriched_news.append(item)
    result["selected_news"] = enriched_news

    return result


def _render_briefing_message(
    profile: Dict[str, Any],
    analysis: Dict[str, Any],
    sec_alerts: List[Dict[str, Any]],
    selected_news: List[Dict[str, Any]],
) -> str:
    ticker = html.escape(profile.get("ticker", ""))
    company_name = html.escape(profile.get("company_name", ""))
    sentiment = html.escape(str(analysis.get("overall_sentiment") or ""))
    exec_summary = html.escape(str(analysis.get("executive_summary") or ""))

    lines = [
        f"🇺🇸 <b>[미국 주식 밸류체인 &amp; SEC 레이더] {ticker}</b>",
        f"🏢 {company_name}",
        f"🧭 풍향계: <b>{sentiment}</b>",
        "",
        f"💡 <b>종합 요약</b>\n{exec_summary}",
    ]

    if sec_alerts:
        lines.extend(["", "🏛️ <b>미국 SEC EDGAR 공식 공시 알림</b>"])
        for sec in sec_alerts:
            form = html.escape(str(sec.get("form") or ""))
            f_date = html.escape(str(sec.get("filing_date") or ""))
            sig = html.escape(str(sec.get("impact_signal") or ""))
            k_title = html.escape(str(sec.get("korean_title") or ""))
            s_desc = html.escape(str(sec.get("summary") or ""))
            s_link = escape_href(sec.get("link", ""))

            lines.append("")
            if s_link:
                lines.append(f'<b>[Form {form} | {sig}]</b> <a href="{s_link}">{k_title}</a> <i>({f_date})</i>')
                lines.append(f"└ <b>공시 내용</b>: {s_desc}")
                lines.append(f'└ 🔗 <a href="{s_link}">SEC EDGAR 원문 공시 보기</a>')
            else:
                lines.append(f"<b>[Form {form} | {sig}]</b> {k_title} <i>({f_date})</i>")
                lines.append(f"└ <b>공시 내용</b>: {s_desc}")

    if selected_news:
        lines.extend(["", "📰 <b>핵심 미국 뉴스 &amp; 연결고리 분석</b>"])
        for i, item in enumerate(selected_news, 1):
            badge = html.escape(str(item.get("layer_badge") or ""))
            signal = html.escape(str(item.get("impact_signal") or ""))
            headline = html.escape(str(item.get("korean_headline") or ""))
            why = html.escape(str(item.get("why_it_matters") or item.get("summary") or ""))
            pub = html.escape(str(item.get("publisher") or "US Media"))
            link = escape_href(item.get("link", ""))

            lines.append("")
            if link:
                lines.append(f'<b>{i}. [{badge} | {signal}]</b> <a href="{link}">{headline}</a>')
                lines.append(f"└ <b>{ticker} 연결고리</b>: {why}")
                lines.append(f'└ 🔗 <a href="{link}">미국 원문 기사 보기 ({pub})</a>')
            else:
                lines.append(f"<b>{i}. [{badge} | {signal}]</b> {headline} <i>({pub})</i>")
                lines.append(f"└ <b>{ticker} 연결고리</b>: {why}")

    cik = profile.get("sec_cik", "")
    sec_search_url = escape_href(
        f"https://www.sec.gov/edgar/browse/?CIK={cik}"
        if cik
        else "https://www.sec.gov/edgar/searchedgar/companysearch"
    )
    raw_ticker = str(profile.get("ticker", "")).strip()
    yahoo_url = escape_href(f"https://finance.yahoo.com/quote/{raw_ticker}")
    sa_url = escape_href(f"https://seekingalpha.com/symbol/{raw_ticker}")
    lines.extend(
        [
            "",
            f'📊 <a href="{yahoo_url}">Yahoo Finance</a> | '
            f'<a href="{sa_url}">Seeking Alpha</a> | '
            f'<a href="{sec_search_url}">SEC EDGAR ({ticker})</a>',
        ]
    )

    return "\n".join(lines)


def build_briefing_message(
    profile: Dict[str, Any],
    analysis: Dict[str, Any],
    max_len: int = 4096,
) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    텔레그램 4,096자 제한에 맞춰 메시지를 렌더링하고,
    실제로 메시지에 포함된 (메시지 문자열, 포함된 SEC 공시 목록, 포함된 뉴스 목록) 반환.
    """
    sec_list = list(analysis.get("sec_alerts", [])[:5])
    news_list = list(analysis.get("selected_news", [])[:5])

    msg = _render_briefing_message(profile, analysis, sec_list, news_list)
    while len(msg) > max_len and news_list:
        news_list.pop()
        msg = _render_briefing_message(profile, analysis, sec_list, news_list)
    while len(msg) > max_len and len(sec_list) > 1:
        sec_list.pop()
        msg = _render_briefing_message(profile, analysis, sec_list, news_list)
    return msg, sec_list, news_list


def main() -> None:
    parser = argparse.ArgumentParser(description="미국 주식 밸류체인 & SEC 공시 인텔리전스 레이더")
    parser.add_argument("--dry-run", action="store_true", help="Telegram 발송 없이 콘솔에 브리핑 출력")
    parser.add_argument("--ticker", type=str, default=None, help="특정 티커만 일회성으로 테스트 (예: --ticker CRDO)")
    parser.add_argument("--refresh-profile", action="store_true", help="밸류체인 검색어 프로필을 새로 생성")
    parser.add_argument("--include-recent-sec", action="store_true", help="테스트용: 최근 30일 내 SEC 공시도 함께 표시")
    parser.add_argument(
        "--market-session",
        choices=["auto", "pre", "regular", "after", "none"],
        default="auto",
        help="미국 증시 지수·종목 시세 브리핑 세션 (auto: 장전/장후/애프터 정시 자동, pre/regular/after: 즉시 실행, none: 생략)",
    )
    args = parser.parse_args()

    config = load_config(CONFIG_FILE)
    news_cfg = config.get("news", {})
    if not news_cfg.get("enabled", True) and not args.ticker:
        print("⏭️ 뉴스 브리핑이 비활성화되어 있습니다.")
        return

    telegram_ready = is_valid_secret(TELEGRAM_TOKEN) and is_valid_secret(CHAT_ID)
    if not args.dry_run and not telegram_ready:
        print("❌ TELEGRAM_TOKEN / CHAT_ID 미설정 (테스트 시 --dry-run 옵션을 사용하세요)")
        sys.exit(1)

    tickers = [args.ticker.upper().strip()] if args.ticker else [
        str(t).upper().strip() for t in news_cfg.get("us_tickers", ["CRDO"]) if str(t).strip()
    ]
    lookback_days = news_cfg.get("lookback_days", 2)
    sec_lookback_days = 30 if args.include_recent_sec else news_cfg.get("sec_lookback_days", 7)
    max_per_layer = news_cfg.get("max_articles_per_layer", 8)
    profile_cache_file = Path(news_cfg.get("profile_cache_file", "us_stock_profiles.json"))
    sent_file = Path(news_cfg.get("sent_file", "news_sent.json"))
    max_history = news_cfg.get("max_history", 500)

    session = create_session()
    state = load_news_state(sent_file)
    seen_sec_set: Set[str] = set(state["seen_sec_filings"])
    state_changed = False

    et_now = _get_us_eastern_now()
    print(f"🚀 미국 주식 밸류체인 & SEC 레이더 시작 ({datetime.now(KST).isoformat()} | ET {et_now.strftime('%Y-%m-%d %H:%M')})")
    print(f"📍 감시 티커: {', '.join(tickers)}\n")

    try:
        # Step A: 미국 증시 지수 & 종목 시세 분리 브리핑 (장전 / 장후 / 애프터 장후)
        target_session: Optional[Tuple[str, str]] = None
        if args.market_session in ("pre", "regular", "after"):
            target_session = (args.market_session, f"{et_now.strftime('%Y-%m-%d')}_{args.market_session}")
        elif args.market_session == "auto":
            auto_sess = detect_current_market_session(et_now)
            if auto_sess and auto_sess[1] not in state["sent_market_sessions"]:
                target_session = auto_sess

        if target_session:
            sess_type, sess_key = target_session
            print(f"📈 미국 증시 시세 브리핑 생성 중 (세션: {sess_type} / {sess_key})...")
            snapshot_all = fetch_us_market_snapshot_all(tickers, session=session)
            market_msg = build_market_session_message(sess_type, snapshot_all, et_now=et_now)
            if args.dry_run:
                print("\n" + "=" * 64)
                for line in market_msg.splitlines():
                    print(line)
                print("=" * 64 + "\n")
            elif send_telegram_message(
                market_msg,
                token=TELEGRAM_TOKEN,
                chat_id=CHAT_ID,
                footer_marker="\n\n📊 ",
                session=session,
            ):
                print(f"✅ 미국 증시 시세 브리핑 발송 완료 ({sess_key})\n")
                if sess_key not in state["sent_market_sessions"]:
                    state["sent_market_sessions"].append(sess_key)
                    state_changed = True
            else:
                print(f"❌ 미국 증시 시세 브리핑 발송 실패 ({sess_key})\n")

        # Step B: 기업별 SEC EDGAR 공시 & 3계층 뉴스 인텔리전스 브리핑 (시세와 완전 분리)
        is_single_legacy = len(tickers) == 1
        for ticker in tickers:
            profile = get_or_build_ticker_profile(
                ticker, profile_cache_file, force_refresh=args.refresh_profile, session=session
            )
            if not profile:
                print(f"⚠️ [{ticker}] 프로필을 생성할 수 없어 건너뜁니다.")
                continue

            ticker_seen_list, ticker_topics_list = _get_ticker_history(state, ticker, is_single_legacy)
            ticker_seen_set = set(ticker_seen_list)

            # 1) SEC EDGAR 공식 공시 체크
            print(f"🏛️ [{ticker}] 미국 SEC EDGAR 공식 공시(8-K, 10-Q/K, Form 4) 조회 중...")
            new_sec_filings, all_recent_sec = fetch_sec_edgar_filings(
                ticker,
                profile,
                seen_filings=seen_sec_set,
                lookback_days=sec_lookback_days,
                session=session,
            )
            if ticker not in state["seeded_sec_tickers"] and all_recent_sec and not args.include_recent_sec:
                new_acc_set = {f["accession_number"] for f in new_sec_filings}
                for old_acc in all_recent_sec:
                    if old_acc not in new_acc_set and old_acc not in seen_sec_set:
                        state["seen_sec_filings"].append(old_acc)
                        seen_sec_set.add(old_acc)
                state["seeded_sec_tickers"].append(ticker)
                state_changed = True

            print(f"   - 신규 SEC 공시: {len(new_sec_filings)}건")

            # 2) 3계층 미국 현지 영문 뉴스 수집
            print(f"🔍 [{ticker}] 3계층 미국 현지 뉴스 수집 중...")
            layered_articles, batch_article_keys = collect_layered_articles(
                profile,
                seen_keys=ticker_seen_set,
                recent_topics=ticker_topics_list,
                lookback_days=lookback_days,
                max_per_layer=max_per_layer,
                session=session,
            )
            total_news = sum(len(v) for v in layered_articles.values())
            print(f"   - 신규 미국 뉴스: 총 {total_news}건")

            if len(new_sec_filings) == 0 and total_news == 0:
                print(f"⏭️ [{ticker}] 지난 체크 이후 새로 올라온 SEC 공시나 미국 기사가 없습니다. (AI 호출 생략)\n")
                continue

            print(f"🤖 [{ticker}] Gemini SEC 공시 & 밸류체인 연결고리 분석 중...")
            analysis = analyze_intelligence_for_ticker(
                profile,
                new_sec_filings,
                layered_articles,
                recent_sent_topics=ticker_topics_list,
                session=session,
            )
            if not analysis:
                print(f"⚠️ [{ticker}] AI 분석 실패 (다음 주기에 재시도합니다).\n")
                continue

            has_sec = bool(analysis.get("sec_alerts"))
            has_news = bool(analysis.get("selected_news"))

            # 채택된 공시/뉴스가 없을 때만 검토 완료 기사 키를 바로 기록 (재평가 방지)
            if not has_sec and not has_news:
                if not args.dry_run and batch_article_keys:
                    ticker_seen_list.extend(batch_article_keys)
                    state["seen_articles"].extend(batch_article_keys)
                    state_changed = True
                print(f"⏭️ [{ticker}] 신규 수집 기사가 모두 이전 발송 주제와 중복되거나 무의미한 소식으로 판별되어 알림을 생략합니다.\n")
                continue

            message, included_sec, included_news = build_briefing_message(profile, analysis)

            if args.dry_run:
                print("\n" + "=" * 64)
                for line in message.splitlines():
                    print(line)
                print("=" * 64 + "\n")
            elif send_telegram_message(
                message,
                token=TELEGRAM_TOKEN,
                chat_id=CHAT_ID,
                footer_marker="\n\n📊 ",
                session=session,
            ):
                print(f"✅ [{ticker}] 브리핑 발송 완료")
                # 발송 성공 이후에만 검토 기사 및 실제 포함된 발송 항목을 이력에 기록
                if batch_article_keys:
                    ticker_seen_list.extend(batch_article_keys)
                    state["seen_articles"].extend(batch_article_keys)
                for item in included_news:
                    if item.get("norm_key"):
                        state["sent_articles"].append(item["norm_key"])
                    orig_t = item.get("orig_title", "")
                    kr_t = item.get("korean_headline", "")
                    if orig_t:
                        topic_label = f"{orig_t} ({kr_t})" if kr_t else orig_t
                        ticker_topics_list.append(topic_label)
                        state["recent_sent_topics"].append(topic_label)
                for s_item in included_sec:
                    if s_item.get("accession_number"):
                        state["seen_sec_filings"].append(s_item["accession_number"])
                        seen_sec_set.add(s_item["accession_number"])
                state_changed = True
            else:
                print(f"❌ [{ticker}] 브리핑 발송 실패 (다음 주기에 재시도합니다)")
    finally:
        if state_changed and not args.dry_run:
            save_news_state(sent_file, state, max_history=max_history)
            print(
                f"💾 이력 저장 완료 (검토 기사 {len(state['seen_articles'])}개, "
                f"SEC 공시 {len(state['seen_sec_filings'])}개)"
            )


if __name__ == "__main__":
    main()
