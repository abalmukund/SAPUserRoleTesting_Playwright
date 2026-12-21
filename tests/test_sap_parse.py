"""Offline tests for the Dynpro screen parsers. No SAP system needed."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from fiori.sap_parse import (
    gateway_page_covers_window,
    datetimes_in_window,
    failure_lines,
    find_auth_objects,
    find_datetimes,
    gateway_rows_for,
    looks_like_failure,
    looks_like_no_failure,
    looks_like_start_page,
    parse_gateway_rows,
    running_transaction,
    parse_su53_rows,
    su53_failures_in_window,
    su53_return_code,
    su53_row_failed,
)
from fiori.su53 import Su53Result

# Shaped like a real SU53 result: a failure header, the object and its fields,
# and the transaction/time columns.
SU53_FAILURE = """
Authorization Check Failed

User                 TESTUSER_SD01
Client               100
Transaction          VA02
Date and Time        12/07/2026 14:23:45

The following authorization check failed:
Authorization object  F_BKPF_BUK   Accounting Document: Authorization for Company Codes
  Field  ACTVT   Value 03
  Field  BUKRS   Value 1000

No authorization for company code 1000
"""

SU53_CLEAN = """
Authorization Check

User                 TESTUSER_SD01
No failed authorization checks found for this user.
"""

GATEWAY_LOG_ROWS = """
Timestamp              User            Status  Error Text
07.12.2026 14:23:46    TESTUSER_SD01   403     Forbidden
07.12.2026 14:23:51    TESTUSER_SD01   403     Forbidden
06.12.2026 09:02:11    OTHERUSER       500     Internal Server Error
"""


class TestFindDatetimes:
    def test_parses_american_slashed_format(self):
        found = find_datetimes("Date and Time 12/07/2026 14:23:45")
        assert found == [datetime(2026, 12, 7, 14, 23, 45)]

    def test_parses_european_dotted_format(self):
        found = find_datetimes("07.12.2026 14:23:45")
        assert found == [datetime(2026, 12, 7, 14, 23, 45)]

    def test_parses_iso_format(self):
        found = find_datetimes("2026-12-07 14:23:45")
        assert found == [datetime(2026, 12, 7, 14, 23, 45)]

    def test_seconds_are_optional(self):
        found = find_datetimes("07.12.2026 14:23")
        assert found == [datetime(2026, 12, 7, 14, 23, 0)]

    def test_day_first_flips_slashed_dates_only(self):
        # 07/12/2026 is 12 July with day_first, 7 December without.
        assert find_datetimes("07/12/2026 08:00:00", day_first=True) == [
            datetime(2026, 12, 7, 8, 0, 0)
        ]
        assert find_datetimes("07/12/2026 08:00:00", day_first=False) == [
            datetime(2026, 7, 12, 8, 0, 0)
        ]

    def test_ignores_number_columns_that_only_look_like_dates(self):
        # Month 45 is not a month. Must not raise, must not invent a date.
        assert find_datetimes("13/45/2026 99:99:99") == []

    def test_reads_all_rows_of_a_log_in_screen_order(self):
        found = find_datetimes(GATEWAY_LOG_ROWS)
        assert found == [
            datetime(2026, 12, 7, 14, 23, 46),
            datetime(2026, 12, 7, 14, 23, 51),
            datetime(2026, 12, 6, 9, 2, 11),
        ]

    def test_empty_text_is_fine(self):
        assert find_datetimes("") == []


class TestFindAuthObjects:
    def test_finds_the_object_from_an_su53_screen(self):
        assert "F_BKPF_BUK" in find_auth_objects(SU53_FAILURE)

    def test_finds_s_tcode(self):
        assert find_auth_objects("Authorization object S_TCODE") == ["S_TCODE"]

    def test_excludes_ordinary_upper_case_tokens(self):
        # These are not authorization objects and must not be reported as such:
        # the prefix before the underscore is longer than one character.
        found = find_auth_objects("DYNP_OKCODE ERROR_LOG SELECTION_SCREEN")
        assert found == []

    def test_deduplicates_but_keeps_first_seen_order(self):
        found = find_auth_objects("S_TCODE F_BKPF_BUK S_TCODE M_MATE_WRK")
        assert found == ["S_TCODE", "F_BKPF_BUK", "M_MATE_WRK"]

    def test_finds_custom_z_objects(self):
        assert "Z_CUSTOM" in find_auth_objects("object Z_CUSTOM checked")

    def test_finds_namespaced_objects(self):
        """A live run reported a real denial as "objects denied in-window: []"
        because the object was /UIF/FLEX. A report naming no object is nearly
        useless to whoever has to fix the role."""
        assert find_auth_objects("/UIF/FLEX") == ["/UIF/FLEX"]
        assert "/IWFND/MGW_MGR" in find_auth_objects("object /IWFND/MGW_MGR denied")

    def test_namespaced_and_standard_objects_coexist(self):
        found = find_auth_objects("S_TCODE and /UIF/FLEX and F_BKPF_BUK")

        assert found == ["S_TCODE", "/UIF/FLEX", "F_BKPF_BUK"]


class TestPhraseDetection:
    def test_detects_a_failure_screen(self):
        assert looks_like_failure(SU53_FAILURE) is True

    def test_failure_screen_is_not_reported_as_clean(self):
        # "No authorization for company code 1000" is SAP's denial message. If it
        # were read as "nothing to report", a real denial would vanish from the
        # report and an over-authorization finding would be missed.
        assert looks_like_no_failure(SU53_FAILURE) is False

    def test_detects_a_clean_screen(self):
        assert looks_like_no_failure(SU53_CLEAN) is True

    def test_clean_screen_is_not_a_failure(self):
        # "No failed authorization checks found" contains the substring
        # "failed authorization check", so a whole-screen search gets this wrong.
        assert looks_like_failure(SU53_CLEAN) is False

    def test_a_real_failure_line_wins_over_a_clean_line(self):
        mixed = "No data exists for the selection\nYou are not authorized to use VA02"
        assert looks_like_failure(mixed) is True
        assert looks_like_no_failure(mixed) is False

    def test_is_case_insensitive(self):
        assert looks_like_failure("YOU ARE NOT AUTHORIZED TO USE TRANSACTION VA02")

    def test_quotes_the_lines_that_triggered(self):
        lines = failure_lines(SU53_FAILURE)

        assert any("No authorization for company code 1000" in line for line in lines)
        # The clean-looking header line must not be quoted as evidence.
        assert not any("No failed" in line for line in lines)

    def test_detects_this_releases_su53_result_wording(self):
        """The live SU53 ALV words its verdict in the 'Result of Authorization
        Check' column, and not with the word 'failed'. A screen listing 26 of
        these was read as reporting no failure at all."""
        assert looks_like_failure("Authorization check not successful") is True
        assert looks_like_failure("No authorization in user master record") is True

    def test_this_releases_wording_is_not_read_as_clean(self):
        # "No authorization in user master record" opens with "No authorization",
        # which must not be mistaken for "nothing to report".
        assert looks_like_no_failure("No authorization in user master record") is False

    def test_neither_classification_fires_on_an_unrelated_screen(self):
        text = "Material Master Display\nMaterial 1000-A\nPlant 1010"
        assert looks_like_failure(text) is False
        assert looks_like_no_failure(text) is False


# Shaped like the real /IWFND/ERROR_LOG ALV: an accessibility hint per row,
# then the cells separated by tabs and newlines. Captured from the live system.
GATEWAY_GRID = """SAP Gateway: Error Log
EXA (200)
Menu
	Line
	Entry Number
	Date
	Time
	User
	T100 Error ID
	HTTP Status Code
	Error Text
To select a row, press the space bar.
	145
	1
	07.12.2026
	16:13:36
	OTHERUSER01
To select a row, press the space bar.
	144
	1
	07.12.2026
	16:04:15
	TEST_PCA
To select a row, press the space bar.
	143
	1
	06.12.2026
	09:02:11
	TEST_PCA
"""


class TestParseGatewayRows:
    def test_reads_user_and_timestamp_per_row(self):
        rows = parse_gateway_rows(GATEWAY_GRID)

        assert [(r["user"], r["timestamp"]) for r in rows] == [
            ("OTHERUSER01", datetime(2026, 12, 7, 16, 13, 36)),
            ("TEST_PCA", datetime(2026, 12, 7, 16, 4, 15)),
            ("TEST_PCA", datetime(2026, 12, 6, 9, 2, 11)),
        ]

    def test_column_headers_are_not_mistaken_for_rows(self):
        # The header block contains the words Date/Time/User but no data.
        assert len(parse_gateway_rows(GATEWAY_GRID)) == 3

    def test_empty_grid_yields_no_rows(self):
        header_only = GATEWAY_GRID.split("To select a row")[0]

        assert parse_gateway_rows(header_only) == []

    def test_dates_are_read_day_first(self):
        # SAP European format. 07.12.2026 is 7 December, not 12 July.
        row = parse_gateway_rows(GATEWAY_GRID)[0]

        assert (row["timestamp"].day, row["timestamp"].month) == (7, 12)

    def test_survives_text_with_no_rows_at_all(self):
        assert parse_gateway_rows("nothing here") == []


class TestGatewayRowsFor:
    def test_filters_by_user_and_window(self):
        rows = parse_gateway_rows(GATEWAY_GRID)

        matched = gateway_rows_for(
            rows, "TEST_PCA", datetime(2026, 12, 7, 16, 0), datetime(2026, 12, 7, 16, 10)
        )

        assert [r["time"] for r in matched] == ["16:04:15"]

    def test_excludes_another_users_errors(self):
        """The log is shared. Without the user filter, OTHERUSER01's error at
        16:13 would be reported against this test."""
        rows = parse_gateway_rows(GATEWAY_GRID)

        matched = gateway_rows_for(
            rows, "TEST_PCA", datetime(2026, 12, 7, 16, 0), datetime(2026, 12, 7, 16, 20)
        )

        assert [r["user"] for r in matched] == ["TEST_PCA"]
        assert all(r["user"] != "OTHERUSER01" for r in matched)

    def test_excludes_the_same_users_older_errors(self):
        """The log is long-lived. Yesterday's TEST_PCA error must not count
        towards today's run."""
        rows = parse_gateway_rows(GATEWAY_GRID)

        matched = gateway_rows_for(
            rows, "TEST_PCA", datetime(2026, 12, 7, 16, 0), datetime(2026, 12, 7, 16, 10)
        )

        assert len(matched) == 1
        assert all(r["date"] == "07.12.2026" for r in matched)

    def test_user_match_is_case_insensitive(self):
        rows = parse_gateway_rows(GATEWAY_GRID)

        matched = gateway_rows_for(
            rows, "test_pca", datetime(2026, 12, 1), datetime(2026, 12, 31)
        )

        assert len(matched) == 2

    def test_unknown_user_matches_nothing(self):
        rows = parse_gateway_rows(GATEWAY_GRID)

        assert (
            gateway_rows_for(rows, "NOBODY", datetime(2026, 1, 1), datetime(2027, 1, 1))
            == []
        )


# The Web GUI footer, verbatim from the live system -- note the U+00A0 between
# each label and its value, which is what defeated a `[ \t]` separator.
WEBGUI_FOOTER = (
    "\t\tSystem\t\xa0EXA (200)\t\xa0\n"
    "\t\tClient\t\xa0200\t\xa0\n"
    "\t\tUser\t\xa0SUPERUSR\t\xa0\n"
    "\t\tScreen\t\xa0SAPLSLVC_FULLSCREEN/0500\t\xa0\n"
    "\t\tTransaction\t\xa0SU53\t\xa0\n"
    "\t\tE2E Time\t\xa01785 ms\t\xa0\n"
)

# The splash the GUI shows when a transaction is refused or has ended.
WEBGUI_START_PAGE = """Menu

SAP NetWeaver

SAP GUI for HTML

SAP NetWeaver 758

System: EXA (200)

© 2026 SAP SE
"""


class TestRunningTransaction:
    def test_reads_the_transaction_from_the_footer(self):
        assert running_transaction(WEBGUI_FOOTER) == "SU53"

    def test_a_non_breaking_space_separator_does_not_hide_the_value(self):
        # The separator is U+00A0, not a space. A `[ \t]` pattern matched the
        # label "Transaction" and then found nothing, reporting "unknown".
        assert "\xa0" in WEBGUI_FOOTER
        assert running_transaction(WEBGUI_FOOTER) != ""

    def test_an_alv_data_row_is_not_mistaken_for_the_footer(self):
        """SU53's ALV has a Type column whose value is literally 'Transaction',
        followed by the application name. Searching for the bare word matched
        that row and concluded SU53 was showing /IWFND/ERROR_LOG."""
        screen = (
            "07.12.2026\n\t16:13:39:010\n\tTransaction\n\t/IWFND/ERROR_LOG\n"
            "\tAuthorization check not successful\n" + WEBGUI_FOOTER
        )

        assert running_transaction(screen) == "SU53"

    def test_slash_transactions_are_read_whole(self):
        footer = WEBGUI_FOOTER.replace(
            "Transaction\t\xa0SU53", "Transaction\t\xa0/IWFND/ERROR_LOG"
        )

        assert running_transaction(footer) == "/IWFND/ERROR_LOG"

    def test_a_screen_without_the_block_reports_nothing(self):
        # Unreadable, not wrong -- the caller must not treat "" as a mismatch.
        assert running_transaction(WEBGUI_START_PAGE) == ""
        assert running_transaction("") == ""


class TestLooksLikeStartPage:
    def test_detects_the_splash(self):
        assert looks_like_start_page(WEBGUI_START_PAGE) is True

    def test_a_real_transaction_screen_is_not_the_splash(self):
        assert looks_like_start_page(SU53_FAILURE + WEBGUI_FOOTER) is False

    def test_one_stray_marker_is_not_enough(self):
        # "SAP NetWeaver" alone can appear in boilerplate; two markers are
        # required so a real screen mentioning it once is not misread.
        assert looks_like_start_page("Powered by SAP NetWeaver") is False


# Shaped like the real SU53 ALV on this release: one row per recorded check,
# cells separated by tabs and newlines, time carrying milliseconds as a fourth
# colon-separated group. Captured from the live system.
SU53_GRID = """Display Authorization Data for User SUPERUSR
EXA (200)
Date
	Date/Time
	AS Instance
	Type
	Application Name
	Result of Authorization Check
	Object

07.12.2026
	16:18:48:883
	examplehost_EXA_01
	Transaction
	SU53
	No authorization in user master record
	S_WEBGUI
	ACTVT
	AG

07.12.2026
	16:13:39:010
	examplehost_EXA_01
	Transaction
	/IWFND/ERROR_LOG
	Authorization check not successful
	S_TABU_DIS
	ACTVT
	02

06.12.2026
	09:02:11:004
	examplehost_EXA_01
	Transaction
	VA02
	Authorization check not successful
	F_BKPF_BUK
	BUKRS
	1000
"""


class TestParseSu53Rows:
    def test_reads_one_row_per_recorded_check(self):
        assert len(parse_su53_rows(SU53_GRID)) == 3

    def test_reads_timestamp_object_and_verdict_per_row(self):
        row = parse_su53_rows(SU53_GRID)[0]

        assert row["timestamp"] == datetime(2026, 12, 7, 16, 18, 48)
        assert row["objects"] == ["S_WEBGUI"]
        assert row["reports_failure"] is True
        assert row["result_lines"] == ["No authorization in user master record"]

    def test_milliseconds_do_not_derail_the_time(self):
        # 16:18:48:883 -- a fourth colon-separated group, not a timezone.
        assert parse_su53_rows(SU53_GRID)[0]["timestamp"].second == 48

    def test_each_row_keeps_its_own_object(self):
        rows = parse_su53_rows(SU53_GRID)

        assert [r["objects"] for r in rows] == [
            ["S_WEBGUI"],
            ["S_TABU_DIS"],
            ["F_BKPF_BUK"],
        ]

    def test_column_header_row_is_not_parsed_as_data(self):
        # The header block has no date cell, so it anchors nothing.
        assert all(r["timestamp"].year == 2026 for r in parse_su53_rows(SU53_GRID))

    def test_a_screen_with_no_rows_yields_nothing(self):
        assert parse_su53_rows("Display Authorization Data for User X") == []

    def test_the_transaction_column_is_not_read_as_the_denied_object(self):
        """The ALV's Application Name column sits *before* the verdict and holds
        a transaction code. For namespaced transactions that is indistinguishable
        from a namespaced authorization object, so scanning the whole row names
        the transaction as the thing that was denied."""
        row = parse_su53_rows(SU53_GRID)[1]

        assert "/IWFND/ERROR_LOG" in row["cells"]
        assert row["object"] == "S_TABU_DIS"
        assert "/IWFND/ERROR_LOG" not in row["objects"]

    def test_the_checked_object_is_distinguished_from_its_field_names(self):
        # Verbatim from the live system: /UIF/FLEX is the object, the two that
        # follow are its fields.
        live = """07.12.2026
	16:32:55:421
	examplehost_EXA_01
	12
	No authorization in user master record
	/UIF/FLEX
	/UIF/KEYU
	X
	/UIF/CHTY
"""
        row = parse_su53_rows(live)[0]

        assert row["object"] == "/UIF/FLEX"
        assert row["objects"] == ["/UIF/FLEX", "/UIF/KEYU", "/UIF/CHTY"]


class TestTheFooterIsNotParsedAsData:
    """Row parsers slice to the next anchor, so the last row would otherwise
    swallow everything the Web GUI renders after the Dynpro content."""

    def test_the_last_row_does_not_absorb_the_footer(self):
        rows = parse_su53_rows(SU53_GRID + WEBGUI_FOOTER)

        assert len(rows) == 3
        assert "SUPERUSR" not in " ".join(rows[-1]["cells"])
        assert "EXA (200)" not in " ".join(rows[-1]["cells"])

    def test_the_diagnostic_users_name_never_reaches_a_row(self):
        """SU53's footer names whoever is *running* the transaction -- the
        diagnostic user -- while the data belongs to the test user. Leaking
        that name into a row's evidence is the one thing guaranteed to make a
        reader doubt the capture."""
        rows = parse_su53_rows(SU53_GRID + WEBGUI_FOOTER)

        assert not any("SUPERUSR" in " ".join(row["cells"]) for row in rows)

    def test_the_rows_themselves_are_unchanged(self):
        with_footer = parse_su53_rows(SU53_GRID + WEBGUI_FOOTER)
        without = parse_su53_rows(SU53_GRID)

        assert [r["object"] for r in with_footer] == [r["object"] for r in without]
        assert [r["timestamp"] for r in with_footer] == [r["timestamp"] for r in without]

    def test_a_footer_verdict_phrase_cannot_create_a_false_failure(self):
        """The latent corruption this guards against: trailing text holding a
        failure phrase would be attributed to the last real row."""
        poisoned = (
            SU53_GRID
            + "\nSave\nEmphasized\nCancel\nAuthorization check not successful\n"
        )
        rows = parse_su53_rows(poisoned)

        assert rows[-1]["result_lines"] == ["Authorization check not successful"]
        # ...which is the row's own verdict, not the trailing copy.
        assert len(rows[-1]["result_lines"]) == 1

    def test_the_gateway_grid_is_trimmed_too(self):
        rows = parse_gateway_rows(GATEWAY_GRID + WEBGUI_FOOTER)

        assert len(rows) == 3
        assert "SUPERUSR" not in " ".join(rows[-1]["cells"])

    def test_running_transaction_still_sees_the_footer(self):
        """The trailer strip must not be applied globally: reading the running
        transaction needs exactly the part it removes."""
        assert running_transaction(SU53_GRID + WEBGUI_FOOTER) == "SU53"


class TestSu53FailuresInWindow:
    def test_keeps_only_failing_rows_inside_the_window(self):
        rows = parse_su53_rows(SU53_GRID)

        hits = su53_failures_in_window(
            rows, datetime(2026, 12, 7, 16, 13, 0), datetime(2026, 12, 7, 16, 14, 0)
        )

        assert [r["objects"] for r in hits] == [["S_TABU_DIS"]]

    def test_an_older_failure_does_not_count_towards_this_window(self):
        rows = parse_su53_rows(SU53_GRID)

        hits = su53_failures_in_window(
            rows, datetime(2026, 12, 7, 16, 0, 0), datetime(2026, 12, 7, 17, 0, 0)
        )

        # Yesterday's VA02 denial is excluded even though it is a real failure.
        assert all(r["timestamp"].day == 7 for r in hits)
        assert ["F_BKPF_BUK"] not in [r["objects"] for r in hits]

    def test_a_clean_row_in_the_window_is_not_a_failure(self):
        clean = """07.12.2026
	16:13:39:010
	examplehost_EXA_01
	Transaction
	VA02
	Authorization check was successful
	F_BKPF_BUK
"""
        rows = parse_su53_rows(clean)

        assert len(rows) == 1
        assert rows[0]["reports_failure"] is False
        assert (
            su53_failures_in_window(
                rows, datetime(2026, 12, 7, 16, 0), datetime(2026, 12, 7, 17, 0)
            )
            == []
        )

    def test_a_failure_outside_the_window_plus_a_row_inside_is_not_a_hit(self):
        """The bug row-level parsing exists to prevent: whole-screen matching
        sees a failure phrase *somewhere* and a timestamp in the window
        *somewhere*, and combines two unrelated rows into a false positive."""
        rows = parse_su53_rows(SU53_GRID)

        # Window covering only the clean-free 06.12 row's neighbourhood.
        hits = su53_failures_in_window(
            rows, datetime(2026, 12, 7, 16, 18, 0), datetime(2026, 12, 7, 16, 19, 0)
        )

        assert [r["objects"] for r in hits] == [["S_WEBGUI"]]
        assert len(hits) == 1


class TestDatetimesInWindow:
    def test_keeps_only_timestamps_inside_the_window(self):
        stamps = [
            datetime(2026, 12, 7, 14, 0, 0),
            datetime(2026, 12, 7, 14, 23, 45),
            datetime(2026, 12, 7, 15, 0, 0),
        ]
        inside = datetimes_in_window(
            stamps, datetime(2026, 12, 7, 14, 20, 0), datetime(2026, 12, 7, 14, 30, 0)
        )
        assert inside == [datetime(2026, 12, 7, 14, 23, 45)]

    def test_bounds_are_inclusive(self):
        edge = datetime(2026, 12, 7, 14, 20, 0)
        assert datetimes_in_window([edge], edge, edge) == [edge]

    def test_tolerates_timezone_aware_bounds(self):
        # The window comes from datetime.now().astimezone(); the SU53 timestamps
        # are naive system-clock readings. Mixing them must not raise.
        from datetime import timezone

        stamps = [datetime(2026, 12, 7, 14, 23, 45)]
        inside = datetimes_in_window(
            stamps,
            datetime(2026, 12, 7, 14, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 7, 15, 0, 0, tzinfo=timezone.utc),
        )
        assert inside == stamps


class TestGatewayPageCoverage:
    """The Gateway error log is shared, newest-first, and read without scrolling.

    So "no entries for this user" is only meaningful if the visible page reached
    back past the start of the window. Measured on the live system: 13 rows
    spanning 67 minutes, already carrying nine other users' errors. Run several
    test users at once and that history shrinks to minutes -- and the failure
    direction is the dangerous one, a `Passed` earned by the evidence having
    scrolled away.
    """

    def rows(self, *stamps: str) -> list[dict]:
        return [{"timestamp": datetime.fromisoformat(s), "user": "X"} for s in stamps]

    def test_a_page_reaching_back_before_the_window_is_trusted(self):
        rows = self.rows("2026-12-08T08:59:44", "2026-12-08T10:07:00")
        assert gateway_page_covers_window(rows, datetime(2026, 12, 8, 10, 11))

    def test_a_page_that_starts_after_the_window_is_not_trusted(self):
        """The parallel-run failure: the log churned past the window."""
        rows = self.rows("2026-12-08T10:20:00", "2026-12-08T10:25:00")
        assert not gateway_page_covers_window(rows, datetime(2026, 12, 8, 10, 11))

    def test_the_oldest_row_decides_not_the_newest(self):
        rows = self.rows("2026-12-08T09:00:00", "2026-12-08T23:59:00")
        assert gateway_page_covers_window(rows, datetime(2026, 12, 8, 10, 11))

    def test_a_row_exactly_at_the_window_start_counts_as_covered(self):
        rows = self.rows("2026-12-08T10:11:00")
        assert gateway_page_covers_window(rows, datetime(2026, 12, 8, 10, 11))

    def test_an_empty_log_covers_any_window(self):
        """A log with no rows is a real result, not a truncated page.

        Getting this wrong would turn every clean run on a quiet system into
        Not Executed.
        """
        assert gateway_page_covers_window([], datetime(2026, 12, 8, 10, 11))

    def test_a_timezone_aware_window_start_is_accepted(self):
        """Windows arrive tz-aware; the rows are naive system-clock readings."""
        rows = self.rows("2026-12-08T08:59:44")
        aware = datetime(2026, 12, 8, 10, 11, tzinfo=timezone.utc)
        assert gateway_page_covers_window(rows, aware)

    def test_the_real_measured_page_is_trusted(self):
        """Verbatim from a live run: 13 rows, window opened at 10:11."""
        rows = self.rows(
            "2026-12-08T08:59:44", "2026-12-08T08:59:52", "2026-12-08T09:01:58",
            "2026-12-08T09:22:20", "2026-12-08T09:22:20", "2026-12-08T09:27:02",
            "2026-12-08T09:45:41", "2026-12-08T09:53:46", "2026-12-08T09:59:47",
            "2026-12-08T09:59:48", "2026-12-08T10:02:12", "2026-12-08T10:02:12",
            "2026-12-08T10:07:00",
        )
        assert gateway_page_covers_window(rows, datetime(2026, 12, 8, 10, 11, 4))


# ----------------------------------------------- SU53 return codes (INT4)
#
# The authoritative rule: a check failed if its INT4 return code is 4 or 12.
# 4 means the user holds the object but not the required field values; 12 means
# the object is not in their master record at all. Nothing else is a missing
# authorization -- 16 is a missing profile, 24 a field name or value the calling
# program got wrong, 8 too many parameters -- and reporting one of those as a
# denial sends somebody granting authorizations that were never the issue.
#
# The rows below are the real cell layout, captured from the live ALV:
# Date, Date/Time, AS Instance, [Type], [Application Name], [Check], INT4,
# Result of Authorization Check, ..., Object, Field 1, Value 1, ...
# Blank columns collapse, which is exactly why the code is located relative to
# the result text rather than by a fixed index.

SU53_RC12 = """08.12.2026
\t
16:07:32:095
\t
examplehost_EXA_01
\t
\t
\t
\t
12
\t
No authorization in user master record
\t
\t
\t
\t
/UIF/FLEX
\t
/UIF/KEYU
\t
X
"""

SU53_RC4 = """08.12.2026
\t
16:20:11:001
\t
examplehost_EXA_01
\t
T
\t
ME21N
\t
\t
4
\t
Authorization check not successful
\t
\t
\t
\t
M_BEST_EKG
\t
ACTVT
\t
01
"""

# 16 = "no profile entered in user master record". Not a missing authorization.
SU53_RC16 = SU53_RC4.replace("\n4\n", "\n16\n").replace(
    "Authorization check not successful", "No profile entered in user master record"
)

# The same row shape as SU53_RC4 but with the Application Name SAP actually
# shows for an OData service check -- prose, with spaces and a colon.
#
# Copied from a captured SU53 evidence page.
# SU53_RC4 alone could not catch the bug this guards: its Application Name is
# `ME21N`, a transaction code with no space, so a scan that stopped at "the
# first cell with a space and a letter" sailed past it and read the code. On
# this row that scan stopped on the Application Name itself and reported no
# code at all -- silently, on exactly the rows that name the denied service.
SU53_RC4_ODATA = """15.12.2026
\t
16:08:22:047
\t
examplehost_EXA_01
\t
SAP Gateway: Service Groups Metadata
\t
ZUI_R2R_INVENTORYTYPEREP_0001
\t
\t
4
\t
Authorization check not successful
\t
\t
\t
\t
S_SERVICE
\t
SRV_NAME
\t
97DC98A1BA884FB765419AF54834D6
\t
SRV_TYPE
\t
HT
"""


class TestSu53ReturnCodes:
    def test_the_code_is_read_from_a_row_with_blank_columns(self):
        [row] = parse_su53_rows(SU53_RC12)
        assert row["return_code"] == 12

    def test_the_code_is_read_from_a_row_with_those_columns_filled(self):
        """Type and Application Name are populated here, so the cell count
        differs -- a fixed column index would read the wrong cell."""
        [row] = parse_su53_rows(SU53_RC4)
        assert row["return_code"] == 4

    def test_a_field_value_is_never_mistaken_for_a_return_code(self):
        """`01` sits in Value 1, after the verdict. The scan must stop before it."""
        [row] = parse_su53_rows(SU53_RC4)
        assert row["return_code"] == 4
        assert "01" in row["cells"]

    @pytest.mark.parametrize("code", [4, 12])
    def test_four_and_twelve_are_failures(self, code):
        row = {"return_code": code, "reports_failure": False}
        assert su53_row_failed(row)

    @pytest.mark.parametrize("code", [0, 8, 16, 24, 28, 36])
    def test_every_other_code_is_not_a_failure(self, code):
        """Including codes whose wording reads like a denial.

        `reports_failure` is True here to prove the code overrules the phrase:
        a 16 that says "No profile entered in user master record" is a
        provisioning problem, not a missing authorization.
        """
        row = {"return_code": code, "reports_failure": True}
        assert not su53_row_failed(row)

    def test_a_sixteen_is_not_reported_as_a_denial(self):
        [row] = parse_su53_rows(SU53_RC16)
        assert row["return_code"] == 16
        assert not su53_row_failed(row)

    def test_the_code_is_read_when_the_application_name_is_prose(self):
        """An OData service check names its application in words, not a tcode.

        This is the row that matters most -- `S_SERVICE` code 4 is how a denied
        OData service shows up, and it is what the `Auth Error Code` column is
        for. Reading no code here does not just blank that cell: with
        `return_code` None the verdict falls back to phrase matching, so the
        wording starts deciding what the code is there to decide.
        """
        [row] = parse_su53_rows(SU53_RC4_ODATA)
        assert row["return_code"] == 4
        assert row["object"] == "S_SERVICE"
        assert su53_row_failed(row)

    def test_the_phrase_is_the_fallback_when_there_is_no_code(self):
        """An older SU53 is a single screen with no INT4 column at all."""
        assert su53_row_failed({"return_code": None, "reports_failure": True})
        assert not su53_row_failed({"return_code": None, "reports_failure": False})

    def test_the_codes_that_count_can_be_overridden(self):
        row = {"return_code": 16, "reports_failure": False}
        assert su53_row_failed(row, failure_codes=(4, 12, 16))

    def test_only_failing_codes_land_in_the_window(self):
        from datetime import datetime

        rows = parse_su53_rows(SU53_RC12) + parse_su53_rows(SU53_RC16)
        start = datetime(2026, 12, 8, 16, 0)
        end = datetime(2026, 12, 8, 17, 0)

        failing = su53_failures_in_window(rows, start, end)

        assert [row["return_code"] for row in failing] == [12]


# --------------------------------------- the codes the report column reports
#
# `Su53Result.failure_codes_in_window` is what fills the `Auth Error Code`
# column. Tested here rather than in a live file because it is pure derivation
# from already-parsed rows, so it needs no SAP system -- and because the
# distinction it has to get right (significant rows, not every failing row) is
# the same one `has_failure_in_window` gets right just above it.


class TestFailureCodesInWindow:
    def test_it_reads_the_rows_that_decide_the_verdict(self):
        result = Su53Result(
            user="U1",
            rows_read=2,
            significant_failing_rows=[
                {"return_code": 12, "object": "S_SERVICE"},
                {"return_code": 4, "object": "F_BKPF_BUK"},
            ],
        )

        # Sorted, so two rows denied on the same codes produce the same cell
        # whatever order SU53 listed them in.
        assert result.failure_codes_in_window == [4, 12]

    def test_shell_noise_is_excluded(self):
        """The invariant that makes the column agree with the verdict column.

        `failing_rows_in_window` includes the objects the Fiori shell checks on
        every navigation regardless of user or app; those are excluded from
        `has_failure_in_window` on purpose. A code sourced from them would put
        a code beside a `Passed`.
        """
        result = Su53Result(
            user="U1",
            rows_read=2,
            failing_rows_in_window=[
                {"return_code": 4, "object": "/UIF/FLEX"},   # shell noise
                {"return_code": 12, "object": "S_SERVICE"},
            ],
            significant_failing_rows=[{"return_code": 12, "object": "S_SERVICE"}],
        )

        assert result.failure_codes_in_window == [12]
        assert result.has_failure_in_window

    def test_duplicates_collapse(self):
        result = Su53Result(
            user="U1",
            rows_read=3,
            significant_failing_rows=[
                {"return_code": 12, "object": "S_SERVICE"},
                {"return_code": 12, "object": "S_TCODE"},
                {"return_code": 12, "object": "S_START"},
            ],
        )

        assert result.failure_codes_in_window == [12]

    def test_a_failure_with_no_code_yields_no_codes(self):
        """An older, single-screen SU53: a real failure, no INT4 column.

        The list is empty but the failure is real, which is why the caller
        writes `AUTH_CODE_NONE` here rather than treating empty as "clean".
        """
        result = Su53Result(
            user="U1",
            rows_read=0,
            reports_failure=True,
            timestamps_in_window=[datetime(2026, 12, 8, 16, 7, 32)],
        )

        assert result.failure_codes_in_window == []
        assert result.has_failure_in_window

    def test_a_clean_screen_yields_no_codes(self):
        result = Su53Result(user="U1", rows_read=5)

        assert result.failure_codes_in_window == []
        assert not result.has_failure_in_window

    def test_a_row_whose_code_is_none_is_skipped_not_crashed_on(self):
        """Mixed rows: one parsed a code, one did not. `None` must not sort."""
        result = Su53Result(
            user="U1",
            rows_read=2,
            significant_failing_rows=[
                {"return_code": None, "object": "S_SERVICE"},
                {"return_code": 4, "object": "F_BKPF_BUK"},
            ],
        )

        assert result.failure_codes_in_window == [4]

    def test_the_codes_reach_the_evidence_manifest(self):
        """The manifest is the authoritative record, so the sheet's cell has to
        be reconstructible from it without re-reading the screen."""
        result = Su53Result(
            user="U1",
            rows_read=1,
            significant_failing_rows=[{"return_code": 12, "object": "S_SERVICE"}],
        )

        assert result.to_dict()["failure_codes_in_window"] == [12]
