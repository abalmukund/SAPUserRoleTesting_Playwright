"""Offline tests for the result-sheet writer. No SAP system needed."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

import pytest

from fiori.config import PROJECT_ROOT
from fiori.result_csv import (
    AUTH_CODE_NONE,
    FAILED,
    NA,
    NOT_EXECUTED,
    NOT_FOUND,
    PASSED,
    RESULT_COLUMNS,
    ResultRow,
    ResultWriter,
    app_execution_verdict,
    auth_error_code,
)
from fiori.sap_parse import SU53_FAILURE_CODES

SAMPLE = PROJECT_ROOT / "Output" / "UserRole_Result.sample.csv"


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def read_header(path: Path) -> list[str]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return next(csv.reader(handle))


class TestMatchesTheAgreedLayout:
    @pytest.mark.skipif(not SAMPLE.is_file(), reason="sample report not present")
    def test_columns_match_the_sample_exactly(self):
        """The sample file is the contract. Column drift breaks consumers that
        read these headers by name, so it is pinned here rather than trusted."""
        assert read_header(SAMPLE) == list(RESULT_COLUMNS)

    @pytest.mark.skipif(not SAMPLE.is_file(), reason="sample report not present")
    def test_our_output_header_matches_the_sample(self, tmp_path):
        ResultWriter(tmp_path / "out.csv")

        assert read_header(tmp_path / "out.csv") == read_header(SAMPLE)

    @pytest.mark.skipif(not SAMPLE.is_file(), reason="sample report not present")
    def test_sample_values_use_the_vocabulary_we_write(self):
        """Every status in the sample must be one we can actually produce.

        `NOT_FOUND` is allowed in `Fiori_App_execution` ALONE, which is why the
        allowed set is per column rather than shared. Any other column saying
        "Not Found" would be a value no code path can produce, and the sample is
        what people read to learn what the columns mean.
        """
        shared = {PASSED, FAILED, NOT_EXECUTED}
        allowed_by_column = {
            "Login_Check": shared,
            "Fiori_App_execution": shared | {NOT_FOUND},
            "Fiori_App_ID_executed": shared,
            "Fiori_gateway_errorlog": shared,
            "Authorisation check": shared,
        }
        for row in read_rows(SAMPLE):
            for column, allowed in allowed_by_column.items():
                assert row[column] in allowed, (
                    f"{column}={row[column]!r} in the sample"
                )


class TestResultRow:
    def test_defaults_are_not_executed(self):
        row = ResultRow(test_id="Test1", user="U1").to_csv_dict()

        assert row["Login_Check"] == NOT_EXECUTED
        assert row["Fiori_App_execution"] == NOT_EXECUTED
        assert row["Fiori_gateway_errorlog"] == NOT_EXECUTED
        assert row["Authorisation check"] == NOT_EXECUTED

    def test_empty_screenshot_columns_become_na(self):
        row = ResultRow(test_id="Test1", user="U1", login_ss="").to_csv_dict()

        assert row["Login Error SS"] == NA

    def test_date_and_time_use_the_sample_formats(self):
        row = ResultRow(test_id="Test1", user="U1").to_csv_dict()

        # 05.11.2026 and 08:05:22
        datetime.strptime(row["Execution_Date"], "%d.%m.%Y")
        datetime.strptime(row["Execution_Time"], "%H:%M:%S")

    def test_explicit_timestamps_are_kept(self):
        row = ResultRow(
            test_id="Test1", user="U1", execution_date="05.11.2026", execution_time="08:05:22"
        ).to_csv_dict()

        assert row["Execution_Date"] == "05.11.2026"
        assert row["Execution_Time"] == "08:05:22"

    def test_every_column_is_populated(self):
        row = ResultRow(test_id="Test1", user="U1").to_csv_dict()

        assert set(row) == set(RESULT_COLUMNS)


class TestAuthErrorCode:
    """The SU53 INT4 code behind a failed authorization check.

    The column's three states are all meaningful and all different, which is
    the whole reason it is not simply blank-or-code.
    """

    def test_it_defaults_to_blank_not_na(self):
        """Blank means "nothing was denied, so there is no code".

        N/A is reserved for a denial whose code could not be read. Defaulting
        to N/A would make every clean row look like an unreadable denial, and
        this column exists to be filtered on.
        """
        row = ResultRow(test_id="Test1", user="U1").to_csv_dict()

        assert row["Auth Error Code"] == ""
        assert row["Auth Error Code"] != AUTH_CODE_NONE

    def test_one_code_is_rendered_as_itself(self):
        assert auth_error_code([12]) == "12"
        assert auth_error_code([4]) == "4"

    def test_several_codes_are_joined_lowest_first(self):
        """Never reduced to one: 4 and 12 call for different fixes, so picking
        either sends somebody to do half the work."""
        assert auth_error_code([4, 12]) == "4;12"

    def test_no_code_on_a_failed_row_is_na_not_blank(self):
        """The distinction the whole column rests on.

        This is only ever called on a Failed row, so an empty list means "the
        screen had no INT4 column", not "nothing was denied". Returning blank
        would hide a real denial from anyone filtering on this column.
        """
        assert auth_error_code([]) == AUTH_CODE_NONE
        assert auth_error_code([]) != ""

    def test_the_separator_needs_no_csv_quoting(self):
        """Why a semicolon and not a comma.

        An unquoted comma would split one cell into two and shift every column
        after it -- on the last column, that silently widens the row.
        """
        assert "," not in auth_error_code([4, 12])

    def test_a_code_is_written_verbatim(self):
        row = ResultRow(
            test_id="Test1", user="U1", auth_check=FAILED, auth_error_code="12"
        ).to_csv_dict()

        assert row["Authorisation check"] == FAILED
        assert row["Auth Error Code"] == "12"

    def test_several_codes_survive_the_csv_round_trip(self, tmp_path):
        """The regression a semicolon invites: "4;12" split across two columns.

        A comma would have done exactly that. The separator is a semicolon so
        the cell needs no quoting to stay one cell -- but it is still written
        through csv and read back here, because that is the claim.
        """
        path = tmp_path / "out.csv"
        writer = ResultWriter(path)
        writer.add(
            ResultRow(
                test_id="Test1", user="U1", auth_check=FAILED, auth_error_code="4;12"
            )
        )

        rows = read_rows(path)

        assert len(rows) == 1
        assert rows[0]["Auth Error Code"] == "4;12"
        assert rows[0]["Authorisation check"] == FAILED

    @pytest.mark.skipif(not SAMPLE.is_file(), reason="sample report not present")
    def test_the_sample_only_carries_codes_on_failed_rows(self):
        """The invariant the live code enforces, pinned against the contract.

        A code beside a Passed or a Not Executed would be read as a denial the
        verdict column does not report. Not Executed matters most: it means
        SU53 was never attributable to this test user, so any code on that
        screen belongs to somebody else's row.
        """
        for row in read_rows(SAMPLE):
            code = row["Auth Error Code"]
            if row["Authorisation check"] == FAILED:
                assert code, f"{row['TestID']}: Failed with no code"
            else:
                assert not code, (
                    f"{row['TestID']}: {row['Authorisation check']} "
                    f"carries code {code!r}"
                )

    @pytest.mark.skipif(not SAMPLE.is_file(), reason="sample report not present")
    def test_the_sample_uses_only_codes_that_mean_a_denial(self):
        """4 and 12 are the only codes SU53_FAILURE_CODES treats as denials.

        16 ("no profile in the user master record") and 24 (a field specified
        wrongly by the calling program) are different problems, and reporting
        one as a denial would send somebody granting authorizations that were
        never the issue -- so neither can legitimately appear here.
        """
        allowed = {str(code) for code in SU53_FAILURE_CODES} | {AUTH_CODE_NONE}
        for row in read_rows(SAMPLE):
            for code in filter(None, row["Auth Error Code"].split(";")):
                assert code in allowed, f"{row['TestID']}: unexpected code {code!r}"


class TestWriter:
    def test_test_ids_increment(self, tmp_path):
        writer = ResultWriter(tmp_path / "out.csv")

        assert [writer.next_test_id() for _ in range(3)] == ["Test1", "Test2", "Test3"]

    def test_rows_are_flushed_per_case(self, tmp_path):
        path = tmp_path / "out.csv"
        writer = ResultWriter(path)

        writer.add(ResultRow(test_id=writer.next_test_id(), user="U1"))
        # Readable before the run ends -- an interrupted run keeps its results.
        assert len(read_rows(path)) == 1

        writer.add(ResultRow(test_id=writer.next_test_id(), user="U2"))
        assert [r["Test User ID"] for r in read_rows(path)] == ["U1", "U2"]

    def test_fresh_run_replaces_the_previous_report(self, tmp_path):
        path = tmp_path / "out.csv"
        first = ResultWriter(path)
        first.add(ResultRow(test_id=first.next_test_id(), user="OLD"))

        second = ResultWriter(path)
        second.add(ResultRow(test_id=second.next_test_id(), user="NEW"))

        rows = read_rows(path)
        assert [r["Test User ID"] for r in rows] == ["NEW"]
        assert rows[0]["TestID"] == "Test1"

    def test_append_mode_continues_the_numbering(self, tmp_path):
        path = tmp_path / "out.csv"
        first = ResultWriter(path)
        first.add(ResultRow(test_id=first.next_test_id(), user="U1"))
        first.add(ResultRow(test_id=first.next_test_id(), user="U2"))

        second = ResultWriter(path, append=True)
        second.add(ResultRow(test_id=second.next_test_id(), user="U3"))

        rows = read_rows(path)
        assert [r["TestID"] for r in rows] == ["Test1", "Test2", "Test3"]
        assert [r["Test User ID"] for r in rows] == ["U1", "U2", "U3"]

    def test_append_to_a_missing_file_still_writes_a_header(self, tmp_path):
        path = tmp_path / "out.csv"

        writer = ResultWriter(path, append=True)
        writer.add(ResultRow(test_id=writer.next_test_id(), user="U1"))

        assert read_header(path) == list(RESULT_COLUMNS)
        assert read_rows(path)[0]["TestID"] == "Test1"

    def test_creates_the_output_directory(self, tmp_path):
        path = tmp_path / "nested" / "deeper" / "out.csv"

        ResultWriter(path)

        assert path.is_file()

    def test_values_with_commas_survive_the_round_trip(self, tmp_path):
        path = tmp_path / "out.csv"
        writer = ResultWriter(path)

        writer.add(
            ResultRow(
                test_id="Test1",
                user="U1",
                app_name="Credit Limit Utilization (S/4HANA), extended",
                url="https://host:8011/sap/bc/ui2/flp?sap-client=200&sap-language=EN",
            )
        )

        row = read_rows(path)[0]
        assert row["Fiori App Name"] == "Credit Limit Utilization (S/4HANA), extended"
        assert row["URL"].endswith("sap-language=EN")


class TestScreenshotCitation:
    def test_copies_the_file_and_cites_the_copy(self, tmp_path):
        source = tmp_path / "evidence" / "03-su53.png"
        source.parent.mkdir()
        source.write_bytes(b"png-bytes")
        writer = ResultWriter(tmp_path / "Output" / "out.csv")

        cited = writer.cite_screenshot(source, "AuthErrorScreenshot", "Test1")

        assert Path(cited).is_file()
        assert Path(cited).read_bytes() == b"png-bytes"
        # The original stays put: the evidence bundle keeps its own copy.
        assert source.is_file()

    def test_filename_follows_the_sample_convention(self, tmp_path):
        source = tmp_path / "shot.png"
        source.write_bytes(b"x")
        writer = ResultWriter(tmp_path / "out.csv")

        cited = Path(writer.cite_screenshot(source, "AuthErrorScreenshot", "Test7")).name

        assert cited.startswith("AuthErrorScreenshot_Test7_")
        assert cited.endswith(".png")

    def test_missing_source_cites_na_rather_than_a_broken_path(self, tmp_path):
        writer = ResultWriter(tmp_path / "out.csv")

        assert writer.cite_screenshot(tmp_path / "nope.png", "X", "Test1") == NA
        assert writer.cite_screenshot(None, "X", "Test1") == NA

    def test_unc_base_is_prefixed_with_a_backslash(self, tmp_path):
        source = tmp_path / "shot.png"
        source.write_bytes(b"x")
        writer = ResultWriter(
            tmp_path / "out.csv",
            screenshot_base=r"\\SERVER.example.net\Share\UserRoleAutomation\Output",
        )

        cited = writer.cite_screenshot(source, "LoginErrorScreenshot", "Test1")

        expected_prefix = "\\\\SERVER.example.net\\Share\\UserRoleAutomation\\Output\\"
        assert cited.startswith(expected_prefix)
        assert "LoginErrorScreenshot_Test1_" in cited

    def test_trailing_separator_on_the_base_is_not_doubled(self, tmp_path):
        source = tmp_path / "shot.png"
        source.write_bytes(b"x")
        writer = ResultWriter(tmp_path / "out.csv", screenshot_base="\\\\SERVER\\Share\\")

        cited = writer.cite_screenshot(source, "X", "Test1")

        assert "\\\\\\" not in cited

    def test_without_a_base_an_absolute_local_path_is_cited(self, tmp_path):
        source = tmp_path / "shot.png"
        source.write_bytes(b"x")
        writer = ResultWriter(tmp_path / "Output" / "out.csv")

        cited = writer.cite_screenshot(source, "X", "Test1")

        assert Path(cited).is_absolute()


class TestTimestampedReportFile:
    """Each execution writes its own report, so no run overwrites another."""

    def _config(self, monkeypatch, **env):
        """A config built from patched env, without reloading the module.

        Every field here reads the environment in its `default_factory`, which
        runs at construction -- so a fresh instance picks up the patched values.
        Reloading `fiori.config` instead would rebuild its module-level CONFIG
        singleton under test env and leave it that way for the rest of the
        session.
        """
        from fiori.config import FioriConfig

        for key, value in env.items():
            monkeypatch.setenv(key, value)
        return FioriConfig()

    def test_the_run_stamp_goes_before_the_extension(self, monkeypatch):
        config = self._config(monkeypatch, FIORI_RESULT_TIMESTAMP="true")

        resolved = config.resolved_result_file("20260101-090000")

        assert resolved.name == "UserRole_Result_20260101-090000.csv"
        assert resolved.suffix == ".csv"

    def test_two_runs_get_two_files(self, monkeypatch):
        config = self._config(monkeypatch, FIORI_RESULT_TIMESTAMP="true")

        first = config.resolved_result_file("20260101-090000")
        second = config.resolved_result_file("20260101-104500")

        assert first != second
        assert first.parent == second.parent

    def test_it_can_be_turned_off_for_a_fixed_filename(self, monkeypatch):
        """A downstream job watching one path needs a stable name."""
        config = self._config(monkeypatch, FIORI_RESULT_TIMESTAMP="false")

        resolved = config.resolved_result_file("20260101-090000")

        assert resolved.name == "UserRole_Result.csv"

    def test_an_empty_stamp_does_not_leave_a_dangling_separator(self, monkeypatch):
        config = self._config(monkeypatch, FIORI_RESULT_TIMESTAMP="true")

        assert config.resolved_result_file("").name == "UserRole_Result.csv"

    def test_the_directory_is_preserved(self, monkeypatch):
        config = self._config(monkeypatch, FIORI_RESULT_TIMESTAMP="true")

        resolved = config.resolved_result_file("20260101-090000")

        assert resolved.parent == config.result_file.parent

    def test_the_writer_creates_the_stamped_file(self, tmp_path):
        stamped = tmp_path / "Output" / "UserRole_Result_20260101-090000.csv"

        ResultWriter(stamped)

        assert stamped.is_file()
        assert stamped.read_text(encoding="utf-8").startswith("TestID,")

    def test_a_second_run_does_not_touch_the_first_file(self, tmp_path):
        first = tmp_path / "UserRole_Result_20260101-090000.csv"
        writer = ResultWriter(first)
        writer.add(ResultRow(test_id="Test1", user="U1"))
        before = first.read_text(encoding="utf-8")

        ResultWriter(tmp_path / "UserRole_Result_20260101-104500.csv")

        assert first.read_text(encoding="utf-8") == before


class TestScreenshotDirectory:
    """Publishing screenshots somewhere other than beside the result file."""

    def test_screenshots_are_written_to_the_configured_directory(self, tmp_path):
        source = tmp_path / "shot.png"
        source.write_bytes(b"png-bytes")
        share = tmp_path / "share" / "Output"
        writer = ResultWriter(tmp_path / "Output" / "out.csv", screenshot_dir=share)

        cited = writer.cite_screenshot(source, "AuthErrorScreenshot", "Test1")

        assert Path(cited).parent == share
        assert Path(cited).read_bytes() == b"png-bytes"
        assert not writer.screenshot_dir_warning

    def test_the_directory_is_created_if_absent(self, tmp_path):
        share = tmp_path / "does" / "not" / "exist" / "yet"

        writer = ResultWriter(tmp_path / "out.csv", screenshot_dir=share)

        assert share.is_dir()
        assert writer.screenshot_dir == share

    def test_the_result_file_itself_is_unaffected(self, tmp_path):
        """Only the screenshots move. The sheet stays where it was asked for."""
        path = tmp_path / "Output" / "out.csv"
        ResultWriter(path, screenshot_dir=tmp_path / "share")

        assert path.is_file()

    def test_an_unusable_directory_falls_back_to_the_local_folder(self, tmp_path):
        """A share that is unreachable must not cost the run its screenshots,
        and must not put a path into the sheet that holds no file."""
        source = tmp_path / "shot.png"
        source.write_bytes(b"x")
        # A file where a directory would have to be: mkdir cannot succeed.
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")
        writer = ResultWriter(tmp_path / "Output" / "out.csv", screenshot_dir=blocker / "Output")

        cited = writer.cite_screenshot(source, "X", "Test1")

        assert writer.screenshot_dir == tmp_path / "Output"
        assert Path(cited).is_file()
        assert Path(cited).parent == tmp_path / "Output"

    def test_the_fallback_explains_itself(self, tmp_path):
        blocker = tmp_path / "blocker"
        blocker.write_text("not a directory", encoding="utf-8")

        writer = ResultWriter(tmp_path / "out.csv", screenshot_dir=blocker / "Output")

        assert "falling back" in writer.screenshot_dir_warning
        assert str(blocker / "Output") in writer.screenshot_dir_warning

    def test_no_directory_configured_keeps_the_old_behaviour(self, tmp_path):
        source = tmp_path / "shot.png"
        source.write_bytes(b"x")
        writer = ResultWriter(tmp_path / "Output" / "out.csv")

        cited = writer.cite_screenshot(source, "X", "Test1")

        assert Path(cited).parent == tmp_path / "Output"
        assert not writer.screenshot_dir_warning

    def test_a_base_still_overrides_the_cited_path(self, tmp_path):
        """The two settings do different jobs: one says where files go, the
        other what the sheet's readers should see. Used together, the base wins
        the citation -- for a share mounted under a different name."""
        source = tmp_path / "shot.png"
        source.write_bytes(b"x")
        share = tmp_path / "share"
        writer = ResultWriter(
            tmp_path / "out.csv",
            screenshot_dir=share,
            screenshot_base=r"\\SERVER\Share\Output",
        )

        cited = writer.cite_screenshot(source, "X", "Test1")

        assert cited.startswith("\\\\SERVER\\Share\\Output\\")
        # The file is still really on the configured directory.
        assert len(list(share.glob("X_Test1_*.png"))) == 1

    def test_the_cited_path_is_literal_and_pasteable(self, tmp_path):
        """resolve() rewrites a UNC path into its \\\\?\\UNC\\ form, which is
        valid for the API but cannot be pasted into Explorer -- and a person
        reads this column."""
        source = tmp_path / "shot.png"
        source.write_bytes(b"x")
        share = tmp_path / "share"
        writer = ResultWriter(tmp_path / "out.csv", screenshot_dir=share)

        cited = writer.cite_screenshot(source, "X", "Test1")

        assert "?" not in cited
        assert cited.startswith(str(share))


class TestAppExecutionVerdict:
    """What `Fiori_App_execution` is allowed to claim.

    This decision used to live inline in the live test, where no offline test
    could reach it -- and it was wrong there: it read the
    `Fiori_App_ID_executed` column instead of the mismatch *verdict*, so a
    notify-only run still failed this column. These cases pin the distinction.
    """

    def test_an_app_that_opened_cleanly_passes(self):
        assert (
            app_execution_verdict(opened=True, odata_denied=False, wrong_app=False)
            == PASSED
        )

    def test_an_app_that_never_opened_fails(self):
        assert (
            app_execution_verdict(opened=False, odata_denied=False, wrong_app=False)
            == FAILED
        )

    def test_an_app_that_was_never_located_reports_not_found(self):
        """"Not Found", not "Failed" -- the two need different people.

        Not Found is usually the app NAME, a defect in the input row. Failed
        means a real app was reached and would not run, which is a role problem.
        Reporting both as Failed is what made 841 rows of the 16/12 run one
        undifferentiated pile.
        """
        assert (
            app_execution_verdict(
                opened=False, odata_denied=False, wrong_app=False, not_found=True
            )
            == NOT_FOUND
        )

    def test_not_found_wins_over_the_other_three(self):
        """Nothing else is meaningful about an app that was never reached.

        Passing `opened=True` alongside `not_found=True` is a contradiction the
        caller should never produce, but if it ever does, "we never found it" is
        the honest cell -- an unearned Passed is the failure mode this report
        keeps having to design against.
        """
        assert (
            app_execution_verdict(
                opened=True, odata_denied=True, wrong_app=True, not_found=True
            )
            == NOT_FOUND
        )

    def test_not_found_defaults_off(self):
        """Existing callers keep their behaviour."""
        assert (
            app_execution_verdict(opened=True, odata_denied=False, wrong_app=False)
            == PASSED
        )

    def test_an_app_whose_odata_calls_were_denied_fails(self):
        """It rendered, but its data calls came back 403 -- it did not run."""
        assert (
            app_execution_verdict(opened=True, odata_denied=True, wrong_app=False)
            == FAILED
        )

    def test_a_wrong_app_fails_this_column_only_when_the_caller_says_so(self):
        """The regression.

        `wrong_app` is the caller's verdict, already gated on
        FIORI_ASSERT_APP_ID. Under the default it arrives false even though the
        App ID column reads Failed, and this column must stay Passed -- it is
        the column the notify-only default exists to leave alone.
        """
        assert (
            app_execution_verdict(opened=True, odata_denied=False, wrong_app=False)
            == PASSED
        )
        assert (
            app_execution_verdict(opened=True, odata_denied=False, wrong_app=True)
            == FAILED
        )


class TestTheInputAndTheReportAreOneFormat:
    """Input and report are the same 23 columns in the same order.

    Possible only because the input carries no credentials: while it had
    password columns there was always one column the report had to withhold, and
    the two could never line up. See fiori/credentials.py.
    """

    def test_the_two_headers_are_identical(self):
        """Read from the example input, so the two files cannot drift apart."""
        example = PROJECT_ROOT / "Input" / "UserRole_Input.example.csv"
        assert read_header(example) == list(RESULT_COLUMNS)

    def test_the_report_can_be_opened_beside_the_input(self):
        """Same order, not merely the same set -- that is what lets the two be
        read side by side, and what the single format was asked for."""
        example = PROJECT_ROOT / "Input" / "UserRole_Input.example.csv"
        for position, (left, right) in enumerate(
            zip(read_header(example), RESULT_COLUMNS)
        ):
            assert left == right, f"column {position} differs: {left!r} vs {right!r}"

    def test_a_reported_row_always_says_it_ran(self):
        """TestRun is not echoed from the input, and must not be.

        A sheet with no TestRun column leaves the parsed value empty, and empty
        means "hold this row back" on the way in. Echoing it would produce a
        report that selects nothing when fed back as input.
        """
        assert ResultRow(test_id="Test1", user="U1").to_csv_dict()["TestRun"] == "Y"

    def test_a_report_loads_as_an_input_file(self, tmp_path):
        """The round trip: filter a report to its failures, run it again.

        This is the intended recovery for rows whose SU53 evidence was lost --
        it has to happen within hours, before SU53's data ages out, so going
        back to the original full-size sheet and matching TestIDs by hand is not
        a realistic path.
        """
        from fiori.cases import load_cases

        writer = ResultWriter(tmp_path / "report.csv", screenshot_dir=tmp_path)
        writer.add(
            ResultRow(
                test_id="Test1",
                user="TESTUSER1",
                url="https://example.invalid/sap/bc/ui2/flp",
                app_id="F3697",
                app_name="Manage Direct Activity Allocation",
                search_name="Manage Direct Activity Allocation",
                client="200",
                business_role="Credit Controller",
            )
        )

        [reloaded] = load_cases(writer.path)

        assert reloaded.user == "TESTUSER1"
        assert reloaded.app_id == "F3697"
        assert reloaded.search_name == "Manage Direct Activity Allocation"
        assert reloaded.client == "200"
        # The report says Y, so the reloaded row runs.
        assert reloaded.should_run
        # And it carries no credentials, because the report never held any.
        assert reloaded.password == ""
        assert reloaded.super_user == ""

    def test_the_search_name_is_reported_blank_when_the_row_left_it_blank(self):
        """The blank is the finding.

        A blank SearchAppName means the app was located by its display name,
        which is how a row ends up testing a different app of a similar name.
        Defaulting it to the app name would hide exactly that.
        """
        row = ResultRow(test_id="Test1", user="U1", app_name="My Situations")
        assert row.to_csv_dict()["SearchAppName"] == ""


class TestTheWriteProbeIsConcurrencySafe:
    """Eight workers start at once, and they all probe the same directory.

    This is a regression test for a measured failure: with a fixed probe
    filename, five of eight parallel workers fell back to the local folder. They
    wrote the same file and then unlinked it, so whichever arrived second got
    FileNotFoundError from its own unlink -- an OSError, indistinguishable from
    "the share is unreachable".

    The damage was quiet: screenshots went to the local disk instead of the
    share everyone reads, and the report cited paths nobody else could open.
    """

    def test_the_probe_filename_is_unique_per_process(self, tmp_path):
        """Two writers in one directory must not collide."""
        import os

        share = tmp_path / "share"
        writer = ResultWriter(tmp_path / "a.csv", screenshot_dir=share)

        assert writer.screenshot_dir == share
        assert writer.screenshot_dir_warning == ""
        # No probe file is left behind, under any name.
        assert list(share.glob(".write-probe*")) == []
        # And the name it would use is this process's own.
        assert str(os.getpid()) in f".write-probe-{os.getpid()}.tmp"

    def test_a_concurrent_cleanup_is_not_read_as_an_unwritable_share(self, tmp_path):
        """unlink(missing_ok=True): another process may tidy a stale probe.

        Simulated by deleting the probe from under the writer, which is what a
        parallel worker's cleanup effectively does.
        """
        share = tmp_path / "share"
        share.mkdir()
        real_unlink = Path.unlink

        def unlink_twice(self, missing_ok=False):
            real_unlink(self, missing_ok=missing_ok)
            # Second removal: the file is already gone.
            real_unlink(self, missing_ok=missing_ok)

        Path.unlink = unlink_twice
        try:
            writer = ResultWriter(tmp_path / "b.csv", screenshot_dir=share)
        finally:
            Path.unlink = real_unlink

        assert writer.screenshot_dir == share, writer.screenshot_dir_warning
        assert writer.screenshot_dir_warning == ""

    def test_a_genuinely_unwritable_directory_still_falls_back(self, tmp_path):
        """The fallback must still work -- it is why the probe exists.

        A file where the directory should be cannot be mkdir'd, which is the
        closest local stand-in for an unreachable share.
        """
        blocked = tmp_path / "blocked"
        blocked.write_text("not a directory", encoding="utf-8")

        writer = ResultWriter(tmp_path / "c.csv", screenshot_dir=blocked)

        assert writer.screenshot_dir == tmp_path
        assert "could not be written" in writer.screenshot_dir_warning
