"""유가보조금 통합 수집기 — 메인 CLI.

여러 계정·여러 사이트를 한 번에 돌리는 비대화형 진입점.

사용 예
-------
모든 사이트의 모든 계정을 최근 6개월 범위로 수집 (백그라운드)::

    python main.py

택시 사이트의 특정 계정 두 개만, 기간 지정::

    python main.py --site taxi --account A지점택시,B지점택시 \
        --start 2025-01-01 --end 2025-12-31

로드된 계정 목록만 확인::

    python main.py --list-accounts

브라우저 창 띄워서 디버깅::

    python main.py --visible --interactive

계정 등록 방법
--------------
``accounts.json`` 또는 ``.env`` 둘 중 한 곳에 정의한다. 자세한 내용은 README 참고.
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Optional

from dotenv import load_dotenv

from common import (
    Account,
    DateRange,
    console,
    ensure_dir,
    env_bool,
    filter_accounts,
    load_accounts,
)
from taxi_scraper import run_taxi
from truck_scraper import run_truck


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="택시·화물 유가보조금 통합관리시스템 데이터 수집기 (멀티 계정 지원)",
    )
    parser.add_argument(
        "--site",
        choices=["taxi", "truck", "both"],
        default="both",
        help="조회 대상 사이트 (기본: both)",
    )
    parser.add_argument(
        "--account",
        default=None,
        help=(
            "특정 계정만 실행. 별칭(name) 또는 ID 로 지정하며, 콤마(,)로 여러 개 가능. "
            "미지정 시 등록된 모든 계정 실행."
        ),
    )
    parser.add_argument(
        "--list-accounts",
        action="store_true",
        help="등록된 계정 목록만 출력하고 종료 (자격증명은 마스킹)",
    )
    parser.add_argument("--start", help="조회 시작일 (YYYY-MM-DD)")
    parser.add_argument("--end", help="조회 종료일 (YYYY-MM-DD)")
    parser.add_argument(
        "--months",
        type=int,
        default=None,
        help="start/end 가 비었을 때 최근 N개월 (기본 6)",
    )
    parser.add_argument(
        "--visible",
        action="store_true",
        help="브라우저 창을 띄워서 동작 확인 (기본은 백그라운드)",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="자동화 실패 시 사용자 개입 허용 (기본은 자동 진행 후 종료)",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="결과 저장 디렉토리 (기본: ./output)",
    )
    parser.add_argument(
        "--state-dir",
        default=None,
        help="Playwright storage_state 캐시 디렉토리 (기본: 현재 디렉토리)",
    )
    parser.add_argument(
        "--taxi-menu",
        default="주유정보>주유거래내역",
        help="택시 사이트 메뉴 경로 (상위>하위). 기본: 주유정보>주유거래내역",
    )
    return parser.parse_args()


def _mask(s: str) -> str:
    if not s:
        return ""
    if len(s) <= 2:
        return "*" * len(s)
    return s[0] + "*" * (len(s) - 2) + s[-1]


def _print_accounts(label: str, accounts: list[Account]) -> None:
    if not accounts:
        console.print(f"[yellow]{label}: 등록된 계정 없음[/]")
        return
    console.print(f"[bold]{label}:[/] {len(accounts)}개")
    for i, a in enumerate(accounts, 1):
        console.print(
            f"  {i}. [cyan]{a.name}[/]  id=[grey]{_mask(a.user_id)}[/]  "
            f"state=[grey]{a.state_filename}[/]"
        )


def _run_for_site(
    site: str,
    accounts: list[Account],
    date_range: DateRange,
    *,
    headless: bool,
    interactive: bool,
    out_dir: str,
    state_dir: str,
    taxi_menu: str,
) -> int:
    """주어진 사이트의 계정들에 대해 순차적으로 수집. 실패 계정 수를 반환."""
    failures = 0

    if site == "taxi":
        parts = [p.strip() for p in taxi_menu.split(">") if p.strip()]
        if len(parts) < 2:
            parts = ["주유정보", parts[-1] if parts else "주유거래내역"]
        menu_parent, menu_child = parts[0], parts[1]
    else:
        menu_parent = menu_child = ""  # 화물은 미사용

    for account in accounts:
        console.rule(
            f"[bold cyan]{site.upper()}[/] · 계정: [bold]{account.name}[/] "
            f"({_mask(account.user_id)})"
        )
        try:
            if site == "taxi":
                df = run_taxi(
                    account, date_range,
                    headless=headless, out_dir=out_dir, state_dir=state_dir,
                    interactive=interactive,
                    menu_parent=menu_parent, menu_child=menu_child,
                )
            else:
                df = run_truck(
                    account, date_range,
                    headless=headless, out_dir=out_dir, state_dir=state_dir,
                    interactive=interactive,
                )
            if df is None or df.empty:
                failures += 1
        except Exception as e:
            console.print(f"[red]{site} ({account.name}) 수집 중 오류[/]: {e}")
            failures += 1

    return failures


def main() -> int:
    load_dotenv()
    args = parse_args()

    if args.visible:
        headless = False
    elif os.getenv("HEADLESS") is not None:
        headless = env_bool("HEADLESS", True)
    else:
        headless = True

    out_dir = args.out or os.getenv("OUTPUT_DIR", "./output")
    state_dir = args.state_dir or os.getenv("STATE_DIR", ".")
    ensure_dir(out_dir)
    ensure_dir(state_dir)

    wanted: Optional[list[str]] = None
    if args.account:
        wanted = [a.strip() for a in args.account.split(",") if a.strip()]

    sites = ["taxi", "truck"] if args.site == "both" else [args.site]

    site_accounts: dict[str, list[Account]] = {}
    for s in sites:
        site_accounts[s] = filter_accounts(load_accounts(s), wanted)

    if args.list_accounts:
        console.rule("[bold]등록된 계정 목록[/]")
        for s in sites:
            _print_accounts(s.upper(), site_accounts[s])
        return 0

    has_any = any(site_accounts.values())
    if not has_any:
        console.print(
            "[red]등록된 계정이 없습니다.[/] "
            "accounts.json 또는 .env 에 자격정보를 등록한 뒤 다시 실행하세요."
        )
        return 1

    if args.start or args.end:
        date_range = DateRange.parse(args.start, args.end)
    else:
        date_range = DateRange.last_n_months(args.months or 6)

    total_runs = sum(len(v) for v in site_accounts.values())
    console.rule(
        f"조회 기간: {date_range.start} ~ {date_range.end} | "
        f"사이트: {','.join(sites)} | 계정 수: {total_runs} | "
        f"headless={headless} | interactive={args.interactive}"
    )

    rc = 0
    for s in sites:
        accounts = site_accounts[s]
        if not accounts:
            console.print(f"[yellow]{s.upper()}: 계정이 없어 건너뜁니다.[/]")
            continue
        failures = _run_for_site(
            s, accounts, date_range,
            headless=headless, interactive=args.interactive,
            out_dir=out_dir, state_dir=state_dir,
            taxi_menu=args.taxi_menu,
        )
        if failures:
            rc = 1

    console.rule("[bold green]완료[/]" if rc == 0 else "[bold yellow]부분/실패 종료[/]")
    return rc


if __name__ == "__main__":
    sys.exit(main())
