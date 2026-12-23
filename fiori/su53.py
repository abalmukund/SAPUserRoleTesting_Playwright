"""SU53 -- failed authorization check display.

What SU53 actually is, because it drives the design here: it shows the *most
recent* failed authorization checks for a user. It has no from/to time
selection. So "evidence for the time range of the earlier steps" is produced by
recording wall-clock around the tile step, then checking the timestamp SU53
reports falls inside that window -- not by filtering SU53 itself.

On this release it is an ALV listing *every* recorded check rather than a single
screen, so the result is parsed row by row -- see `parse_su53_rows`.

Three consequences worth knowing before reading a report:

* **SU53 timestamps are on the SAP system clock**, which is frequently not the
  clock of the machine running the tests. Set `FIORI_SYSTEM_TZ_OFFSET_MINUTES`.
  `scripts/probe_webgui.py` prints the system time so you can read it off.
* **A missing tile produces no SU53 entry, and that is correct.** If the user
  has no catalog assignment the tile never renders, so no authorization check
  ever runs and there is nothing to fail. An empty SU53 is only suspicious when
  the app was actually launched.
* **Everything here reads a screen that is still painting.** The toolbar entry,
  the popup field and the transaction check all have to wait rather than sample
  once; each of the three was a bug first. `scripts/probe_su53.py` walks the
  path one step at a time when something stops matching.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .config import FioriConfig
from . import system_clock
from .evidence import EvidenceBundle, TimeWindow
from .sap_parse import (
    classify_lines,
    datetimes_in_window,
    find_auth_objects,
    find_datetimes,
    parse_su53_rows,
    su53_failures_in_window,
)
from .webgui import WebGui, WebGuiError

TRANSACTION = "SU53"

# How SU53 lets you see somebody else's failed checks.
#
# On the release this was built against, SU53 has **no user field on its initial
# screen** -- it opens straight onto the current user's own last failed check,
# titled "Display Authorization Data for User <whoever ran it>". Filling in a
# field is therefore not an option; you have to ask for a different user.
#
# The way in is an application-toolbar entry rendered as plain text (its tooltip
# says something else entirely -- "Stored Checks for Other Users (Shift+F5)"),
# so it is matched by its visible text. Clicking it opens a "Select User" popup
# whose input carries the tooltip "User Name in User Master Record".
DIFFERENT_USER_TEXTS = (
    "Display for Different User",
    "Stored Checks for Other Users",
    "Other User",
)
DIFFERENT_USER_TITLES = (r"Stored Checks for Other Users", r"Other User")

# Matched as one locator so the toolbar is waited for once rather than each
# candidate in turn -- the alternative multiplies the timeout by the number of
# spellings on exactly the screens where none of them is ever going to appear.
_ANY_DIFFERENT_USER_TEXT = re.compile(
    "|".join(re.escape(text) for text in DIFFERENT_USER_TEXTS), re.IGNORECASE
)

# Tooltip/label candidates for the user field, in the popup or on an initial
# screen that happens to have one.
USER_FIELD_LABELS = (
    "User Name in User Master Record",
    "User Name",
    "User name",
    "Users",
    "User",
    "Benutzer",
)


@dataclass
class Su53Result:
    """Parsed SU53 screen plus the time-window verdict."""

    user: str
    screen_text: str = ""
    status_text: str = ""
    title: str = ""
    transaction_opened: bool = False
    user_filter_applied: bool = False
    # How many attempts the user filter needed. >1 means a race was lost
    # and retried; 0 means it was never tried (SU53 did not open).
    filter_attempts: int = 0
    authorization_objects: list[str] = field(default_factory=list)
    timestamps: list[datetime] = field(default_factory=list)
    timestamps_in_window: list[datetime] = field(default_factory=list)
    window_checked: tuple[str, str] | None = None
    reports_failure: bool = False
    reports_no_failure: bool = False
    # The exact screen lines that reported a denial -- the quotable evidence.
    failure_lines: list[str] = field(default_factory=list)
    rows_read: int = 0
    # Every INT4 return code the screen showed, and any that have no rule.
    return_codes_seen: list[int] = field(default_factory=list)
    unexpected_return_codes: list[int] = field(default_factory=list)
    # Every failing row in the window -- the evidence, including shell noise.
    failing_rows_in_window: list[dict] = field(default_factory=list)
    # Those whose object is not on the ignore list -- what decides the verdict.
    significant_failing_rows: list[dict] = field(default_factory=list)
    ignored_objects_in_window: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_failure_in_window(self) -> bool:
        """A single row reports a *significant* failure inside our window.

        Row-level on purpose. The whole-screen version of this test -- "a
        failure phrase appears somewhere" and "a timestamp falls in the window"
        -- can be satisfied by two different rows, so an old failure sitting
        above an unrelated recent row would read as a failure inside the window.

        "Significant" excludes the objects the Fiori shell checks on every
        navigation regardless of user or app (see `su53_ignore_objects`). They
        are still recorded in `failing_rows_in_window`; they just do not decide
        whether this user's access to this app was wrong.
        """
        if self.rows_read:
            return bool(self.significant_failing_rows)
        # No parseable rows (an older, single-screen SU53): fall back to the
        # whole-screen reading, which is all such a screen can offer.
        return self.reports_failure and bool(self.timestamps_in_window)

    @property
    def failing_objects_in_window(self) -> list[str]:
        """Authorization objects from the failing rows inside the window."""
        seen: dict[str, None] = {}
        for row in self.significant_failing_rows:
            # The row's own checked object, not its field names.
            if row.get("object"):
                seen.setdefault(row["object"], None)
        return list(seen)

    @property
    def failure_codes_in_window(self) -> list[int]:
        """Distinct `INT4` return codes of the failures that decide the verdict.

        Read from `significant_failing_rows`, not `failing_rows_in_window`: the
        difference between the two is the shell objects checked on every
        navigation regardless of user or app, which are excluded from the
        verdict on purpose. A code column sitting beside a `Failed` has to
        describe the same failures that earned it, or the sheet contradicts
        itself.

        Sorted so the value is stable across runs -- two rows denied on the same
        codes must produce the same cell, whatever order SU53 listed them in.

        Empty when the screen showed no code at all: an older, single-screen
        SU53 has no INT4 column, and `su53_row_failed` falls back to the result
        wording there. That is a real failure with no code, which the caller
        reports as `AUTH_CODE_NONE` rather than as blank.
        """
        codes = {
            row["return_code"]
            for row in self.significant_failing_rows
            if row.get("return_code") is not None
        }
        return sorted(codes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "user": self.user,
            "title": self.title,
            "status_text": self.status_text,
            "transaction_opened": self.transaction_opened,
            "user_filter_applied": self.user_filter_applied,
            "filter_attempts": self.filter_attempts,
            "authorization_objects": self.authorization_objects,
            "timestamps": [ts.isoformat(timespec="seconds") for ts in self.timestamps],
            "timestamps_in_window": [
                ts.isoformat(timespec="seconds") for ts in self.timestamps_in_window
            ],
            "window_checked": self.window_checked,
            "reports_failure": self.reports_failure,
            "reports_no_failure": self.reports_no_failure,
            "failure_lines": self.failure_lines,
            "rows_read": self.rows_read,
            "return_codes_seen": self.return_codes_seen,
            "unexpected_return_codes": self.unexpected_return_codes,
            "failing_rows_in_window": self.failing_rows_in_window,
            "significant_failing_rows": self.significant_failing_rows,
            "ignored_objects_in_window": self.ignored_objects_in_window,
            "failing_objects_in_window": self.failing_objects_in_window,
            "failure_codes_in_window": self.failure_codes_in_window,
            "has_failure_in_window": self.has_failure_in_window,
            "warnings": self.warnings,
            # Trimmed: the full text is saved alongside as 03-su53.txt.
            "screen_text_excerpt": self.screen_text[:2000],
        }


def capture(
    webgui: WebGui,
    config: FioriConfig,
    target_user: str,
    window: TimeWindow,
    evidence: EvidenceBundle,
    name: str = "03-su53",
) -> Su53Result:
    """Open SU53 for `target_user`, capture the screen, and parse it."""
    evidence.step("opening SU53", for_user=target_user)

    # Direct URL first, OK code second. This Web GUI theme renders no visible
    # command field at all (the input exists as #ToolbarOkCode but stays
    # hidden), so an OK code cannot be typed -- while the direct
    # ?~transaction= URL works reliably.
    result = Su53Result(user=target_user)

    try:
        webgui.open_transaction(TRANSACTION)
        result.transaction_opened = True
    except WebGuiError as direct_error:
        try:
            webgui.switch_transaction(TRANSACTION)
            result.transaction_opened = True
        except WebGuiError as okcode_error:
            result.warnings.append(
                f"SU53 did not open, so no authorization evidence was collected for "
                f"{target_user}. This is about the *diagnostic* user's authorizations, "
                f"not the test user's.\n"
                f"  direct URL: {direct_error}\n"
                f"  OK code:    {okcode_error}"
            )
            evidence.step("WARNING: SU53 did not open", reason=str(direct_error)[:200])
            try:
                evidence.screenshot(webgui.page, name)
            except Exception:
                pass
            return result

    # Scope the display to the test user -- and retry the WHOLE sequence if it
    # does not take, rather than only the field fill.
    #
    # Measured: this failed on 2 of 43 live cases, always on timing, and always
    # on a toolbar that paints a beat after the Dynpro body the readiness check
    # waits on. Retrying just the fill is not enough, because a half-opened
    # "Select User" popup leaves the screen in a state the next fill cannot
    # reason about -- so each attempt reopens the transaction and starts clean.
    #
    # It matters at scale: an unfiltered SU53 is reported as `Not Executed`, so
    # at a 5% miss rate a long campaign loses the authorization evidence for
    # about one row in twenty, and re-running them later is the only recovery
    # because SU53's own data ages out within hours.
    attempts = max(config.su53_filter_attempts, 1)
    reasons: list[str] = []

    for attempt in range(1, attempts + 1):
        took, reason = _apply_user_filter(webgui, target_user, attempt)
        if took:
            result.user_filter_applied = True
            result.filter_attempts = attempt
            if attempt > 1:
                evidence.step(
                    f"SU53 user filter took {attempt} attempt(s) for {target_user}",
                    earlier=reasons[-1][:160],
                )
            break

        reasons.append(f"attempt {attempt}: {reason}")
        result.filter_attempts = attempt
        if attempt >= attempts:
            break

        # Fresh screen for the next attempt. Without this the retry inherits
        # whatever the failed one left behind.
        try:
            webgui.open_transaction(TRANSACTION)
        except WebGuiError as exc:
            reasons.append(f"could not reopen SU53 for attempt {attempt + 1}: {exc}")
            break

    if not result.user_filter_applied:
        result.warnings.append(
            f"Could not scope SU53 to {target_user} in {result.filter_attempts} "
            f"attempt(s), so the screen may be showing the diagnostic user's own "
            f"last failed check instead. Check {name}.png, and consider "
            f"STAUTHTRACE if this release's SU53 cannot filter by user.\n  "
            + "\n  ".join(reasons)
        )

    result.screen_text = webgui.screen_text()
    result.status_text = webgui.status_text()
    result.title = webgui.title_text()

    evidence.screenshot(webgui.page, name)
    evidence.save_text(name, result.screen_text)
    evidence.save_html(webgui.page, name)

    result.authorization_objects = find_auth_objects(result.screen_text)
    result.timestamps = find_datetimes(result.screen_text)

    failures, cleans = classify_lines(result.screen_text)
    result.failure_lines = failures
    result.reports_failure = bool(failures)
    result.reports_no_failure = bool(cleans) and not failures

    window_start, window_end = window.padded(
        minutes=config.su53_tolerance_minutes,
        offset_minutes=system_clock.effective_offset(config, webgui.page.url),
    )
    result.window_checked = (
        window_start.isoformat(timespec="seconds"),
        window_end.isoformat(timespec="seconds"),
    )
    result.timestamps_in_window = datetimes_in_window(
        result.timestamps, window_start, window_end
    )

    # Per-row parse. This is what has_failure_in_window actually uses; the
    # whole-screen fields above stay for the report and for older releases
    # whose SU53 shows a single check rather than a list.
    rows = parse_su53_rows(result.screen_text)
    result.rows_read = len(rows)
    failing = su53_failures_in_window(
        rows, window_start, window_end, tuple(config.su53_failure_codes)
    )

    # Every return code the screen showed, and whether any of them is one we do
    # not have a rule for. An unknown code must not pass silently: it is either
    # a real failure we are about to report as clean, or a new kind of problem
    # worth naming. 0 is success, so it is expected and not reported.
    result.return_codes_seen = sorted(
        {row["return_code"] for row in rows if row["return_code"] is not None}
    )
    known = set(config.su53_failure_codes) | {0}
    result.unexpected_return_codes = [
        code for code in result.return_codes_seen if code not in known
    ]
    if result.unexpected_return_codes:
        result.warnings.append(
            f"SU53 showed return code(s) {result.unexpected_return_codes} which are "
            f"neither success (0) nor a configured failure "
            f"{list(config.su53_failure_codes)}. They are NOT counted as "
            f"authorization failures. 16 means no profile in the user master "
            f"record, 24 a field name or value the calling program got wrong, 8 "
            f"too many parameters -- none of which is a missing authorization. "
            f"Check {name}.png, and set FIORI_SU53_FAILURE_CODES if this release "
            f"reports denials differently."
        )

    def as_record(row: dict) -> dict:
        return {
            "timestamp": row["timestamp"].isoformat(timespec="seconds"),
            # Carried through because `failure_codes_in_window` -- and so the
            # `Auth Error Code` column -- reads these records, NOT the parsed
            # rows. Dropping it here made that column report AUTH_CODE_NONE on
            # every failing row even when the INT4 cell plainly showed 4 or 12.
            # Anything that column needs has to survive this projection.
            "return_code": row["return_code"],
            "object": row["object"],
            "objects": row["objects"],
            "result_lines": row["result_lines"][:3],
            "cells": row["cells"],
        }

    ignore = {obj.upper() for obj in config.su53_ignore_objects}
    result.failing_rows_in_window = [as_record(row) for row in failing[:20]]
    result.significant_failing_rows = [
        as_record(row) for row in failing if row["object"].upper() not in ignore
    ][:20]
    result.ignored_objects_in_window = sorted(
        {row["object"] for row in failing if row["object"].upper() in ignore}
    )

    if result.ignored_objects_in_window:
        evidence.step(
            "SU53: ignoring shell-level checks that fail for every user "
            f"({', '.join(result.ignored_objects_in_window)}); they are recorded "
            "in the manifest but do not decide the verdict. "
            "Set FIORI_SU53_IGNORE_OBJECTS= to count them."
        )

    if result.timestamps and not result.timestamps_in_window:
        result.warnings.append(
            f"SU53 reported timestamps {[t.isoformat() for t in result.timestamps[:5]]} "
            f"but none fall in the expected window {result.window_checked}. "
            "The usual cause is a clock offset between the SAP system and this machine -- "
            "set FIORI_SYSTEM_TZ_OFFSET_MINUTES (see scripts/probe_webgui.py)."
        )

    evidence.step(
        "SU53 captured",
        rows_read=result.rows_read,
        codes=result.return_codes_seen or "none",
        failing_in_window=len(result.failing_rows_in_window),
        significant=len(result.significant_failing_rows),
        objects=result.failing_objects_in_window[:5] or "none",
    )
    return result


def _apply_user_filter(
    webgui: WebGui, target_user: str, attempt: int = 1
) -> tuple[bool, str]:
    """Point SU53 at `target_user`. Returns (took, why not).

    Success is not "we clicked things" -- it is the screen title naming the
    target user. SU53's title reads "Display Authorization Data for User X", so
    it is an unambiguous check, and without it a failed filter would quietly
    report the diagnostic user's own authorization failures as the test user's.

    Returns the reason rather than writing warnings, so the caller can retry
    without accumulating one warning per attempt -- a retried success should
    read as a success, not as three failures and a success.

    `attempt` stretches the waits. A first attempt that lost a race deserves
    more patience, not the same budget again: the observed failures were all
    timing, under load, on a toolbar that paints after the body.
    """
    patience = 1 + (attempt - 1) * 0.75  # 1.0, 1.75, 2.5 ...

    opened_popup = _open_different_user_popup(webgui, timeout=15_000 * patience)

    filled = False
    for index, label in enumerate(USER_FIELD_LABELS):
        try:
            # Only the first candidate waits. It is the documented tooltip on
            # this release, and by the time it has timed out the popup has
            # certainly painted -- so letting every spelling wait in turn would
            # just multiply the delay on screens that have no user field at all.
            webgui.fill_field(
                label, target_user, timeout=8_000 * patience if index == 0 else 0
            )
            filled = True
            break
        except WebGuiError:
            continue

    if not filled:
        where = "the 'Select User' popup" if opened_popup else "the SU53 screen"
        return False, (
            f"no user field found on {where} (tried {list(USER_FIELD_LABELS)})"
        )

    try:
        webgui.execute()
    except WebGuiError as exc:
        return False, f"filled the user field but could not execute: {exc}"

    # Verify by title rather than trusting the clicks.
    title = webgui.title_text()
    if target_user.upper() in title.upper():
        return True, ""

    return False, (
        f"screen is still titled {title!r} after asking for {target_user!r}, "
        "so the data on it belongs to somebody else"
    )


def _open_different_user_popup(webgui: WebGui, timeout: float = 15_000) -> bool:
    """Click SU53's 'Display for Different User' toolbar entry, if present.

    The entry is *waited* for, and that is the whole point of this function's
    shape. `count()` and `is_visible()` are instantaneous reads, and SU53's
    application toolbar paints a beat after the Dynpro body that
    `wait_for_screen()` waits on -- so an immediate probe found zero matches and
    gave up, reporting "no user field on the SU53 screen". The same click
    succeeded in `scripts/probe_su53.py`, which only differed in spending a few
    seconds dumping the screen first. It was a race, never a selector.
    """
    frame = webgui.frame()

    entry = frame.get_by_text(_ANY_DIFFERENT_USER_TEXT).first
    try:
        entry.wait_for(state="visible", timeout=timeout)
        entry.click()
        webgui.wait_for_screen()
        return True
    except Exception:
        pass

    # Some releases expose it only as a tooltip on an icon button.
    for pattern in DIFFERENT_USER_TITLES:
        if webgui._click_by_title(pattern):
            webgui.wait_for_screen()
            return True

    return False
