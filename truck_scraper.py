"""국토교통부 화물 유가보조금 통합한도관리시스템 (truckcard.kr) 스크래퍼.

택시 스크래퍼와 마찬가지로, 사이트별 셀렉터/메뉴 키워드만 정의하고
공통 흐름은 :func:`common.run_site` 가 담당한다.

이 모듈이 정의하는 것
    - :data:`TRUCK_SPEC`            : 화물 사이트 :class:`SiteSpec`
    - :data:`DEFAULT_MENU_CANDIDATES` : "유가보조금 지급내역" 등 메뉴 후보 텍스트
    - :func:`navigate_truck_menu`   : 메뉴 후보를 순차 클릭
    - :func:`run_truck`             : 한 계정에 대한 한 사이클을 실행하는 thin wrapper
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

LOGIN_URL = "https://www.truckcard.kr/login/login.do?request=goLoginPage"
HOME_URL = "https://www.truckcard.kr/"

DEFAULT_MENU_CANDIDATES: list[str] = [
    "유가보조금 지급내역", "유가보조금지급내역",
    "보조금 지급내역", "지급내역 조회", "지급내역",
    "유류구매 내역", "유류구매내역", "결제내역",
    "유가보조금 사용내역", "사용내역",
    "유가보조금",
]


TRUCK_SPEC = SiteSpec(
    site="truck",
    display_name="국토부 화물 유가보조금 통합한도관리시스템",
    login_url=LOGIN_URL,
    base_name_prefix="truck",
    id_selectors=[
        "input#id", "input#userId", "input#user_id",
        "input[name='id']", "input[name='userId']",
        "input[name='user_id']", "input[name='loginId']",
    ],
    pw_selectors=[
        "input#password", "input#userPwd", "input#userPw",
        "input[name='password']", "input[name='userPwd']",
        "input[name='userPw']", "input[name='passwd']",
        "input[type='password']",
    ],
    submit_selectors=[
        "button:has-text('로그인')",
        "a:has-text('로그인')",
        "input[type='submit'][value*='로그인']",
        "input[type='button'][value*='로그인']",
        "button[type='submit']",
        "a[onclick*='login']",
        "#btnLogin", ".btn-login",
    ],
    login_js_fns=("actionLogin", "fnLogin", "login", "doLogin"),
    logged_in_markers=[
        "a[href*='logout']",
        "a:has-text('로그아웃')",
        "text=/반갑습니다/",
        ".login_after",
    ],
)


# ---------------------------------------------------------------------------
# 메뉴 진입
# ---------------------------------------------------------------------------

def navigate_truck_menu(page: Page, candidates: list[str]) -> bool:
    """후보 키워드를 순회하며 처음으로 잡히는 메뉴를 클릭."""
    for fr in all_frames(page):
        for kw in candidates:
            for sel in (
                f"a:has-text('{kw}')",
                f"button:has-text('{kw}')",
                f"li:has-text('{kw}') >> a",
            ):
                try:
                    el = fr.locator(sel).first
                    if not el.count():
                        continue
                    try:
                        el.scroll_into_view_if_needed(timeout=1500)
                    except Exception:
                        pass
                    el.click(timeout=3000)
                    try:
                        page.wait_for_load_state("networkidle", timeout=15000)
                    except PlaywrightTimeoutError:
                        pass
                    console.log(f"[green]메뉴 진입[/]: {kw}")
                    return True
                except Exception:
                    continue
    return False


# ---------------------------------------------------------------------------
# 외부 진입점
# ---------------------------------------------------------------------------

def run_truck(
    account: Account,
    date_range: DateRange,
    *,
    headless: bool = True,
    out_dir: str = "./output",
    state_dir: str = ".",
    interactive: bool = False,
    base_name: Optional[str] = None,
    menu_candidates: Optional[list[str]] = None,
) -> Optional[pd.DataFrame]:
    """화물 사이트에서 한 계정으로 한 사이클 실행."""
    candidates = menu_candidates or DEFAULT_MENU_CANDIDATES
    if base_name is None:
        base_name = f"{TRUCK_SPEC.base_name_prefix}_{account.safe_name}_subsidy"

    navigate_fn = partial(navigate_truck_menu, candidates=candidates)

    return run_site(
        TRUCK_SPEC,
        account,
        date_range,
        navigate_fn,
        headless=headless,
        out_dir=out_dir,
        state_dir=state_dir,
        interactive=interactive,
        base_name=base_name,
    )
