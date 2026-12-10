"""
DART API 응답 데이터 확인용 스크립트
사용법: python scripts/debug_dart.py
"""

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
        "page_count": 50,
    }

    response = requests.get(DART_BASE_URL, params=params, timeout=10)
    response.raise_for_status()
    data = response.json()

    print(f"🔍 오늘({today}) DART API 응답 분석\n")
    print(f"상태: {data.get('status')}")
    print(f"메시지: {data.get('message')}\n")

    announcements = data.get("list", [])
    print(f"총 공시: {len(announcements)}개\n")

    corp_groups = {}
    for ann in announcements:
        corp_code = ann.get("corp_code", "Unknown")
        corp_name = ann.get("corp_name", "Unknown")
        report_nm = ann.get("report_nm", "Unknown")

        if corp_code not in corp_groups:
            corp_groups[corp_code] = {"name": corp_name, "count": 0, "reports": []}

        corp_groups[corp_code]["count"] += 1
        corp_groups[corp_code]["reports"].append(report_nm)

    print("📊 기업별 공시 현황 TOP 10:\n")
    for corp_code, info in sorted(corp_groups.items(), key=lambda x: x[1]["count"], reverse=True)[:10]:
        print(f"  {corp_code} ({info['name']}): {info['count']}개")
        for report in info["reports"][:2]:
            print(f"    - {report}")
        if len(info["reports"]) > 2:
            print(f"    ... 외 {len(info['reports']) - 2}개")
        print()

    meritz = corp_groups.get("00860332", {})
    if meritz:
        print(f"✅ 메리츠금융지주(00860332) 발견: {meritz['count']}개")
    else:
        print("❌ 메리츠금융지주(00860332) 없음 (오늘 공시 없을 수 있음)")


if __name__ == "__main__":
    main()
