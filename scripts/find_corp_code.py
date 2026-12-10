"""
회사명으로 DART corp_code 조회
- corpCode.xml (전체 목록 ZIP) 다운로드 후 검색
사용법:
  python scripts/find_corp_code.py 메리츠금융지주 삼성전자
"""

import argparse
import io
import os
import sys
import xml.etree.ElementTree as ET
import zipfile

import requests
from dotenv import load_dotenv

load_dotenv()
DART_API_KEY = os.getenv("DART_API_KEY", "").strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="회사명으로 DART 기업 고유번호(corp_code) 검색")
    parser.add_argument(
        "companies",
        nargs="*",
        default=["메리츠금융지주"],
        help="검색할 회사명 (공백으로 여러 개 지정 가능, 기본값: 메리츠금융지주)",
    )
    args = parser.parse_args()

    if not DART_API_KEY or DART_API_KEY.startswith("your-"):
        print("❌ DART_API_KEY 환경 변수가 설정되지 않았습니다.")
        sys.exit(1)

    print("📥 DART 전체 기업 코드 목록 다운로드 중...")
    resp = requests.get(
        "https://opendart.fss.or.kr/api/corpCode.xml",
        params={"crtfc_key": DART_API_KEY},
        timeout=30,
    )
    resp.raise_for_status()

    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        xml_data = z.read("CORPCODE.xml")

    root = ET.fromstring(xml_data)
    all_corps = [
        {
            "corp_code": item.findtext("corp_code", ""),
            "corp_name": item.findtext("corp_name", ""),
            "stock_code": item.findtext("stock_code", ""),
        }
        for item in root.findall("list")
    ]

    print(f"✅ 총 {len(all_corps)}개 기업 로드 완료\n")

    for name in args.companies:
        matches = [c for c in all_corps if name in c["corp_name"]]
        print(f"[{name}] 검색 결과 {len(matches)}개:")
        for m in matches:
            print(f"  corp_code={m['corp_code']}  corp_name={m['corp_name']}  stock_code={m['stock_code']}")
        print()


if __name__ == "__main__":
    main()
