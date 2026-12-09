"""Find out what the shell's About dialog says about the app that is open.

The suite opens apps *by name* (SearchAppName), but the input file declares a
`Fiori App ID`. Nothing connected the two, so a name that resolved to the wrong
app would have been tested silently and reported under an ID nobody checked.

The About dialog is the shell's own answer to "what am I actually running": the
user menu has an About entry, and the popup names the app's ID -- labelled
either `ID` or `Technical Component ID` depending on release.

This probe does not assume any of that. It opens a row's app, then dumps:

  * every item in the user-actions menu, with ids and labels
  * the full text and DOM of whatever dialog the About entry opens
  * label/value pairs extracted from that text
  * the same answer read out of the UI5 AppLifeCycle API, as a cross-check

Output goes to evidence/about-probe-<timestamp>/ as JSON plus screenshots.

    python scripts/probe_about.py                  # first selected row
    python scripts/probe_about.py --test-id Test7
    python scripts/probe_about.py --headless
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
from fiori.launchpad import Launchpad  # noqa: E402
from fiori.sessions import INCOGNITO_LAUNCH_ARGS  # noqa: E402
from fiori.whoami import prime_session  # noqa: E402

# Candidate selectors for the user-actions ("Me Area") button. Same list the
# logout path uses -- if one of these works there, it works here.
USER_MENU_BUTTON = (
    "#userActionsMenuHeaderButton",
    '[id$="userActionsMenuHeaderButton"]',
    "#shell-header [aria-label*='user' i]",
    ".sapUshellShellHeadAction",
)

# Anything that could be the About entry, by id or by visible text.
ABOUT_ITEM = (
    "#userActionsMenuHeaderButton-about",
    '[id$="-about"]',
    "li:has-text('About')",
    ".sapMSLIItem:has-text('About')",
)

DIALOG = ".sapMDialog, .sapMPopover, .sapMMessageDialog"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--test-id", default="", help="probe this row instead of the first")
    args = parser.parse_args()

    if not CONFIG.has_input:
        print(f"ERROR: {CONFIG.input_file} not found.")
        return 2

    cases = [c for c in load_cases(CONFIG.input_file) if c.should_run]
    if not cases:
        print("ERROR: no rows are selected by the TestRun column.")
        return 2
    case = next((c for c in cases if c.test_id == args.test_id), None) if args.test_id else cases[0]
    if case is None:
        print(f"ERROR: no selected row with TestID {args.test_id!r}. "
              f"Have: {[c.test_id for c in cases]}")
        return 2

    out_dir = CONFIG.evidence_dir / f"about-probe-{datetime.now():%Y%m%d-%H%M%S}"
    out_dir.mkdir(parents=True, exist_ok=True)

    report: dict = {
        "test_id": case.test_id,
        "user": case.user,
        "declared_app_id": case.app_id,
        "declared_app_name": case.app_name,
        "searched_for": case.search_term,
    }
    print(f"Probing as {case.user}: {case.search_term!r} (declared ID {case.app_id!r})")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=args.headless, args=INCOGNITO_LAUNCH_ARGS)
        context = browser.new_context(
            ignore_https_errors=CONFIG.ignore_https_errors,
            viewport={"width": 1680, "height": 1050},
            locale="en-US",
            http_credentials={
                "username": case.user,
                "password": case.password,
                "origin": case.base_url,
            },
        )
        page = context.new_page()
        page.set_default_timeout(30_000)
        launchpad = Launchpad(page, CONFIG)

        try:
            prime_session(page, case.base_url, case.client, case.language)
            launchpad.open(user=case.user, password=case.password, url=case.launchpad_url)
            report["login"] = "ok"
        except Exception as exc:
            report["login"] = f"FAILED: {exc}"
            page.screenshot(path=str(out_dir / "login-failed.png"), full_page=True)
            _finish(report, out_dir, browser)
            return 1

        # --- open the app ----------------------------------------------------
        attempt = launchpad.attempt_open_via_app_finder(
            case.search_term, case.app_name, case.search_name
        )
        report["open_outcome"] = attempt.outcome
        report["hash_after"] = attempt.hash_after
        print(f"  opened: {attempt.outcome}  hash={attempt.hash_after}")
        page.screenshot(path=str(out_dir / "01-app.png"), full_page=True)

        if not attempt.reached_app:
            report["note"] = "app never opened, so there is nothing for About to describe"
            _finish(report, out_dir, browser)
            _print_verdict(report)
            return 1

        # --- the UI5 API view, as a cross-check ------------------------------
        report["applifecycle"] = _probe_applifecycle(page)

        # --- the user-actions menu -------------------------------------------
        report["user_menu"] = _probe_user_menu(page, out_dir)

        # --- the About dialog ------------------------------------------------
        report["about"] = _probe_about_dialog(page, out_dir)

        _finish(report, out_dir, browser)

    _print_verdict(report)
    print(f"\nFull dump: {out_dir}")
    return 0


def _probe_applifecycle(page) -> dict:
    """Ask UI5 itself which app is running.

    Independent of the dialog's DOM and its translations, so it is the right
    thing to compare the dialog against: if both agree, the reading is sound.
    """
    try:
        return page.evaluate(
            """async () => {
                 const out = {};
                 try {
                   if (!window.sap || !sap.ushell || !sap.ushell.Container) {
                     return {error: 'sap.ushell.Container not present'};
                   }
                   const svc = await sap.ushell.Container.getServiceAsync('AppLifeCycle');
                   const app = svc.getCurrentApplication();
                   if (!app) return {error: 'no current application'};
                   out.applicationType = app.applicationType || '';
                   out.homePage = !!app.homePage;
                   if (app.getTechnicalParameters) {
                     try { out.technicalParameters = await app.getTechnicalParameters(); }
                     catch (e) { out.technicalParametersError = String(e).slice(0, 200); }
                   }
                   const ci = app.componentInstance;
                   if (ci && ci.getManifest) {
                     const m = ci.getManifest() || {};
                     const sapApp = m['sap.app'] || {};
                     out.manifestId = sapApp.id || '';
                     out.manifestTitle = sapApp.title || '';
                     out.manifestAppVersion = (sapApp.applicationVersion || {}).version || '';
                     out.manifestAch = sapApp.ach || '';
                   }
                   if (ci && ci.getMetadata) {
                     out.componentName = ci.getMetadata().getName();
                   }
                 } catch (e) {
                   out.error = String(e).slice(0, 300);
                 }
                 return out;
               }"""
        )
    except Exception as exc:
        return {"error": str(exc)[:300]}


def _probe_user_menu(page, out_dir) -> dict:
    """Open the user-actions menu and list everything in it."""
    result: dict = {"opened": False, "items": []}
    for selector in USER_MENU_BUTTON:
        locator = page.locator(selector).first
        try:
            locator.wait_for(state="visible", timeout=4_000)
            locator.click()
            result["opened"] = True
            result["button_selector"] = selector
            break
        except Exception:
            continue
    if not result["opened"]:
        result["note"] = "no user-actions button matched any candidate selector"
        return result

    page.wait_for_timeout(1_500)
    try:
        result["items"] = page.evaluate(
            """() => Array.from(document.querySelectorAll(
                 '.sapMPopover li, .sapMMenu li, .sapMList li, .sapMLIB, .sapMActionSheet button'
               )).slice(0, 60).map(el => ({
                 id: el.id || '',
                 text: (el.innerText || '').trim().slice(0, 60),
                 visible: !!(el.offsetWidth || el.offsetHeight),
               })).filter(i => i.text)"""
        )
    except Exception as exc:
        result["error"] = str(exc)[:300]
    page.screenshot(path=str(out_dir / "02-user-menu.png"), full_page=True)
    return result


def _probe_about_dialog(page, out_dir) -> dict:
    """Click About and dump whatever comes up."""
    result: dict = {"clicked": False}

    for selector in ABOUT_ITEM:
        locator = page.locator(selector).first
        try:
            locator.wait_for(state="visible", timeout=3_000)
            locator.click()
            result["clicked"] = True
            result["item_selector"] = selector
            break
        except Exception:
            continue
    if not result["clicked"]:
        result["note"] = "no About entry matched any candidate selector"
        page.screenshot(path=str(out_dir / "03-about-not-found.png"), full_page=True)
        return result

    # Give the dialog time to render -- and do not read it before it has, which
    # is the mistake that made the SU53 toolbar look absent.
    try:
        page.locator(DIALOG).first.wait_for(state="visible", timeout=15_000)
    except Exception as exc:
        result["error"] = f"no dialog became visible after clicking About: {exc}"[:300]
        page.screenshot(path=str(out_dir / "03-about-no-dialog.png"), full_page=True)
        return result

    page.wait_for_timeout(1_000)
    page.screenshot(path=str(out_dir / "03-about.png"), full_page=True)

    dialogs = page.locator(DIALOG)
    count = dialogs.count()
    result["dialog_count"] = count
    result["dialogs"] = []
    for index in range(min(count, 4)):
        item = dialogs.nth(index)
        try:
            if not item.is_visible():
                continue
            entry = {
                "id": item.get_attribute("id") or "",
                "class": item.get_attribute("class") or "",
                "title": "",
                "text": item.inner_text(timeout=5_000),
            }
            title = item.locator(".sapMDialogTitle, .sapMTitle, header .sapMText").first
            if title.count() > 0:
                entry["title"] = title.inner_text(timeout=2_000).strip()
            result["dialogs"].append(entry)
        except Exception as exc:
            result["dialogs"].append({"error": str(exc)[:200]})

    # UI5 renders these forms as Label/value pairs; dump them structurally too,
    # so the text parser can be checked against something that does not depend
    # on line order.
    try:
        result["label_value_dom"] = page.evaluate(
            """(sel) => {
                 const dlg = Array.from(document.querySelectorAll(sel))
                   .find(d => d.offsetWidth || d.offsetHeight);
                 if (!dlg) return [];
                 return Array.from(dlg.querySelectorAll('.sapMLabel')).slice(0, 40).map(lbl => {
                   let value = '';
                   // UI5 SimpleForm puts the value in a sibling container.
                   let node = lbl.parentElement;
                   for (let hop = 0; hop < 3 && node && !value; hop++) {
                     const next = node.nextElementSibling;
                     if (next) value = (next.innerText || '').trim();
                     node = node.parentElement;
                   }
                   return {label: (lbl.innerText || '').trim(), value: value.slice(0, 200)};
                 }).filter(p => p.label);
               }""",
            DIALOG,
        )
    except Exception as exc:
        result["label_value_dom_error"] = str(exc)[:300]

    (out_dir / "about-dialog.html").write_text(
        page.locator(DIALOG).first.inner_html(timeout=5_000), encoding="utf-8"
    )
    return result


def _finish(report: dict, out_dir: Path, browser) -> None:
    (out_dir / "report.json").write_text(
        json.dumps(report, indent=2, default=str, ensure_ascii=False), encoding="utf-8"
    )
    browser.close()


def _print_verdict(report: dict) -> None:
    print("\n=== What About says ===")
    print(f"  login:          {report.get('login')}")
    print(f"  open outcome:   {report.get('open_outcome')}  {report.get('hash_after', '')}")
    print(f"  declared ID:    {report.get('declared_app_id')!r}")

    api = report.get("applifecycle", {})
    print(f"  AppLifeCycle:   manifest id={api.get('manifestId')!r} "
          f"type={api.get('applicationType')!r}")
    if api.get("technicalParameters"):
        print(f"    technical parameters: {api['technicalParameters']}")
    if api.get("error"):
        print(f"    error: {api['error']}")

    menu = report.get("user_menu", {})
    print(f"  user menu:      opened={menu.get('opened')} items={len(menu.get('items', []))}")
    for item in menu.get("items", [])[:12]:
        print(f"    {item.get('id','')!r:50} {item.get('text','')!r}")

    about = report.get("about", {})
    print(f"  About clicked:  {about.get('clicked')} via {about.get('item_selector','-')!r}")
    for pair in about.get("label_value_dom", [])[:20]:
        print(f"    {pair.get('label','')!r:32} = {pair.get('value','')!r}")
    for dialog in about.get("dialogs", [])[:2]:
        if "text" in dialog:
            print(f"\n  --- dialog {dialog.get('id','')!r} text ---")
            for line in dialog["text"].splitlines()[:40]:
                if line.strip():
                    print(f"    {line.strip()}")
    if about.get("note"):
        print(f"  note: {about['note']}")
    if about.get("error"):
        print(f"  error: {about['error']}")


if __name__ == "__main__":
    raise SystemExit(main())
