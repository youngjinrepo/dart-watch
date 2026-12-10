"""
DART API 응답 필드 구조 확인용 스크립트
사용법: python scripts/inspect_api.py
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv

load_dotenv()

KST = timezone(timedelta(hours=9))
DART_API_KEY = os.getenv("DART_API_KEY", "").strip()
DART_BASE_URL = "https://opendart.fss.or.kr/api/list.json"


def main() -> None:
    if not DART_API_KEY or DART_API_KEY.startswith("your-"):
        print("❌ DART_API_KEY 환경 변수가 설정되지 않았습니다.")
        sys.exit(1)

    today = datetime.now(KST).strftime("%Y%m%d")
    params = {
        "crtfc_key": DART_API_KEY,
        "bgn_de": today,
        "end_de": today,
        "page_count": 5,
    }

    response = requests.get(DART_BASE_URL, params=params, timeout=10)
    response.raise_for_status()
    data = response.json()

    announcements = data.get("list", [])
    if announcements:
        print("📋 첫 번째 공시 데이터 구조:\n")
        first = announcements[0]
        print(json.dumps(first, indent=2, ensure_ascii=False))

        print("\n\n🔗 링크 관련 필드:")
        for key in first.keys():
            if any(tok in key.lower() for tok in ("url", "link", "href", "docno", "rcept")):
                print(f"  {key}: {first[key]}")
    else:
        print(f"⏭️ 오늘({today}) 조회된 공시가 없습니다 (status={data.get('status')}).")


if __name__ == "__main__":
    main()
