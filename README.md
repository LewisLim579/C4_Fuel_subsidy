# 유가보조금 통합 수집기 (UGA)

택시·화물 두 곳의 정부 유가보조금 시스템에 본인 계정으로 로그인하여,
조회 기간의 거래·지급 내역을 자동으로 수집해 **CSV / XLSX** 로 저장하는
Python 기반 웹 자동화 도구입니다.

**v2 부터 멀티 계정**(동일 사이트의 N개 사업장 계정)을 한 번의 명령으로
순차 수집할 수 있도록 공통 모듈 구조로 재설계되었습니다.

대상 사이트
- 택시 유가보조금 통합관리시스템 — <https://www.taxicard.co.kr/login/loginUsr.do>
- 국토교통부 화물 유가보조금 통합한도관리시스템 — <https://www.truckcard.kr/login/login.do?request=goLoginPage>

> **본인 계정의 본인 데이터를 가져오는 용도로만 사용하세요.**
> 두 사이트의 이용약관·자동화 정책을 준수해야 하며, CAPTCHA·공동인증서·OTP 등
> 추가 인증이 요구되는 경우 자동 로그인이 실패할 수 있습니다.

---

## 목차

1. [핵심 기능](#핵심-기능)
2. [아키텍처](#아키텍처)
3. [사용된 기술](#사용된-기술)
4. [설치](#설치)
5. [계정 등록 (3가지 방법)](#계정-등록-3가지-방법)
6. [실행 예시](#실행-예시)
7. [CLI 옵션 전체](#cli-옵션-전체)
8. [동작 흐름](#동작-흐름)
9. [파일 구성](#파일-구성)
10. [새 사이트 추가 가이드](#새-사이트-추가-가이드)
11. [알려진 한계 / 트러블슈팅](#알려진-한계--트러블슈팅)

---

## 핵심 기능

- **멀티 계정**: 한 사이트에 여러 사업장 계정을 등록하고 한 번의 명령으로 순차 수집
- **계정별 세션 캐시**: 계정마다 별도의 `state_<site>_<별칭>.json` 으로 재로그인 최소화
- **계정별 결과 파일**: `taxi_<별칭>_<메뉴>_<기간>_<timestamp>.csv` 식으로 출처 식별 가능
- **사이트 추상화**: 사이트별 코드는 *셀렉터/URL/JS 함수* + *메뉴 진입 함수* 만 가짐.
  로그인·팝업 닫기·날짜 입력·페이지네이션·표 추출은 모두 공통 모듈이 담당
- **다중 셀렉터 fallback** + **JS 함수 직접 호출** + **모든 frame 탐색** 으로 사이트 구조 변경에 견고
- **headless / headed 양쪽 지원**, 실패 시 자동 디버그 덤프(스크린샷·HTML)
- **CSV(UTF-8 BOM, 한글 깨짐 방지) + XLSX** 동시 저장

---

## 아키텍처

```
┌────────────────────────────────────────────────────────────────────┐
│                            main.py                                 │
│  ─ argparse / .env load                                            │
│  ─ load_accounts(site)  → [Account, Account, ...]                  │
│  ─ filter_accounts(--account)                                      │
│  ─ for site in sites:                                              │
│        for account in site_accounts[site]:                         │
│            run_taxi(account, ...)  /  run_truck(account, ...)      │
└──────────────────────┬─────────────────────────────────────────────┘
                       │
        ┌──────────────┴──────────────┐
        ▼                             ▼
┌─────────────────────┐     ┌────────────────────────┐
│  taxi_scraper.py    │     │   truck_scraper.py     │
│ ─ TAXI_SPEC         │     │ ─ TRUCK_SPEC           │
│   (셀렉터/URL/JS)   │     │   (셀렉터/URL/JS)      │
│ ─ navigate_taxi_menu│     │ ─ navigate_truck_menu  │
│   (상위→하위 메뉴)  │     │   (후보 키워드 순회)   │
│ ─ run_taxi(...)     │     │ ─ run_truck(...)       │
│   (thin wrapper)    │     │   (thin wrapper)       │
└──────────┬──────────┘     └──────────┬─────────────┘
           │                           │
           └─────────────┬─────────────┘
                         ▼
        ┌──────────────────────────────────────┐
        │             common.py                │
        │  도메인:                             │
        │   ─ Account, DateRange, SiteSpec     │
        │  계정 로딩:                          │
        │   ─ load_accounts(site)              │
        │   ─ filter_accounts(...)             │
        │  Playwright 헬퍼:                    │
        │   ─ all_frames, try_fill, try_click  │
        │   ─ dismiss_popups, is_logged_in     │
        │  일반화된 흐름:                      │
        │   ─ login(page, account, spec)       │
        │   ─ query_period(page, dr, spec)     │
        │   ─ collect_all_pages(page)          │
        │  저장/디버그:                        │
        │   ─ save_dataframe, dump_debug       │
        │  오케스트레이션:                     │
        │   ─ run_site(spec, account, dr,      │
        │              navigate_fn, ...)       │
        └──────────────────────────────────────┘
```

**핵심 추상화**

| 객체 | 역할 |
|---|---|
| `Account(site, name, user_id, password)` | 사이트별 단일 로그인 계정. `name` 은 파일명/세션 캐시용 별칭. |
| `SiteSpec(...)` | 사이트의 *데이터*: 로그인 URL, ID/PW/제출 셀렉터 후보, 로그인 JS 함수 후보, 로그인 마커, 검색 셀렉터/JS 함수 등. |
| `run_site(spec, account, dr, navigate_fn, ...)` | 한 사이트·한 계정에 대해 (로그인→팝업 닫기→메뉴→조회→페이지네이션→저장) 한 사이클을 수행. |
| `navigate_fn(page) -> bool` | 사이트별로 로그인 후 결과 화면까지 이동시키는 callable. 메뉴 인자는 `functools.partial` 로 바인딩. |

이 구조 덕분에 **새 사이트 추가 = `SiteSpec` 인스턴스 + `navigate_fn` 작성** 만으로
끝납니다 ([새 사이트 추가 가이드](#새-사이트-추가-가이드) 참고).

---

## 사용된 기술

### 언어 / 런타임
| 항목 | 버전 | 비고 |
|---|---|---|
| Python | 3.10+ | `from __future__ import annotations`, `\|` union, `dataclass` 등 사용 |

### 핵심 라이브러리
| 영역 | 라이브러리 | 용도 |
|---|---|---|
| 브라우저 자동화 | **Playwright (sync API)** + Chromium | 로그인, 메뉴 클릭, 폼 입력, iframe 탐색, 페이지네이션 |
| HTML 표 파싱 | **pandas `read_html`** + **lxml** + **beautifulsoup4** + **html5lib** | 페이지/iframe 내 가장 큰 표를 자동 선택해 DataFrame 으로 변환 |
| 데이터 처리 / 저장 | **pandas** | 페이지별 표 누적, 중복 행 제거(`drop_duplicates`) |
| 엑셀 출력 | **openpyxl** | `DataFrame.to_excel()` 백엔드 |
| 환경변수 관리 | **python-dotenv** | `.env` 의 ID/PW/HEADLESS 로드 |
| 콘솔 출력 | **rich** | 컬러 로그, 구획선(`console.rule`), 상태 표시 |
| 표준 라이브러리 | `argparse`, `dataclasses`, `datetime`, `functools.partial`, `json`, `pathlib`, `re`, `io.StringIO` | CLI, 날짜 범위, 계정 로딩, 파일명 sanitize, 사이트별 함수 바인딩 |

`requirements.txt`

```text
playwright>=1.47.0
python-dotenv>=1.0.1
pandas>=2.2.2
openpyxl>=3.1.5
rich>=13.7.1
lxml>=5.2.0
beautifulsoup4>=4.12.3
html5lib>=1.1
```

### 자동화에 적용된 패턴
- **세션 재사용 (계정별 분리)**: `context.storage_state()` 로 로그인 쿠키를
  `state_<site>_<별칭>.json` 에 저장하고 다음 실행 때 재사용 → 재로그인 최소화
- **다중 셀렉터 fallback**: ID/PW input·검색 버튼·다음 페이지 링크 등을 후보 셀렉터 리스트로 순회하며 첫 번째로 잡히는 요소 사용
- **JS 함수 직접 호출**: 버튼 클릭이 안 잡히면 사이트 내장 JS(`actionLogin`, `fn_btnSearch_day`, `fnSearch` 등)를 `page.evaluate()` 로 직접 호출
- **모든 frame 탐색**: `page.main_frame + page.frames` 를 순회해 iframe 내부 폼/표까지 처리
- **datepicker 호환 입력**: `fill()` 후 `input/change/blur` 이벤트와 `jQuery(el).trigger('change')` 까지 디스패치해 jQuery datepicker 가 값을 인식하게 강제
- **팝업 자동 닫기**: "30일 후 다시보기", "다음에 변경", "오늘 하루 보지않기", "닫기/취소/확인" 등 알려진 텍스트로 비밀번호·약관 안내 팝업 dismiss
- **페이지네이션 자동 순회**: 다음 페이지 번호·"다음"·`a.next` 등을 시도하고, 마지막 행 시그니처가 직전과 같으면 종료 (무한 루프 방지, 최대 200페이지)
- **계정별 격리**: 각 계정은 자기 자신의 storage_state·결과 파일명을 가져 다른 계정과 섞이지 않음
- **headless / headed 모드 양쪽 지원**: 기본은 headless, `--visible` 또는 `HEADLESS=false` 로 디버그용 창 표시
- **실패 시 디버그 덤프**: 자동 흐름이 깨지면 `output/debug/` 에 전체 페이지 스크린샷(`*.png`)과 HTML(`*.html`) 자동 저장 (파일명에 계정 별칭 포함)
- **저장 포맷**: CSV (`utf-8-sig`, BOM 포함 → 엑셀에서 한글 깨짐 방지) + XLSX 동시 저장, 파일명에 타임스탬프 포함

---

## 설치

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
python -m playwright install chromium
```

---

## 계정 등록 (3가지 방법)

다음 3가지 중 하나를 선택해 계정을 등록합니다. **여러 방법이 동시에 존재하면
우선순위가 높은 것 하나만 사용**됩니다.

### 우선순위 1 — `accounts.json` (가장 깔끔, 권장)

`accounts.example.json` 을 `accounts.json` 으로 복사한 뒤 채우세요.
`.gitignore` 에 포함되어 커밋되지 않습니다.

```json
{
  "taxi": [
    { "name": "A지점택시", "id": "your_taxi_id",    "pw": "your_taxi_password"    },
    { "name": "B지점택시", "id": "second_taxi_id",  "pw": "second_taxi_password"  }
  ],
  "truck": [
    { "name": "A지점화물", "id": "your_truck_id",   "pw": "your_truck_password"   }
  ]
}
```

- `name` 은 사람이 알아볼 수 있는 별칭 (출력 파일명·세션 파일명·`--account` 매칭에 사용)
- `id`, `pw` 는 사이트 로그인 자격증명
- 같은 사이트 안에서 객체를 여러 개 추가하면 자동으로 모두 순회

### 우선순위 2 — `.env` 별칭 그룹

```env
TAXI_ACCOUNTS=branch_a,branch_b

TAXI_branch_a_ID=branch_a_id
TAXI_branch_a_PW=branch_a_password
TAXI_branch_a_NAME=A지점택시

TAXI_branch_b_ID=branch_b_id
TAXI_branch_b_PW=branch_b_password
TAXI_branch_b_NAME=B지점택시
```

`<SITE>_ACCOUNTS` 에 콤마로 구분한 alias 목록을 적고,
각 alias 마다 `<SITE>_<ALIAS>_ID/_PW/_NAME` 을 정의합니다.
`_NAME` 은 생략 가능 (생략 시 alias 가 별칭이 됨).

### 우선순위 3 — `.env` 단일/번호식 (가장 단순, 기존 호환)

```env
TAXI_ID=your_taxi_id
TAXI_PW=your_taxi_password
TAXI_NAME=A지점택시          # 선택

TAXI_ID_2=second_taxi_id
TAXI_PW_2=second_taxi_password
TAXI_NAME_2=B지점택시        # 선택
```

`<SITE>_ID/_PW`(1번째) → `<SITE>_ID_2/_PW_2`(2번째) → `_3`, `_4` … 순서대로 로드됩니다.
중간이 비면 거기서 멈춥니다.

> **별칭(name) 의 중요성**: 결과 파일명·세션 캐시 파일명·`--account` 매칭에
> 모두 사용됩니다. ID 와 같아도 되지만 `A지점택시`, `B지점` 처럼 사람이 알아볼 수
> 있는 한국어 이름을 권장합니다.

---

## 실행 예시

```powershell
# 등록된 모든 계정·모든 사이트, 최근 6개월 (백그라운드)
python main.py

# 등록된 계정 목록만 확인 (자격증명 마스킹)
python main.py --list-accounts

# 택시만, 기간 지정
python main.py --site taxi --start 2025-01-01 --end 2025-12-31

# 특정 계정 두 개만 (별칭 또는 ID 로 지정 가능, 콤마 구분)
python main.py --account A지점택시,B지점택시

# 화물 사이트의 특정 계정 1개만
python main.py --site truck --account A지점화물

# 디버깅용으로 브라우저 창 보기 + 실패 시 사용자 개입 허용
python main.py --visible --interactive

# 택시 메뉴 경로 변경
python main.py --site taxi --taxi-menu "유가보조금정보>월별 지급내역"
```

결과는 `./output/` 에 다음 형태로 저장됩니다 (계정 별칭이 파일명에 포함).

```
taxi_A지점택시_주유정보_주유거래내역_YYYYMMDD_YYYYMMDD_<timestamp>.csv
taxi_A지점택시_주유정보_주유거래내역_YYYYMMDD_YYYYMMDD_<timestamp>.xlsx
taxi_B지점택시_주유정보_주유거래내역_YYYYMMDD_YYYYMMDD_<timestamp>.csv
truck_A지점화물_subsidy_YYYYMMDD_YYYYMMDD_<timestamp>.csv
truck_A지점화물_subsidy_YYYYMMDD_YYYYMMDD_<timestamp>.xlsx
```

세션 캐시는 다음 형태로 저장됩니다 (재실행 시 자동 재사용 → 재로그인 최소화).

```
state_taxi_A지점택시.json
state_taxi_B지점택시.json
state_truck_A지점화물.json
```

---

## CLI 옵션 전체

```text
--site {taxi,truck,both}     조회 대상 사이트 (기본: both)
--account ALIAS[,ALIAS...]   특정 계정만 실행. name 또는 ID 로 지정,
                             콤마(,)로 여러 개 가능. 미지정 시 모든 등록 계정.
--list-accounts              등록된 계정 목록만 출력하고 종료 (자격증명 마스킹)
--start YYYY-MM-DD           조회 시작일
--end   YYYY-MM-DD           조회 종료일
--months N                   start/end 미지정 시 최근 N개월 (기본 6)
--visible                    브라우저 창 표시 (기본 headless)
--interactive                자동화 실패 시 사용자 개입(엔터 대기) 허용
--out PATH                   결과 저장 디렉토리 (기본 ./output, .env OUTPUT_DIR)
--state-dir PATH             storage_state 캐시 디렉토리 (기본 ., .env STATE_DIR)
--taxi-menu "상위>하위"      택시 메뉴 경로 (기본: 주유정보>주유거래내역)
```

`.env` 환경변수

```text
HEADLESS=true|false          --visible 미지정 시 사용
OUTPUT_DIR=./output          --out 미지정 시 사용
STATE_DIR=.                  --state-dir 미지정 시 사용
DOWNLOAD_DIR=./downloads     (옵션)
```

---

## 동작 흐름

```
┌── main.py ────────────────────────────────────────────────────┐
│  load_accounts(site) → [Account...]   (json or .env)          │
│  filter_accounts(--account)                                    │
│                                                                │
│  for site in sites:                                            │
│      for account in site_accounts[site]:                       │
│          run_taxi(account, ...)  or  run_truck(account, ...)   │
└──────────────────────────┬─────────────────────────────────────┘
                           ▼
┌── run_<site>(account, ...) (thin wrapper) ────────────────────┐
│  navigate_fn = partial(navigate_<site>_menu, parent, child)    │
│  return common.run_site(SPEC, account, dr, navigate_fn, ...)   │
└──────────────────────────┬─────────────────────────────────────┘
                           ▼
┌── common.run_site(spec, account, dr, navigate_fn) ────────────┐
│  sync_playwright → Chromium                                    │
│  context = browser.new_context(storage_state=계정별 state)     │
│                                                                │
│  1. login(page, account, spec)                                 │
│       ─ ID/PW 입력 (셀렉터 fallback)                           │
│       ─ 클릭 실패 시 spec.login_js_fns 후보 evaluate            │
│       ─ logged_in_markers 로 성공 판정                         │
│                                                                │
│  2. dismiss_popups(page)                                       │
│       ─ 알려진 close_text 들로 모든 frame 닫기 시도            │
│                                                                │
│  3. navigate_fn(page)         ← 사이트 고유 메뉴 진입          │
│                                                                │
│  4. query_period(page, dr, spec)                               │
│       ─ 모든 frame 에서 날짜 input 탐색                        │
│       ─ fill + input/change/blur + jQuery trigger              │
│       ─ search_selectors 클릭 → 실패 시 search_js_fns evaluate │
│                                                                │
│  5. collect_all_pages(page)                                    │
│       ─ 가장 행 많은 표가 있는 frame 선택                      │
│       ─ 다음 페이지 링크 클릭 → 표 누적 (max 200, 시그니처 dedupe)│
│                                                                │
│  6. save_dataframe(df, csv + xlsx)                             │
│  7. context.storage_state(path=계정별 state)  (성공/실패 무관) │
│                                                                │
│  실패 시: dump_debug() 로 output/debug/ 에 png+html 저장       │
│           파일명에 사이트·단계·계정 별칭 포함                  │
└────────────────────────────────────────────────────────────────┘
```

---

## 파일 구성

```
.
├── main.py                  # CLI 진입점 (멀티 계정 루프)
├── common.py                # 공통 모듈: Account/SiteSpec/run_site/모든 공용 헬퍼
├── taxi_scraper.py          # taxicard.co.kr SPEC + 메뉴 진입 + run_taxi() wrapper
├── truck_scraper.py         # truckcard.kr   SPEC + 메뉴 진입 + run_truck() wrapper
├── requirements.txt
├── accounts.example.json    # 멀티 계정 등록 예시 (JSON)
├── accounts.json            # 실제 계정 정보 (커밋 금지, .gitignore 포함)
├── .env.example             # 단일/번호식/별칭그룹 .env 예시
├── .env                     # 실제 자격정보 (커밋 금지)
├── state_<site>_<별칭>.json # Playwright storage_state 캐시 (계정별, 자동 생성)
└── output/                  # 결과 CSV/XLSX + debug/ 스크린샷·HTML
```

---

## 새 사이트 추가 가이드

1. `<newsite>_scraper.py` 를 만들고 `SiteSpec` 을 작성합니다.

   ```python
   from common import SiteSpec, run_site, all_frames

   NEWSITE_SPEC = SiteSpec(
       site="newsite",
       display_name="새 유가보조금 시스템",
       login_url="https://example.com/login",
       base_name_prefix="newsite",
       id_selectors=["input#userId", "input[name='id']"],
       pw_selectors=["input#userPw", "input[name='password']"],
       submit_selectors=["button:has-text('로그인')", "#btnLogin"],
       login_js_fns=("doLogin", "fnLogin"),
   )
   ```

2. 메뉴 진입 함수를 작성 (페이지를 받아 결과 화면까지 이동).

   ```python
   def navigate_newsite_menu(page, target_text):
       for fr in all_frames(page):
           el = fr.locator(f"a:has-text('{target_text}')").first
           if el.count():
               el.click()
               return True
       return False
   ```

3. thin wrapper 작성.

   ```python
   from functools import partial

   def run_newsite(account, date_range, *, target_text="지급내역", **kw):
       return run_site(
           NEWSITE_SPEC, account, date_range,
           partial(navigate_newsite_menu, target_text=target_text),
           **kw,
       )
   ```

4. `main.py` 에서 사이트 분기에 추가하고, `accounts.json` / `.env` 에 `newsite` 키로 계정 등록.

이게 전부입니다. 로그인·팝업·날짜 입력·페이지네이션·저장은 `run_site` 가 처리합니다.

---

## 알려진 한계 / 트러블슈팅

- 두 시스템 모두 비공개 메뉴 구조와 인증 정책을 가지고 있어, 사이트 개편 시 자동
  메뉴 탐색이 실패할 수 있습니다. 실패 시에도 `--interactive --visible` 모드의
  수동 보조 흐름으로 데이터 추출이 가능합니다.
- 비밀번호 90일 변경 안내·약관 동의 팝업이 떠 있을 수 있어, **신규 계정의 최초 1회는
  `--visible --interactive` 로 실행**하는 것을 권장합니다. 이후에는 storage_state 가
  캐시되어 자동 진행됩니다.
- 다운로드 버튼이 별도 엑셀을 제공하는 경우, 현재 단순 표 파싱만 수행합니다.
  필요 시 `common.run_site` 를 참고해 다운로드 흐름을 추가하면 됩니다.
- CAPTCHA / 공동인증서 / OTP 가 요구되면 자동 로그인은 불가합니다.
- **세션 캐시가 만료되면** `state_<site>_<별칭>.json` 파일을 지우고 다시 실행하면
  새로 로그인합니다.
- **여러 계정 동시 실행은 직렬**입니다. (Playwright context 충돌 방지 + 사이트
  부하 최소화) 병렬이 필요하면 별도 프로세스로 `python main.py --account A` 와
  `--account B` 를 따로 실행하세요.
