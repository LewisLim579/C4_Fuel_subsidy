"""유가보조금 통합 수집기 — 공통 모듈.

두 사이트(택시/화물) 스크래퍼가 공유하는 모든 인프라를 한 곳에 모았다.

이 모듈이 책임지는 것
    1. 도메인 모델
        - :class:`Account`        : 사이트별 로그인 계정 (사용자 정의 별칭 포함)
        - :class:`DateRange`      : 조회 기간
        - :class:`SiteSpec`       : 사이트별 셀렉터/JS 함수/URL 묶음
    2. 계정 로딩
        - :func:`load_accounts`   : ``accounts.json`` 또는 ``.env`` 에서 사이트별 계정 N개 로드
    3. Playwright 공통 헬퍼
        - 셀렉터 fallback 입력/클릭, 모든 frame 순회, 팝업 자동 닫기
    4. 일반화된 흐름
        - :func:`login`           : Spec 기반 로그인 (셀렉터·JS 함수 fallback)
        - :func:`query_period`    : 날짜 input + 검색 버튼 자동 처리
        - :func:`collect_all_pages` : 페이지네이션 자동 순회 + 표 누적
    5. 결과 저장
        - :func:`save_dataframe`  : CSV(UTF-8 BOM) + XLSX 동시 저장
        - :func:`dump_debug`      : 실패 시 스크린샷·HTML 덤프
    6. 오케스트레이션
        - :func:`run_site`        : Spec + 계정 + 메뉴 네비게이터를 받아 한 사이클 실행

사이트 스크래퍼(:mod:`taxi_scraper`, :mod:`truck_scraper`)는 이 모듈을 import 한 뒤
``SiteSpec`` 인스턴스와 사이트 고유 메뉴 진입 함수만 제공하면 된다.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, date
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import pandas as pd
from playwright.sync_api import (
    Frame,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)
from rich.console import Console

console = Console()


# ---------------------------------------------------------------------------
# 도메인 모델
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DateRange:
    """조회 기간."""
    start: date
    end: date

    @classmethod
    def last_n_months(cls, months: int = 6) -> "DateRange":
        today = date.today()
        year = today.year
        month = today.month - months
        while month <= 0:
            month += 12
            year -= 1
        return cls(start=date(year, month, 1), end=today)

    @classmethod
    def parse(cls, start: str | None, end: str | None) -> "DateRange":
        """``YYYY-MM-DD`` / ``YYYYMMDD`` / ``YYYY/MM/DD`` / ``YYYY.MM.DD`` 모두 허용."""
        def _p(s: str) -> date:
            s = s.strip()
            for fmt in ("%Y-%m-%d", "%Y%m%d", "%Y/%m/%d", "%Y.%m.%d"):
                try:
                    return datetime.strptime(s, fmt).date()
                except ValueError:
                    continue
            raise ValueError(f"날짜 형식을 인식할 수 없습니다: {s}")

        if not start and not end:
            return cls.last_n_months(6)
        today = date.today()
        return cls(
            start=_p(start) if start else date(today.year, 1, 1),
            end=_p(end) if end else today,
        )

    def fmt(self, sep: str = "-") -> tuple[str, str]:
        return (
            self.start.strftime(f"%Y{sep}%m{sep}%d"),
            self.end.strftime(f"%Y{sep}%m{sep}%d"),
        )


@dataclass(frozen=True)
class Account:
    """사이트별 로그인 계정.

    Attributes
    ----------
    site
        ``"taxi"`` 또는 ``"truck"``.
    name
        사람이 읽을 수 있는 별칭 (예: ``"A지점택시"``). 결과 파일명/세션 파일명에 사용된다.
    user_id
        사이트 로그인 ID.
    password
        사이트 로그인 비밀번호.
    """
    site: str
    name: str
    user_id: str
    password: str

    @property
    def safe_name(self) -> str:
        """파일/디렉토리 이름으로 안전한 별칭."""
        return safe_filename(self.name or self.user_id)

    @property
    def state_filename(self) -> str:
        """Playwright ``storage_state`` 캐시 파일명."""
        return f"state_{self.site}_{self.safe_name}.json"


@dataclass
class SiteSpec:
    """사이트마다 다른 부분을 데이터로 표현.

    이 객체 하나만 갈아끼우면 같은 :func:`run_site` 흐름이 다른 사이트에서도 동작한다.

    Notes
    -----
    각 selector 리스트는 후보를 ``첫 번째로 잡히는 것 우선`` 순회한다.
    ``*_js_fns`` 는 셀렉터 클릭이 모두 실패했을 때 ``page.evaluate`` 로 호출할
    사이트 내장 JS 함수 후보들이다.
    """
    site: str
    display_name: str
    login_url: str
    base_name_prefix: str

    id_selectors: list[str]
    pw_selectors: list[str]
    submit_selectors: list[str]
    login_js_fns: tuple[str, ...] = ()

    logged_in_markers: list[str] = field(default_factory=lambda: [
        "a:has-text('로그아웃')",
        "a[href*='logout']",
        "a[href*='actionLogout']",
        "text=/반갑습니다/",
        ".login_after",
    ])

    search_selectors: list[str] = field(default_factory=lambda: [
        "button.btn_search", ".btn_search",
        "button:has-text('검색')", "a:has-text('검색')",
        "button:has-text('조회')", "a:has-text('조회')",
        "input[type='button'][value*='검색']",
        "input[type='button'][value*='조회']",
        "input[type='submit'][value*='검색']",
        "input[type='submit'][value*='조회']",
        "#btnSearch", ".btn-search",
    ])
    search_js_fns: tuple[str, ...] = (
        "fn_btnSearch_day", "fn_btnSearch", "fnSearch", "doSearch",
    )


# ---------------------------------------------------------------------------
# 작은 유틸
# ---------------------------------------------------------------------------

def env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "y", "on"}


def ensure_dir(path: str | Path) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def safe_filename(name: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣_\-]+", "_", (name or "")).strip("_") or "default"


# ---------------------------------------------------------------------------
# 계정 로딩 (accounts.json + .env 다중 포맷)
# ---------------------------------------------------------------------------

ACCOUNTS_JSON = Path("accounts.json")


def load_accounts(site: str) -> list[Account]:
    """주어진 사이트의 모든 계정을 로드.

    우선순위:
        1. 작업 디렉토리에 ``accounts.json`` 이 있으면 그 안의 ``site`` 키를 사용
        2. ``<SITE>_ACCOUNTS`` 환경변수가 ``alias1,alias2`` 처럼 정의되어 있으면
           각 alias 에 대해 ``<SITE>_<alias>_ID/PW/NAME`` 으로 N개 로드
        3. 번호식 환경변수 ``<SITE>_ID``, ``<SITE>_ID_2``, ``<SITE>_ID_3`` …
           각각의 ``_PW`` / ``_NAME`` 페어로 N개 로드
        4. 위 모두 없으면 빈 리스트 반환

    예시 (.env)::

        TAXI_ID=user1
        TAXI_PW=pw1
        TAXI_NAME=A지점택시

        TAXI_ID_2=user2
        TAXI_PW_2=pw2
        TAXI_NAME_2=다른택시
    """
    site = site.lower().strip()

    if ACCOUNTS_JSON.exists():
        try:
            data = json.loads(ACCOUNTS_JSON.read_text(encoding="utf-8"))
        except Exception as e:
            console.log(f"[yellow]accounts.json 파싱 실패[/]: {e}")
            data = {}
        items = data.get(site) or []
        out: list[Account] = []
        for i, item in enumerate(items, 1):
            uid = (item.get("id") or "").strip()
            pw = (item.get("pw") or item.get("password") or "").strip()
            if not uid or not pw:
                console.log(f"[yellow]accounts.json {site}[{i}] 항목에 id/pw 가 비어있어 건너뜀[/]")
                continue
            name = (item.get("name") or uid).strip()
            out.append(Account(site=site, name=name, user_id=uid, password=pw))
        if out:
            return out

    site_u = site.upper()
    aliases_env = os.getenv(f"{site_u}_ACCOUNTS", "").strip()
    if aliases_env:
        out = []
        for alias in [a.strip() for a in aliases_env.split(",") if a.strip()]:
            uid = (os.getenv(f"{site_u}_{alias}_ID") or "").strip()
            pw = (os.getenv(f"{site_u}_{alias}_PW") or "").strip()
            name = (os.getenv(f"{site_u}_{alias}_NAME") or alias).strip()
            if not uid or not pw:
                console.log(f"[yellow]{site_u}_{alias}_ID / _PW 가 비어있어 건너뜀[/]")
                continue
            out.append(Account(site=site, name=name, user_id=uid, password=pw))
        if out:
            return out

    out = []
    uid = (os.getenv(f"{site_u}_ID") or "").strip()
    pw = (os.getenv(f"{site_u}_PW") or "").strip()
    if uid and pw:
        name = (os.getenv(f"{site_u}_NAME") or uid).strip()
        out.append(Account(site=site, name=name, user_id=uid, password=pw))

    i = 2
    while True:
        uid = (os.getenv(f"{site_u}_ID_{i}") or "").strip()
        pw = (os.getenv(f"{site_u}_PW_{i}") or "").strip()
        if not uid or not pw:
            break
        name = (os.getenv(f"{site_u}_NAME_{i}") or uid).strip()
        out.append(Account(site=site, name=name, user_id=uid, password=pw))
        i += 1

    return out


def filter_accounts(accounts: list[Account], wanted: Iterable[str] | None) -> list[Account]:
    """``--account`` CLI 옵션으로 받은 별칭/ID 리스트로 필터.

    빈 리스트나 ``None`` 이면 전체 반환.
    """
    if not wanted:
        return accounts
    wanted_set = {w.strip().lower() for w in wanted if w and w.strip()}
    if not wanted_set:
        return accounts
    out = [a for a in accounts if a.name.lower() in wanted_set or a.user_id.lower() in wanted_set]
    return out


# ---------------------------------------------------------------------------
# 결과 저장 / 표 파싱 / 디버그 덤프
# ---------------------------------------------------------------------------

def save_dataframe(
    df: pd.DataFrame,
    out_dir: str | Path,
    base_name: str,
    formats: Iterable[str] = ("csv", "xlsx"),
) -> list[Path]:
    """DataFrame 을 csv / xlsx 등으로 저장."""
    out_dir = ensure_dir(out_dir)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = safe_filename(f"{base_name}_{stamp}")
    saved: list[Path] = []
    for fmt in formats:
        if fmt == "csv":
            p = out_dir / f"{fname}.csv"
            df.to_csv(p, index=False, encoding="utf-8-sig")
        elif fmt == "xlsx":
            p = out_dir / f"{fname}.xlsx"
            df.to_excel(p, index=False)
        else:
            continue
        saved.append(p)
        console.log(f"[green]저장 완료[/]: {p}")
    return saved


def _is_form_table(table_tag: Any) -> bool:
    """검색 폼 테이블인지 판별.

    "검색 조건 입력 영역" 의 핵심은 사용자가 *눈에 보이게* 입력하는 컨트롤이다.
    데이터 테이블은 행마다 ``<input type="hidden">`` 으로 레코드 ID 같은 상태를
    숨겨둘 수 있으므로 hidden input 은 폼 판정에서 제외해야 한다.

    판정 기준 (다음 중 하나라도 참이면 폼):
        1. ``<select>`` 또는 ``<textarea>`` 가 있음
        2. hidden 이 아닌 ``<input>`` (text, radio, checkbox, password ...) 이 있음
    """
    try:
        if table_tag.find(["select", "textarea"]):
            return True
        for inp in table_tag.find_all("input"):
            t = (inp.get("type") or "text").lower()
            if t != "hidden":
                return True
        return False
    except Exception:
        return False


def parse_html_table(html: str) -> pd.DataFrame | None:
    """주어진 HTML 에서 가장 그럴듯한 결과 테이블 하나를 골라 DataFrame 으로 반환.

    선택 우선순위 (높음 → 낮음):
        1. 폼 컨트롤이 없는 + ``<thead>`` 가 있는 테이블 (전형적 결과표)
        2. 폼 컨트롤이 없는 일반 테이블
        3. 폼 컨트롤이 있는 테이블 (검색폼; 비상시에만 fallback)

    동일 우선순위 안에서는 셀 총개수(행×열) 가 많은 표를 선택.
    결과 테이블이 비어있다(=조회 결과 0건)면 폼 테이블을 절대 반환하지 않고
    ``None`` 을 반환해 호출 측이 "데이터 없음" 을 인지하게 한다.
    """
    from io import StringIO
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        BeautifulSoup = None  # type: ignore[assignment]

    if BeautifulSoup is None:
        try:
            tables = pd.read_html(StringIO(html))
        except (ValueError, ImportError):
            return None
        if not tables:
            return None
        tables.sort(key=lambda t: len(t), reverse=True)
        return tables[0]

    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return None

    raw_tables = soup.find_all("table")
    if not raw_tables:
        return None

    scored: list[tuple[int, int, str]] = []
    for t in raw_tables:
        rows = t.find_all("tr")
        cell_count = sum(len(r.find_all(["td", "th"])) for r in rows)
        if cell_count == 0:
            continue

        is_form = _is_form_table(t)
        has_thead = bool(t.find("thead"))

        if not is_form and has_thead:
            priority = 3
        elif not is_form:
            priority = 2
        else:
            priority = 1  # 폼 테이블 — 마지막 fallback

        scored.append((priority, cell_count, str(t)))

    if not scored:
        return None

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    top_priority = scored[0][0]

    # 폼 테이블만 있다면 = 결과가 비어있다는 뜻 → None 반환
    if top_priority <= 1:
        return None

    for _, _, table_html in scored:
        try:
            tables = pd.read_html(StringIO(table_html))
        except (ValueError, ImportError):
            continue
        if tables and not tables[0].empty:
            return tables[0]
    return None


def dump_debug(page: Page, out_dir: str | Path, tag: str) -> None:
    """실패 시 디버깅용으로 전체 페이지 스크린샷·HTML 을 저장."""
    try:
        debug_dir = ensure_dir(Path(out_dir) / "debug")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = safe_filename(f"{tag}_{stamp}")
        try:
            page.screenshot(path=str(debug_dir / f"{base}.png"), full_page=True)
        except Exception:
            pass
        try:
            html = page.content()
            (debug_dir / f"{base}.html").write_text(html, encoding="utf-8")
        except Exception:
            pass
        console.log(f"[grey]디버그 덤프 저장[/]: {debug_dir / base}.{{png,html}}")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Playwright 공통 헬퍼
# ---------------------------------------------------------------------------

def all_frames(page: Page) -> list[Frame]:
    """``page.main_frame + page.frames`` 를 중복 없이 반환."""
    seen, out = set(), []
    for fr in [page.main_frame] + list(page.frames):
        if id(fr) in seen:
            continue
        seen.add(id(fr))
        out.append(fr)
    return out


def try_fill(scope: Any, selectors: list[str], value: str) -> bool:
    """후보 셀렉터를 순회하며 첫 번째로 visible 한 input 에 ``value`` 입력."""
    for sel in selectors:
        try:
            el = scope.locator(sel).first
            if el.count() and el.is_visible():
                el.fill(value)
                return True
        except Exception:
            continue
    return False


def try_click(scope: Any, selectors: list[str]) -> bool:
    """후보 셀렉터를 순회하며 첫 번째로 visible 한 요소 클릭."""
    for sel in selectors:
        try:
            el = scope.locator(sel).first
            if el.count() and el.is_visible():
                el.click()
                return True
        except Exception:
            continue
    return False


POPUP_CLOSE_TEXTS: list[str] = [
    "30일 후 다시보기", "다음에 변경", "오늘 하루 보지않기",
    "오늘 하루 열지 않음", "오늘하루 열지않음",
    "닫기", "취소", "확인",
]


def dismiss_popups(page: Page) -> None:
    """비밀번호 변경 안내 / 약관 / 공지 팝업을 모든 frame 에서 닫기 시도."""
    for fr in all_frames(page):
        for txt in POPUP_CLOSE_TEXTS:
            try:
                btns = fr.get_by_role("button", name=txt)
                cnt = btns.count()
                for i in range(cnt):
                    try:
                        b = btns.nth(i)
                        if b.is_visible():
                            b.click(timeout=1500)
                            page.wait_for_timeout(150)
                    except Exception:
                        continue
            except Exception:
                pass
            try:
                link = fr.locator(f"a:has-text('{txt}')").first
                if link.count() and link.is_visible():
                    link.click(timeout=1500)
                    page.wait_for_timeout(150)
            except Exception:
                pass


def is_logged_in(page: Page, markers: list[str]) -> bool:
    """``markers`` 중 하나라도 어떤 frame 에 존재하면 로그인 상태로 간주."""
    for fr in all_frames(page):
        for sel in markers:
            try:
                if fr.locator(sel).first.count():
                    return True
            except Exception:
                continue
    return False


# ---------------------------------------------------------------------------
# 일반화된 로그인 / 검색 / 페이지네이션
# ---------------------------------------------------------------------------

def login(page: Page, account: Account, spec: SiteSpec) -> bool:
    """``SiteSpec`` 의 셀렉터/JS 함수 후보를 활용한 일반화된 로그인."""
    console.log(f"[cyan]{spec.display_name} 로그인 페이지로 이동[/]: {spec.login_url}")
    page.goto(spec.login_url, wait_until="domcontentloaded")
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except PlaywrightTimeoutError:
        pass

    if is_logged_in(page, spec.logged_in_markers):
        console.log("[green]이미 로그인된 세션입니다 (storage_state 재사용)[/]")
        return True

    # JS 가 input 을 늦게 채울 수 있어 명시적으로 visible 대기
    found = False
    for _ in range(20):
        for fr in all_frames(page):
            try:
                el = fr.locator(",".join(spec.id_selectors)).first
                if el.count() and el.is_visible():
                    found = True
                    break
            except Exception:
                continue
        if found:
            break
        page.wait_for_timeout(500)

    target: Any = None
    for fr in all_frames(page):
        try:
            if fr.locator(",".join(spec.id_selectors)).first.count():
                target = fr
                break
        except Exception:
            continue
    target = target or page

    if not try_fill(target, spec.id_selectors, account.user_id):
        console.log("[red]아이디 입력란을 찾지 못했습니다[/]")
        return False
    if not try_fill(target, spec.pw_selectors, account.password):
        console.log("[red]비밀번호 입력란을 찾지 못했습니다[/]")
        return False

    console.log(f"[cyan]로그인 시도[/]: {account.name} ({account.user_id})")
    clicked = try_click(target, spec.submit_selectors)
    if not clicked:
        for fn in spec.login_js_fns:
            try:
                page.evaluate(f"if (typeof {fn} === 'function') {fn}();")
                clicked = True
                break
            except Exception:
                continue
    if not clicked:
        try:
            page.keyboard.press("Enter")
        except Exception:
            pass

    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except PlaywrightTimeoutError:
        pass

    dismiss_popups(page)

    success = is_logged_in(page, spec.logged_in_markers)
    if not success:
        try:
            err = page.locator("text=/오류|실패|불일치|확인/").first
            if err.count():
                console.log(f"[yellow]로그인 응답 메시지[/]: {err.inner_text()[:100]}")
        except Exception:
            pass
    console.log(
        f"[{'green' if success else 'red'}]로그인 {'성공' if success else '실패'}[/] "
        f"(URL: {page.url})"
    )
    return success


# ---- 날짜 input + 검색 -----------------------------------------------------

DATE_START_SELECTORS: list[str] = [
    "input[name='txtStartDt']", "input#txtStartDt",
    "input[name='strDt']", "input[name='startDt']", "input[name='fromDt']",
    "input[name='sDate']", "input[name='startDate']", "input[name='sDt']",
    "input[name='searchStartDt']", "input[name='schStrDt']",
    "input#strDt", "input#startDt", "input#fromDt",
    "input.start-date", "input[placeholder*='시작']",
]

DATE_END_SELECTORS: list[str] = [
    "input[name='txtEndDt']", "input#txtEndDt",
    "input[name='endDt']", "input[name='toDt']",
    "input[name='eDate']", "input[name='endDate']", "input[name='eDt']",
    "input[name='searchEndDt']", "input[name='schEndDt']",
    "input#endDt", "input#toDt",
    "input.end-date", "input[placeholder*='종료']",
]


def _find_date_inputs(scope: Any) -> tuple[Optional[Any], Optional[Any]]:
    start = end = None
    for sel in DATE_START_SELECTORS:
        try:
            el = scope.locator(sel).first
            if el.count() and el.is_visible():
                start = el
                break
        except Exception:
            continue
    for sel in DATE_END_SELECTORS:
        try:
            el = scope.locator(sel).first
            if el.count() and el.is_visible():
                end = el
                break
        except Exception:
            continue
    return start, end


def _set_date_value(locator: Any, value: str) -> None:
    """jQuery datepicker 가 값을 인식하도록 ``input/change/blur`` + ``$.trigger`` 디스패치."""
    try:
        locator.fill("")
    except Exception:
        pass
    try:
        locator.fill(value)
    except Exception:
        return
    try:
        locator.evaluate(
            "(el, v) => { el.value = v; "
            "el.dispatchEvent(new Event('input', {bubbles:true})); "
            "el.dispatchEvent(new Event('change', {bubbles:true})); "
            "el.dispatchEvent(new Event('blur', {bubbles:true})); "
            "if (window.jQuery) jQuery(el).trigger('change').trigger('blur'); }",
            value,
        )
    except Exception:
        pass


def query_period(page: Page, dr: DateRange, spec: SiteSpec) -> bool:
    """모든 frame 에서 날짜 input 을 찾아 채우고 검색 버튼/JS 호출."""
    start_s, end_s = dr.fmt("-")
    start_d, end_d = dr.fmt("")

    target_frame: Optional[Frame] = None
    filled_any = False

    for fr in all_frames(page):
        start, end = _find_date_inputs(fr)
        if start is None and end is None:
            continue
        target_frame = fr
        try:
            if start is not None:
                _set_date_value(start, start_s)
            if end is not None:
                _set_date_value(end, end_s)
            filled_any = True
        except Exception:
            try:
                if start is not None:
                    _set_date_value(start, start_d)
                if end is not None:
                    _set_date_value(end, end_d)
                filled_any = True
            except Exception:
                pass
        break

    if target_frame is None:
        console.log("[yellow]조회 폼(날짜 input)을 찾지 못했습니다.[/]")
        return False

    if filled_any:
        console.log(f"[cyan]조회 기간 입력[/]: {start_s} ~ {end_s}")

    clicked = try_click(target_frame, spec.search_selectors)
    if not clicked:
        for fn in spec.search_js_fns:
            try:
                page.evaluate(f"if (typeof {fn} === 'function') {fn}();")
                clicked = True
                break
            except Exception:
                continue

    if not clicked:
        console.log("[yellow]검색 버튼/함수를 찾지 못했습니다.[/]")
        return False

    try:
        page.wait_for_load_state("networkidle", timeout=25000)
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(800)
    return True


# ---- 표 수집 + 페이지네이션 -----------------------------------------------

def _best_table_from_frame(fr: Frame) -> Optional[pd.DataFrame]:
    try:
        html = fr.content()
    except Exception:
        return None
    df = parse_html_table(html)
    if df is None or df.empty:
        return None
    return df


def _best_frame_with_table(page: Page) -> tuple[Optional[Frame], Optional[pd.DataFrame]]:
    best_fr, best_df = None, None
    for fr in all_frames(page):
        df = _best_table_from_frame(fr)
        if df is None:
            continue
        if best_df is None or len(df) > len(best_df):
            best_fr, best_df = fr, df
    return best_fr, best_df


NEXT_PAGE_SELECTORS_TPL: list[str] = [
    # 페이지 번호는 *정확 매칭* 으로만 잡는다.
    # ``:has-text('3')`` 는 ``<a>3개월</a>`` 같은 검색폼 프리셋도 매칭해 버리므로 위험.
    "a:text-is('{n}')",
    "button:text-is('{n}')",
    # onclick / href 안의 숫자는 함수 호출 형태 (예: goPage(3)) 또는 쿼리스트링으로 한정.
    "a[onclick*='({n})']",
    "a[onclick*='({n},']",
    "a[onclick*=', {n})']",
    "a[href*='page={n}&']",
    "a[href$='page={n}']",
    "a[href*='pageNo={n}&']",
    "a[href$='pageNo={n}']",
    "a[href*='pageIndex={n}&']",
    "a[href$='pageIndex={n}']",
]

NEXT_PAGE_GENERIC_SELECTORS: list[str] = [
    "a:has-text('다음')",
    "button:has-text('다음')",
    "a.next", "a.btn-next",
    "a[title='다음']", "a[alt='다음']",
]


def _click_next_page(scope: Any, current_idx: int) -> bool:
    """``current_idx + 1`` 번 페이지 또는 '다음' 링크 클릭."""
    next_no = current_idx + 1
    selectors = [s.format(n=next_no) for s in NEXT_PAGE_SELECTORS_TPL]
    selectors.extend(NEXT_PAGE_GENERIC_SELECTORS)
    for sel in selectors:
        try:
            el = scope.locator(sel).first
            if not el.count() or not el.is_visible():
                continue
            try:
                cls = (el.get_attribute("class") or "").lower()
                if "disabled" in cls or "active" in cls:
                    continue
            except Exception:
                pass
            el.click(timeout=3000)
            return True
        except Exception:
            continue
    return False


def collect_all_pages(page: Page, max_pages: int = 5000) -> Optional[pd.DataFrame]:
    """현재 결과 화면에서 표를 가져오고, '다음 페이지' 가 있으면 끝까지 누적.

    무한 루프 방지: 마지막 행 시그니처가 직전 페이지와 같으면 종료.
    중복 행 제거: ``DataFrame.drop_duplicates()``.

    ``max_pages`` 에 도달하면 경고 로그를 출력한다 (데이터가 잘렸을 가능성 알림).
    """
    fr, first = _best_frame_with_table(page)
    if first is None:
        return None
    console.log(f"[green]1 페이지 수집[/]: {len(first)} 행")

    frames: list[pd.DataFrame] = [first]
    last_signature: Optional[str] = None
    try:
        last_signature = first.tail(1).to_csv(index=False)
    except Exception:
        last_signature = None

    hit_max = True
    for i in range(1, max_pages):
        clicked = _click_next_page(fr, i) if fr is not None else False
        if not clicked:
            hit_max = False
            break
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except PlaywrightTimeoutError:
            pass
        page.wait_for_timeout(400)

        df = _best_table_from_frame(fr) if fr is not None else None
        if df is None or df.empty:
            hit_max = False
            break
        try:
            sig = df.tail(1).to_csv(index=False)
        except Exception:
            sig = None
        if sig is not None and sig == last_signature:
            hit_max = False
            break
        last_signature = sig
        console.log(f"[green]{i + 1} 페이지 수집[/]: {len(df)} 행")
        frames.append(df)

    if hit_max:
        console.log(
            f"[yellow]경고: max_pages({max_pages}) 도달 — 데이터가 잘렸을 수 있습니다. "
            f"기간을 좁혀서 재실행하거나 max_pages 를 늘려주세요.[/]"
        )

    if not frames:
        return None
    try:
        out = pd.concat(frames, ignore_index=True)
    except Exception:
        out = frames[0]
    try:
        out = out.drop_duplicates().reset_index(drop=True)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# 통합 오케스트레이션
# ---------------------------------------------------------------------------

NavigateFn = Callable[[Page], bool]
"""사이트별 메뉴 진입 함수. 성공 시 True 반환."""


def run_site(
    spec: SiteSpec,
    account: Account,
    date_range: DateRange,
    navigate_fn: NavigateFn,
    *,
    headless: bool = True,
    out_dir: str | Path = "./output",
    state_dir: str | Path = ".",
    interactive: bool = False,
    base_name: str | None = None,
) -> Optional[pd.DataFrame]:
    """한 사이트에 대해 한 계정으로 (로그인 → 메뉴 → 조회 → 저장) 한 사이클 수행.

    Parameters
    ----------
    spec
        사이트별 셀렉터/URL/JS 함수 묶음.
    account
        해당 사이트의 단일 계정.
    date_range
        조회 기간.
    navigate_fn
        로그인 후 결과 화면까지 이동시키는 사이트 고유 함수. ``page`` 만 받는 callable
        로 만들기 위해 호출 측에서 ``functools.partial`` 등으로 메뉴 인자를 바인딩한다.
    headless
        브라우저 창 숨김 여부 (기본 True).
    out_dir
        결과 저장 디렉토리.
    state_dir
        Playwright ``storage_state`` 캐시 파일이 저장될 디렉토리.
    interactive
        자동화 실패 시 사용자 Enter 입력으로 수동 보조를 허용할지 여부.
    base_name
        저장 파일명의 prefix. ``None`` 이면 ``f"{spec.base_name_prefix}_{account.safe_name}"``.

    Returns
    -------
    DataFrame | None
        수집된 표. 실패 시 ``None``.
    """
    out_dir = ensure_dir(out_dir)
    state_dir = ensure_dir(state_dir)
    state_path = Path(state_dir) / account.state_filename
    base = base_name or f"{spec.base_name_prefix}_{account.safe_name}"

    df: Optional[pd.DataFrame] = None
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        ctx_kwargs: dict = {"locale": "ko-KR"}
        if state_path.exists():
            ctx_kwargs["storage_state"] = str(state_path)
        context = browser.new_context(**ctx_kwargs)
        page = context.new_page()

        try:
            ok = login(page, account, spec)
            if not ok:
                dump_debug(page, out_dir, f"{spec.site}_login_fail_{account.safe_name}")
                if interactive:
                    console.print("[yellow]자동 로그인 실패. 직접 로그인 후 Enter.[/]")
                    input(">>> ")
                    ok = "login" not in page.url.lower()
            if not ok:
                console.log(f"[red]{spec.display_name}: 로그인 실패. 종료합니다.[/]")
                return None

            try:
                context.storage_state(path=str(state_path))
            except Exception:
                pass

            dismiss_popups(page)

            navigated = navigate_fn(page)
            if not navigated:
                dismiss_popups(page)
                navigated = navigate_fn(page)
            if not navigated:
                dump_debug(page, out_dir, f"{spec.site}_menu_fail_{account.safe_name}")
                if interactive:
                    console.print("[yellow]메뉴 자동 진입 실패. 직접 이동 후 Enter.[/]")
                    input(">>> ")
                else:
                    console.log("[red]메뉴 자동 이동 실패[/]")
                    return None

            queried = query_period(page, date_range, spec)
            if not queried:
                dump_debug(page, out_dir, f"{spec.site}_query_fail_{account.safe_name}")
                if interactive:
                    console.print("[yellow]조회 자동 실행 실패. 직접 조회 후 Enter.[/]")
                    input(">>> ")

            df = collect_all_pages(page)
            if df is None or df.empty:
                dump_debug(page, out_dir, f"{spec.site}_extract_fail_{account.safe_name}")
                if interactive:
                    console.print("[yellow]표 추출 실패. 화면 확인 후 Enter.[/]")
                    input(">>> ")
                    df = collect_all_pages(page)

            if df is not None and not df.empty:
                start_s, end_s = date_range.fmt("")
                save_dataframe(df, out_dir, f"{base}_{start_s}_{end_s}")
                console.print(
                    f"[bold green]{spec.display_name} ({account.name}): "
                    f"총 {len(df)} 행 수집 완료[/]"
                )
            else:
                console.log(
                    f"[red]{spec.display_name} ({account.name}): "
                    f"추출된 데이터가 없습니다[/]"
                )
        finally:
            try:
                context.storage_state(path=str(state_path))
            except Exception:
                pass
            context.close()
            browser.close()
    return df
