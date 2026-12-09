"""Probe SU53's 'Display for Different User' path on the live system.

Written because the full test takes a minute per attempt and reported only
"could not find a user field", which does not say *which* step broke -- the
toolbar click, the popup, or the field inside it. This walks the path one step
at a time and dumps what is on screen after each.

    python scripts/probe_su53.py
    python scripts/probe_su53.py --test-id Test1 --headless

Reads the super-user credentials from Input/UserRole_Input.csv, so there is
nothing to configure and no password on the command line.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import sync_playwright

from fiori import su53
from fiori.cases import load_cases
from fiori.config import CONFIG
from fiori.sessions import webgui_session


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-id", default="", help="row to take credentials from")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--out", default="", help="where to write the dump")
    args = parser.parse_args()

    config = CONFIG
    cases = load_cases(config.input_file)
    case = next((c for c in cases if c.test_id == args.test_id), cases[0])

    out_dir = Path(args.out) if args.out else config.evidence_dir / "probe-su53"
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"row         : {case.test_id}")
    print(f"super user  : {case.super_user}")
    print(f"target user : {case.user}")
    print(f"system      : {case.base_url}  client={case.client}")
    print(f"dump        : {out_dir}\n")

    report: dict = {"test_id": case.test_id, "target_user": case.user}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=args.headless, args=["--incognito"], slow_mo=0 if args.headless else 200
        )
        try:
            with webgui_session(
                browser,
                config,
                case.super_user,
                case.super_password,
                transaction=su53.TRANSACTION,
                base_url=case.base_url,
                client=case.client,
                language=case.language,
            ) as session:
                report.update(_probe(session.webgui, case.user, out_dir))
        finally:
            browser.close()

    (out_dir / "probe-su53.json").write_text(
        json.dumps(report, indent=2, default=str), encoding="utf-8"
    )
    print(f"\nwrote {out_dir / 'probe-su53.json'}")
    return 0


def _probe(webgui, target_user: str, out_dir: Path) -> dict:
    report: dict = {}

    report["opened"] = {
        "title": webgui.title_text(),
        "running_transaction": webgui.running_transaction(),
        "looks_like_start_page": webgui.looks_like_start_page(),
    }
    print("--- SU53 opened")
    for key, value in report["opened"].items():
        print(f"    {key}: {value!r}")

    # Step 1: is the toolbar entry there at all, and is it clickable?
    frame = webgui.frame()
    print("\n--- candidates for the 'different user' toolbar entry")
    candidates = []
    for text in su53.DIFFERENT_USER_TEXTS:
        locator = frame.get_by_text(text, exact=True)
        count = locator.count()
        entry: dict = {"text": text, "count": count, "matches": []}
        for index in range(min(count, 4)):
            item = locator.nth(index)
            try:
                entry["matches"].append(
                    {
                        "visible": item.is_visible(),
                        "enabled": item.is_enabled(),
                        "tag": item.evaluate("el => el.tagName"),
                        "class": item.evaluate("el => el.className"),
                        "title": item.evaluate("el => el.getAttribute('title')"),
                        "role": item.evaluate("el => el.getAttribute('role')"),
                        "box": item.bounding_box(),
                    }
                )
            except Exception as exc:
                entry["matches"].append({"error": str(exc)[:200]})
        candidates.append(entry)
        print(f"    {text!r}: count={count}")
        for match in entry["matches"]:
            print(f"        {match}")
    report["toolbar_candidates"] = candidates

    # Step 2: click it, and report what changed.
    print("\n--- clicking")
    before = webgui.screen_text()
    opened = su53._open_different_user_popup(webgui)
    after = webgui.screen_text()
    report["popup_opened"] = opened
    report["screen_changed"] = before != after
    print(f"    _open_different_user_popup() -> {opened}")
    print(f"    screen text changed: {before != after}")
    print(f"    title now: {webgui.title_text()!r}")

    webgui.page.screenshot(path=str(out_dir / "after-click.png"), full_page=True)
    (out_dir / "after-click.txt").write_text(after, encoding="utf-8")

    # Step 3: what inputs exist now? This is the list to pick a user field from.
    inventory = webgui.field_inventory()
    inputs = [f for f in inventory if f.get("tag", "").lower() == "input"]
    report["inputs_after_click"] = inputs
    print(f"\n--- {len(inputs)} input(s) on screen after the click")
    for item in inputs[:30]:
        print(
            f"    visible={item.get('visible')!s:<5} "
            f"title={str(item.get('title'))[:40]!r:<42} "
            f"label={str(item.get('label_guess'))[:40]!r:<42} "
            f"id={str(item.get('id'))[:24]!r}"
        )

    # Step 4: try filling each label candidate and report which one takes.
    print("\n--- fill attempts")
    attempts = []
    for label in su53.USER_FIELD_LABELS:
        try:
            webgui.fill_field(label, target_user)
            attempts.append({"label": label, "filled": True})
            print(f"    {label!r}: FILLED")
            break
        except Exception as exc:
            attempts.append({"label": label, "filled": False, "error": str(exc)[:160]})
            print(f"    {label!r}: no")
    report["fill_attempts"] = attempts

    if any(a["filled"] for a in attempts):
        try:
            webgui.execute()
        except Exception as exc:
            print(f"    execute() raised: {exc}")
        title = webgui.title_text()
        report["title_after_execute"] = title
        report["target_user_in_title"] = target_user.upper() in title.upper()
        print(f"\n    title after execute: {title!r}")
        print(f"    names {target_user}: {report['target_user_in_title']}")
        webgui.page.screenshot(path=str(out_dir / "after-execute.png"), full_page=True)
        (out_dir / "after-execute.txt").write_text(webgui.screen_text(), encoding="utf-8")

    return report


if __name__ == "__main__":
    raise SystemExit(main())
