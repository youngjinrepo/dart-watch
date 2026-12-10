"""
DART 공시 자동 알림 시스템
- DART Open API를 사용한 실시간 공시 조회
- Telegram 메시지 발송
- rcept_no 기반 중복 방지 (해시 미사용)
"""

import argparse
import html
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from dotenv import load_dotenv

from common.config import (
    CONFIG_FILE,
    KST,
    is_valid_secret,
    load_config,
    load_json_file,
    save_json_file,
)
from common.dart import (
    DART_LIST_URL,
    download_dart_document_text,
    extract_clean_text,
    fetch_dart_list_paginated,
)
from common.gemini import call_gemini
from common.http import create_session, sanitize_error
from common.telegram import escape_href, send_telegram_message, truncate_telegram_html

load_dotenv()

DART_API_KEY = os.getenv("DART_API_KEY", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.getenv("CHAT_ID", "").strip()

# 하위 호환을 위한 별칭
_truncate_telegram_html = truncate_telegram_html


def load_sent_history(sent_file: Path) -> List[str]:
    """이미 발송한 rcept_no 목록 로드 (발송 순서 유지)."""
    data = load_json_file(sent_file, [])
    if isinstance(data, list):
        return [str(item) for item in data]
    return []


def save_sent_history(sent_file: Path, rcept_nos: List[str], max_history: int = 100) -> None:
    """발송한 rcept_no 목록 저장 (순서 유지, 중복 제거 후 최근 N개만 유지)."""
    try:
        unique_ordered = list(dict.fromkeys(rcept_nos))
        recent = unique_ordered[-max_history:]
        save_json_file(sent_file, recent)
    except Exception as e:
        print(f"❌ 발송 이력 저장 실패: {e}")


def fetch_dart_announcements(
    corp_codes: List[str],
    api_key: Optional[str] = None,
    dart_base_url: str = DART_LIST_URL,
    api_page_count: int = 100,
    days: Optional[int] = None,
    session: Optional[requests.Session] = None,
) -> Optional[List[Dict[str, Any]]]:
    """
    DART API에서 공시 목록 조회 (KST 기준).
    - days 지정 시: 최근 N일간 조회 (테스트용)
    - 월요일: 금요일(19:00 이후 야간 공시 포함)부터 당일까지
    - 주말(토/일): 금요일부터 당일까지
    - 화~금: 전일(19:00 이후 야간 공시 포함)부터 당일까지
    - 감시 대상 기업이 1~20개이면 기업별 조회로 결산 시즌 3,000건 초과 누락 방지

    Returns:
        Optional[List[Dict]]: 공시 리스트 (API 통신/파싱 오류 시 None)
    """
    key = (api_key if api_key is not None else DART_API_KEY).strip()
    try:
        today = datetime.now(KST)

        if days is not None and days > 0:
            start_date = today - timedelta(days=days)
            end_date = today
        elif today.weekday() == 0:
            start_date = today - timedelta(days=3)
            end_date = today
        elif today.weekday() >= 5:
            days_to_friday = today.weekday() - 4
            start_date = today - timedelta(days=days_to_friday)
            end_date = today
        else:
            start_date = today - timedelta(days=1)
            end_date = today

        bgn_de = start_date.strftime("%Y%m%d")
        end_de = end_date.strftime("%Y%m%d")
        print(f"📅 조회 기간 (KST): {bgn_de} ~ {end_de}")

        announcements: List[Dict[str, Any]] = []
        unique_codes = list(dict.fromkeys(c.strip() for c in corp_codes if c and c.strip()))
        if 1 <= len(unique_codes) <= 20:
            for code in unique_codes:
                announcements.extend(
                    fetch_dart_list_paginated(
                        api_key=key,
                        bgn_de=bgn_de,
                        end_de=end_de,
                        base_url=dart_base_url,
                        page_count=api_page_count,
                        extra_params={"corp_code": code},
                        session=session,
                    )
                )
        else:
            announcements = fetch_dart_list_paginated(
                api_key=key,
                bgn_de=bgn_de,
                end_de=end_de,
                base_url=dart_base_url,
                page_count=api_page_count,
                session=session,
            )

        print(f"📊 조회된 공시 총 {len(announcements)}개")
        return announcements
    except Exception as e:
        print(f"❌ DART API 호출 실패: {sanitize_error(e, secrets=[key])}")
        return None


def filter_announcements(
    announcements: List[Dict[str, Any]],
    corp_codes: List[str],
    keywords: List[str],
) -> List[Dict[str, Any]]:
    """공시 목록을 기업 코드와 키워드로 필터링."""
    filtered: List[Dict[str, Any]] = []

    if corp_codes:
        code_set = set(corp_codes)
        code_match = [ann for ann in announcements if ann.get("corp_code", "") in code_set]
    else:
        code_match = list(announcements)
    print(f"📌 기업 코드 필터링: {len(announcements)} → {len(code_match)}개")
    if code_match:
        print(f"   샘플: {code_match[0].get('corp_name', 'N/A')} - {code_match[0].get('report_nm', 'N/A')}")

    valid_keywords = [k.strip() for k in (keywords or []) if k and k.strip()]

    for ann in code_match:
        title = ann.get("report_nm", "")
        if valid_keywords and not any(kw.lower() in title.lower() for kw in valid_keywords):
            continue
        filtered.append(ann)

    print(f"🔍 키워드 필터링: {len(code_match)} → {len(filtered)}개 공시 해당")
    return filtered


def fetch_announcement_text(
    rcept_no: str,
    api_key: Optional[str] = None,
    session: Optional[requests.Session] = None,
) -> Optional[str]:
    """
    DART 공시 원문 텍스트 조회.
    1차: DART Open API (document.xml ZIP 다운로드)
    2차 (fallback): DART 웹 뷰어 (dsaf001/main.do -> report/viewer.do)
    """
    key = (api_key if api_key is not None else DART_API_KEY).strip()
    if key:
        text = download_dart_document_text(
            rcept_no=rcept_no,
            api_key=key,
            timeout=15,
            max_chars=4000,
            session=session,
        )
        if text:
            return text

    # 2차: DART 웹 뷰어 스크래핑 (fallback)
    client = session or requests
    main_url = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        main_resp = client.get(main_url, timeout=10, headers=headers)
        main_resp.raise_for_status()
        match = re.search(
            r'viewDoc\(["\'](\d+)["\']\s*,\s*["\'](\d+)["\']\s*,\s*["\']([^"\']*)["\']\s*,\s*["\']([^"\']*)["\']\s*,\s*["\']([^"\']*)["\']\s*,\s*["\']([^"\']*)["\']',
            main_resp.text,
        )
        if not match:
            return None

        params = {
            "rcpNo": match.group(1),
            "dcmNo": match.group(2),
            "eleId": match.group(3),
            "offset": match.group(4),
            "length": match.group(5),
            "dtd": match.group(6),
        }
        viewer_resp = client.get(
            "https://dart.fss.or.kr/report/viewer.do",
            params=params,
            timeout=10,
            headers=headers,
        )
        viewer_resp.raise_for_status()
        text = extract_clean_text(viewer_resp.content)
        return text[:4000] if text else None
    except Exception as e:
        print(f"⚠️ 공시 원문 조회 실패: {sanitize_error(e)}")
        return None


def summarize_simple(text: str, max_len: int = 350) -> Optional[str]:
    """AI API 키가 없을 때 공시 원문에서 핵심 내용을 발췌."""
    if not text:
        return None

    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line and line != "-"]

    if lines and "/" in lines[0] and "(" in lines[0]:
        lines = lines[1:]

    if len(lines) >= 2 and len(lines[0]) < 40 and not re.match(r"^\d+\.", lines[0]):
        lines = lines[1:]

    merged: List[str] = []
    for line in lines:
        if re.match(r"^(\d+\.|[-※•])", line):
            merged.append(line)
        elif merged:
            if re.match(r"^\d+\.", merged[-1]) and ":" not in merged[-1]:
                merged[-1] = f"{merged[-1]}: {line}"
            else:
                merged[-1] = f"{merged[-1]} {line}"
        else:
            merged.append(line)

    result = "\n".join(merged).strip()
    if not result:
        return None
    if len(result) > max_len:
        return result[:max_len].rstrip() + "…"
    return result


def summarize_with_gemini(
    text: str,
    corp_name: str,
    title: str,
    session: Optional[requests.Session] = None,
) -> Optional[str]:
    """Google Gemini API로 공시 요약 (무료 쿼터 초과 시 자동 모델 폴백)."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not is_valid_secret(api_key):
        return None
    prompt = (
        f"{corp_name}의 '{title}' 공시입니다.\n"
        f"투자자 관점에서 핵심 수치와 내용을 3줄 이내의 개조식(•)으로 요약해주세요.\n"
        f"마크다운 기호(**, #, * 등)는 사용하지 말고 순수 텍스트로만 작성해주세요.\n\n{text}"
    )
    return call_gemini(
        prompt=prompt,
        api_key=api_key,
        max_tokens=1024,
        temperature=0.2,
        thinking_budget=0,
        timeout=25,
        session=session,
    )


def summarize_with_claude(text: str, corp_name: str, title: str) -> Optional[str]:
    """Claude Haiku로 공시 요약 (선택적 anthropic 패키지 필요)."""
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not is_valid_secret(api_key):
        return None
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=api_key)
        response = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=300,
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"{corp_name}의 '{title}' 공시입니다.\n"
                        f"투자자 관점에서 핵심만 3줄 이내로 요약해주세요.\n\n{text}"
                    ),
                }
            ],
        )
        return response.content[0].text.strip()
    except Exception as e:
        print(f"⚠️ Claude 요약 실패: {sanitize_error(e, secrets=[api_key])}")
        return None


def summarize_announcement(
    text: str,
    corp_name: str,
    title: str,
    summary_cfg: Dict[str, Any],
    session: Optional[requests.Session] = None,
) -> Optional[str]:
    """설정에 따라 공시 요약 생성 (API 키 미설정/실패 시 simple 원문 발췌로 자동 대체)."""
    if not text or not summary_cfg.get("enabled", True):
        return None

    method = summary_cfg.get("method", "gemini")
    if method == "none":
        return None

    if method == "gemini":
        gemini_summary = summarize_with_gemini(text, corp_name, title, session=session)
        if gemini_summary:
            return gemini_summary
    elif method == "claude":
        claude_summary = summarize_with_claude(text, corp_name, title)
        if claude_summary:
            return claude_summary

    return summarize_simple(text)


def build_message(announcement: Dict[str, Any], summary: Optional[str] = None) -> str:
    """공시 정보를 Telegram HTML 메시지로 변환."""
    raw_corp = announcement.get("corp_name", "Unknown").strip()
    raw_title = re.sub(r"\s+", " ", announcement.get("report_nm", "No title")).strip()
    raw_date = announcement.get("rcept_dt", "N/A").strip()

    corp_name = html.escape(raw_corp)
    title = html.escape(raw_title)
    rcept_date = html.escape(raw_date)
    rcept_no = announcement.get("rcept_no", "").strip()

    dart_link = escape_href(f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}")

    message = (
        f"📰 <b>{corp_name}</b>\n"
        f"📋 {title}\n"
        f"📅 {rcept_date}\n"
    )

    if summary:
        message += f"\n💡 {html.escape(summary)}\n"

    message += f'\n🔗 <a href="{dart_link}">공시 보기</a>'
    return message


def main() -> None:
    """메인 실행 함수."""
    parser = argparse.ArgumentParser(description="DART 공시 알림 시스템")
    parser.add_argument("--dry-run", action="store_true", help="Telegram 발송 및 이력 저장 없이 콘솔에 메시지 출력")
    parser.add_argument("--days", type=int, default=None, help="최근 N일간 공시 조회 (테스트용)")
    args = parser.parse_args()

    config = load_config(CONFIG_FILE)
    print(f"✅ 설정 파일 로드: {CONFIG_FILE}")

    sent_file = Path(config.get("sent_file", "sent.json"))
    max_history = config.get("max_history", 100)
    dart_base_url = config.get("dart_api_url", DART_LIST_URL)
    api_page_count = min(config.get("api_page_count", 100), 100)
    corp_codes = config.get("corp_codes", [])
    keywords = config.get("keywords", [])
    summary_cfg = config.get("summary", {})

    if not is_valid_secret(DART_API_KEY):
        print("❌ 필수 환경 변수 누락: DART_API_KEY")
        sys.exit(1)

    telegram_ready = is_valid_secret(TELEGRAM_TOKEN) and is_valid_secret(CHAT_ID)
    if not args.dry_run and not telegram_ready:
        print("❌ 필수 환경 변수 누락 (또는 테스트 실행 시 --dry-run 옵션을 사용하세요):")
        print(f"  - TELEGRAM_TOKEN 설정됨: {is_valid_secret(TELEGRAM_TOKEN)}")
        print(f"  - CHAT_ID 설정됨: {is_valid_secret(CHAT_ID)}")
        sys.exit(1)

    print(f"🚀 DART 공시 알림 시스템 시작 ({datetime.now(KST).isoformat()})")
    if args.dry_run:
        print("🧪 [DRY-RUN 모드] Telegram 발송 및 sent.json 저장을 건너뜁니다.")
    print(f"📍 감시 대상: {', '.join(corp_codes) if corp_codes else '전체'}")
    print(f"🔑 필터 키워드: {', '.join(k for k in keywords if k) or '없음 (전체 공시)'}\n")

    session = create_session()

    # 1단계: 발송 이력 로드
    sent_history = load_sent_history(sent_file)
    sent_set = set(sent_history)
    print(f"📂 이전 발송 이력: {len(sent_history)}개")

    # 2단계: DART API에서 공시 조회
    announcements = fetch_dart_announcements(
        corp_codes=corp_codes,
        api_key=DART_API_KEY,
        dart_base_url=dart_base_url,
        api_page_count=api_page_count,
        days=args.days,
        session=session,
    )
    if announcements is None:
        sys.exit(1)
    if not announcements:
        print("⏭️ 조회된 공시가 없습니다")
        return

    # 3단계: 공시 필터링
    filtered = filter_announcements(announcements, corp_codes, keywords)
    if not filtered:
        print("⏭️ 필터링 조건에 맞는 공시가 없습니다")
        return

    # 4단계: 중복 제거 (오래된 공시부터 시간순 발송을 위해 역순 정렬 + 배치 내 중복 방지)
    new_announcements: List[Dict[str, Any]] = []
    seen_in_batch = set(sent_set)
    for ann in reversed(filtered):
        rno = str(ann.get("rcept_no", "")).strip()
        if not rno or rno in seen_in_batch:
            continue
        seen_in_batch.add(rno)
        new_announcements.append(ann)

    print(f"✨ 신규 공시: {len(new_announcements)}개\n")
    if not new_announcements:
        print("✅ 이미 전송된 공시입니다")
        return

    # 5단계: 공시별 메시지 전송
    successfully_sent: List[str] = []
    try:
        for i, announcement in enumerate(new_announcements, 1):
            rcept_no = announcement.get("rcept_no", "").strip()
            corp_name = announcement.get("corp_name", "Unknown").strip()
            title = re.sub(r"\s+", " ", announcement.get("report_nm", "")).strip()

            summary = None
            if summary_cfg.get("enabled", True) and summary_cfg.get("method", "gemini") != "none":
                print("  🤖 요약 추출 중...")
                text = fetch_announcement_text(rcept_no, api_key=DART_API_KEY, session=session)
                if text:
                    summary = summarize_announcement(
                        text, corp_name, title, summary_cfg=summary_cfg, session=session
                    )

            message = build_message(announcement, summary)
            print(f"[{i}/{len(new_announcements)}] {corp_name} - {title}")

            if args.dry_run:
                print("  📨 [DRY-RUN 메시지 미리보기]")
                for line in message.splitlines():
                    print(f"     {line}")
                print()
            elif send_telegram_message(
                message,
                token=TELEGRAM_TOKEN,
                chat_id=CHAT_ID,
                disable_web_page_preview=True,
                session=session,
            ):
                print(f"  ✅ 발송 완료 (rcept_no: {rcept_no})")
                successfully_sent.append(rcept_no)
            else:
                print("  ❌ 발송 실패")
    finally:
        # 6단계: 발송 이력 업데이트
        if successfully_sent and not args.dry_run:
            updated_history = sent_history + successfully_sent
            save_sent_history(sent_file, updated_history, max_history=max_history)
            print(f"\n💾 발송 이력 저장 완료 ({min(len(updated_history), max_history)}개)")

    print(f"\n✨ 작업 완료 ({datetime.now(KST).isoformat()})")


if __name__ == "__main__":
    main()
