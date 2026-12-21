"""Driver for SAP GUI for HTML ("Web GUI"), the ITS-rendered Dynpro UI.

SU53 and /IWFND/ERROR_LOG are classic transactions, not Fiori apps, so they are
reached through this rather than through the launchpad.

Two things make Web GUI awkward to automate, and shape everything below:

1. **DOM ids are generated and meaningless** -- `M0:46:::0:28`. They change when
   the screen layout changes, so nothing here selects by id. Fields are found by
   their label, title, or aria-label instead.
2. **It may or may not be in an iframe.** Opened by direct URL it owns the page;
   launched from a launchpad tile it is an `<iframe>` inside the shell. `frame()`
   resolves whichever applies, so callers never care.

If a selector here misses on your system, run `python scripts/probe_webgui.py`.
It dumps the real field inventory of each screen to a JSON file, which is far
faster than guessing.
"""

from __future__ import annotations

import re
import time
from typing import Any

from playwright.sync_api import Frame, Page, TimeoutError as PlaywrightTimeout

from .config import FioriConfig
from .login import login_if_form_present
from .sap_parse import looks_like_start_page, running_transaction

# Any of these means a Dynpro screen has rendered. `ocmd` is the OK-code field;
# the `ur*` classes are SAP's Unified Rendering stylesheet.
SCREEN_READY = "input#ocmd, .urBdyStd, .urLblStd, table.urLayoutTable, #sapwd_main_window_root_"

OKCODE_FIELD = (
    'input#ocmd, input#ToolbarOkCode, input[name="ocmd"], '
    'input[title*="Command field" i], input[title*="transaction code" i]'
)

# SAP status bar -- where "You are not authorized to..." messages land.
STATUS_BAR = "#sbar, .urSbStd, [id^='sbar'], .lsStatusbar"

TITLE_BAR = "#titl, .urTitStd, .lsTitlebar"

# Why open_transaction verifies at all: the Web GUI start page renders the same
# `.urBdyStd` body as a real Dynpro screen, so `wait_for_screen` cannot tell the
# two apart and `open_transaction` returned success for a transaction that never
# opened. The symptom was an empty /IWFND/ERROR_LOG grid reported as "could not
# be read", when the truth was that the diagnostic user may not run it at all.
# The text parsing lives in sap_parse so it can be tested without a system.

# OK codes. More reliable than synthetic function-key presses, which the
# browser may swallow before the GUI sees them.
OKCODE_ENTER = "/00"
OKCODE_EXECUTE = "ONLI"
OKCODE_BACK = "/03"
OKCODE_LOGOFF = "/nex"


class WebGuiError(RuntimeError):
    """Raised when a Web GUI screen cannot be reached or driven."""


class WebGui:
    def __init__(
        self,
        page: Page,
        config: FioriConfig,
        base_url: str = "",
        client: str = "",
        language: str = "",
    ):
        """`base_url`, `client` and `language` override .env per case.

        The input file carries a URL, Client and Language on every row, so the
        diagnostic transactions must run against that row's host and client --
        otherwise SU53 would be read from whichever system .env happens to name.
        """
        self.page = page
        self.config = config
        self.base_url = base_url
        self.client = client
        self.language = language

    def url_for(self, transaction: str) -> str:
        return self.config.webgui_url(
            transaction,
            base_url=self.base_url,
            client=self.client,
            language=self.language,
        )

    # ------------------------------------------------------------------- frame

    def frame(self) -> Frame:
        """The frame the Dynpro screen lives in.

        Resolved on every call rather than cached: the launchpad swaps the app
        iframe out on navigation, and a cached Frame would go stale.
        """
        for frame in self.page.frames:
            url = (frame.url or "").lower()
            if "its/webgui" in url or "/sap/bc/gui/sap/" in url:
                return frame
        return self.page.main_frame

    # -------------------------------------------------------------- navigation

    def open_transaction(
        self,
        transaction: str,
        user: str = "",
        password: str = "",
    ) -> "WebGui":
        """Open `transaction` by direct Web GUI URL, logging in if prompted."""
        url = self.url_for(transaction)
        self.page.goto(
            url, wait_until="domcontentloaded", timeout=self.config.nav_timeout
        )

        if user and password:
            # Only a form login, never a shell check: a Dynpro screen is not a
            # Fiori shell, and with Basic-auth priming no form is shown at all.
            login_if_form_present(
                self.page,
                user,
                password,
                probe_timeout=4_000,
                nav_timeout=self.config.nav_timeout,
            )

        try:
            self.wait_for_screen()
        except PlaywrightTimeout as exc:
            raise WebGuiError(
                f"Transaction {transaction!r} did not render a Dynpro screen.\n"
                f"  URL:    {url}\n"
                f"  Landed: {self.page.url}\n"
                f"  Title:  {self.page.title()!r}\n"
                "Either SAP GUI for HTML is not active on this system (service "
                "/sap/bc/gui/sap/its/webgui must be published in SICF), FIORI_WEBGUI_PATH "
                "is wrong, or this user may not run the transaction. "
                "Run: python scripts/probe_webgui.py"
            ) from exc

        self.verify_transaction(transaction)
        return self

    def running_transaction(self) -> str:
        """The transaction code the GUI says is on screen, or "" if unreadable."""
        return running_transaction(self.screen_text())

    def looks_like_start_page(self) -> bool:
        """True if the Web GUI splash is on screen instead of a transaction."""
        return looks_like_start_page(self.screen_text())

    def verify_transaction(self, transaction: str, timeout: float = 20_000) -> None:
        """Wait for `transaction` to be the one actually on screen.

        Polls rather than sampling once, and that distinction is the whole
        function. The start page is **genuinely on screen while a transaction
        loads**, so a single immediate read sees the splash and concludes the
        transaction was refused -- which is how a working SU53 came to be
        reported as "did not open".

        Deliberately asymmetric once the deadline passes: a *contradiction*
        raises, an unreadable indicator does not. Being strict would fail runs
        on releases with no system-information block; being silent is what let a
        refused transaction be reported as an empty result.
        """
        wanted = transaction.strip().upper()
        deadline = time.monotonic() + max(timeout, 0) / 1000
        text = ""
        mismatch = ""

        while True:
            text = self.screen_text()
            running = running_transaction(text)

            if running == wanted:
                return
            if running:
                mismatch = running

            if time.monotonic() >= deadline:
                break
            self.page.wait_for_timeout(400)

        if mismatch:
            raise WebGuiError(
                f"Asked for transaction {transaction!r} but the GUI reports "
                f"{mismatch!r} on screen, so anything read from it belongs to the "
                "wrong transaction."
            )

        if looks_like_start_page(text):
            raise WebGuiError(
                f"Transaction {transaction!r} did not open -- the SAP GUI for HTML "
                f"start page is still on screen after {timeout / 1000:.0f}s.\n"
                "The usual cause is that this user may not run it. Check the "
                f"diagnostic user's authorizations for {transaction!r} "
                "(SU53 run as that user will show the missing object), or run: "
                "python scripts/probe_webgui.py"
            )

        # Neither confirmed nor contradicted: let the caller judge the screen.

    def switch_transaction(self, transaction: str) -> "WebGui":
        """Jump to another transaction from within an open Web GUI session.

        Uses the `/n` OK code, which ends the current transaction first. Without
        the `/n`, SAP refuses the code while a transaction holds the screen.
        """
        self.enter_okcode(f"/n{transaction}")
        self.wait_for_screen()
        self.verify_transaction(transaction)
        return self

    def open_transaction_via_launchpad(self, transaction: str, tile_title: str, launchpad) -> "WebGui":
        """Fallback path: open a Web GUI tile from the launchpad, then the tcode.

        Used when the direct URL is blocked (common when the webgui service is
        only exposed through a Transaction Launcher tile).
        """
        launchpad.open_tile(tile_title)
        self.wait_for_screen()
        return self.switch_transaction(transaction)

    def wait_for_screen(self, timeout: float | None = None) -> None:
        timeout = timeout or self.config.webgui_timeout
        self.frame().locator(SCREEN_READY).first.wait_for(state="visible", timeout=timeout)
        # Dynpro round-trips post the whole form and repaint; a brief settle
        # avoids reading a half-rendered screen.
        self.page.wait_for_timeout(300)

    def logoff(self) -> None:
        """End the SAP session from inside the GUI."""
        try:
            self.enter_okcode(OKCODE_LOGOFF, wait=False)
            # /nex pops a confirmation on some releases.
            confirm = self.frame().locator(
                'div[title="Yes"], a[title="Yes"], button:has-text("Yes")'
            ).first
            if confirm.count() > 0 and confirm.is_visible():
                confirm.click()
        except Exception:
            # Best effort. The context is torn down after this anyway.
            pass

    # ------------------------------------------------------------- interaction

    def enter_okcode(self, code: str, wait: bool = True) -> None:
        """Type an OK code into the command field and submit it."""
        field = self.frame().locator(OKCODE_FIELD).first
        try:
            field.wait_for(state="visible", timeout=10_000)
        except PlaywrightTimeout as exc:
            raise WebGuiError(
                f"Command (OK-code) field not found, so {code!r} could not be entered. "
                "It may be hidden by the GUI theme -- run scripts/probe_webgui.py to see "
                "what the toolbar actually renders."
            ) from exc
        field.click()
        field.fill(code)
        field.press("Enter")
        if wait:
            self.wait_for_screen()

    def fill_field(self, label: str, value: str, timeout: float = 0) -> None:
        """Fill the input belonging to `label`.

        Tries, in order: accessible label, title attribute, then the first input
        following a matching label element in document order -- which is how
        Dynpro lays out a selection screen.

        `timeout` (ms) retries the whole list until the deadline. Pass it when
        the field belongs to something that has just been opened: `count()` and
        `is_visible()` are instantaneous reads, so on a popup that has not
        painted yet every strategy misses and the call reports the field as
        absent. Default 0 keeps the immediate behaviour for screens already on
        display.
        """
        frame = self.frame()
        pattern = re.compile(re.escape(label), re.IGNORECASE)

        candidates = [
            # 1. Proper accessible label (label[for], aria-label, aria-labelledby).
            frame.get_by_label(pattern),
            # 2. An <input> whose own tooltip is the field name. Common in ITS.
            frame.locator("input").and_(frame.get_by_title(pattern)),
        ]

        # 3. The input following the label element in document order -- how a
        #    Dynpro selection screen is laid out. Matches on the element's own
        #    text node, not its descendants' text, so it anchors to the label
        #    itself rather than to a wrapping table cell or div.
        if '"' not in label:
            candidates.extend(
                [
                    frame.locator(
                        f'xpath=//*[normalize-space(text())="{label}"]/following::input[1]'
                    ),
                    frame.locator(
                        f'xpath=//*[contains(normalize-space(text()), "{label}")]'
                        f"/following::input[1]"
                    ),
                ]
            )

        deadline = time.monotonic() + max(timeout, 0) / 1000
        while True:
            for candidate in candidates:
                try:
                    target = candidate.first
                    if target.count() == 0 or not target.is_visible():
                        continue
                    target.click()
                    target.fill(value)
                    return
                except PlaywrightTimeout:
                    continue
                except Exception:
                    continue

            if time.monotonic() >= deadline:
                break
            self.page.wait_for_timeout(250)

        raise WebGuiError(
            f"No input field found for label {label!r} on the current screen "
            f"(title: {self.title_text()!r}).\n"
            f"Visible fields: {[f['label_guess'] or f['title'] for f in self.field_inventory() if f['visible']][:25]}\n"
            "Run scripts/probe_webgui.py for the full inventory."
        )

    def fill_dynpro_field(self, sid_name: str, value: str, timeout: float = 0) -> None:
        """Fill the input whose SAP GUI field name is `sid_name`, e.g. "IP_USER".

        For the screens where `fill_field` cannot work. The Web GUI renders a
        Dynpro label as

            <span id="M1:46:::4:5-r"><label ct="DTF" lsdata='{..."1":"User Name",
                 ..."SID":"wnd[1]/usr/lblUSER_TEXT"...}'>

        -- the caption lives inside an `lsdata` JSON **attribute**, not in a text
        node. So `get_by_label`, `get_by_title` and the "input following a label
        element" xpath all miss, and a screen full of fields reports every one of
        them as absent. Measured on /IWFND/ERROR_LOG's selection popup: zero of
        41 fields were resolvable by label.

        What IS on every element is the GUI scripting id, and its last segment is
        the ABAP name of the field:

            wnd[1]/usr/ctxtIP_USER   -> IP_USER    (user name)
            wnd[1]/usr/ctxtIP_FDAT   -> IP_FDAT    (date from)

        Those names come from the program's selection screen, so they are stable
        across sessions, themes and releases in a way the `M1:46:::4:31` grid
        coordinates are not -- the coordinates move when a field is added above.

        Matching is on `IP_USER` as a substring of the SID rather than on the
        whole path, because the window index (`wnd[0]` vs `wnd[1]`) differs
        between a popup and a full screen, and the control prefix (`ctxt`, `txt`)
        depends on whether the field has a value help.
        """
        frame = self.frame()
        quoted = sid_name.replace('"', '')
        candidates = [
            frame.locator(f'input[lsdata*="{quoted}"]'),
            # The input may be a child of the element carrying the SID.
            frame.locator(f'[lsdata*="{quoted}"] input'),
            frame.locator(f'[lsdata*="{quoted}"]').locator("xpath=following::input[1]"),
        ]

        deadline = time.monotonic() + max(timeout, 0) / 1000
        while True:
            for candidate in candidates:
                try:
                    target = candidate.first
                    if target.count() == 0 or not target.is_visible():
                        continue
                    target.click()
                    target.fill(value)
                    return
                except PlaywrightTimeout:
                    continue
                except Exception:
                    continue

            if time.monotonic() >= deadline:
                break
            self.page.wait_for_timeout(250)

        raise WebGuiError(
            f"No Dynpro field named {sid_name!r} on the current screen "
            f"(title: {self.title_text()!r}). "
            "Run scripts/probe_gateway_reselect.py for the SIDs actually present."
        )

    def execute(self) -> None:
        """Trigger Execute (F8) -- 'run this selection screen'."""
        if self._click_by_title(r"Execute"):
            self.wait_for_screen()
            return
        # Selection screens accept ONLI as the execute OK code.
        self.enter_okcode(OKCODE_EXECUTE)

    def back(self) -> None:
        if self._click_by_title(r"Back"):
            self.wait_for_screen()
            return
        self.enter_okcode(OKCODE_BACK)

    def _click_by_title(self, title_fragment: str) -> bool:
        """Click a toolbar button by its tooltip, e.g. 'Execute (F8)'."""
        pattern = re.compile(title_fragment, re.IGNORECASE)
        button = self.frame().get_by_title(pattern).first
        try:
            if button.count() > 0 and button.is_visible():
                button.click()
                return True
        except Exception:
            pass
        return False

    # ----------------------------------------------------------------- reading

    def screen_text(self) -> str:
        """Visible text of the whole Dynpro screen."""
        frame = self.frame()
        for selector in ("body", ".urBdyStd", "#BODY"):
            try:
                locator = frame.locator(selector).first
                if locator.count() > 0:
                    return locator.inner_text(timeout=10_000)
            except Exception:
                continue
        return ""

    def status_text(self) -> str:
        """Status-bar message, where SAP puts 'You are not authorized...'."""
        try:
            bar = self.frame().locator(STATUS_BAR).first
            if bar.count() > 0:
                return bar.inner_text(timeout=5_000).strip()
        except Exception:
            pass
        return ""

    def title_text(self) -> str:
        try:
            title = self.frame().locator(TITLE_BAR).first
            if title.count() > 0:
                return title.inner_text(timeout=5_000).strip()
        except Exception:
            pass
        return self.page.title()

    def field_inventory(self) -> list[dict[str, Any]]:
        """Every interactive element on screen, with whatever identifies it.

        This is the probe's payload and the content of the error messages above.
        Given that Dynpro ids are generated, a dump of real labels is the only
        practical way to write a selector for an unfamiliar screen.
        """
        return self.frame().evaluate(
            """() => {
              const labelGuess = (el) => {
                // Dynpro puts the label immediately before the input, often in a
                // sibling table cell. Walk backwards for the nearest real text.
                let node = el;
                for (let hops = 0; hops < 6 && node; hops++) {
                  let sib = node.previousElementSibling;
                  while (sib) {
                    const text = (sib.innerText || '').trim();
                    if (text && text.length < 120) return text;
                    sib = sib.previousElementSibling;
                  }
                  node = node.parentElement;
                }
                return '';
              };
              const nodes = document.querySelectorAll(
                'input, select, textarea, button, a[title], div[title][role], span[title][role]'
              );
              return Array.from(nodes).slice(0, 400).map((el) => ({
                tag: el.tagName.toLowerCase(),
                type: el.getAttribute('type') || '',
                id: el.id || '',
                name: el.getAttribute('name') || '',
                title: el.getAttribute('title') || '',
                aria_label: el.getAttribute('aria-label') || '',
                placeholder: el.getAttribute('placeholder') || '',
                value: (el.value || '').slice(0, 60),
                label_guess: labelGuess(el),
                visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length),
              }));
            }"""
        )
