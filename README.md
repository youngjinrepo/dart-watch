# 📊 dart-watch

국내 관심 기업 DART 전자공시, 공모주(IPO) 수요예측 100점 스코어링, 미국 주식 밸류체인 뉴스 및 SEC EDGAR 공시를 모니터링해 **Telegram**으로 실시간 알림을 전송하는 자동화 시스템입니다.

---

## ✨ 주요 기능

1. **DART 공시 실시간 알림 (`main.py`)**
   - DART Open API(`list.json`)를 통해 대상 기업(`corp_codes`)의 신규 공시를 조회합니다. (야간·주말 시간외 공시 누락 방지를 위해 전일/금요일부터 조회 후 `rcept_no`로 중복 제거)
   - 공시 원문을 DART Open API(`document.xml` ZIP 내 최대 크기 본문 우선 추출) 및 웹 뷰어(`report/viewer.do`) 이중 경로로 추출합니다.
   - **Google Gemini** 모델 폴백 체인(`gemini-3-flash-preview` → `gemini-2.5-flash` → `gemini-3.1-flash-lite`)을 사용해 투자자 관점 3줄 요약을 생성합니다. (API 키 미설정·실패 시 원문 핵심 항목을 자동 발췌)
   - 발송 완료된 접수번호(`rcept_no`)를 `sent.json`에 순서대로 기록하여 중복 발송을 방지합니다.

2. **AI 공모주(IPO) 100점 스코어링 & 주간 청약 캘린더 (`ipo_main.py`)**
   - DART 발행공시(`C001`, 비상장법인 `E`)에서 **`[발행조건확정]증권신고서(지분증권)`** 및 본 투자설명서/증권신고서 원문을 결합해 수집합니다.
   - 7대 평가 항목(**기업 경쟁력 15점, 밸류에이션 20점, 유통가능 물량 20점, 기관 경쟁률 5점, 가격 제시 분포 15점, 의무보유확약 15점, 공모 구조 10점**)을 결정론적 스코어링 엔진으로 채점합니다.
   - 단일/복합 위험 등급 상한(Cap) 및 자료 완성도(80% 미만 시 분석 보류) 규칙을 적용합니다.
   - **2단계 알림 타이밍 + 상장 철회 감지**: ① 기관 수요예측 확정 공시 직후 정밀 스코어링 리포트 발송(동일 공모가 재정정 중복 방지) + ② 일반청약 1일차 당일 리마인더 발송 + ③ `철회신고서` 제출 시 즉시 철회 알림 및 리마인더 삭제.
   - **일요일 오전 주간 청약 & 계좌 준비 캘린더**: 매주 일요일 09:00(또는 `--weekly-calendar`) 실행 시 향후 3주간 예정된 공모주의 청약 일정·공모가·유통물량·주관사 및 전일(D-1) 계좌개설 필수 증권사 가이드를 한 번에 브리핑합니다.

3. **미국 주식 밸류체인 & SEC EDGAR 인텔리전스 레이더 (`news_main.py`)**
   - `config.json`의 `news.us_tickers`에 티커를 지정하면 100% 영문 추론(Thinking)으로 3계층(직접 이슈 / 전방 수요·CapEx / 생태계·경쟁사) 검색 프로필(`us_stock_profiles.json`)을 자동 생성·캐싱합니다.
   - **시세 브리핑과 기업 뉴스 브리핑 완전 분리 (3단계 장 세션 알림)**:
     - **기업 뉴스 & SEC 공시 브리핑**: 1시간마다 신규 소식이 있을 때만 발송 (시세/지수 혼재 제거).
     - **미국 증시 지수·종목 등락 분리 브리핑**: 미국 동부시간(ET, 서머타임 자동 반영) 기준 **장전(09시 ET / 프리마켓+선물)**, **장후(16시 ET / 정규장 마감)**, **애프터 장후(20시 ET / 시간외 마감)**에 **나스닥(`^IXIC`)·S&P500(`^GSPC`)·나스닥100/S&P500 선물(`NQ=F`, `ES=F`)** 및 감시 종목 등락률을 별도 메시지로 발송 (`sent_market_sessions`로 세션당 1회 보장).
   - **SEC EDGAR 공식 서버**(`data.sec.gov`)에서 `8-K`, `10-Q`, `10-K`, `Form 4`(내부자 매매), `SC 13D/G` 공시를 API 키 없이 감지·요약합니다.
   - **Google News US (영문 RSS)**에서 3계층 뉴스를 수집하고 유사 제목 중복 차단 후 Gemini로 2차 연결고리까지 한국어 브리핑을 생성합니다.
   - 새로 올라온 SEC 공시나 뉴스가 없으면 AI 호출 없이 1초 만에 종료됩니다.

4. **정시 실행 자동화 & 수동 실행 옵션 (`google_apps_script.js` + `.github/workflows/`)**
   - GitHub Actions `schedule(cron)` 지연을 피하기 위해 **Google Apps Script(`google_apps_script.js`)**가 10분마다 실행되며 KST 정시에 각 워크플로우의 `workflow_dispatch` API를 호출합니다.
   - **`dart.yml` (국내 DART 공시)**: 평일 **08:00 ~ 19:00 (KST) 30분 간격**
   - **`ipo.yml` (공모주 스코어링 & 리마인더)**: 평일 **08:30 / 16:00 / 20:00 (KST)** + 일요일 **09:00 (KST) 주간 캘린더** (수동 실행 시 `days`, `weekly_calendar` 입력 가능)
   - **`us_news.yml` (미국 주식 밸류체인 & SEC 레이더)**: 월~토 **매시 정각 (KST) 1시간 간격** (수동 실행 시 `ticker`, `refresh_profile`, `include_recent_sec`, `market_session` 입력 가능)

---

## 🛠️ 환경 설정

### 1. 패키지 설치
```bash
pip install -r requirements.txt
```

### 2. 환경 변수 설정 (`.env`)
`.env.example`을 복사해 `.env` 파일을 생성하고 키를 입력합니다.
```env
DART_API_KEY=your-dart-api-key
TELEGRAM_TOKEN=your-telegram-token
CHAT_ID=your-chat-id
GEMINI_API_KEY=your-gemini-api-key
```

### 3. 설정 파일 (`config.json`)
- `corp_codes`: 감시 대상 기업 고유번호 (현재 `00860332` 메리츠금융지주)
- `keywords`: 공시 제목 필터 키워드 (빈 배열 `[]`이면 모든 공시 수신)
- `summary.method`: 요약 방식 (`gemini` 기본값, 키 미설정 시 `simple` 원문 발췌로 자동 대체)
- `news.us_tickers`: 미국 주식 밸류체인 & SEC 감시 티커 목록 (예: `["CRDO"]`)
- `ipo.only_confirmed`: `true`면 `[발행조건확정]` 공시만 분석

---

## 🚀 실행 방법

```bash
# DART 공시 알림 실행 및 로컬 테스트
python main.py
python main.py --dry-run --days 10

# 공모주(IPO) 100점 스코어링 실행 및 로컬 테스트 / 주간 캘린더 미리보기
python ipo_main.py
python ipo_main.py --dry-run --days 5
python ipo_main.py --dry-run --weekly-calendar

# 미국 주식 밸류체인 & SEC 레이더 실행 / 장전·장후·애프터 시세 분리 테스트
python news_main.py
python news_main.py --dry-run --ticker CRDO --include-recent-sec
python news_main.py --dry-run --market-session pre
python news_main.py --dry-run --market-session regular
python news_main.py --dry-run --market-session after

# 기업명으로 DART 고유번호(corp_code) 검색 / 당일 DART 응답 디버깅
python scripts/find_corp_code.py 메리츠금융지주
python scripts/debug_dart.py

# 단위 테스트 실행
python -m unittest discover -s tests -v
```

---

## 📌 운영 및 유지보수 참고사항 (Reference Notes)

### 1. `bot-state` 브랜치 분리 아키텍처 & 공통 모듈
- 발송 이력(`sent.json`, `ipo_sent.json`, `news_sent.json`)과 AI가 자동 생성한 프로필 캐시(`us_stock_profiles.json`)는 `main` 브랜치를 깔끔하게 유지하기 위해 `.gitignore`에 포함되며 GitHub 원격 **`bot-state` 브랜치**에 별도 저장됩니다.
- 각 워크플로우(`.github/workflows/dart.yml`, `ipo.yml`, `us_news.yml`)는 공통 Composite Action(`.github/actions/load-bot-state`, `.github/actions/save-bot-state`)을 통해 **자신이 담당하는 상태 파일만** 읽고 덮어쓰며, 동시 실행 시 랜덤 지터 백오프로 최대 5회 재시도합니다.
- 텔레그램 발송·HTML 안전 절삭, Gemini 모델 폴백, DART 문서 조회, HTTP 세션 재시도 및 토큰 마스킹은 `common/` 패키지(`telegram.py`, `gemini.py`, `dart.py`, `http.py`, `config.py`)로 통합되어 있습니다.

### 2. Google Apps Script 정시 트리거 & GitHub PAT 관리
- `google_apps_script.js`는 `PropertiesService`에 `LAST_SLOT_<workflow>` 키를 기록하여 10분 간격 실행 중 같은 시간 슬롯 내 중복 트리거를 방지합니다.
- GitHub Personal Access Token(**Fine-grained PAT**, 대상 저장소 `dart-watch`의 `Actions: Read and write` 권한 권장)은 코드에 직접 적지 않고 Google Apps Script 웹 편집기 → **프로젝트 설정 → 스크립트 속성(`GITHUB_TOKEN`)**에 등록해 사용하세요. 토큰 교체 후 `testTriggerNow()`로 즉시 연동 테스트할 수 있습니다.

### 3. Gemini API 모델 폴백 및 `thinkingConfig` 주의사항
- 세 스크립트(`main.py`, `ipo_main.py`, `news_main.py`) 모두 `common/gemini.py`의 단일 폴백 체인(`gemini-3-flash-preview` → `gemini-2.5-flash` → `gemini-3.1-flash-lite`)을 공유합니다.
- `gemini-3.1-flash-lite` 등 `flash-lite` 계열 모델은 `thinkingConfig` 파라미터를 지원하지 않아 요청 시 400 에러가 날 수 있으므로 `"flash-lite" not in model_name` 조건으로 분기되어 있습니다.

### 4. 미국 주식 티커 추가/갱신 및 SEC EDGAR 정책
- `config.json`의 `news.us_tickers`에 티커를 여러 개 추가해도 티커별 이력(`seen_articles_by_ticker`, `recent_sent_topics_by_ticker`)이 분리되어 공통 거시/경쟁사 뉴스 충돌이 발생하지 않습니다.
- 사업 구조 변화 등으로 검색 키워드를 재생성하고 싶을 때는 `python news_main.py --ticker <TICKER> --refresh-profile`을 실행하세요.
- `news_main.py`의 SEC EDGAR `User-Agent`는 `.env` 또는 GitHub Secrets의 `SEC_USER_AGENT`로 실제 연락 이메일을 지정할 수 있으며, 미국 증시 정규 휴장일에는 시세 브리핑을 자동 생략합니다.

### 5. 공모주(IPO) 100점 스코어링 원문 결합 및 보류 기준
- `[발행조건확정]` 정정신고서는 정정 내용만 담고 있어 재무제표나 유통가능 물량 표가 누락되는 경우가 많습니다. 이를 보완하기 위해 `ipo_main.py`는 원문 길이가 **25만 자 미만**일 때 최근 180일 내 동일 기업의 `투자설명서` 또는 `증권신고서(지분증권)`(15만 자 이상)를 자동으로 찾아 결합합니다.
- 추출된 항목 중 확인 가능한 배점의 합이 **80% 미만(`completeness_pct < 80`)**이면 잘못된 고득점·저득점을 막기 위해 `분석 보류`로 판정합니다.
- 청약 1일차 리마인더(`scheduled_reminders`)는 발송 완료 여부와 무관하게 청약 시작일이 오늘보다 과거가 되면 `save_ipo_state()`에서 즉시 정리됩니다.
- **Google Apps Script 업데이트 주의**: `google_apps_script.js`에 일요일 09:00 주간 캘린더 트리거가 추가되었으므로, Git에 반영한 뒤 Google Apps Script 웹 편집기에도 최신 `google_apps_script.js` 내용을 붙여넣고 저장해야 일요일 자동 실행이 활성화됩니다.
