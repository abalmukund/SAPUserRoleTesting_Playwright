"""Capture a logged-in browser session for the tests to reuse.

Run this when your system uses SSO, MFA, or anything else that cannot be
scripted:

    python scripts/save_auth.py

A real browser window opens on the launchpad. Log in by hand -- password, MFA
push, smartcard, whatever your system asks for. As soon as the Fiori shell
appears, the session (cookies + localStorage) is written to
auth/storage_state.json and the tests pick it up automatically.

The file is a live logon. It is gitignored; treat it like a password and
re-run this script when it expires.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from playwright.sync_api import sync_playwright  # noqa: E402

from fiori.config import CONFIG  # noqa: E402
from fiori.sessions import INCOGNITO_LAUNCH_ARGS  # noqa: E402
from fiori.launchpad import SHELL_HEADER  # noqa: E402
from fiori.ui5 import wait_for_ui5  # noqa: E402

# Generous: a human has to get through an MFA prompt in this window.
MANUAL_LOGIN_TIMEOUT = 5 * 60 * 1000


def main() -> int:
    target = CONFIG.storage_state
    target.parent.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False, args=INCOGNITO_LAUNCH_ARGS)
        context = browser.new_context(
            ignore_https_errors=CONFIG.ignore_https_errors,
            viewport={"width": 1680, "height": 1050},
            locale="en-US",
        )
        page = context.new_page()

        print(f"Opening {CONFIG.launchpad_url}")
        page.goto(CONFIG.launchpad_url, wait_until="domcontentloaded")

        print("\n>>> Log in in the browser window. Waiting for the Fiori shell...\n")
        try:
            page.locator(SHELL_HEADER).first.wait_for(
                state="visible", timeout=MANUAL_LOGIN_TIMEOUT
            )
        except Exception as exc:
            print(f"ERROR: the Fiori shell never appeared ({exc}).")
            print(f"Last URL was {page.url}. Nothing was saved.")
            browser.close()
            return 1

        wait_for_ui5(page, timeout=CONFIG.ui5_timeout)
        context.storage_state(path=str(target))
        print(f"Session saved to {target}")
        print("This file is a live logon -- it is gitignored, keep it that way.")

        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
