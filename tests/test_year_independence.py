"""Nothing in the date handling may depend on which year it is running in.

Every fixture in this suite carries a fixed date, and the SU53 and Gateway
parsers are the only things standing between a recorded timestamp and the row
it gets attributed to. A year hardcoded anywhere in that path -- in a regex, in
a format string, in a two-digit-year assumption -- would not fail on the day it
was written. It would fail on 1 January, quietly, by attributing a denial to
the wrong row or by finding no rows at all.

So this file asserts the property directly rather than trusting that no literal
crept in. It is deliberately NOT named after a particular year: the point is
that no year is special, and a file called `test_2027` would read as a one-off
and be stale the following January.

The nastiest case is here too: a row that runs at 23:58 on 31 December gets a
padded window whose two ends fall in different years, and both ends are written
into separate Dynpro fields on the Gateway selection screen.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from fiori.evidence import TimeWindow
from fiori.gateway_log import DATE_FORMAT, TIME_FORMAT
from fiori.sap_parse import (
    datetimes_in_window,
    find_datetimes,
    gateway_rows_for,
    parse_gateway_rows,
)

# A leap year is in here on purpose: 29 February only exists in some of them,
# and a parser that built dates by substituting a year would raise on it.
YEARS = [2026, 2027, 2028, 2031, 2099]


def gateway_grid(*rows: tuple[str, str, str, str]) -> str:
    """The ALV as the Web GUI renders it: a hint per row, one cell per line."""
    out = ["SAP Gateway: Error Log"]
    for entry, date, time, user in rows:
        out.append("To select a row, press the space bar.")
        out.append(f"\t{entry}\n\t1\n\t{date}\n\t{time}\n\t{user}")
    return "\n".join(out) + "\n"


class TestTimestampParsing:
    """The three formats SAP renders, in any year."""

    @pytest.mark.parametrize("year", YEARS)
    def test_a_dotted_date_parses_in_any_year(self, year):
        assert find_datetimes(f"07.12.{year} 14:23:45") == [
            datetime(year, 12, 7, 14, 23, 45)
        ]

    @pytest.mark.parametrize("year", YEARS)
    def test_an_iso_date_parses_in_any_year(self, year):
        assert find_datetimes(f"{year}-12-07 14:23:45") == [
            datetime(year, 12, 7, 14, 23, 45)
        ]

    def test_a_leap_day_parses(self):
        """29 February exists in 2028 and not in 2027."""
        assert find_datetimes("29.02.2028 09:00:00") == [
            datetime(2028, 2, 29, 9, 0, 0)
        ]

    def test_the_year_is_read_rather_than_assumed(self):
        """Two timestamps a decade apart stay a decade apart."""
        found = find_datetimes("07.12.2026 14:23:45 and 07.12.2036 14:23:45")

        assert [d.year for d in found] == [2026, 2036]


class TestTheGatewayGridAcrossNewYear:
    """A log read just after midnight on 1 January holds both years."""

    GRID = gateway_grid(
        ("146", "01.01.2027", "00:00:12", "TESTUSER9"),
        ("145", "31.12.2026", "23:59:48", "TESTUSER9"),
    )

    def test_both_rows_are_parsed(self):
        assert len(parse_gateway_rows(self.GRID)) == 2

    def test_their_timestamps_keep_their_own_years(self):
        rows = parse_gateway_rows(self.GRID)

        assert [r["timestamp"] for r in rows] == [
            datetime(2027, 1, 1, 0, 0, 12),
            datetime(2026, 12, 31, 23, 59, 48),
        ]

    def test_a_window_opened_last_year_still_claims_both(self):
        """The whole point: neither row is lost because the year ticked over."""
        rows = parse_gateway_rows(self.GRID)
        start = datetime(2026, 12, 31, 23, 55)
        end = datetime(2027, 1, 1, 0, 5)

        matched = gateway_rows_for(rows, "TESTUSER9", start, end)

        assert len(matched) == 2

    def test_a_row_outside_it_is_still_excluded(self):
        """Guards the opposite error: a window that swallows everything."""
        rows = parse_gateway_rows(self.GRID)
        start = datetime(2027, 1, 1, 0, 0, 0)
        end = datetime(2027, 1, 1, 0, 5, 0)

        matched = gateway_rows_for(rows, "TESTUSER9", start, end)

        assert [r["timestamp"] for r in matched] == [datetime(2027, 1, 1, 0, 0, 12)]


class TestAWindowThatStraddlesNewYear:
    """A row running at 23:58 on 31 December."""

    @staticmethod
    def straddling() -> tuple[datetime, datetime]:
        started = datetime(2026, 12, 31, 23, 58, tzinfo=timezone.utc)
        window = TimeWindow(
            started_at=started,
            ended_at=started + timedelta(minutes=3),
            not_before=started - timedelta(minutes=1),
        )
        return window.padded(minutes=10)

    def test_its_two_ends_fall_in_different_years(self):
        start, end = self.straddling()

        assert (start.year, end.year) == (2026, 2027)

    def test_each_end_is_formatted_from_its_own_date(self):
        """The selection screen takes the two dates in separate fields, so a
        shared year would put 31.12.2027 or 01.01.2026 into one of them."""
        start, end = self.straddling()

        assert start.strftime(DATE_FORMAT) == "31.12.2026"
        assert end.strftime(DATE_FORMAT) == "01.01.2027"

    def test_the_times_cross_midnight(self):
        """The backward pad is clamped to `not_before` (23:57), so the start
        stays in the old year rather than being padded back to 23:48."""
        start, end = self.straddling()

        assert start.strftime(TIME_FORMAT) == "23:57:00"
        assert end.strftime(TIME_FORMAT) == "00:11:00"

    def test_a_next_year_timestamp_falls_inside_it(self):
        """Naive, as the parsers produce: `datetimes_in_window` compares
        naive-to-naive and strips tzinfo from the bounds itself."""
        start, end = self.straddling()
        inside = datetime(2027, 1, 1, 0, 0, 12)

        assert datetimes_in_window([inside], start, end) == [inside]


class TestNoYearIsHardcoded:
    """A regex pinned to `202x` would pass every test above and still rot."""

    @pytest.mark.parametrize("year", YEARS)
    def test_the_same_instant_parses_identically_whatever_the_year(self, year):
        grid = gateway_grid(("1", f"07.12.{year}", "16:13:36", "TESTUSER9"))

        rows = parse_gateway_rows(grid)

        assert len(rows) == 1
        assert rows[0]["timestamp"] == datetime(year, 12, 7, 16, 13, 36)
