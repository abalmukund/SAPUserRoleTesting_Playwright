"""Parsers for text scraped off Dynpro screens.

Kept separate from the page objects so it can be tested without a SAP system --
see tests/test_sap_parse.py.
"""

from __future__ import annotations

import re
from datetime import datetime

# Date/time as SU53 and /IWFND/ERROR_LOG render it. The separator tells us the
# field order, which is the only reliable signal available:
#   2026-12-07 14:23:45   ISO
#   07.12.2026 14:23:45   SAP European  (DD.MM.YYYY)
#   12/07/2026 14:23:45   SAP American  (MM/DD/YYYY)
# Date and time may sit in separate ALV columns, hence the loose \s+ between.
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})[\sT]+(\d{2}):(\d{2})(?::(\d{2}))?\b")
_DOTTED = re.compile(r"\b(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2})(?::(\d{2}))?\b")
_SLASHED = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\s+(\d{2}):(\d{2})(?::(\d{2}))?\b")

# SAP authorization objects, in their two real shapes:
#
#   S_TCODE, F_BKPF_BUK, M_MATE_WRK, Z_CUSTOM   one letter, underscore, name
#   /UIF/FLEX, /IWFND/MGW_MGR                   namespaced
#
# The single leading letter in the first form is what keeps ordinary upper-case
# tokens like DYNP_OKCODE or ERROR_LOG out of the results.
#
# The namespaced form was missing until a live run reported a real denial as
# "objects denied in-window: []" -- the object was /UIF/FLEX, and a report that
# names no object is nearly useless to whoever has to fix the role.
_AUTH_OBJECT = re.compile(
    r"(/[A-Z0-9]{1,10}/[A-Z0-9_]{1,12}\b"
    r"|\b[A-Z]_[A-Z0-9]{2,8}(?:_[A-Z0-9]{1,8}){0,2}\b)"
)

# Phrases meaning "nothing to report".
#
# Note what is deliberately absent: a bare "no authorization". SAP's own failure
# message is "No authorization for company code 1000", so treating that prefix
# as a clean signal would mark real denials as clean -- the exact inversion that
# would make an over-authorization finding disappear.
_NO_FAILURE_PHRASES = (
    "no failed authorization",
    "no authorization data",
    "authorization check was successful",
    "no data exists",
    "no values exist",
    "does not contain any data",
    "list contains no data",
)

# Phrases meaning an authorization failure was recorded.
#
# These overlap textually with the clean phrases above -- "no failed
# authorization checks" contains "failed authorization check" -- so matching is
# done per line with the clean phrases taking precedence, never by searching the
# whole screen for a substring.
_FAILURE_PHRASES = (
    "no authorization for",
    "you are not authorized",
    "not authorized",
    "authorization check failed",
    "failed authorization check",
    "missing authorization",
    "authorization missing",
    # The exact wording in this release's SU53 "Result of Authorization Check"
    # column. Measured on the live system: a screen listing 26 failed checks,
    # every one of them worded like this, was classified as reporting no failure
    # at all, because the list above only knew "authorization check *failed*".
    "authorization check not successful",
    "no authorization in user master record",
)


def find_datetimes(text: str, day_first: bool = False) -> list[datetime]:
    """Every timestamp in `text`, naive, in the order encountered.

    Naive on purpose: these are SAP system-clock readings. Attaching the local
    machine's timezone to them would be wrong, so the caller shifts them with
    `system_tz_offset_minutes` instead.

    `day_first` only affects slash-separated dates, the one ambiguous form. SAP
    renders DD.MM.YYYY with dots and MM/DD/YYYY with slashes, so the default is
    correct unless the system has an unusual date format set.
    """
    found: list[tuple[int, datetime]] = []

    for match in _ISO.finditer(text):
        year, month, day, hour, minute, second = match.groups()
        found.append((match.start(), _build(year, month, day, hour, minute, second)))

    for match in _DOTTED.finditer(text):
        day, month, year, hour, minute, second = match.groups()
        found.append((match.start(), _build(year, month, day, hour, minute, second)))

    for match in _SLASHED.finditer(text):
        first_part, second_part, year, hour, minute, second = match.groups()
        day, month = (first_part, second_part) if day_first else (second_part, first_part)
        found.append((match.start(), _build(year, month, day, hour, minute, second)))

    results = []
    for _, value in sorted(found, key=lambda pair: pair[0]):
        if value is not None:
            results.append(value)
    return results


def _build(year, month, day, hour, minute, second) -> datetime | None:
    try:
        return datetime(
            int(year), int(month), int(day), int(hour), int(minute), int(second or 0)
        )
    except ValueError:
        # e.g. 13/45/2026 -- a column of numbers that only looked like a date.
        return None


def find_auth_objects(text: str) -> list[str]:
    """Authorization object names in `text`, de-duplicated, order preserved."""
    seen: dict[str, None] = {}
    for match in _AUTH_OBJECT.finditer(text):
        seen.setdefault(match.group(1), None)
    return list(seen)


def classify_lines(text: str) -> tuple[list[str], list[str]]:
    """Split `text` into (failure lines, clean lines).

    Classification is per line, and a clean phrase wins within its own line.
    That ordering is what distinguishes "No failed authorization checks found"
    from "Authorization check failed" -- a whole-screen substring search cannot,
    because the first string contains the second.
    """
    failures: list[str] = []
    cleans: list[str] = []

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lowered = stripped.lower()
        if any(phrase in lowered for phrase in _NO_FAILURE_PHRASES):
            cleans.append(stripped)
        elif any(phrase in lowered for phrase in _FAILURE_PHRASES):
            failures.append(stripped)

    return failures, cleans


def failure_lines(text: str) -> list[str]:
    """The lines that report an authorization failure. Good evidence to quote."""
    return classify_lines(text)[0]


def looks_like_failure(text: str) -> bool:
    """True if any line reports an authorization failure."""
    return bool(classify_lines(text)[0])


def looks_like_no_failure(text: str) -> bool:
    """True if the screen says there is nothing to report, and nothing contradicts it."""
    failures, cleans = classify_lines(text)
    return bool(cleans) and not failures


# /IWFND/ERROR_LOG opens straight onto an ALV grid -- there is no selection
# screen to fill in. Each row is preceded by an accessibility hint, and its
# cells arrive separated by tabs and newlines:
#
#     To select a row, press the space bar.
#       145 <tab> 1 <tab> 07.12.2026 <tab> 16:13:36 <tab> OTHERUSER01
#
# Parsing those rows and filtering in Python is far steadier than driving
# Dynpro filter dialogs, and it means the log can be attributed to a user even
# though the transaction offers no user filter.
_GATEWAY_ROW_SPLIT = re.compile(r"To select a row[^\n]*\n")
_GATEWAY_DATE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
_GATEWAY_TIME = re.compile(r"^\d{2}:\d{2}(?::\d{2})?$")


def parse_gateway_rows(text: str) -> list[dict]:
    """Rows of the Gateway error-log ALV: timestamp, user, and the raw cells.

    Anchors on the date cell rather than on fixed column positions, because the
    user can reorder or hide ALV columns and a positional parse would then read
    the wrong field.
    """
    rows: list[dict] = []

    for chunk in _GATEWAY_ROW_SPLIT.split(strip_screen_trailer(text))[1:]:
        cells = [cell.strip() for cell in re.split(r"[\n\t]+", chunk) if cell.strip()]

        date_index = next(
            (i for i, cell in enumerate(cells) if _GATEWAY_DATE.match(cell)), None
        )
        if date_index is None:
            continue

        date_cell = cells[date_index]
        time_cell = ""
        user_cell = ""
        if date_index + 1 < len(cells) and _GATEWAY_TIME.match(cells[date_index + 1]):
            time_cell = cells[date_index + 1]
            if date_index + 2 < len(cells):
                user_cell = cells[date_index + 2]

        day, month, year = date_cell.split(".")
        hour, minute, second = (time_cell.split(":") + ["0"])[:3] if time_cell else ("0", "0", "0")
        timestamp = _build(year, month, day, hour, minute, second)
        if timestamp is None:
            continue

        rows.append(
            {
                "timestamp": timestamp,
                "user": user_cell,
                "date": date_cell,
                "time": time_cell,
                "cells": cells[:14],
            }
        )

    return rows


# The Web GUI start page -- the "SAP GUI for HTML / SAP NetWeaver <release>"
# splash you land on when a transaction is refused or has ended. It renders the
# same `.urBdyStd` body as a real Dynpro screen, so readiness checks cannot tell
# the two apart; these markers can.
START_PAGE_MARKERS = ("SAP GUI for HTML", "SAP NetWeaver")

# The GUI's own system-information block, which names the running transaction:
#     System  EXA (200)  /  Client  200  /  User  SUPERUSR
#     Screen  SAPLSLVC_FULLSCREEN/0500  /  Transaction  SU53
#
# Anchored on the preceding `Screen <program>/<dynpro>` rather than on the word
# "Transaction" alone, and that is not fussiness: SU53's own ALV has a "Type"
# column whose value is literally "Transaction", followed by an "Application
# Name" column -- so a bare search matched a *data row* and concluded SU53 was
# showing /IWFND/ERROR_LOG.
#
# `[^\S\n]` is horizontal whitespace -- spaces, tabs *and* the non-breaking
# space this theme separates label from value with. A literal `[ \t]` matched
# the label and then stopped dead on the U+00A0 before the value.
_RUNNING_TRANSACTION = re.compile(
    r"\bScreen\b\s+\S+/\d+\s+Transaction\b[^\S\n]*([A-Z0-9/_]{2,40})", re.IGNORECASE
)


def running_transaction(text: str) -> str:
    """The transaction code the GUI reports on screen, or "" if unreadable.

    Read from the system-information block rather than the title bar: the title
    is a translated description ("Display Authorization Data for User X"),
    while this is the code itself.
    """
    matches = list(_RUNNING_TRANSACTION.finditer(text))
    # Last match: the block sits in the footer, below any screen content.
    return matches[-1].group(1).strip().upper() if matches else ""


def looks_like_start_page(text: str) -> bool:
    """True if the Web GUI splash is on screen instead of a transaction."""
    return sum(marker in text for marker in START_PAGE_MARKERS) >= 2


# Everything the Web GUI renders *after* the Dynpro content: the system
# information block, and the long accessibility blob ("To select a row, press
# the space bar." and its fifty siblings).
#
# Row parsers slice from one anchor to the next, so the final row would
# otherwise run to the end of the text and swallow all of this. Measured on a
# real SU53 capture, the last row's cells came out as:
#
#     ... '/UIF/CHTY', 'Save', 'Emphasized', 'Cancel', 'System', 'EXA (200)',
#         'Client', '200', ... 'User', 'SUPERUSR', ...
#
# The verdict and object survived, because they are read from before the
# junk -- but the evidence for that row showed the *diagnostic* user's name,
# which is the one thing guaranteed to make a reader doubt the capture. It is
# also a latent corruption path: trailing text that happened to hold a failure
# phrase or an object-shaped token would be attributed to a real row.
_TRAILER_MARKERS = (
    # System info: "System  EXA (200)" then "Client  200".
    re.compile(r"\bSystem\b[^\S\n]*\S+[^\S\n]*\(\d+\)[^\S\n]*\n[^\S\n]*Client\b"),
    # The dialog buttons that sit immediately above it.
    re.compile(r"\bSave\s*\n\s*Emphasized\s*\n\s*Cancel\b"),
    # Start of the accessibility boilerplate.
    re.compile(r"EmphasizedPrevious Action"),
)


def strip_screen_trailer(text: str) -> str:
    """`text` up to the Web GUI's own footer, for row parsing.

    Not used by `running_transaction`, which needs exactly the part this
    removes.
    """
    cut = len(text)
    for pattern in _TRAILER_MARKERS:
        match = pattern.search(text)
        if match:
            cut = min(cut, match.start())
    return text[:cut]


# SU53 on this release is not the classic single-screen display -- it is an ALV
# listing every recorded check, one row each:
#
#   07.12.2026 | 16:18:48:883 | examplehost_EXA_01 | Transaction | SU53 |
#   4 | Authorization check not successful | ... | S_GUI | ACTVT | 02
#
# Note the time carries milliseconds as a fourth colon-separated group.
#
# Rows are parsed individually because the whole-screen alternative is wrong in
# a way that is easy to miss: "a failure phrase appears somewhere" AND "a
# timestamp falls in the window" can be satisfied by two *different* rows, so an
# old failure plus an unrelated recent row reads as a failure inside the window.
_SU53_ROW_ANCHOR = re.compile(
    r"(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2}):(\d{2})(?::\d{1,3})?"
)


# SU53's `INT4` column is the AUTHORITY-CHECK return code, and it -- not the
# wording beside it -- is what says whether a check actually failed.
#
#     4   the user has the object, but not the required field values
#     12  the object is not in the user's master record at all
#
# Those two are the authorization failures. Every other non-zero code is a
# different kind of problem and must not be reported as a missing
# authorization: 16 is "no profile entered in user master record", 24 is a field
# name or value specified wrongly by the calling program, 8 is too many
# parameters. Reporting any of those as a denial would send somebody granting
# authorizations that were never the issue.
#
# Measured on this system: across 1,347 rows from 78 captures every row was a 4
# or a 12 -- 1,113 "No authorization in user master record" and 234
# "Authorization check not successful". So on this release the code and the
# wording agree; the code is used because it is the thing that *means* it, and
# because a release wording it differently would otherwise go uncounted.
SU53_FAILURE_CODES = (4, 12)

# A cell holding nothing but a small integer -- a candidate return code.
_SU53_CODE_CELL = re.compile(r"\d{1,2}")


def _is_result_text(cell: str) -> bool:
    """Whether a cell is the row's "Result of Authorization Check" wording."""
    lowered = cell.strip().lower()
    return any(
        phrase in lowered for phrase in (*_FAILURE_PHRASES, *_NO_FAILURE_PHRASES)
    )


def _is_prose(cell: str) -> bool:
    """Whether a cell reads as a sentence rather than a code or identifier.

    Deliberately crude: it is the fallback for result wordings no phrase list
    knows. Field names and values (`ACTVT`, `03`, `RFCDEST`) have no space, so
    they do not qualify.
    """
    return " " in cell.strip() and any(character.isalpha() for character in cell)


def su53_return_code(cells: list[str]) -> int | None:
    """The `INT4` return code of one ALV row, or None if the column is absent.

    Located relative to the result text rather than by column index, because
    empty cells collapse when a screen is split into cells: a row whose Type and
    Application Name are blank has fewer cells than one where they are filled,
    so a fixed index reads a different column from row to row.

    The scan stops at the result text so a *field value* can never be mistaken
    for a return code. Those sit after the verdict, and `12` is a perfectly
    ordinary field value.

    The result text is identified by the known result PHRASES, not by "the first
    cell that reads like prose". That earlier heuristic -- any cell with a space
    and a letter -- aborted the scan on the *Application Name* column, which is
    prose too ("SAP Gateway: Service Groups Metadata"). So every row naming an
    application yielded no code, while bare shell rows worked, and those are
    exactly the wrong way round: the rows that name a service are the per-app
    denials worth reporting. In one observed case a row's
    `S_SERVICE` code 4 -- the OData service that returned 403 -- came back as
    None and the `Auth Error Code` cell read `N/A`.

    That also mattered to the verdict, not just the code: with no code,
    `su53_row_failed` falls back to phrase matching, which counts a 16 or a 24
    as a denial when neither is one.

    What anchors the scan is the ALV's column ORDER: `INT4` is always the cell
    immediately before "Result of Authorization Check". So the code is the
    integer whose NEXT cell is the verdict, which neither a field value (its
    neighbour is another field name) nor a numeric Application Name can satisfy.

    Known phrases are tried first and any prose second, because the wording is
    open-ended -- return code 16 reads "No profile entered in user master
    record", which is in neither phrase list, and anchoring only on the known
    wordings walked straight past it into the field values and returned 1.
    """
    body = cells[2:]  # past the date and time

    def followed_by(index: int, predicate) -> bool:
        return index + 1 < len(body) and predicate(body[index + 1])

    for test in (_is_result_text, _is_prose):
        for index, cell in enumerate(body):
            if _SU53_CODE_CELL.fullmatch(cell) and followed_by(index, test):
                return int(cell)
    return None


def su53_row_failed(
    row: dict, failure_codes: tuple[int, ...] = SU53_FAILURE_CODES
) -> bool:
    """Did this row record an authorization failure?

    The return code decides wherever the ALV shows one. Phrase matching is the
    fallback for a release whose SU53 is a single screen with no `INT4` column,
    where the wording is all there is.
    """
    code = row.get("return_code")
    if code is not None:
        return code in failure_codes
    return bool(row.get("reports_failure"))


def parse_su53_rows(text: str) -> list[dict]:
    """Rows of the SU53 ALV, each with its own timestamp, verdict and objects.

    Anchored on the date/time cell: everything from one timestamp up to the next
    belongs to that row. That holds regardless of how many columns the ALV shows
    or what order they are in.
    """
    text = strip_screen_trailer(text)
    anchors = list(_SU53_ROW_ANCHOR.finditer(text))
    rows: list[dict] = []

    for index, match in enumerate(anchors):
        end = anchors[index + 1].start() if index + 1 < len(anchors) else len(text)
        body = text[match.start() : end]

        day, month, year, hour, minute, second = match.groups()
        timestamp = _build(year, month, day, hour, minute, second)
        if timestamp is None:
            continue

        failures, _ = classify_lines(body)

        # Objects are read from the cells *after* the verdict, not the whole
        # row. The ALV's "Application Name" column sits before it and holds a
        # transaction code -- which for namespaced transactions like
        # /IWFND/ERROR_LOG is indistinguishable from a namespaced authorization
        # object, so scanning the whole row reports the transaction as the
        # object that was denied.
        tail = body
        if failures:
            cut = body.find(failures[-1])
            if cut >= 0:
                tail = body[cut + len(failures[-1]) :]

        objects = find_auth_objects(tail)
        cells = [cell.strip() for cell in re.split(r"[\n\t]+", body) if cell.strip()]
        rows.append(
            {
                "timestamp": timestamp,
                # The AUTHORITY-CHECK return code: 4 and 12 are the
                # authorization failures. None when the ALV has no INT4 column.
                "return_code": su53_return_code(cells),
                # Kept alongside it: the wording, which is the fallback for a
                # release that shows no code, and which is quoted as evidence.
                "reports_failure": bool(failures),
                "result_lines": failures,
                # First object after the verdict is the one that was checked;
                # any that follow are its field names (/UIF/FLEX then /UIF/KEYU).
                "object": objects[0] if objects else "",
                "objects": objects,
                "cells": cells[:20],
            }
        )

    return rows


def su53_failures_in_window(
    rows: list[dict],
    window_start: datetime,
    window_end: datetime,
    failure_codes: tuple[int, ...] = SU53_FAILURE_CODES,
) -> list[dict]:
    """Rows that record an authorization failure and are dated in the window.

    "Record a failure" means an `INT4` return code in `failure_codes` -- 4 or
    12 -- rather than merely a result text that reads like a denial. See
    `SU53_FAILURE_CODES`.
    """
    start = window_start.replace(tzinfo=None)
    end = window_end.replace(tzinfo=None)
    return [
        row
        for row in rows
        if su53_row_failed(row, failure_codes) and start <= row["timestamp"] <= end
    ]


def gateway_page_covers_window(rows: list[dict], window_start: datetime) -> bool:
    """Whether the visible ALV page reaches back far enough to be trusted.

    `/IWFND/ERROR_LOG` is read from the rendered page -- newest first, no
    scrolling -- so it shows the N most recent entries of a **system-wide** log.
    If the oldest row on screen is newer than the window started, the page's
    history begins after the window did, and an entry from the early part of the
    window may have scrolled off. "No entries for this user" is then unprovable,
    not true.

    This matters because the log is shared. Measured on this system: 13 visible
    rows spanning 67 minutes, already carrying nine other users' errors. Running
    several test users concurrently multiplies the arrival rate and shrinks that
    history to minutes -- and the failure direction is the bad one, a `Passed`
    earned by the evidence having scrolled away.

    An empty page covers any window: a log with no rows at all is a real result,
    not a truncated one. The one case this calls uncovered without being
    truncated is a log whose every row is newer than the window -- the system's
    first-ever errors arriving mid-test. Reporting that as unprovable is the
    conservative answer, and the right one: it cannot be distinguished from
    truncation from the page alone.
    """
    if not rows:
        return True
    oldest = min(row["timestamp"] for row in rows)
    return oldest <= window_start.replace(tzinfo=None)


def gateway_rows_for(
    rows: list[dict],
    user: str,
    window_start: datetime,
    window_end: datetime,
) -> list[dict]:
    """Rows belonging to `user` inside the window.

    Both filters matter. The log is shared, so without the user filter another
    user's errors would be reported against this test; and it is long-lived, so
    without the window every previous run's errors would be counted again.
    """
    start = window_start.replace(tzinfo=None)
    end = window_end.replace(tzinfo=None)
    wanted = user.strip().upper()
    return [
        row
        for row in rows
        if row["user"].strip().upper() == wanted and start <= row["timestamp"] <= end
    ]


def datetimes_in_window(
    timestamps: list[datetime],
    window_start: datetime,
    window_end: datetime,
) -> list[datetime]:
    """Subset of `timestamps` falling inside [window_start, window_end].

    Comparison is naive-to-naive; strip tzinfo from the bounds first.
    """
    start = window_start.replace(tzinfo=None)
    end = window_end.replace(tzinfo=None)
    return [ts for ts in timestamps if start <= ts <= end]
