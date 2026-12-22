"""/IWFND/ERROR_LOG -- SAP Gateway error log.

This transaction has **no selection screen**. Against the live system it opens
straight onto an ALV grid of log entries, with Date, Time and User as columns
and no input fields at all -- an earlier version of this module tried to fill in
user and date filters and found nothing to fill.

So the grid is read and filtered in Python instead: rows are matched to the test
user by their User column and to the measured window by their timestamp. That is
steadier than driving Dynpro filter dialogs, and it still attributes entries
correctly even though the transaction offers no user filter.

Both filters matter. The log is shared between users, and it is long-lived --
without the user filter another user's errors would be reported against this
test, and without the window every previous run's errors would be counted again.

Failing to *open* the transaction is reported as `Not Executed` with the reason
attached, rather than as an empty log. The hazard is specific: the Web GUI start
page renders the same Dynpro body as a real screen, so an unopened transaction
read as "no Gateway errors for this user" -- a `Passed` resting on no evidence
whatsoever. `WebGui.verify_transaction` is what now rules that out.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .config import FioriConfig
from . import system_clock
from .evidence import EvidenceBundle, TimeWindow
from .sap_parse import (
    gateway_page_covers_window,
    gateway_rows_for,
    parse_gateway_rows,
)
from .webgui import WebGui, WebGuiError

TRANSACTION = "/IWFND/ERROR_LOG"

# Column headers the ALV renders. Their presence means the grid was reached and
# is readable, even when it holds no rows -- an empty log is a real result.
GRID_MARKERS = ("Entry Number", "T100 Error ID", "HTTP Status Code", "Error Text")

# The toolbar entry that reopens the selection screen. The transaction lands
# straight on the ALV with its last selection applied -- "Today only, All Users"
# by default -- and this is the only way back to the criteria.
RESELECT_TEXTS = ("Re-Select", "Reselect", "Re-select")

# Buttons that apply the selection popup, in preference order.
SELECTION_CONFIRM_TEXTS = ("Continue", "Execute", "OK")

# ABAP field names on /IWFND/SUTIL_LOG/0100's selection popup, captured with
# scripts/probe_gateway_reselect.py. See WebGui.fill_dynpro_field for why these
# are matched rather than the captions or the grid coordinates.
FIELD_USER = "IP_USER"
FIELD_DATE_FROM = "IP_FDAT"
FIELD_DATE_TO = "IP_TDAT"
FIELD_TIME_FROM = "IP_FTIM"
FIELD_TIME_TO = "IP_TTIM"

# How that screen writes a date and a time. Both were read off the popup's own
# defaults -- 21.12.2026 and 00:00:00 / 23:59:59 -- rather than assumed, because
# a locale-dependent guess here would silently select the wrong day.
DATE_FORMAT = "%d.%m.%Y"
TIME_FORMAT = "%H:%M:%S"


@dataclass
class GatewayLogResult:
    screen_text: str = ""
    status_text: str = ""
    title: str = ""
    transaction_opened: bool = False
    filters_applied: list[str] = field(default_factory=list)
    user_filter_applied: bool = False
    # Whether the SERVER was asked for this user and window, rather than the
    # whole log being read and filtered here. When true, the grid holds only
    # this case's entries -- which is what makes a negative result provable
    # without the page having to reach back past the window, and what makes the
    # screenshot readable as evidence for one row.
    selection_applied: bool = False
    selection_values: dict[str, str] = field(default_factory=dict)
    timestamps: list[datetime] = field(default_factory=list)
    timestamps_in_window: list[datetime] = field(default_factory=list)
    window_checked: tuple[str, str] | None = None
    entry_count_estimate: int = 0
    rows_read: int = 0
    matching_rows: list[dict] = field(default_factory=list)
    users_seen: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Whether the visible page reached back past the start of the window. See
    # sap_parse.gateway_page_covers_window: if it did not, an absence of entries
    # proves nothing, because they may simply have scrolled off a shared log.
    page_covers_window: bool = True
    oldest_row_seen: datetime | None = None

    @property
    def has_entries_in_window(self) -> bool:
        """Gateway errors dated inside the measured window.

        Scoped to the window rather than to the whole screen: the log holds
        entries from every previous run, and counting those would report a
        failure for every user after the first.
        """
        return bool(self.timestamps_in_window)

    @property
    def is_attributable(self) -> bool:
        """Whether the grid could be read and therefore attributed.

        A *negative* result carries one extra condition: the visible page must
        have reached back past the start of the window. Finding entries proves
        they exist whatever the page covered, but finding none only means
        something if they would have been on the page had they existed.

        That condition is waived when the SERVER did the filtering. With
        `IP_USER` and the date/time range submitted on the selection screen, the
        grid contains only this user's entries inside this window, so there is
        nothing for an entry to hide behind -- an empty grid is then a genuine
        "no Gateway errors" rather than an unread page.

        It is the client-side path that needs the guard: there the log is shared
        across every user on the system and is read without scrolling, so rows
        are matched to this case by their User column after the fact. 11 rows of
        one long campaign were unattributable for exactly that reason, all
        of them while several workers were filling the log at once.
        """
        if not (self.transaction_opened and self.user_filter_applied):
            return False
        if self.selection_applied:
            return True
        if not self.has_entries_in_window and not self.page_covers_window:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "status_text": self.status_text,
            "transaction_opened": self.transaction_opened,
            "filters_applied": self.filters_applied,
            "user_filter_applied": self.user_filter_applied,
            "selection_applied": self.selection_applied,
            "selection_values": self.selection_values,
            "timestamps": [ts.isoformat(timespec="seconds") for ts in self.timestamps],
            "timestamps_in_window": [
                ts.isoformat(timespec="seconds") for ts in self.timestamps_in_window
            ],
            "window_checked": self.window_checked,
            "entry_count_estimate": self.entry_count_estimate,
            "rows_read": self.rows_read,
            "matching_rows": self.matching_rows,
            "users_seen": self.users_seen,
            "page_covers_window": self.page_covers_window,
            "oldest_row_seen": (
                self.oldest_row_seen.isoformat(timespec="seconds")
                if self.oldest_row_seen
                else None
            ),
            "has_entries_in_window": self.has_entries_in_window,
            "is_attributable": self.is_attributable,
            "warnings": self.warnings,
            "screen_text_excerpt": self.screen_text[:2000],
        }


def _click_text(webgui: WebGui, texts: tuple[str, ...]) -> str:
    """Click the first visible control carrying one of `texts`. Returns which."""
    frame = webgui.frame()
    for text in texts:
        try:
            candidate = frame.get_by_text(text, exact=True).first
            if candidate.count() == 0 or not candidate.is_visible():
                continue
            candidate.click()
            webgui.wait_for_screen()
            return text
        except Exception:  # noqa: BLE001 - any failure just means "try the next"
            continue
    return ""


def apply_selection(
    webgui: WebGui,
    target_user: str,
    window_start: datetime,
    window_end: datetime,
    result: GatewayLogResult,
) -> bool:
    """Ask the server for one user's entries inside one window.

    Returns whether the selection was submitted. On False the caller still has a
    readable grid -- the transaction's own selection -- so the client-side filter
    remains the fallback and the row is never lost to a popup that did not open.

    Why this is done on every row rather than only when the page turns out not to
    cover the window: the screenshot is the deliverable. A capture of the
    unfiltered log is a wall of other users' entries, and nobody reading the
    evidence for one row can tell which line, if any, belongs to it. Filtering
    server-side makes the screenshot answer the question it was taken to answer.

    The window is already in SAP system time -- `TimeWindow.padded` applied
    `FIORI_SYSTEM_TZ_OFFSET_MINUTES` before this is called -- so the values go in
    as they arrive. Converting again here would re-introduce the hour that hid
    every denial across 11,472 rows.
    """
    opened = _click_text(webgui, RESELECT_TEXTS)
    if not opened:
        result.warnings.append(
            "No 'Re-Select' control on the Gateway log toolbar, so the log could "
            "not be narrowed to this user. Falling back to reading the shared "
            f"grid and filtering here. Tried {list(RESELECT_TEXTS)}."
        )
        return False

    values = {
        FIELD_USER: target_user,
        FIELD_DATE_FROM: window_start.strftime(DATE_FORMAT),
        FIELD_TIME_FROM: window_start.strftime(TIME_FORMAT),
        FIELD_DATE_TO: window_end.strftime(DATE_FORMAT),
        FIELD_TIME_TO: window_end.strftime(TIME_FORMAT),
    }

    # The user field is the one that matters. If the rest cannot be filled the
    # window is still applied in Python, so a partial selection is better than
    # none -- but a missing USER field means this is not the screen expected,
    # and guessing further on it would submit something unknown.
    try:
        webgui.fill_dynpro_field(FIELD_USER, target_user, timeout=8_000)
    except WebGuiError as exc:
        result.warnings.append(
            f"The Gateway selection popup opened but had no {FIELD_USER} field, "
            f"so it was not submitted: {exc}"[:400]
        )
        _click_text(webgui, ("Cancel",))
        return False

    filled = {FIELD_USER: target_user}
    for name, value in values.items():
        if name == FIELD_USER:
            continue
        try:
            webgui.fill_dynpro_field(name, value)
            filled[name] = value
        except WebGuiError:
            result.warnings.append(
                f"Could not fill {name} on the Gateway selection popup; the "
                "window is still applied when the rows are read."
            )

    confirmed = _click_text(webgui, SELECTION_CONFIRM_TEXTS)
    if not confirmed:
        result.warnings.append(
            "Filled the Gateway selection popup but found nothing to submit it "
            f"with (tried {list(SELECTION_CONFIRM_TEXTS)}), so the grid below is "
            "whatever the transaction selected by default."
        )
        return False

    result.selection_values = filled
    result.selection_applied = True
    return True


def capture(
    webgui: WebGui,
    config: FioriConfig,
    target_user: str,
    window: TimeWindow,
    evidence: EvidenceBundle,
    name: str = "04-gateway-log",
) -> GatewayLogResult:
    """Open the Gateway error log, filter to the window, and capture it."""
    evidence.step("opening /IWFND/ERROR_LOG", for_user=target_user)

    # Direct URL first, OK code second. This Web GUI theme renders no visible
    # command field at all (the input exists as #ToolbarOkCode but stays
    # hidden), so an OK code cannot be typed -- while the direct
    # ?~transaction= URL works reliably.
    result = GatewayLogResult()

    try:
        webgui.open_transaction(TRANSACTION)
        result.transaction_opened = True
    except WebGuiError as direct_error:
        try:
            webgui.switch_transaction(TRANSACTION)
            result.transaction_opened = True
        except WebGuiError as okcode_error:
            # Not fatal, but not an empty log either -- and the difference
            # matters. The transaction never ran, so the column is Not Executed
            # with the reason attached, rather than a `Passed` that would claim
            # this user caused no Gateway errors on no evidence at all.
            result.warnings.append(
                f"/IWFND/ERROR_LOG did not open, so no Gateway evidence was collected "
                f"for {target_user}. This is about the *diagnostic* user's "
                f"authorizations, not the test user's.\n"
                f"  direct URL: {direct_error}\n"
                f"  OK code:    {okcode_error}"
            )
            evidence.step("WARNING: /IWFND/ERROR_LOG did not open", reason=str(direct_error)[:200])
            try:
                evidence.screenshot(webgui.page, name)
            except Exception:
                pass
            return result

    window_start, window_end = window.padded(
        minutes=config.su53_tolerance_minutes,
        offset_minutes=system_clock.effective_offset(config, webgui.page.url),
    )

    result.window_checked = (
        window_start.isoformat(timespec="seconds"),
        window_end.isoformat(timespec="seconds"),
    )

    # Narrow the log to this user and window on the SERVER before reading it.
    # The transaction lands on the ALV with its own selection already applied
    # ("Today only, All Users"), so this reopens the criteria via Re-Select --
    # see apply_selection for why it runs on every row, not just the ones that
    # would otherwise be unprovable.
    apply_selection(webgui, target_user, window_start, window_end, result)

    result.screen_text = webgui.screen_text()
    result.status_text = webgui.status_text()
    result.title = webgui.title_text()

    # Rows are still parsed and matched here. When the selection was applied
    # this is confirmation rather than filtering -- and when it was not, it is
    # the fallback that keeps the row reportable.
    all_rows = parse_gateway_rows(result.screen_text)
    result.rows_read = len(all_rows)
    result.entry_count_estimate = len(all_rows)
    result.timestamps = [row["timestamp"] for row in all_rows]

    matching = gateway_rows_for(all_rows, target_user, window_start, window_end)
    result.timestamps_in_window = [row["timestamp"] for row in matching]
    result.matching_rows = [
        {
            "date": row["date"],
            "time": row["time"],
            "user": row["user"],
            "cells": row["cells"],
        }
        for row in matching[:20]
    ]
    result.users_seen = sorted({row["user"] for row in all_rows if row["user"]})

    result.page_covers_window = gateway_page_covers_window(all_rows, window_start)
    result.oldest_row_seen = min((r["timestamp"] for r in all_rows), default=None)
    if not result.page_covers_window and not result.timestamps_in_window:
        result.warnings.append(
            f"The visible error-log page only reaches back to "
            f"{result.oldest_row_seen}, which is after this case's window opened "
            f"({window_start.isoformat(timespec='seconds')}). The log is shared and "
            f"read without scrolling, so an entry for {target_user} could have "
            f"scrolled off the page -- 'no Gateway errors' is unprovable here, not "
            f"true. Expect this when several users run concurrently."
        )

    # The grid is readable if its own column headers are there, even when it
    # holds no rows -- an empty log is a real result, not a failure to read one.
    grid_readable = bool(all_rows) or _looks_like_the_grid(result.screen_text)
    result.user_filter_applied = grid_readable
    if not grid_readable:
        result.warnings.append(
            "The Gateway error-log grid could not be read, so its contents are not "
            "attributed to this user. Check the screenshot; the transaction may have "
            "opened on an unexpected screen."
        )
    where = "server-side" if result.selection_applied else "python-side"
    result.filters_applied = [f"user={target_user} ({where})", f"window={where}"]

    evidence.screenshot(webgui.page, name)
    evidence.save_text(name, result.screen_text)
    evidence.save_html(webgui.page, name)

    evidence.step(
        "Gateway log captured",
        rows_read=result.rows_read,
        users_seen=result.users_seen[:6],
        entries_for_user_in_window=len(result.timestamps_in_window),
    )
    return result


def _looks_like_the_grid(text: str) -> bool:
    """True if the error-log ALV's own column headers are on screen."""
    return sum(marker in text for marker in GRID_MARKERS) >= 2
