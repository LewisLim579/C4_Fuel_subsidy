"""택시 유가보조금 통합관리시스템 (taxicard.co.kr) 스크래퍼.

이 모듈은 사이트 고유의 부분만 가진다.
공통 흐름(로그인 → 팝업 닫기 → 메뉴 → 조회 → 페이지네이션 → 저장)은
:func:`common.run_site` 가 담당한다.

이 모듈이 정의하는 것
    - :data:`TAXI_SPEC`         : 택시 사이트 :class:`SiteSpec`
    - :func:`navigate_taxi_menu` : "주유정보 → 주유거래내역" 등 2단 메뉴 진입
    - :func:`run_taxi`          : 한 계정에 대한 한 사이클을 실행하는 thin wrapper
"""
from __future__ import annotations

from functools import partial
from typing import Optional

import pandas as pd
from playwright.sync_api import (
    Page,
    TimeoutError as PlaywrightTimeoutError,
)

from common import (
    Account,
    DateRange,
    SiteSpec,
    all_frames,
    console,
    run_site,
)

LOGIN_URL = "https://www.taxicard.co.kr/login/loginUsr.do"
HOME_URL = "https://www.taxicard.co.kr/"

# 기본 메뉴 경로 (상위, 하위)
DEFAULT_MENU_PATH = ("주유정보", "주유거래내역")


TAXI_SPEC = SiteSpec(
    site="taxi",
    display_name="택시 유가보조금 통합관리시스템",
    login_url=LOGIN_URL,
    base_name_prefix="taxi",
    id_selectors=[
        "input#id", "input#userId", "input#user_id",
        "input[name='id']", "input[name='userId']",
        "input[name='user_id']", "input[name='loginId']",
        "input[type='text'][placeholder*='아이디']",
    ],
    pw_selectors=[
        "input#password", "input#userPw", "input#user_pw",
        "input[name='password']", "input[name='userPw']",
        "input[name='user_pw']", "input[name='passwd']",
        "input[type='password']",
    ],
    submit_selectors=[
        "button:has-text('로그인')",
        "a:has-text('로그인')",
        "input[type='submit'][value*='로그인']",
        "input[type='button'][value*='로그인']",
        "button[type='submit']",
        "a[onclick*='actionLogin']",
        "#btnLogin", ".btn-login",
    ],
    login_js_fns=("actionLogin", "fnLogin", "doLogin"),
    logged_in_markers=[
        "a[href*='actionLogout']",
        "a:has-text('로그아웃')",
        "text=/반갑습니다/",
        ".login_after",
    ],
)


# ---------------------------------------------------------------------------
# 메뉴 이동: 상위 → 하위
# ---------------------------------------------------------------------------

def _click_menu(scope, text: str, *, hover_first: bool = False) -> bool:
    candidates = [
        f"a:has-text('{text}')",
        f"button:has-text('{text}')",
        f"li:has-text('{text}') >> a",
        f"li:has-text('{text}') >> button",
        f"text='{text}'",
    ]
    for sel in candidates:
        try:
            el = scope.locator(sel).first
            if not el.count():
                continue
            try:
                el.scroll_into_view_if_needed(timeout=1500)
            except Exception:
                pass
            if hover_first:
                try:
                    el.hover(timeout=1500)
                except Exception:
                    pass
            el.click(timeout=3000)
            return True
        except Exception:
            continue
    return False


def navigate_taxi_menu(page: Page, parent: str, child: str) -> bool:
    """택시 사이트의 ``상위 → 하위`` 2단 메뉴 진입.

    1) 상위 메뉴 hover (드롭다운 펼침 유도)
    2) 하위 메뉴 클릭
    3) 안 되면 상위 click 후 재시도
    """
    console.log(f"[cyan]메뉴 진입 시도[/]: {parent} → {child}")
    for fr in all_frames(page):
        try:
            parent_loc = fr.locator(
                f"a:has-text('{parent}'), button:has-text('{parent}'), li:has-text('{parent}')"
            ).first
            if parent_loc.count():
                try:
                    parent_loc.hover(timeout=1500)
                    page.wait_for_timeout(300)
                except Exception:
                    pass
        except Exception:
            pass

        if _click_menu(fr, child):
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except PlaywrightTimeoutError:
                pass
            console.log(f"[green]하위 메뉴 클릭 완료[/]: {child}")
            return True

        if _click_menu(fr, parent):
            page.wait_for_timeout(500)
            if _click_menu(fr, child):
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except PlaywrightTimeoutError:
                    pass
                console.log(f"[green]상위→하위 클릭 완료[/]: {parent} → {child}")
                return True

    return False


# ---------------------------------------------------------------------------
# 외부 진입점
# ---------------------------------------------------------------------------

def run_taxi(
    account: Account,
    date_range: DateRange,
    *,
    headless: bool = True,
    out_dir: str = "./output",
    state_dir: str = ".",
    interactive: bool = False,
    menu_parent: str = DEFAULT_MENU_PATH[0],
    menu_child: str = DEFAULT_MENU_PATH[1],
    base_name: Optional[str] = None,
) -> Optional[pd.DataFrame]:
    """택시 사이트에서 한 계정으로 한 사이클 실행.

    저장 파일명은 ``base_name`` 미지정 시
    ``taxi_<계정별칭>_<상위>_<하위>`` 형태가 된다.
    """
    if base_name is None:
        base_name = f"{TAXI_SPEC.base_name_prefix}_{account.safe_name}_{menu_parent}_{menu_child}"

    navigate_fn = partial(navigate_taxi_menu, parent=menu_parent, child=menu_child)

    return run_site(
        TAXI_SPEC,
        account,
        date_range,
        navigate_fn,
        headless=headless,
        out_dir=out_dir,
        state_dir=state_dir,
        interactive=interactive,
        base_name=base_name,
    )
