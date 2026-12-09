"""Can two Web GUI sessions run as the SAME super user at the same time?

This decides whether the campaign can be parallelised. Partitioning the matrix
by *test* user is easy and correct -- each user's SU53 data is their own, and
keeping all of a user's rows on one worker stops them overlapping each other.
But on the supplied input every one of the 8,419 rows names the same
`SuperUserID`, so every parallel worker would log into the Web GUI as that one
account to read SU53 and the Gateway log.

If this system has `login/disable_multi_gui_login` set, the second logon raises
SAP's multiple-logon dialog, and one of its options **terminates the other
session**. A worker that answered it wrong would kill its siblings mid-run.

So this probe answers three questions, in order:

  1. Does a second concurrent logon as the super user raise a dialog?
  2. Does the FIRST session survive the second one logging on?
  3. With both alive, does each SU53 read its own target user -- or do two
     sessions as one account bleed into each other?

It is read-only: two logons, SU53 (a display transaction), and screenshots. It
**never clicks** a "terminate any other logons" option -- that is the dangerous
answer, and the point is to find out whether it is being asked, not to take it.

    python scripts/probe_parallel.py
    python scripts/probe_parallel.py --headless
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
from fiori.evidence import EvidenceBundle, TimeWindow  # noqa: E402
from fiori.sessions import INCOGNITO_LAUNCH_ARGS  # noqa: E402
from fiori.webgui import WebGui  # noqa: E402
from fiori.whoami import prime_session  # noqa: E402
from fiori import su53  # noqa: E402

# How SAP words the multiple-logon dialog. Matched case-insensitively against
# the screen text; several releases and translations are covered because a
# missed match here would read as "no dialog" -- the answer that would send us
# building parallelism on a false premise.
MULTI_LOGON_MARKERS = (
    "already logged on",
    "has already been logged on",
    "multiple logon",
    "multiple sign-on",
    "end any other logons",
    "without ending any other logons",
    "terminate this logon",
    "mehrfachanmeldung",
    "license information for multiple logon",
)

# Markers that the session was thrown out rather than merely shown a dialog.
LOGGED_OFF_MARKERS = (
    "has been logged off",
    "session was terminated",
    "logon again",
    "you are logged off",
    "session has been closed",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument(
        "--targets",
        default="",
        help="two comma-separated users to read SU53 for, instead of the first "
        "two in the input. Worth setting to a user you know HAS recorded "
        "failed checks: two users with no SU53 data both read zero rows, so "
        "the bleed test then rests on the screen title alone.",
    )
    args = parser.parse_args()

    if not CONFIG.has_input:
        print(f"ERROR: {CONFIG.input_file} not found.")
        return 2

    cases = [c for c in load_cases(CONFIG.input_file) if c.should_run]
    if not cases:
        print("ERROR: the TestRun column selects no rows.")
        return 2

    base = cases[0]
    # Two DIFFERENT target users, so question 3 has a detectable answer: if the
    # sessions bleed, both screens end up naming the same user.
    targets = [t.strip() for t in args.targets.split(",") if t.strip()]
    for case in cases:
        if len(targets) >= 2:
            break
        if case.user not in targets:
            targets.append(case.user)
    if len(targets) < 2:
        print("ERROR: need two distinct test users in the input to test bleed-through.")
        return 2

    run_id = f"parallel-probe-{datetime.now():%Y%m%d-%H%M%S}"
    out_dir = CONFIG.evidence_dir / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    report: dict = {
        "super_user": base.super_user,
        "targets": targets,
        "system": base.base_url,
        "client": base.client,
    }
    print(f"Super user:  {base.super_user}")
    print(f"Targets:     A={targets[0]}  B={targets[1]}")
    print(f"System:      {base.base_url} client {base.client}\n")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=args.headless, args=INCOGNITO_LAUNCH_ARGS
        )
        try:
            _probe(browser, base, targets, out_dir, report)
        finally:
            browser.close()

    (out_dir / "report.json").write_text(
        json.dumps(report, indent=2, default=str, ensure_ascii=False), encoding="utf-8"
    )
    _verdict(report)
    print(f"\nFull dump: {out_dir}")
    return 0


def _session(browser, case, label: str):
    """A fresh context logged in as the super user, with SU53 not yet opened."""
    context = browser.new_context(
        ignore_https_errors=CONFIG.ignore_https_errors,
        viewport={"width": 1680, "height": 1050},
        locale="en-US",
        http_credentials={
            "username": case.super_user,
            "password": case.super_password,
            "origin": case.base_url,
        },
    )
    page = context.new_page()
    page.set_default_timeout(30_000)
    # Must precede the first navigation, or SSO signs in the Windows account.
    prime_session(page, case.base_url, case.client, case.language)
    webgui = WebGui(
        page, CONFIG, base_url=case.base_url, client=case.client, language=case.language
    )
    return context, page, webgui


def _probe(browser, base, targets, out_dir, report):
    # --- session A -----------------------------------------------------------
    print("[A] opening Web GUI as the super user ...")
    ctx_a, page_a, gui_a = _session(browser, base, "A")
    gui_a.open_transaction(su53.TRANSACTION, user=base.super_user, password=base.super_password)
    page_a.screenshot(path=str(out_dir / "01-A-after-logon.png"), full_page=True)
    text_a = gui_a.screen_text()
    report["A_first_logon"] = {
        "transaction": gui_a.running_transaction(),
        "title": gui_a.title_text(),
        "multi_logon_dialog": _found(text_a, MULTI_LOGON_MARKERS),
    }
    print(f"[A] transaction={report['A_first_logon']['transaction']!r} "
          f"dialog={report['A_first_logon']['multi_logon_dialog']}")

    # --- session B, while A is still open ------------------------------------
    print("[B] opening a SECOND Web GUI as the SAME super user ...")
    ctx_b, page_b, gui_b = _session(browser, base, "B")
    b_error = ""
    try:
        gui_b.open_transaction(
            su53.TRANSACTION, user=base.super_user, password=base.super_password
        )
    except Exception as exc:
        b_error = str(exc)[:400]
    page_b.screenshot(path=str(out_dir / "02-B-after-logon.png"), full_page=True)
    text_b = gui_b.screen_text()
    report["B_second_logon"] = {
        "error": b_error,
        "transaction": gui_b.running_transaction(),
        "title": gui_b.title_text(),
        "multi_logon_dialog": _found(text_b, MULTI_LOGON_MARKERS),
        "logged_off_markers": _found(text_b, LOGGED_OFF_MARKERS),
        "screen_excerpt": text_b[:1200],
    }
    print(f"[B] transaction={report['B_second_logon']['transaction']!r} "
          f"dialog={report['B_second_logon']['multi_logon_dialog']} "
          f"error={b_error[:80]!r}")

    # --- did A survive B? ----------------------------------------------------
    print("[A] checking the first session is still alive ...")
    a_alive = False
    a_after = ""
    try:
        page_a.reload(wait_until="domcontentloaded")
        gui_a.wait_for_screen()
        a_after = gui_a.screen_text()
        a_alive = bool(gui_a.running_transaction()) and not _found(
            a_after, LOGGED_OFF_MARKERS
        )
    except Exception as exc:
        a_after = f"(reload failed: {exc})"[:400]
    page_a.screenshot(path=str(out_dir / "03-A-after-B-logged-on.png"), full_page=True)
    report["A_survived_B"] = {
        "alive": a_alive,
        "transaction": gui_a.running_transaction(),
        "logged_off_markers": _found(a_after, LOGGED_OFF_MARKERS),
        "multi_logon_dialog": _found(a_after, MULTI_LOGON_MARKERS),
        "screen_excerpt": a_after[:1200],
    }
    print(f"[A] alive={a_alive}")

    # --- do two concurrent SU53 reads stay separate? -------------------------
    if a_alive and not b_error:
        print(f"[A/B] reading SU53 concurrently for {targets[0]} and {targets[1]} ...")
        report["concurrent_su53"] = _concurrent_su53(
            gui_a, gui_b, targets, out_dir, run_dir=out_dir
        )
    else:
        report["concurrent_su53"] = {
            "skipped": "one of the two sessions was not usable, so a bleed test "
                       "would prove nothing"
        }

    ctx_b.close()
    ctx_a.close()


def _concurrent_su53(gui_a, gui_b, targets, out_dir, run_dir):
    """Read SU53 for a different target user in each live session."""
    results = {}
    # Interleaved deliberately: A is filtered, then B is filtered, then both are
    # read. If the sessions share server-side state, A's screen will have
    # followed B's filter by the time it is read.
    bundles = {}
    for label, gui, target in (("A", gui_a, targets[0]), ("B", gui_b, targets[1])):
        window = TimeWindow(started_at=datetime.now().astimezone()).close()
        evidence = EvidenceBundle(run_dir, "probe", f"su53-{label}")
        bundles[label] = (gui, target, window, evidence)

    for label, (gui, target, window, evidence) in bundles.items():
        result = su53.capture(gui, CONFIG, target, window, evidence, name=f"su53-{label}")
        results[label] = {
            "asked_for": target,
            "transaction_opened": result.transaction_opened,
            "user_filter_applied": result.user_filter_applied,
            "rows_read": result.rows_read,
            "warnings": result.warnings[:3],
        }

    # The decisive read: now that BOTH have been filtered, does each screen
    # still show the user it asked for?
    for label, (gui, target, _w, _e) in bundles.items():
        title = gui.title_text()
        results[label]["title_after_both"] = title
        results[label]["title_names_own_target"] = target.upper() in title.upper()
        other = targets[1] if label == "A" else targets[0]
        results[label]["title_names_other_target"] = other.upper() in title.upper()

    return results


def _found(text: str, markers: tuple[str, ...]) -> list[str]:
    low = (text or "").lower()
    return [m for m in markers if m in low]


def _verdict(report: dict) -> None:
    a1 = report.get("A_first_logon", {})
    b = report.get("B_second_logon", {})
    surv = report.get("A_survived_B", {})
    su = report.get("concurrent_su53", {})

    print("\n=== Can the campaign be parallelised? ===")
    print(f"  1. second logon raised a dialog: {b.get('multi_logon_dialog') or 'NO'}")
    print(f"     second session reached SU53:  {b.get('transaction') or 'NO'}"
          f"{'  error=' + b['error'][:60] if b.get('error') else ''}")
    print(f"  2. first session survived it:    {surv.get('alive')}")
    if surv.get("logged_off_markers"):
        print(f"     ... but shows: {surv['logged_off_markers']}")
    if "skipped" in su:
        print(f"  3. concurrent SU53: skipped -- {su['skipped']}")
    else:
        for label in ("A", "B"):
            r = su.get(label, {})
            print(f"  3{label}. asked {r.get('asked_for')!r}: "
                  f"filtered={r.get('user_filter_applied')} "
                  f"rows={r.get('rows_read')} "
                  f"own={r.get('title_names_own_target')} "
                  f"other={r.get('title_names_other_target')}")

    clean = (
        not b.get("multi_logon_dialog")
        and bool(b.get("transaction"))
        and surv.get("alive")
        and all(
            su.get(x, {}).get("title_names_own_target")
            and not su.get(x, {}).get("title_names_other_target")
            for x in ("A", "B")
        )
        if "skipped" not in su
        else False
    )
    print()
    if clean:
        print("  VERDICT: two sessions as one super user coexisted and each SU53 read")
        print("  its own target. Partitioning by test user is viable.")
    else:
        print("  VERDICT: not clean -- read the three answers above before building")
        print("  anything. Check the screenshots in the dump directory.")


if __name__ == "__main__":
    raise SystemExit(main())
