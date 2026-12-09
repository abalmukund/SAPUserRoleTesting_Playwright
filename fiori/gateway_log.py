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


@dataclass
class GatewayLogResult:
    screen_text: str = ""
    status_text: str = ""
    title: str = ""
    transaction_opened: bool = False
    filters_applied: list[str] = field(default_factory=list)
    user_filter_applied: bool = False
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

        The log is shared across users, so rows are matched to this case by
        their User column rather than by a server-side filter.

        A *negative* result carries one extra condition: the visible page must
        have reached back past the start of the window. Finding entries proves
        they exist whatever the page covered, but finding none only means
        something if they would have been on the page had they existed.
        """
        if not (self.transaction_opened and self.user_filter_applied):
            return False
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
        offset_minutes=config.system_tz_offset_minutes,
    )

    result.window_checked = (
        window_start.isoformat(timespec="seconds"),
        window_end.isoformat(timespec="seconds"),
    )

    result.screen_text = webgui.screen_text()
    result.status_text = webgui.status_text()
    result.title = webgui.title_text()

    # The transaction opens straight onto the ALV -- there is no selection
    # screen, and no user filter to fill in. So read the grid and filter here.
    # See parse_gateway_rows() for why this beats driving Dynpro filters.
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
    result.filters_applied = [f"user={target_user}", "window=python-side"]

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
