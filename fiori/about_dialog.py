"""Reads the shell's About dialog to confirm *which app* actually opened.

The gap this closes. The suite opens apps by name -- `SearchAppName` from the
input file -- but the input also declares a `Fiori App ID`, and until now
nothing connected the two. `app_id` was carried into the report column, the
evidence folder name and an assertion message, and never checked against
anything. A name that resolved to a different app than the ID denotes would have
been tested silently and reported under an ID nobody verified.

The shell answers the question itself: user menu -> About opens a popup naming
the running app. Which field carries the id depends on the *app type*, not just
the release, and the two cases were both measured on this system:

    field                   native Fiori (F3697)      classic transaction (KSPI)
    Title                   Manage Direct Activ...    Run Plan Price Calcula...
    ID                      F3697                     -- not shown --
    Technical Component ID  fin.co.directactivi...    KSPI
    Framework ID            UI5                       GUI

So `ID` holds the Fiori app id and `Technical Component ID` holds the
transaction code -- which is exactly the pair of forms the input file's column
holds, F-numbers on some rows and t-codes on others. A declared id matching
*either* reading confirms the app; checking only the first would reject every
correctly-declared row of one of the two kinds.

Two independent readings are taken, and that is deliberate:

* **The dialog**, because it is what a human would open to check by hand, so the
  evidence is reproducible by the person reading the report. It is also the only
  source that covers both app types.
* **The UI5 AppLifeCycle API** (`sap.app.id` from the running component's
  manifest), because it does not depend on the dialog's DOM, its translations,
  or its line order. It covers native Fiori apps only: a classic transaction
  launched through the shell reports `applicationType: "TR"` with no component
  and no manifest at all.

Disagreement between them is itself reportable: it means the reading is not
trustworthy and the comparison should not be asserted on.

Parsing is pure text work, split out into `parse_about_text` and
`app_id_candidates` so it is testable without a SAP system --
see tests/test_about_dialog.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

# The user-actions ("Me Area") button. Same candidate list the logout path uses.
USER_MENU_BUTTON = (
    "#userActionsMenuHeaderButton",
    '[id$="userActionsMenuHeaderButton"]',
    "#shell-header [aria-label*='user' i]",
    ".sapUshellShellHeadAction",
)

# The About entry inside that menu.
#
# The id is generated -- on this release it came out as `__list9-4-aboutBtn`,
# where `__list9` is a UI5 run-time counter that changes between page loads.
# So the stable selectors are the `-aboutBtn` suffix and the visible text; the
# fully-qualified ids are kept first for releases that do assign them.
ABOUT_ITEM = (
    "#userActionsMenuHeaderButton-about",
    '[id$="-aboutBtn"]',
    '[id$="-about"]',
    "li:has-text('About')",
    ".sapMSLIItem:has-text('About')",
)

# Measured: `aboutDialogFragment--aboutDialog`.
#
# A tuple, tried in order, rather than one comma-separated selector: Playwright
# resolves a comma list in *DOM* order, so `.first` on it would return whatever
# dialog happens to sit earliest in the document -- not the About dialog. The
# generic classes are a fallback for other releases, and must only be reached
# when the specific id is absent.
ABOUT_DIALOG = (
    "#aboutDialogFragment--aboutDialog",
    "[id$='--aboutDialog']",
    ".sapMDialog",
    ".sapMMessageDialog",
)

# Buttons that close it: "Close" on this release, "OK" on others.
CLOSE_BUTTON = (
    "[id$='--aboutDialog'] button:has-text('Close')",
    "[id$='--aboutDialog'] button:has-text('OK')",
    ".sapMDialog button:has-text('Close')",
    ".sapMDialog button:has-text('OK')",
)

# Labels in the dialog whose value can be the app's identifier, best first.
#
# Order is measured, not guessed. On this release (S/4HANA 2023, UI5 1.120) the
# dialog's Application section reads:
#
#     Title                   Manage Direct Activity Allocation
#     ID                      F3697
#     Version                 12.0.4
#     Component               CO-FIO-CCA-TRA
#     Technical Component ID  fin.co.directactivityallocation.manage
#
# So `ID` is the Fiori app id -- the thing the input file's column holds -- and
# `Technical Component ID` is the UI5 component namespace. `ID` therefore comes
# first; the rest are fallbacks for releases or app types that omit it.
ID_LABELS = (
    "id",
    "application id",
    "app id",
    "technical component id",
    "technical name",
)


@dataclass
class AboutInfo:
    """What the About dialog and the UI5 API said about the running app."""

    dialog_opened: bool = False
    raw_text: str = ""
    fields: dict[str, str] = field(default_factory=dict)
    # Values from the dialog that could be the app's id, best guess first.
    candidates: list[str] = field(default_factory=list)
    # Independent reading from sap.ushell AppLifeCycle -> manifest "sap.app".
    manifest_id: str = ""
    manifest_title: str = ""
    application_type: str = ""
    technical_parameters: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def observed_id(self) -> str:
        """The single best reading of the running app's id, or ""."""
        if self.candidates:
            return self.candidates[0]
        return self.manifest_id

    @property
    def is_readable(self) -> bool:
        """Whether anything was read that a declared id could be checked against.

        False means the check did not run -- which must never be reported as a
        match. An unread dialog and a confirmed app are not the same finding.
        """
        return bool(self.observed_id)

    @property
    def all_readings(self) -> list[str]:
        """Every id-shaped value read, dialog first, API last."""
        readings = list(self.candidates)
        if self.manifest_id and self.manifest_id not in readings:
            readings.append(self.manifest_id)
        return readings

    def matching_reading(self, declared: str) -> str:
        """The reading that confirms `declared`, or "" if none does.

        Checks every reading, not just the best one. The input file's `Fiori App
        ID` column is heterogeneous -- F-numbers on native Fiori rows, classic
        transaction codes on GUI rows -- and the dialog puts those in different
        fields: a UI5 app shows the F-number under `ID` and a GUI app shows the
        transaction code under `Technical Component ID`. Comparing against only
        the first reading would fail every correctly-declared row of one kind.
        """
        for reading in self.all_readings:
            if id_matches(declared, reading):
                return reading
        return ""

    def confirms(self, declared: str) -> bool:
        return bool(self.matching_reading(declared))

    def describe(self, declared: str) -> str:
        """One line for the run log: what was declared, what was found."""
        if not self.dialog_opened:
            return f"About dialog did not open, so {declared or '(no App ID)'} is unverified"
        if not declared:
            return f"no Fiori App ID declared; About reports {self.observed_id!r}"
        if not self.is_readable:
            return f"About opened but named no app id, so {declared} is unverified"
        matched = self.matching_reading(declared)
        if matched:
            return f"App ID {declared} confirmed by About ({matched!r})"
        return (
            f"App ID MISMATCH: input declares {declared!r}, About reports "
            f"{self.all_readings}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "dialog_opened": self.dialog_opened,
            "observed_id": self.observed_id,
            "candidates": self.candidates,
            "manifest_id": self.manifest_id,
            "manifest_title": self.manifest_title,
            "application_type": self.application_type,
            "technical_parameters": self.technical_parameters,
            "fields": self.fields,
            "warnings": self.warnings,
            # Last, and truncated: useful for a human checking a disagreement,
            # but it is the bulkiest thing in the manifest.
            "raw_text": self.raw_text[:4000],
        }


# ------------------------------------------------------------------ pure parsing


def parse_about_text(text: str) -> dict[str, str]:
    """Label -> value pairs from the About dialog's visible text.

    UI5 renders the dialog's form as a label line followed by its value, so
    pairs are read that way rather than by splitting on a separator: the values
    themselves contain colons (version strings, user agents).

    A value runs to the next known label, not just one line. `Product Version`
    is a list of a dozen software components on one field, and taking a single
    line would silently truncate it -- the dialog is captured as evidence, so a
    field that reads as complete but is not would be worse than an obvious gap.

    A label immediately followed by another label has no value and is recorded
    as empty rather than stealing the next one's. The dialog's section headings
    ("Application", "System", "Environment") are exactly that shape.
    """
    lines = [line.strip() for line in text.splitlines()]
    lines = [line for line in lines if line]

    def is_label(candidate: str) -> bool:
        return candidate.rstrip(":").strip().lower() in _KNOWN_LABELS

    fields: dict[str, str] = {}
    for index, line in enumerate(lines):
        if not is_label(line):
            continue
        key = line.rstrip(":").strip().lower()
        value_lines: list[str] = []
        for following in lines[index + 1 :]:
            if is_label(following):
                break
            value_lines.append(following)
        fields.setdefault(key, "\n".join(value_lines))
    return fields


def app_id_candidates(fields: dict[str, str]) -> list[str]:
    """Values that could be the running app's id, most likely first.

    Follows ID_LABELS order rather than the dialog's own, so a release showing
    both `ID` and `Technical Component ID` yields the more specific one first.
    """
    found: list[str] = []
    for label in ID_LABELS:
        value = (fields.get(label) or "").strip()
        if value and value not in found:
            found.append(value)
    return found


# The three outcomes of the identity check. Deliberately not the result sheet's
# Passed/Failed/Not Executed: that vocabulary belongs to the report, and the
# caller maps onto it. Keeping them separate is what lets this module be read
# and tested without knowing anything about a CSV layout.
CONFIRMED = "confirmed"
MISMATCH = "mismatch"
UNVERIFIED = "unverified"


class AppIdMismatch(UserWarning):
    """Raised as a warning when the app that opened is not the declared one.

    A warning rather than an assertion, because an App ID mismatch is a defect
    in the *input row*, not in the user's authorizations -- and the matrix it
    was measured against has 135 app names that are a prefix of another app's
    name, so failing on it would bury the authorization findings the run exists
    to produce. pytest collects these into its warnings summary, which is the
    notification without the stoppage.
    """


def identity_state(
    declared: str,
    about: "AboutInfo | None",
    reached_app: bool,
) -> str:
    """Whether the app that opened is the one `declared` names.

    The single source for both the `Fiori_App_ID_executed` column and the pytest
    assertion, so the sheet and the verdict cannot disagree about whether a row
    tested the right app.

    `UNVERIFIED` -- not `MISMATCH` -- for every situation that merely fails to
    confirm, and that distinction is the whole point of the function:

      * `about` is None -- the reader never ran (FIORI_READ_ABOUT=false)
      * `reached_app` is False -- nothing opened, so there is nothing to identify
      * `declared` is empty -- nothing to compare against
      * the dialog named no id -- the check could not run

    Reporting any of those as a failure would send someone looking for a role
    problem that does not exist. Only a reading that names a *different* app is
    a defect -- and it is a defect in the input row, not in the user's roles.

    This reports what is *true*, with no switch to soften it. Whether a mismatch
    also fails the case is a separate decision made by the caller
    (FIORI_ASSERT_APP_ID): suppressing the state itself would leave the report
    unable to tell "wrong app" from "could not check", which is exactly the
    distinction the `Fiori_App_ID_executed` column exists to carry.
    """
    if about is None or not reached_app:
        return UNVERIFIED
    if not declared or not about.is_readable:
        return UNVERIFIED
    if about.confirms(declared):
        return CONFIRMED
    return MISMATCH


def identity_failed(
    declared: str,
    about: "AboutInfo | None",
    reached_app: bool,
) -> bool:
    """Shorthand for `identity_state(...) == MISMATCH`."""
    return identity_state(declared, about, reached_app) == MISMATCH


def id_matches(declared: str, observed: str) -> bool:
    """Whether `observed` confirms the declared `Fiori App ID`.

    Not equality, because the two are not always written the same way and the
    input file's column is heterogeneous by design -- on the system this was
    built against it holds Fiori app ids (F2680, W0165) on some rows and classic
    transaction codes (KSPI, CO88) on others.

    Accepted as a match:

      * the same token, ignoring case and surrounding punctuation
      * the declared id appearing as a whole token inside the observed value,
        which covers ids rendered with a prefix or a version suffix

    Deliberately NOT accepted: a bare substring hit. `F268` inside `F2680` is a
    different app, and a check that cannot tell them apart is worse than no
    check, because it reports confidence it does not have.
    """
    wanted = declared.strip().strip(".:").upper()
    seen = observed.strip().upper()
    if not wanted or not seen:
        return False
    if wanted == seen:
        return True
    return bool(re.search(rf"(?<![A-Z0-9_]){re.escape(wanted)}(?![A-Z0-9_])", seen))


# Every label worth pairing. Kept much wider than ID_LABELS so the whole dialog
# is captured as evidence, not just the field being asserted on: when a mismatch
# is reported, the next question is always "well, what *did* it say?"
#
# The first block is measured off this release's dialog; the rest are labels
# other releases use for the same information. An unlisted label is not an
# error -- it just gets absorbed into the preceding field's value, which is
# visible in the captured text rather than silently dropped.
_KNOWN_LABELS = {
    label
    for label in (
        *ID_LABELS,
        # S/4HANA 2023 / UI5 1.120, in the order the dialog renders them.
        "about",
        "application",
        "title",
        "version",
        "component",
        "framework id",
        "framework version",
        "system",
        "product version",
        "environment",
        "device type",
        "theme",
        "optimized for touch input",
        "touch input supported",
        "user agent",
        # Seen on other releases.
        "ach",
        "application component",
        "application version",
        "client",
        "launchpad version",
        "sapui5 version",
        "ui5 version",
        "server",
        "support component",
        "technical information",
        "user",
        "username",
    )
}


# --------------------------------------------------------------------- driving


# Modals that sit over the shell and swallow the click on the user-actions
# menu. Restricted to visible ones: UI5 leaves closed dialogs in the DOM.
BLOCKING_DIALOG = (
    ".sapMDialog:visible, .sapMMessageDialog:visible, "
    ".sapMMessageBox:visible, .sapMPopover:visible"
)
# Buttons that close one, tried in order. Escape is the fallback; some dialogs
# ignore it.
#
# A TUPLE, not a comma-joined CSS string: `_click_first` iterates its argument,
# so a string would be walked character by character and the first "selector" it
# tried would be ".". Unlike BLOCKING_DIALOG, which goes straight to
# page.locator() and so is correctly one comma-separated string.
DIALOG_DISMISS_BUTTON = (
    ".sapMDialog:visible button:has-text('OK')",
    ".sapMMessageBox:visible button:has-text('OK')",
    ".sapMDialog:visible button:has-text('Close')",
    ".sapMDialog:visible button:has-text('Cancel')",
    ".sapMDialog:visible .sapMDialogCloseButton",
)


def dismiss_blocking_dialog(page: Page, attempts: int = 3) -> list[str]:
    """Clear modals sitting over the shell. Returns what it dismissed.

    Rule 4 says an app that opened must have its App ID checked, and a pop-up
    over the shell is a known reason the check cannot run: the About dialog is
    reached through the user-actions menu, and a modal swallows that click. With
    no dismissal the row reports `Failed` for an obstruction that one Escape
    would have cleared.

    **This cannot discard an authorization finding.** The app's `error_texts`
    and its screenshot are captured during the app phase, before the SU53 window
    closes and long before About is read -- so anything a dialog was reporting is
    already recorded. Dismissing it here only clears the path to the user menu.

    Returns the text of each dialog it closed so the caller can record it; a
    reader then knows a dialog was in the way rather than wondering why the
    screenshot looks different from the app screenshot.

    Never raises: this runs before an evidence read that is itself best-effort.
    """
    dismissed: list[str] = []
    for _ in range(attempts):
        dialog = page.locator(BLOCKING_DIALOG).first
        try:
            if not dialog.is_visible():
                break
            label = " ".join((dialog.inner_text(timeout=1_000) or "").split())
        except Exception:  # noqa: BLE001 - nothing here is worth losing About for
            break

        dismissed.append(label[:160] or "(a dialog with no readable text)")
        # 500ms per candidate, not the usual seconds: the dialog is ALREADY
        # visible, so its buttons are rendered -- there is nothing to wait for.
        # At 2s across five candidates and three attempts an immovable modal
        # cost 30s a row, which over the ~1,200 rows that reach this path is
        # hours of a campaign spent waiting for buttons that are not there.
        if not _click_first(page, DIALOG_DISMISS_BUTTON, timeout=500):
            try:
                page.keyboard.press("Escape")
            except Exception:  # noqa: BLE001
                break
        try:
            page.wait_for_timeout(300)
        except Exception:  # noqa: BLE001
            break
    return dismissed


def read_about(
    page: Page,
    timeout: float = 15_000,
    on_open: Callable[[], Any] | None = None,
) -> AboutInfo:
    """Open the shell's About dialog, read it, and close it again.

    `on_open` is called once while the dialog is on screen, for a screenshot --
    the text in the manifest is what gets asserted on, but a picture of the
    dialog is what convinces a reader that the app under test was the right one.

    Never raises. A dialog that will not open is a gap in the evidence, not a
    reason to lose a case that has already produced real authorization
    findings -- the caller reports it as unverified.

    Closing it again is not optional: the next thing the flow does is sign out
    through the same user menu, and a modal dialog left on screen blocks it.
    """
    info = AboutInfo()

    # A modal over the shell swallows the click on the user menu, which used to
    # report the App ID as unverified for a reason that had nothing to do with
    # the app's identity. See `dismiss_blocking_dialog` for why this cannot lose
    # a finding.
    for closed in dismiss_blocking_dialog(page):
        info.warnings.append(
            f"Dismissed a dialog blocking the user-actions menu: {closed}"
        )

    if not _click_first(page, USER_MENU_BUTTON, timeout=5_000):
        info.warnings.append(
            "Could not open the shell's user-actions menu, so About was never "
            "reached. If a dialog was dismissed above, another may have replaced "
            "it; if not, the shell header itself may be gone."
        )
        return info

    if not _click_first(page, ABOUT_ITEM, timeout=5_000):
        info.warnings.append(
            "The user-actions menu opened but had no About entry matching "
            f"{ABOUT_ITEM}."
        )
        page.keyboard.press("Escape")
        return info

    # Wait, rather than sampling: the dialog is built from a fragment that loads
    # on first use, so an immediate read lands before it has rendered. This is
    # the same mistake that made the SU53 toolbar look absent.
    dialog = _wait_for_about(page, timeout)
    if dialog is None:
        info.warnings.append(
            f"No About dialog became visible within {timeout:.0f}ms "
            f"(tried {ABOUT_DIALOG})."
        )
        page.keyboard.press("Escape")
        return info
    try:
        info.raw_text = dialog.inner_text(timeout=timeout)
        info.dialog_opened = True
    except (PlaywrightTimeout, AssertionError) as exc:
        info.warnings.append(f"About dialog never became readable: {exc}"[:300])
        page.keyboard.press("Escape")
        return info

    info.fields = parse_about_text(info.raw_text)
    info.candidates = app_id_candidates(info.fields)

    if on_open is not None:
        try:
            on_open()
        except Exception as exc:  # a failed screenshot must not lose the reading
            info.warnings.append(f"Could not capture the About dialog: {exc}"[:200])

    _close_about(page, dialog)
    _read_applifecycle(page, info)
    return info


def _wait_for_about(page: Page, timeout: float):
    """The About dialog once it is visible, or None.

    The first selector gets the full timeout and the fallbacks a short one: the
    specific id is what this release uses, and spending the whole budget again
    on each generic fallback would turn one missing dialog into a four-minute
    stall per case.
    """
    for index, selector in enumerate(ABOUT_DIALOG):
        locator = page.locator(selector).first
        try:
            locator.wait_for(state="visible", timeout=timeout if index == 0 else 2_000)
            return locator
        except (PlaywrightTimeout, AssertionError):
            continue
    return None


def _close_about(page: Page, dialog) -> None:
    """Dismiss the dialog, by button if there is one and by Escape otherwise.

    Confirms it against the locator that was actually read, not against the
    selector list: waiting for "hidden" on a selector that never matched
    anything succeeds instantly -- detached counts as hidden -- so a dialog
    still sitting on screen would be reported as closed.
    """
    if not _click_first(page, CLOSE_BUTTON, timeout=3_000):
        page.keyboard.press("Escape")
    try:
        dialog.wait_for(state="hidden", timeout=5_000)
    except (PlaywrightTimeout, AssertionError):
        # Try harder: a modal left on screen blocks the sign-out that follows,
        # and a failed logout leaks the test user's session into the next case.
        page.keyboard.press("Escape")


def _read_applifecycle(page: Page, info: AboutInfo) -> None:
    """Ask UI5 which app is running, as a reading independent of the dialog.

    Only meaningful for UI5 apps. Classic transactions launched through the
    shell report `applicationType: "TR"` with no component and no manifest, so
    this returns nothing for them -- which is exactly why the dialog, and not
    this, is the primary source.
    """
    try:
        state = page.evaluate(
            """async () => {
                 try {
                   if (!window.sap || !sap.ushell || !sap.ushell.Container) return {};
                   const svc = await sap.ushell.Container.getServiceAsync('AppLifeCycle');
                   const app = svc.getCurrentApplication();
                   if (!app) return {};
                   const out = {applicationType: app.applicationType || ''};
                   const ci = app.componentInstance;
                   if (ci && ci.getManifest) {
                     const sapApp = (ci.getManifest() || {})['sap.app'] || {};
                     out.manifestId = sapApp.id || '';
                     out.manifestTitle = sapApp.title || '';
                   }
                   if (app.getTechnicalParameters) {
                     try { out.technicalParameters = await app.getTechnicalParameters(); }
                     catch (e) { /* not available on every release */ }
                   }
                   return out;
                 } catch (e) {
                   return {error: String(e).slice(0, 200)};
                 }
               }"""
        )
    except Exception as exc:  # page navigated away, or UI5 not present
        info.warnings.append(f"Could not read the UI5 AppLifeCycle service: {exc}"[:200])
        return

    state = state or {}
    info.manifest_id = (state.get("manifestId") or "").strip()
    info.manifest_title = (state.get("manifestTitle") or "").strip()
    info.application_type = (state.get("applicationType") or "").strip()
    parameters = state.get("technicalParameters")
    if isinstance(parameters, dict):
        info.technical_parameters = parameters
    if state.get("error"):
        info.warnings.append(f"AppLifeCycle reported: {state['error']}")

    # Cross-check the two readings where both exist. They name the same thing --
    # the UI5 component -- so a disagreement means one of them is not describing
    # the app that is on screen, and neither should then be trusted.
    technical = (info.fields.get("technical component id") or "").strip()
    if info.manifest_id and technical and info.manifest_id.lower() != technical.lower():
        info.warnings.append(
            f"About reports Technical Component ID {technical!r} but the UI5 "
            f"AppLifeCycle service reports {info.manifest_id!r}. The two readings "
            "disagree, so the App ID check is not reliable for this case."
        )


def _click_first(page: Page, selectors: tuple[str, ...], timeout: float) -> bool:
    """Click the first of `selectors` that becomes visible. False if none does."""
    for selector in selectors:
        locator = page.locator(selector).first
        try:
            locator.wait_for(state="visible", timeout=timeout)
            locator.click()
            return True
        except (PlaywrightTimeout, AssertionError):
            continue
    return False
