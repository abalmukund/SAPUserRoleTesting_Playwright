"""Find out how this launchpad lets you reach an app.

Written because guessing was wrong once already: the first run showed a shell
with a "Home" dropdown, no search icon, and a blank content area, so neither
tile-clicking nor the search intent could work.

Logs in as a row's test user and reports:

  * what the shell header actually contains (buttons, their ids and labels)
  * whether a shell search field exists at all
  * what the home page renders, and how long it takes to appear
  * what the "Home" / spaces dropdown offers
  * whether #Shell-appfinder works, and whether its search box finds the app

Output goes to evidence/launchpad-probe-<timestamp>/ as JSON plus screenshots.

    python scripts/probe_launchpad.py                 # first row of the input
    python scripts/probe_launchpad.py --test-id Test3
    python scripts/probe_launchpad.py --headless
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import sync_playwright  # noqa: E402

from fiori.cases import load_cases  # noqa: E402
from fiori.config import CONFIG  # noqa: E402
from fiori.sessions import INCOGNITO_LAUNCH_ARGS  # noqa: E402
from fiori.whoami import prime_session  # noqa: E402
from fiori.launchpad import (  # noqa: E402
    APP_FINDER_HASH,
    EMPTY_PAGE,
    LAUNCHPAD_CONTENT,
    TILE,
    Launchpad,
)

HEADER_ELEMENTS = (
    "#shell-header button, #shell-header a[role=button], #shell-header [role=button], "
    "#shell-header input, .sapUshellShellHead button, .sapUshellShellHeadAction"
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--test-id", default="", help="probe this row instead of the first")
    args = parser.parse_args()

    if not CONFIG.has_input:
        print(f"ERROR: {CONFIG.input_file} not found.")
        return 2

    cases = load_cases(CONFIG.input_file)
    case = next((c for c in cases if c.test_id == args.test_id), None) if args.test_id else cases[0]
    if case is None:
        print(f"ERROR: no row with TestID {args.test_id!r}. Have: {[c.test_id for c in cases]}")
        return 2

    out_dir = CONFIG.evidence_dir / f"launchpad-probe-{datetime.now():%Y%m%d-%H%M%S}"
    out_dir.mkdir(parents=True, exist_ok=True)

    report: dict = {
        "test_id": case.test_id,
        "user": case.user,
        "url": case.launchpad_url,
        "app_name": case.app_name,
        "search_name": case.search_name,
        "app_id": case.app_id,
    }
    print(f"Probing as {case.user} -> {case.launchpad_url}")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=args.headless, args=INCOGNITO_LAUNCH_ARGS)
        context = browser.new_context(
            ignore_https_errors=CONFIG.ignore_https_errors,
            viewport={"width": 1680, "height": 1050},
            locale="en-US",
            # Without these the probe gets SSO'd as the machine's Windows
            # account and reports that user's apps. See fiori/whoami.py.
            http_credentials={
                "username": case.user,
                "password": case.password,
                "origin": case.base_url,
            },
        )
        page = context.new_page()
        page.set_default_timeout(30_000)
        launchpad = Launchpad(page, CONFIG)

        # --- login -----------------------------------------------------------
        started = datetime.now()
        try:
            # Must precede the first navigation -- see fiori/whoami.py.
            primed = prime_session(page, case.base_url, case.client, case.language)
            report["authenticated_as"] = primed.id if primed else None
            report["authenticated_name"] = primed.full_name if primed else None
            launchpad.open(user=case.user, password=case.password, url=case.launchpad_url)
            report["login"] = "ok"
            if primed and primed.id.upper() != case.user.upper():
                report["login"] = (
                    f"WRONG USER: authenticated as {primed.id}, expected {case.user}"
                )
        except Exception as exc:
            report["login"] = f"FAILED: {exc}"
            page.screenshot(path=str(out_dir / "login-failed.png"), full_page=True)
            _finish(report, out_dir, browser)
            return 1
        report["seconds_to_ready"] = round((datetime.now() - started).total_seconds(), 1)

        # --- what rendered? --------------------------------------------------
        report["content_marker"] = launchpad.wait_for_content()
        report["tile_count"] = page.locator(TILE).count()
        report["tile_titles"] = launchpad.tile_titles()[:60]
        report["has_launchpad_content"] = page.locator(LAUNCHPAD_CONTENT).count() > 0
        report["has_empty_page_marker"] = page.locator(EMPTY_PAGE).count() > 0
        page.screenshot(path=str(out_dir / "01-home.png"), full_page=True)

        # --- the shell header ------------------------------------------------
        report["header_elements"] = page.evaluate(
            """(sel) => Array.from(document.querySelectorAll(sel)).slice(0, 60).map(el => ({
                 tag: el.tagName.toLowerCase(),
                 id: el.id || '',
                 title: el.getAttribute('title') || '',
                 aria_label: el.getAttribute('aria-label') || '',
                 text: (el.innerText || '').trim().slice(0, 40),
                 visible: !!(el.offsetWidth || el.offsetHeight),
               }))""",
            HEADER_ELEMENTS,
        )
        report["search_field_present"] = (
            page.locator('#searchFieldInShell-input, input[id*="searchField" i]').count() > 0
        )
        report["search_button_present"] = (
            page.locator('#sf, [id$="-searchButton"], #shell-header [aria-label*="Search" i]').count()
            > 0
        )

        # --- the Home / spaces menu ------------------------------------------
        report["home_menu"] = _probe_home_menu(page, out_dir)

        # --- the App Finder --------------------------------------------------
        report["app_finder"] = _probe_app_finder(page, launchpad, case, out_dir)

        _finish(report, out_dir, browser)

    _print_verdict(report)
    print(f"\nFull dump: {out_dir}")
    return 0


def _probe_home_menu(page, out_dir) -> dict:
    """Open the header's 'Home' dropdown and list what it contains."""
    result: dict = {"opened": False, "items": []}
    toggle = page.locator(
        "#shell-header .sapUshellShellHeadTitle, #shell-header button:has-text('Home'), "
        "#shellAppTitle, [id$='shellAppTitle']"
    ).first
    try:
        if toggle.count() == 0:
            result["note"] = "no Home/title dropdown found in the header"
            return result
        toggle.click()
        page.wait_for_timeout(1_500)
        result["opened"] = True
        result["items"] = page.evaluate(
            """() => Array.from(document.querySelectorAll(
                 '.sapMPopover li, .sapMMenu li, .sapMSelectList li, .sapMLIB'
               )).slice(0, 80).map(el => (el.innerText || '').trim()).filter(Boolean)"""
        )
        page.screenshot(path=str(out_dir / "02-home-menu.png"), full_page=True)
        page.keyboard.press("Escape")
    except Exception as exc:
        result["error"] = str(exc)[:300]
    return result


def _probe_app_finder(page, launchpad, case, out_dir) -> dict:
    """Open the App Finder and try to find the case's app by name."""
    result: dict = {"opened": False}
    try:
        page.evaluate("h => { window.location.hash = h; }", APP_FINDER_HASH)
        page.wait_for_timeout(3_000)
        launchpad.wait_for_content()
        result["opened"] = page.locator(
            ".sapUshellAppFinder, .sapUshellCatalogPage, [id*='appFinder' i]"
        ).count() > 0
        result["hash"] = page.evaluate("() => window.location.hash")
        page.screenshot(path=str(out_dir / "03-appfinder.png"), full_page=True)

        # The App Finder has its own search box, independent of shell search.
        search = page.locator(
            ".sapUshellAppFinder input, [id*='appFinderSearch' i] input, "
            "input[placeholder*='Search' i]"
        ).first
        result["search_box_present"] = search.count() > 0
        if search.count() > 0 and case.search_term:
            search.click()
            search.fill(case.search_term)
            search.press("Enter")
            page.wait_for_timeout(3_000)
            result["searched_for"] = case.search_term
            result["result_tile_count"] = page.locator(TILE).count()
            result["result_titles"] = launchpad.tile_titles()[:40]
            page.screenshot(path=str(out_dir / "04-appfinder-search.png"), full_page=True)
    except Exception as exc:
        result["error"] = str(exc)[:300]
    return result


def _finish(report: dict, out_dir: Path, browser) -> None:
    (out_dir / "report.json").write_text(
        json.dumps(report, indent=2, default=str, ensure_ascii=False), encoding="utf-8"
    )
    browser.close()


def _print_verdict(report: dict) -> None:
    print("\n=== What this launchpad offers ===")
    print(f"  login:               {report.get('login')}")
    print(f"  authenticated as:    {report.get('authenticated_as')!r} ({report.get('authenticated_name')})")
    print(f"  seconds to ready:    {report.get('seconds_to_ready')}")
    print(f"  content marker:      {report.get('content_marker')}")
    print(f"  tiles on home:       {report.get('tile_count')}")
    if report.get("tile_titles"):
        print(f"  first tile titles:   {report['tile_titles'][:8]}")
    print(f"  shell search field:  {report.get('search_field_present')}")
    print(f"  shell search button: {report.get('search_button_present')}")

    menu = report.get("home_menu", {})
    print(f"  Home menu opened:    {menu.get('opened')} items={len(menu.get('items', []))}")
    if menu.get("items"):
        print(f"    {menu['items'][:10]}")

    finder = report.get("app_finder", {})
    print(f"  App Finder opened:   {finder.get('opened')} (hash {finder.get('hash')!r})")
    print(f"  App Finder search:   {finder.get('search_box_present')}")
    if "result_tile_count" in finder:
        print(f"  results for {finder.get('searched_for')!r}: {finder['result_tile_count']}")
        print(f"    {finder.get('result_titles', [])[:8]}")

    print("\n=== Suggested navigation strategy ===")
    if finder.get("result_tile_count"):
        print("  App Finder search works -- use it. It is also the right tool for role")
        print("  testing, since it lists exactly what the user is authorized for.")
    elif report.get("search_field_present") or report.get("search_button_present"):
        print("  Shell search exists -- the search-based path should work.")
    elif report.get("tile_count"):
        print("  Tiles render on the home page -- navigate by tile title.")
    else:
        print("  None of the three paths worked. Check the screenshots; the user may")
        print("  genuinely have no apps assigned, or the page needs longer to load.")


if __name__ == "__main__":
    raise SystemExit(main())
