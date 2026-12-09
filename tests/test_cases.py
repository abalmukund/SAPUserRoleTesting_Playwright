"""Offline tests for the input-file loader. No SAP system needed.

All credentials below are obvious placeholders. Never paste real values from
Input/UserRole_Input.csv into a tracked test file.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlsplit

import pytest

from fiori.cases import (
    ALLOWED,
    DENIED,
    RoleCase,
    batch_count,
    load_cases,
    partition_by_user,
    read_input_text,
    select_batch,
    select_users,
)
from fiori.config import CONFIG

# The exact header of the supplied input file.
HEADER = (
    "TestID,Test User ID,Test Password,SuperUserID,SuperUserPassword,"
    "SAPConnectionName,Language,Business role,System,Client,URL,"
    "Fiori App ID,Fiori App Name,SearchAppName\n"
)

URL_PLAIN = "https://sap.example.net:8011/sap/bc/ui2/flp"
URL_WITH_PARAMS = f"{URL_PLAIN}?sap-client=200&sap-language=EN"

ROW = (
    "Test1,TESTUSER,placeholder-pw,SUPERUSER,placeholder-superpw,"
    "Example Connection (Without SSO),EN,Example Role,S4,200,"
    f"{URL_PLAIN},F2680,Manage Material Valuations,Manage Material Valuations\n"
)


def write_input(tmp_path, body: str, header: str = HEADER):
    path = tmp_path / "UserRole_Input.csv"
    path.write_text(header + body, encoding="utf-8")
    return path


# The same header and row, with the TestRun column that gates execution.
HEADER_WITH_RUN = (
    "TestID,TestRun,Test User ID,Test Password,SuperUserID,SuperUserPassword,"
    "SAPConnectionName,Language,Business role,System,Client,URL,"
    "Fiori App ID,Fiori App Name,SearchAppName\n"
)


def run_row(test_id: str, test_run: str, app_id: str = "F2680") -> str:
    return (
        f"{test_id},{test_run},TESTUSER,placeholder-pw,SUPERUSER,placeholder-superpw,"
        f"Example Connection (Without SSO),EN,Example Role,S4,200,"
        f"{URL_PLAIN},{app_id},Manage Material Valuations,Manage Material Valuations\n"
    )


class TestTestRunColumn:
    """The TestRun column selects which rows execute."""

    @pytest.mark.parametrize("value", ["Y", "y", "Yes", "YES", "true", "1", "x", " y "])
    def test_affirmative_values_select_a_row(self, tmp_path, value):
        path = write_input(tmp_path, run_row("Test1", value), header=HEADER_WITH_RUN)

        assert load_cases(path)[0].should_run is True

    @pytest.mark.parametrize("value", ["N", "n", "No", "NO", "false", "0", "", "  "])
    def test_everything_else_holds_a_row_back(self, tmp_path, value):
        path = write_input(tmp_path, run_row("Test1", value), header=HEADER_WITH_RUN)

        assert load_cases(path)[0].should_run is False

    def test_a_blank_holds_the_row_back(self, tmp_path):
        """Blank must mean "do not run". The column exists to hold rows back,
        so the safe reading of an unfilled cell is the restrictive one."""
        path = write_input(tmp_path, run_row("Test1", ""), header=HEADER_WITH_RUN)

        assert load_cases(path)[0].should_run is False

    def test_a_file_without_the_column_runs_every_row(self, tmp_path):
        """The older input format has no TestRun column, and must keep working.
        Absent is not the same as blank."""
        path = write_input(tmp_path, ROW)

        cases = load_cases(path)

        assert len(cases) == 1
        assert cases[0].should_run is True

    def test_mixed_selection_is_read_per_row(self, tmp_path):
        body = (
            run_row("Test1", "Y")
            + run_row("Test2", "N")
            + run_row("Test3", "y")
            + run_row("Test4", "n")
        )
        path = write_input(tmp_path, body, header=HEADER_WITH_RUN)

        cases = load_cases(path)

        assert [case.test_id for case in cases if case.should_run] == ["Test1", "Test3"]

    def test_all_rows_are_still_loaded_so_the_run_can_report_what_it_skipped(self, tmp_path):
        path = write_input(
            tmp_path, run_row("Test1", "Y") + run_row("Test2", "N"), header=HEADER_WITH_RUN
        )

        # Filtering is the caller's job: the loader returns everything, so a run
        # can say which rows it held back instead of them vanishing silently.
        assert len(load_cases(path)) == 2

    def test_the_raw_cell_is_kept_for_the_log(self, tmp_path):
        path = write_input(tmp_path, run_row("Test1", "Nope"), header=HEADER_WITH_RUN)

        assert load_cases(path)[0].test_run == "Nope"

    def test_header_aliases_are_accepted(self, tmp_path):
        header = HEADER_WITH_RUN.replace("TestRun", "Run")
        path = write_input(tmp_path, run_row("Test1", "Y"), header=header)

        assert load_cases(path)[0].should_run is True


class TestHeldBackRowsAreNotValidated:
    """A deselected row can be incomplete without blocking the whole file."""

    def test_an_incomplete_held_back_row_does_not_fail_the_load(self, tmp_path):
        """Parking a half-finished row with TestRun=N is the natural way to use
        the column. Validating it anyway would make the file unloadable for a
        row nobody asked to run."""
        incomplete = f"Test2,N,,,,,,,,,,,,,\n"
        path = write_input(
            tmp_path, run_row("Test1", "Y") + incomplete, header=HEADER_WITH_RUN
        )

        cases = load_cases(path)

        assert [case.test_id for case in cases if case.should_run] == ["Test1"]

    def test_the_same_row_selected_is_rejected(self, tmp_path):
        # Flip it to Y and the missing fields must be reported.
        incomplete = f"Test2,Y,,,,,,,,,,,,,\n"
        path = write_input(
            tmp_path, run_row("Test1", "Y") + incomplete, header=HEADER_WITH_RUN
        )

        with pytest.raises(ValueError, match="is empty"):
            load_cases(path)

    def test_duplicate_test_ids_are_rejected_even_when_held_back(self, tmp_path):
        """TestID keys the result sheet. A duplicate makes two rows
        indistinguishable in the report whichever of them ran, so this is
        checked regardless of selection."""
        body = run_row("Test1", "Y") + run_row("Test1", "N")
        path = write_input(tmp_path, body, header=HEADER_WITH_RUN)

        with pytest.raises(ValueError, match="already used"):
            load_cases(path)


class TestTheSuppliedFile:
    """Smoke tests against the real input file, if it is present."""

    @pytest.mark.skipif(not CONFIG.has_input, reason="input file not present")
    def test_loads_without_errors(self):
        cases = load_cases(CONFIG.input_file)

        assert cases, "the input file produced no cases"

    @pytest.mark.skipif(not CONFIG.has_input, reason="input file not present")
    def test_every_row_has_what_the_flow_needs(self):
        """What a row must carry -- which no longer includes credentials.

        This used to assert `case.password` and `case.super_password` on every
        row. It does not any more, and that reversal is the point: the sheet
        says what to test, and fiori/credentials.py says who to log in as.
        """
        for case in load_cases(CONFIG.input_file):
            assert case.test_id
            assert case.user
            assert case.search_term, f"{case.test_id} has nothing to search for"
            assert case.base_url.startswith("http")

    @pytest.mark.skipif(not CONFIG.has_input, reason="input file not present")
    def test_the_supplied_file_carries_no_credentials(self):
        """The migration, asserted against the file actually in use.

        A regression here means somebody put the password columns back, and the
        matrix has quietly become a password file again -- shareable only by
        accident, and only once.
        """
        offenders = [
            case.test_id
            for case in load_cases(CONFIG.input_file)
            if case.password or case.super_password
        ]
        assert offenders == [], (
            f"{len(offenders)} row(s) still carry a password, starting at "
            f"{offenders[:3]}. Run python scripts/strip_input_credentials.py "
            f"and set FIORI_DEFAULT_TEST_PASSWORD / FIORI_SUPER_PASSWORD instead."
        )

    @pytest.mark.skipif(not CONFIG.has_input, reason="input file not present")
    def test_test_ids_are_unique(self):
        ids = [case.test_id for case in load_cases(CONFIG.input_file)]

        assert len(ids) == len(set(ids))


class TestHappyPath:
    def test_reads_every_column(self, tmp_path):
        case = load_cases(write_input(tmp_path, ROW))[0]

        assert case.test_id == "Test1"
        assert case.user == "TESTUSER"
        assert case.super_user == "SUPERUSER"
        assert case.password and case.super_password
        assert case.connection_name == "Example Connection (Without SSO)"
        assert case.language == "EN"
        assert case.business_role == "Example Role"
        assert case.system == "S4"
        assert case.client == "200"
        assert case.app_id == "F2680"
        assert case.app_name == "Manage Material Valuations"
        assert case.search_name == "Manage Material Valuations"
        assert case.row_number == 2

    def test_expected_defaults_to_allowed(self, tmp_path):
        """The supplied format has no 'expected' column, so a row with no
        expectation is a positive test: the user should reach the app."""
        case = load_cases(write_input(tmp_path, ROW))[0]

        assert case.expected == ALLOWED
        assert case.expects_access is True

    def test_optional_expected_column_is_honoured(self, tmp_path):
        path = write_input(
            tmp_path,
            ROW.rstrip("\n") + ",denied\n",
            header=HEADER.rstrip("\n") + ",expected\n",
        )

        case = load_cases(path)[0]

        assert case.expected == DENIED
        assert case.expects_access is False

    def test_skips_comment_and_blank_rows(self, tmp_path):
        path = write_input(tmp_path, "# a comment row\n\n" + ROW)

        assert [c.test_id for c in load_cases(path)] == ["Test1"]

    def test_tolerates_a_utf8_bom(self, tmp_path):
        # Excel writes a BOM, and these files come out of Excel.
        path = tmp_path / "UserRole_Input.csv"
        path.write_text("﻿" + HEADER + ROW, encoding="utf-8")

        assert load_cases(path)[0].test_id == "Test1"

    def test_matches_headers_through_aliases(self, tmp_path):
        """Minor header edits must not break the loader."""
        path = write_input(
            tmp_path,
            "Test1,U1,pw,SUPER,spw,conn,EN,Role,S4,200,"
            f"{URL_PLAIN},F1,App One,App One\n",
            header=(
                "test_id,user,password,super_user,super_password,connection_name,"
                "lang,role,system,sap_client,url,app_id,app_name,search_name\n"
            ),
        )

        case = load_cases(path)[0]

        assert case.user == "U1"
        assert case.super_user == "SUPER"
        assert case.app_name == "App One"


class TestSearchTerm:
    def test_prefers_the_search_name(self, tmp_path):
        """One supplied row names an app
        'Calculate Work in Process  - - Collective' but searches for the
        cleaner 'Calculate Work in Process - Collective'."""
        path = write_input(
            tmp_path,
            "Test9,U1,pw,S1,spw,conn,EN,Role,S4,200,"
            f"{URL_PLAIN},KKAO,Calculate Work in Process  - - Collective,"
            "Calculate Work in Process - Collective\n",
        )

        case = load_cases(path)[0]

        assert case.search_term == "Calculate Work in Process - Collective"
        assert case.app_name == "Calculate Work in Process  - - Collective"

    def test_falls_back_to_the_app_name(self, tmp_path):
        path = write_input(
            tmp_path,
            f"Test1,U1,pw,S1,spw,conn,EN,Role,S4,200,{URL_PLAIN},F1,Only A Name,\n",
        )

        assert load_cases(path)[0].search_term == "Only A Name"


class TestUrlHandling:
    def test_adds_client_and_language_when_the_url_has_none(self, tmp_path):
        case = load_cases(write_input(tmp_path, ROW))[0]

        query = dict(parse_qsl(urlsplit(case.launchpad_url).query))
        assert query["sap-client"] == "200"
        assert query["sap-language"] == "EN"

    def test_does_not_override_params_already_in_the_url(self, tmp_path):
        path = write_input(
            tmp_path,
            "Test1,U1,pw,S1,spw,conn,DE,Role,S4,999,"
            f"{URL_WITH_PARAMS},F1,App,App\n",
        )

        case = load_cases(path)[0]

        # The URL's own 200/EN must win over the columns' 999/DE: the URL is the
        # more specific instruction, and silently switching client would send a
        # whole run at the wrong system.
        query = dict(parse_qsl(urlsplit(case.launchpad_url).query))
        assert query["sap-client"] == "200"
        assert query["sap-language"] == "EN"

    def test_base_url_is_scheme_and_host_only(self, tmp_path):
        case = load_cases(write_input(tmp_path, ROW))[0]

        assert case.base_url == "https://sap.example.net:8011"

    def test_preserves_a_fragment(self, tmp_path):
        path = write_input(
            tmp_path,
            "Test1,U1,pw,S1,spw,conn,EN,Role,S4,200,"
            f"{URL_PLAIN}#Shell-home,F1,App,App\n",
        )

        assert load_cases(path)[0].launchpad_url.endswith("#Shell-home")

    def test_relative_url_is_rejected(self, tmp_path):
        path = write_input(
            tmp_path,
            "Test1,U1,pw,S1,spw,conn,EN,Role,S4,200,/sap/bc/ui2/flp,F1,App,App\n",
        )

        with pytest.raises(ValueError, match="not absolute"):
            load_cases(path)


class TestValidation:
    def test_missing_file_names_itself(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="nope.csv"):
            load_cases(tmp_path / "nope.csv")

    def test_missing_required_column_lists_accepted_spellings(self, tmp_path):
        """`url` is required; the credential columns no longer are.

        This test used to use `super_user` as its example of a required column.
        That changed deliberately -- see tests/test_credentials.py, which pins
        that a sheet with no credential columns at all loads.
        """
        path = tmp_path / "in.csv"
        path.write_text("TestID,Test User ID\nTest1,U1\n", encoding="utf-8")

        with pytest.raises(ValueError) as excinfo:
            load_cases(path)

        message = str(excinfo.value)
        assert "url" in message
        assert "launchpad_url" in message  # the accepted spelling is shown
        # The credential columns are absent here too, and that is not an error.
        assert "super_user" not in message
        assert "password" not in message

    def test_empty_required_cell_reports_the_row(self, tmp_path):
        path = write_input(
            tmp_path,
            f"Test1,,pw,S1,spw,conn,EN,Role,S4,200,{URL_PLAIN},F1,App,App\n",
        )

        with pytest.raises(ValueError) as excinfo:
            load_cases(path)

        assert "row 2" in str(excinfo.value)
        assert "'user' is empty" in str(excinfo.value)

    def test_row_with_nothing_to_open_is_rejected(self, tmp_path):
        path = write_input(
            tmp_path, f"Test1,U1,pw,S1,spw,conn,EN,Role,S4,200,{URL_PLAIN},F1,,\n"
        )

        with pytest.raises(ValueError, match="SearchAppName"):
            load_cases(path)

    def test_duplicate_test_ids_are_rejected(self, tmp_path):
        """TestID keys the result sheet, so duplicates would make two rows
        indistinguishable to whoever reads the report."""
        path = write_input(tmp_path, ROW + ROW)

        with pytest.raises(ValueError, match="already used"):
            load_cases(path)

    def test_bad_expected_value_is_rejected(self, tmp_path):
        path = write_input(
            tmp_path,
            ROW.rstrip("\n") + ",mabye\n",
            header=HEADER.rstrip("\n") + ",expected\n",
        )

        with pytest.raises(ValueError, match="mabye"):
            load_cases(path)

    def test_all_problems_are_reported_together(self, tmp_path):
        """One pass reports every bad row, not just the first.

        The three rows here are an empty user, a relative URL and an empty URL.
        Two of them used to be empty credential cells; those are no longer
        problems, because the sheet is not where credentials come from.
        """
        path = write_input(
            tmp_path,
            f"Test1,,pw,S1,spw,conn,EN,Role,S4,200,{URL_PLAIN},F1,App,App\n"
            f"Test2,U2,pw,S1,spw,conn,EN,Role,S4,200,not-a-url,F2,App,App\n"
            f"Test3,U3,pw,S1,spw,conn,EN,Role,S4,200,,F3,App,App\n",
        )

        with pytest.raises(ValueError) as excinfo:
            load_cases(path)

        message = str(excinfo.value)
        assert "3 problem(s)" in message
        assert "row 2" in message and "row 3" in message and "row 4" in message

    def test_header_only_file_is_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="no usable rows"):
            load_cases(write_input(tmp_path, ""))


class TestCredentialsAreNotLeaked:
    """The input file holds plaintext passwords, so nothing else is protecting
    them. A traceback or pytest dump must not print them."""

    SECRET = "pw-must-not-appear"
    SUPER_SECRET = "superpw-must-not-appear"

    def _case(self) -> RoleCase:
        return RoleCase(
            test_id="Test1",
            user="U1",
            super_user="S1",
            url=URL_PLAIN,
            password=self.SECRET,
            super_password=self.SUPER_SECRET,
            app_name="App",
        )

    def test_repr_hides_both_passwords(self):
        rendered = repr(self._case())

        assert self.SECRET not in rendered
        assert self.SUPER_SECRET not in rendered

    def test_str_hides_both_passwords(self):
        rendered = str(self._case())

        assert self.SECRET not in rendered
        assert self.SUPER_SECRET not in rendered
        assert "Test1" in rendered and "U1" in rendered


class TestCaseId:
    def test_combines_test_id_user_and_app(self, tmp_path):
        assert load_cases(write_input(tmp_path, ROW))[0].case_id == "Test1-TESTUSER-F2680"

    def test_is_filesystem_safe(self, tmp_path):
        path = write_input(
            tmp_path,
            "Test1,U/1,pw,S1,spw,conn,EN,Role,S4,200,"
            f"{URL_PLAIN},UKM_BRF_CONFIG (UKM_BRF_CONFIG_AC),App,App\n",
        )

        case_id = load_cases(path)[0].case_id

        assert "/" not in case_id
        assert "(" not in case_id and " " not in case_id


class TestInputEncoding:
    """The input file is maintained in Excel, which does not write UTF-8.

    A real 8,419-row file failed to load at all on byte 0x96 -- the en-dash in
    "Customer 360 - View". These pin the fallback down, because the symptom was
    a UnicodeDecodeError with a byte offset and nothing else: no row number, no
    column, no hint that the encoding was the problem.
    """

    def test_reads_a_utf8_file(self, tmp_path):
        path = tmp_path / "in.csv"
        path.write_text(HEADER_WITH_RUN + run_row("Test1", "Y"), encoding="utf-8")
        _text, encoding = read_input_text(path)
        assert encoding == "utf-8-sig"
        assert len(load_cases(path)) == 1

    def test_reads_a_utf8_file_with_a_bom(self, tmp_path):
        """What this project writes, and what Excel writes when asked for UTF-8."""
        path = tmp_path / "in.csv"
        path.write_text(HEADER_WITH_RUN + run_row("Test1", "Y"), encoding="utf-8-sig")
        assert read_input_text(path)[1] == "utf-8-sig"
        assert load_cases(path)[0].test_id == "Test1"

    def test_reads_an_excel_cp1252_file(self, tmp_path):
        """The real failure: an en-dash, a non-breaking space and a degree sign."""
        row = run_row("Test1", "Y").replace(
            "Manage Material Valuations", "Customer \u2013 360\u00b0\u00a0View"
        )
        path = tmp_path / "in.csv"
        path.write_bytes((HEADER_WITH_RUN + row).encode("cp1252"))

        _text, encoding = read_input_text(path)
        assert encoding == "cp1252"
        # And the name survives intact -- a fallback that mangled it would be
        # worse than the crash, because the search term is what opens the app.
        assert load_cases(path)[0].app_name == "Customer \u2013 360\u00b0\u00a0View"

    def test_an_undecodable_byte_does_not_lose_the_whole_file(self, tmp_path):
        """One bad byte must not cost an 8,419-row campaign."""
        path = tmp_path / "in.csv"
        path.write_bytes((HEADER_WITH_RUN + run_row("Test1", "Y")).encode("utf-8") + b"\x81")
        text, encoding = read_input_text(path)
        assert "replacement" in encoding or encoding == "cp1252"
        assert "Test1" in text


class TestBatchSelection:
    """FIORI_BATCH_SIZE / FIORI_BATCH, which slice a long campaign up."""

    def cases(self, tmp_path, count: int):
        body = "".join(run_row(f"Test{i}", "Y") for i in range(1, count + 1))
        return load_cases(write_input(tmp_path, body, header=HEADER_WITH_RUN))

    def test_no_batching_runs_everything(self, tmp_path):
        cases = self.cases(tmp_path, 10)
        assert len(select_batch(cases, 0, 1)) == 10

    def test_batches_are_consecutive_and_cover_everything_exactly_once(self, tmp_path):
        """The property that matters: no row skipped, none run twice."""
        cases = self.cases(tmp_path, 25)
        seen = []
        for batch in range(1, batch_count(len(cases), 10) + 1):
            seen += [c.test_id for c in select_batch(cases, 10, batch)]
        assert seen == [c.test_id for c in cases]

    def test_the_first_batch_starts_at_the_first_row(self, tmp_path):
        got = select_batch(self.cases(tmp_path, 25), 10, 1)
        assert [c.test_id for c in got] == [f"Test{i}" for i in range(1, 11)]

    def test_the_last_batch_is_short_rather_than_padded(self, tmp_path):
        got = select_batch(self.cases(tmp_path, 25), 10, 3)
        assert [c.test_id for c in got] == ["Test21", "Test22", "Test23", "Test24", "Test25"]

    def test_batch_count_rounds_up(self):
        assert batch_count(8419, 100) == 85
        assert batch_count(100, 100) == 1
        assert batch_count(101, 100) == 2
        assert batch_count(0, 100) == 1
        assert batch_count(8419, 0) == 1

    @pytest.mark.parametrize("batch", [0, -1, 4, 99])
    def test_an_out_of_range_batch_raises_instead_of_running_nothing(self, tmp_path, batch):
        """A silently empty batch is the failure you would never notice.

        Driving 85 batches from a script, a batch that quietly tests nothing and
        reports success is worse than one that stops.
        """
        cases = self.cases(tmp_path, 25)
        with pytest.raises(ValueError, match="out of range"):
            select_batch(cases, 10, batch)

    def test_batching_applies_to_the_testrun_selection_not_the_whole_file(self, tmp_path):
        """TestRun says what is in the campaign; the batch says what runs now."""
        body = "".join(
            run_row(f"Test{i}", "Y" if i % 2 else "N") for i in range(1, 21)
        )
        cases = load_cases(write_input(tmp_path, body, header=HEADER_WITH_RUN))
        selected = [c for c in cases if c.should_run]
        assert len(selected) == 10

        got = select_batch(selected, 4, 1)
        assert [c.test_id for c in got] == ["Test1", "Test3", "Test5", "Test7"]


class TestUserPartition:
    """The axis the parallel runner splits on, and the one that keeps it safe.

    A test user's SU53 data is their own, so workers holding different users
    cannot read each other's evidence. Two workers holding the *same* user would
    overlap each other's measured windows -- the one way this suite produces
    confident, wrong findings. So the invariant under test is: every user lands
    in exactly one bucket.
    """

    def cases(self, tmp_path, per_user: dict[str, int]):
        body = ""
        n = 0
        for user, count in per_user.items():
            for _ in range(count):
                n += 1
                body += run_row(f"Test{n}", "Y").replace("TESTUSER", user)
        return load_cases(write_input(tmp_path, body, header=HEADER_WITH_RUN))

    def test_every_user_lands_in_exactly_one_bucket(self, tmp_path):
        cases = self.cases(tmp_path, {f"U{i}": i for i in range(1, 11)})
        buckets = partition_by_user(cases, 4)
        flat = [u for b in buckets for u in b]
        assert sorted(flat) == sorted({c.user for c in cases})
        assert len(flat) == len(set(flat)), "a user was split across workers"

    def test_load_is_balanced_despite_a_lopsided_distribution(self, tmp_path):
        """The real matrix has a 737-row user and a 74-row user.

        Round-robin would leave one worker running for hours after the others
        had finished, so the heaviest user must be placed first.
        """
        per_user = {"heavy": 737, "medium": 300, "light": 74, "tiny": 10}
        cases = self.cases(tmp_path, per_user)
        buckets = partition_by_user(cases, 2)
        loads = sorted(sum(per_user[u] for u in b) for b in buckets)
        # Perfect split is 560/561; heaviest-first gets 384/737.
        # What must hold is that nothing beats putting 'heavy' alone.
        assert max(loads) == 737

    def test_one_worker_gets_everything(self, tmp_path):
        cases = self.cases(tmp_path, {"a": 2, "b": 3})
        assert partition_by_user(cases, 1) == [["a", "b"]]

    def test_more_workers_than_users_does_not_create_empty_workers(self, tmp_path):
        """An empty worker would launch a browser to test nothing."""
        cases = self.cases(tmp_path, {"a": 1, "b": 1})
        buckets = partition_by_user(cases, 8)
        assert len(buckets) == 2
        assert all(buckets)

    def test_the_heaviest_user_sets_the_floor(self, tmp_path):
        """Why adding workers stops helping past a point."""
        cases = self.cases(tmp_path, {"heavy": 50, **{f"u{i}": 1 for i in range(9)}})
        for workers in (4, 8, 20):
            buckets = partition_by_user(cases, workers)
            loads = [sum(1 for c in cases if c.user in b) for b in buckets]
            assert max(loads) >= 50


class TestUserSelection:
    """FIORI_USERS, which is how a worker is told which partition it owns."""

    def cases(self, tmp_path):
        body = "".join(
            run_row(f"Test{i}", "Y").replace("TESTUSER", f"U{i % 3}")
            for i in range(1, 10)
        )
        return load_cases(write_input(tmp_path, body, header=HEADER_WITH_RUN))

    def test_no_users_means_everything(self, tmp_path):
        cases = self.cases(tmp_path)
        assert len(select_users(cases, ())) == len(cases)

    def test_only_the_named_users_run(self, tmp_path):
        got = select_users(self.cases(tmp_path), ("U1",))
        assert {c.user for c in got} == {"U1"}
        assert len(got) == 3

    def test_file_order_is_preserved(self, tmp_path):
        """Rows for a user must run in file order, so windows stay sequential."""
        got = select_users(self.cases(tmp_path), ("U1", "U2"))
        assert [c.test_id for c in got] == [
            c.test_id for c in self.cases(tmp_path) if c.user in ("U1", "U2")
        ]

    def test_matching_ignores_case(self, tmp_path):
        assert len(select_users(self.cases(tmp_path), ("u1",))) == 3

    def test_an_unknown_user_raises_rather_than_running_nothing(self, tmp_path):
        """A worker handed a typo would test nothing and report success."""
        with pytest.raises(ValueError, match="not in the input file"):
            select_users(self.cases(tmp_path), ("U1", "TYPO"))

    def test_the_partition_and_the_selection_round_trip(self, tmp_path):
        """What the runner actually relies on: the buckets cover every row once."""
        cases = self.cases(tmp_path)
        buckets = partition_by_user(cases, 3)
        seen = [c.test_id for b in buckets for c in select_users(cases, tuple(b))]
        assert sorted(seen) == sorted(c.test_id for c in cases)
        assert len(seen) == len(set(seen))
