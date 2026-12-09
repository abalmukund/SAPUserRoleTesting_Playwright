"""Find out how SU53 and /IWFND/ERROR_LOG actually render on your system.

Dynpro DOM ids are generated, so the only practical way to write selectors for
an unfamiliar screen is to look at what it really contains. This logs in as the
super user, opens each transaction, and dumps:

    evidence/probe-<timestamp>/
        summary.json              what worked, what did not
        SU53-fields.json          every input/button, with labels and titles
        SU53-screen.txt           the screen text
        SU53.png
        IWFND_ERROR_LOG-*.{json,txt,png}

Run it before the first real run:

    python scripts/probe_webgui.py                 # headed, watch it work
    python scripts/probe_webgui.py --headless
    python scripts/probe_webgui.py --tile "Transaction Launcher"

The `--tile` form tests the fallback path, for systems where the direct
/sap/bc/gui/sap/its/webgui URL is not published and transactions are only
reachable through a launchpad tile.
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
from fiori.launchpad import Launchpad  # noqa: E402
from fiori.sap_parse import find_datetimes  # noqa: E402
from fiori.webgui import WebGui, WebGuiError  # noqa: E402
from fiori.whoami import prime_session  # noqa: E402

TRANSACTIONS = ("SU53", "/IWFND/ERROR_LOG")


def _connection_details():
    """Where to probe, and as whom.

    Prefers the input file: it already carries the URL, client, language and
    super-user credentials for every row, so the probe works with no .env setup
    at all. Falls back to .env for a system that is not in the input file.
    """
    if CONFIG.has_input:
        try:
            first = load_cases(CONFIG.input_file)[0]
        except (ValueError, FileNotFoundError, IndexError) as exc:
            print(f"Could not read {CONFIG.input_file}: {exc}")
        else:
            return {
                "source": f"{CONFIG.input_file.name} row {first.row_number} "
                          f"({first.test_id})",
                "base_url": first.base_url,
                "launchpad_url": first.launchpad_url,
                "client": first.client,
                "language": first.language,
                "user": first.super_user,
                "password": first.super_password,
            }

    return {
        "source": ".env",
        "base_url": CONFIG.base_url,
        "launchpad_url": "",
        "client": CONFIG.sap_client,
        "language": CONFIG.sap_language,
        "user": CONFIG.super_user,
        "password": CONFIG.super_password,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headless", action="store_true", help="run without a visible browser")
    parser.add_argument(
        "--tile",
        default="",
        help="launchpad tile that opens SAP GUI for HTML, to test the fallback path",
    )
    parser.add_argument(
        "--transaction",
        action="append",
        default=[],
        help="probe only this transaction (repeatable). Defaults to SU53 and the Gateway log.",
    )
    args = parser.parse_args()

    connection = _connection_details()
    if not connection["base_url"]:
        print(
            "ERROR: no system to probe. Provide Input/UserRole_Input.csv, "
            "or set FIORI_BASE_URL in .env."
        )
        return 2
    if not (connection["user"] and connection["password"]):
        print(
            "ERROR: no super-user credentials. Set FIORI_SUPER_USER and "
            "FIORI_SUPER_PASSWORD in .env (or keep SuperUserID / "
            "SuperUserPassword columns in the input sheet, which still win "
            "where they have a value)."
        )
        return 2

    print(f"Connection details from: {connection['source']}")

    transactions = args.transaction or list(TRANSACTIONS)
    out_dir = CONFIG.evidence_dir / f"probe-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)

    local_now = datetime.now().astimezone()
    summary = {
        "probed_at_local": local_now.isoformat(timespec="seconds"),
        "connection_source": connection["source"],
        "base_url": connection["base_url"],
        "webgui_path": CONFIG.webgui_path,
        "super_user": connection["user"],
        "sap_language": connection["language"] or CONFIG.sap_language,
        "sap_client": connection["client"] or "(default)",
        "direct_url_works": None,
        "tile_fallback_works": None,
        "transactions": {},
        "timestamps_seen": [],
    }

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=args.headless, args=INCOGNITO_LAUNCH_ARGS)
        context = browser.new_context(
            ignore_https_errors=CONFIG.ignore_https_errors,
            viewport={"width": 1680, "height": 1050},
            locale="en-US",
            # Without these the probe gets SSO'd as the machine's Windows
            # account and dumps the wrong user's screens. See fiori/whoami.py.
            http_credentials={
                "username": connection["user"],
                "password": connection["password"],
                "origin": connection["base_url"],
            },
        )
        page = context.new_page()
        page.set_default_timeout(30_000)

        # Must precede the first navigation -- see fiori/whoami.py.
        primed = prime_session(
            page, connection["base_url"], connection["client"], connection["language"]
        )
        summary["authenticated_as"] = primed.id if primed else None
        print(f"Authenticated as: {primed.id if primed else 'UNKNOWN'}")
        if primed and primed.id.upper() != connection["user"].upper():
            print(
                f"    WARNING: expected {connection['user']}. The dump below describes "
                "the wrong user's screens."
            )

        webgui = WebGui(
            page,
            CONFIG,
            base_url=connection["base_url"],
            client=connection["client"],
            language=connection["language"],
        )

        # --- does the direct Web GUI URL work at all? ------------------------
        first = transactions[0]
        print(f"\n=== Direct URL: {webgui.url_for(first)}")
        try:
            webgui.open_transaction(
                first, user=connection["user"], password=connection["password"]
            )
            summary["direct_url_works"] = True
            print("    OK -- direct URL works. Use this path.")
        except WebGuiError as exc:
            summary["direct_url_works"] = False
            summary["direct_url_error"] = str(exc)
            print(f"    FAILED: {exc}")

            if not args.tile:
                print(
                    "\nThe direct URL did not work and no --tile was given, so there is "
                    "nothing left to try.\nFind the launchpad tile that opens SAP GUI for "
                    'HTML and re-run with --tile "<tile title>".'
                )
                _finish(summary, out_dir, browser)
                return 1

            print(f"\n=== Fallback: launchpad tile {args.tile!r}")
            try:
                launchpad = Launchpad(page, CONFIG).open(
                    user=connection["user"],
                    password=connection["password"],
                    url=connection.get("launchpad_url") or None,
                )
                webgui.open_transaction_via_launchpad(first, args.tile, launchpad)
                summary["tile_fallback_works"] = True
                print("    OK -- tile fallback works.")
            except Exception as tile_exc:
                summary["tile_fallback_works"] = False
                summary["tile_fallback_error"] = str(tile_exc)
                print(f"    FAILED: {tile_exc}")
                _finish(summary, out_dir, browser)
                return 1

        # --- dump each transaction ------------------------------------------
        for index, transaction in enumerate(transactions):
            safe = transaction.strip("/").replace("/", "_")
            print(f"\n=== {transaction}")
            entry: dict = {"opened": False}
            try:
                if index > 0:
                    webgui.switch_transaction(transaction)
                else:
                    webgui.wait_for_screen()
                entry["opened"] = True
            except Exception as exc:
                entry["error"] = str(exc)
                print(f"    could not open: {exc}")
                summary["transactions"][transaction] = entry
                continue

            screen_text = webgui.screen_text()
            fields = webgui.field_inventory()
            entry["title"] = webgui.title_text()
            entry["status_bar"] = webgui.status_text()
            entry["field_count"] = len(fields)
            entry["visible_labels"] = [
                field["label_guess"] or field["title"] or field["aria_label"]
                for field in fields
                if field["visible"] and (field["label_guess"] or field["title"] or field["aria_label"])
            ][:60]

            (out_dir / f"{safe}-fields.json").write_text(
                json.dumps(fields, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            (out_dir / f"{safe}-screen.txt").write_text(screen_text, encoding="utf-8")
            page.screenshot(path=str(out_dir / f"{safe}.png"), full_page=True)

            stamps = find_datetimes(screen_text)
            entry["timestamps_on_screen"] = [s.isoformat(timespec="seconds") for s in stamps]
            summary["timestamps_seen"].extend(entry["timestamps_on_screen"])

            print(f"    title:        {entry['title']!r}")
            print(f"    status bar:   {entry['status_bar']!r}")
            print(f"    fields found: {entry['field_count']}")
            print(f"    labels:       {entry['visible_labels'][:15]}")

            summary["transactions"][transaction] = entry

        webgui.logoff()
        _finish(summary, out_dir, browser)

    _print_offset_hint(summary, local_now)
    print(f"\nFull dump: {out_dir}")
    return 0


def _finish(summary: dict, out_dir: Path, browser) -> None:
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, default=str, ensure_ascii=False), encoding="utf-8"
    )
    browser.close()


def _print_offset_hint(summary: dict, local_now: datetime) -> None:
    """Help the user derive FIORI_SYSTEM_TZ_OFFSET_MINUTES.

    There is no reliable screen-scrape for "the SAP system clock", so this works
    backwards from the newest timestamp the probe happened to see. Gateway log
    entries are usually recent enough to make the offset obvious.
    """
    print("\n=== Clock offset")
    print(f"    This machine's local time: {local_now.strftime('%Y-%m-%d %H:%M:%S %z')}")

    stamps = sorted(set(summary["timestamps_seen"]))
    if not stamps:
        print(
            "    No timestamps appeared on the probed screens, so the offset cannot be\n"
            "    inferred yet. Leave FIORI_SYSTEM_TZ_OFFSET_MINUTES at 0 and run the suite\n"
            "    with FIORI_ASSERT_SU53_TIMESTAMP=false once; the manifests will record the\n"
            "    SU53 timestamps and the measured window side by side.\n"
            "    Transaction STZAC also shows the system time zone directly."
        )
        return

    newest = stamps[-1]
    print(f"    Newest timestamp on those screens: {newest}")
    print(
        "    If that entry was written just now, the offset in minutes is\n"
        "    (that time - the local time above). Put it in FIORI_SYSTEM_TZ_OFFSET_MINUTES.\n"
        "    If it is an old log entry, ignore it and use transaction STZAC instead."
    )


if __name__ == "__main__":
    raise SystemExit(main())
