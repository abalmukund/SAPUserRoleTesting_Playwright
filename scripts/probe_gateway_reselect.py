"""Probe /IWFND/ERROR_LOG's 'Re-Select' selection screen on the live system.

    python scripts/probe_gateway_reselect.py
    python scripts/probe_gateway_reselect.py --headless

The Gateway log is read today by dumping the ALV that the transaction opens
onto and filtering in Python. That makes a *negative* result conditional on the
visible page reaching back past the window start -- a handful of rows in one long
campaign could not be attributed for exactly that reason -- and it makes the
screenshot a wall of other users' entries, which is useless as evidence for one
row.

`Re-Select` is in the toolbar and should reopen the transaction's selection
screen, where a user and a time range can be entered server-side. Nobody has
captured that screen, so this walks to it and dumps what is actually there
rather than letting the implementation guess at field labels.

ONE login, ONE visit, every candidate probed in that visit: a live SAP round
trip is the expensive part, so the cost of asking an extra question here is
nearly zero and the cost of a second trip is not.

Reads the diagnostic user from the environment (FIORI_SUPER_USER /
FIORI_SUPER_PASSWORD via fiori/credentials.py), so no password is passed on the
command line, where a process listing would show it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import sync_playwright

from fiori import credentials as credentials_module
from fiori import gateway_log
from fiori.cases import load_cases
from fiori.config import CONFIG
from fiori.sessions import webgui_session

# What the toolbar entry might be called. Re-Select is what this system shows,
# but the others are the same control on other releases and themes.
RESELECT_TEXTS = (
    "Re-Select",
    "Reselect",
    "Re-select",
    "Select Again",
    "Selection",
    "Change Selection",
)

# Field labels a selection screen might use for the user and the time range.
# Matching SU53's approach: try several spellings, report which one existed.
USER_LABELS = ("User", "User Name", "Benutzer", "Created By", "User ID")
DATE_LABELS = ("Date", "Date of First Error", "From", "Date From", "Created On")
TIME_LABELS = ("Time", "Time of First Error", "Time From")


def dump(webgui, out_dir: Path, name: str) -> dict:
    """Everything worth knowing about the screen as it stands."""
    (out_dir / f"{name}.txt").write_text(webgui.screen_text(), encoding="utf-8")
    try:
        (out_dir / f"{name}.html").write_text(
            webgui.frame().content(), encoding="utf-8"
        )
    except Exception as exc:  # noqa: BLE001 - a dump must not abort the probe
        (out_dir / f"{name}.html").write_text(f"<!-- {exc} -->", encoding="utf-8")
    try:
        webgui.page.screenshot(path=str(out_dir / f"{name}.png"), full_page=True)
    except Exception:
        pass

    inventory = webgui.field_inventory()
    (out_dir / f"{name}-fields.json").write_text(
        json.dumps(inventory, indent=2, default=str), encoding="utf-8"
    )
    labelled = [f for f in inventory if (f.get("label") or "").strip()]
    inputs = [f for f in inventory if (f.get("type") or "") in ("text", "input")]
    return {
        "title": webgui.title_text(),
        "running_transaction": webgui.running_transaction(),
        "status": webgui.status_text()[:300],
        "fields_total": len(inventory),
        "fields_labelled": [
            {"label": f.get("label"), "name": f.get("name"), "type": f.get("type")}
            for f in labelled[:40]
        ],
        "input_fields": [
            {"label": f.get("label"), "name": f.get("name")} for f in inputs[:40]
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    config = CONFIG
    cases = load_cases(config.input_file)
    case = cases[0]
    credentials = credentials_module.resolve(config, cases)
    super_user = credentials.super_user_for(case)
    super_password = credentials.super_password_for(case)
    if not (super_user and super_password):
        print("ABORT: no diagnostic user resolved; set FIORI_SUPER_USER / "
              "FIORI_SUPER_PASSWORD in .env")
        return 2

    out_dir = Path(args.out) if args.out else config.evidence_dir / "gateway-reselect-probe"
    out_dir.mkdir(parents=True, exist_ok=True)

    target_user = case.user
    print(f"diagnostic user : {super_user}   (password not shown)")
    print(f"target user     : {target_user}")
    print(f"system          : {case.base_url}  client={case.client}")
    print(f"dump            : {out_dir}\n")

    report: dict = {"target_user": target_user, "transaction": gateway_log.TRANSACTION}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=args.headless,
            args=["--incognito"],
            slow_mo=0 if args.headless else 150,
        )
        try:
            with webgui_session(
                browser,
                config,
                super_user,
                super_password,
                transaction=gateway_log.TRANSACTION,
                base_url=case.base_url,
                client=case.client,
                language=case.language,
            ) as session:
                webgui = session.webgui

                print("--- on arrival")
                report["on_arrival"] = dump(webgui, out_dir, "01-on-arrival")
                for key in ("title", "running_transaction", "fields_total"):
                    print(f"    {key}: {report['on_arrival'][key]!r}")

                # Which toolbar entry exists, and is it clickable?
                frame = webgui.frame()
                print("\n--- Re-Select candidates")
                found = []
                for text in RESELECT_TEXTS:
                    locator = frame.get_by_text(text, exact=True)
                    count = locator.count()
                    entry: dict = {"text": text, "count": count, "matches": []}
                    for index in range(min(count, 3)):
                        item = locator.nth(index)
                        try:
                            entry["matches"].append({
                                "visible": item.is_visible(),
                                "enabled": item.is_enabled(),
                                "tag": item.evaluate("el => el.tagName"),
                                "class": item.evaluate("el => el.className"),
                                "title": item.evaluate("el => el.getAttribute('title')"),
                                "id": item.evaluate("el => el.id"),
                            })
                        except Exception as exc:  # noqa: BLE001
                            entry["matches"].append({"error": str(exc)[:200]})
                    found.append(entry)
                    print(f"    {text!r}: count={count}")
                    for match in entry["matches"]:
                        print(f"        {match}")
                report["reselect_candidates"] = found

                # Click the first visible one and dump what appears.
                clicked = ""
                for entry in found:
                    if any(m.get("visible") for m in entry["matches"]):
                        try:
                            frame.get_by_text(entry["text"], exact=True).first.click()
                            webgui.wait_for_screen()
                            clicked = entry["text"]
                            break
                        except Exception as exc:  # noqa: BLE001
                            entry["click_error"] = str(exc)[:200]
                report["clicked"] = clicked
                print(f"\n--- clicked {clicked!r}")

                if clicked:
                    report["after_reselect"] = dump(webgui, out_dir, "02-after-reselect")
                    print(f"    title        : {report['after_reselect']['title']!r}")
                    print(f"    transaction  : {report['after_reselect']['running_transaction']!r}")
                    print(f"    fields       : {report['after_reselect']['fields_total']}")
                    print("    labelled fields:")
                    for field in report["after_reselect"]["fields_labelled"]:
                        print(f"        {field}")

                    # Can the user field actually be filled? This is the question
                    # the implementation hinges on, and it is free to ask now.
                    print("\n--- filling the user field")
                    fills = []
                    for label in USER_LABELS:
                        try:
                            webgui.fill_field(label, target_user, timeout=4_000)
                            fills.append({"label": label, "filled": True})
                            print(f"    {label!r}: FILLED")
                            break
                        except Exception as exc:  # noqa: BLE001
                            fills.append({"label": label, "error": str(exc)[:120]})
                            print(f"    {label!r}: {str(exc)[:100]}")
                    report["user_field"] = fills
                    report["after_fill"] = dump(webgui, out_dir, "03-after-fill")

                    # And what the date/time fields are called, without filling
                    # them -- the labels are what the implementation needs.
                    labels_present = {
                        f["label"] for f in report["after_reselect"]["fields_labelled"]
                        if f.get("label")
                    }
                    report["date_labels_present"] = sorted(
                        set(DATE_LABELS) & labels_present
                    )
                    report["time_labels_present"] = sorted(
                        set(TIME_LABELS) & labels_present
                    )
                    print(f"\n    date labels present: {report['date_labels_present']}")
                    print(f"    time labels present: {report['time_labels_present']}")
        finally:
            browser.close()

    (out_dir / "probe-gateway-reselect.json").write_text(
        json.dumps(report, indent=2, default=str), encoding="utf-8"
    )
    print(f"\nwrote {out_dir / 'probe-gateway-reselect.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
