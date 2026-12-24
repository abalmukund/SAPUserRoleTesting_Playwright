"""Writes the UserRole_Result.csv report.

Column layout and value vocabulary are fixed by Output/UserRole_Result.sample.csv
and must not drift -- downstream consumers read these headers by name.

**The report is a superset of the input sheet.** Every input column appears
here, under the same header, so the two files can be read together and a report
can be fed back in as an input file. That became possible once the input stopped
carrying credentials (see fiori/credentials.py): there is no longer a column
that must be withheld from the report, which is what used to make the two
formats irreconcilable.

Two properties worth knowing about the round trip:

* **Filter the report to its failed rows and it re-runs them.** A sheet with no
  `TestRun` column runs every row it has -- absent is not blank -- so the
  filtering *is* the selection. That is the intended way to retry the ~5% of
  rows whose SU53 evidence was lost, which has to happen within hours before
  SU53's data ages out.
* **Credentials come from the environment either way**, so a report handed to
  somebody else is runnable by them without ever having held a password.

**What Passed / Failed mean here.** These four columns are *observations*, read
literally:

    Login_Check            did the test user get into the launchpad
    Fiori_App_execution    did the row's declared app open and run cleanly
    Fiori_App_ID_executed  was the app that opened the one `Fiori App ID` names
    Fiori_gateway_errorlog were there Gateway error-log entries in the window
    Authorisation check    did SU53 record a failed authorization check
    Auth Error Code        the SU53 `INT4` return code behind that failure

`Auth Error Code` is the one column here that is not a verdict but a *value*,
and it exists because "Failed" alone does not tell you what to do next. The
`INT4` return code does:

    4   the user has the authorization object, but not the required field
        values -- a role needs widening
    12  the object is not in the user's master record at all -- a role is
        missing outright

Those are the two codes `SU53_FAILURE_CODES` counts as denials, so they are the
only ones that can appear on a Failed row. More than one distinct code in the
window is written semicolon-separated, lowest first (`4;12`), because a row can
record several failed checks and collapsing them to one would discard evidence.

Three states, all meaningful and all different:

    (blank)  no failure was recorded, so there is no code to report
    4 / 12   the return code SU53 showed
    N/A      a failure WAS recorded but the screen had no INT4 column to read
             it from -- see AUTH_CODE_NONE

`Fiori_App_ID_executed` exists because apps are located by *name*
(`SearchAppName`), so nothing otherwise ties the run to the declared ID: a name
resolving to the wrong app would report `Passed` for an app nobody tested. It is
read from the shell's own About dialog -- see fiori/about_dialog.py -- and uses
the full vocabulary:

    Passed        About names the declared app
    Failed        About names a different app: this row tested the wrong one
    Not Executed  the check could not run -- nothing opened, no App ID declared,
                  the dialog could not be read, or FIORI_READ_ABOUT=false

That third value is the one worth having a column for. "Could not verify" and
"verified as wrong" need different people to act, and before this column existed
they were indistinguishable in the sheet.

By default a `Failed` here is reported and nothing more: the row keeps whatever
verdict its authorization evidence earned, and a mismatch is additionally raised
as an `AppIdMismatch` warning in pytest's summary. Set `FIORI_ASSERT_APP_ID=true`
and it also turns `Fiori_App_execution` to `Failed` and fails the case -- on the
reading that that column means the row's *declared* app ran, so a row which
exercised a different app has not satisfied it.

Notify is the default because a mismatch is a defect in the *input row* rather
than in the user's authorizations, and the supplied matrix has 135 app names that
are a prefix of another app's name. Failing on those would bury the
authorization findings the campaign exists to produce.

Either way each column cites its own evidence -- `Fiori_App_ID_error SS` the
About dialog, which names the app that really opened, and `Fiori App Error SS`
the app screenshot.

They are not a verdict against the case's `expected` value. For a row the CSV
declares as `denied`, `Failed` in these columns is the evidence you went looking
for, and the pytest result -- not this sheet -- says whether that matched
expectations. Keeping the sheet factual is deliberate: a column called
"Authorisation check" reading `Passed` because a denial was expected would be
read wrong by anyone auditing the report later.

`Not Executed` means the step genuinely did not run: login failed, the
diagnostic transaction never opened, or a filter could not be applied so the
result cannot be attributed to this user.

**Screenshots.** `screenshot_dir` decides where the PNGs are written (a share,
typically) and `screenshot_base` decides what the sheet cites, for the case
where those differ. The directory is probed for writability up front and falls
back to the result file's own folder, because the one thing this module must
never do is cite a path that holds no file.
"""

from __future__ import annotations

import csv
import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# Exact header, in order. Taken from the sample file.
RESULT_COLUMNS = (
    # This is the input sheet's layout, column for column. The two files are one
    # format: a report can be pasted back in as an input file, and the input can
    # be opened next to the report with every column lining up.
    #
    # That is only possible because the input carries no credentials -- while it
    # had password columns there was always one column the report had to
    # withhold, and the two could never line up. See fiori/credentials.py.
    #
    # Order is the sheet's, not a tidier one of our own: these headers are a
    # contract with whatever reads them, and the mixed underscore/space in
    # "Fiori_App_ID_error SS" is reproduced exactly rather than normalised.
    "TestID",
    "TestRun",
    "Execution_Date",
    "Execution_Time",
    "Test User ID",
    "Business role",
    "System",
    "Client",
    "URL",
    "Fiori App ID",
    "Fiori App Name",
    # Blank on every row of the supplied matrix, which is itself the explanation
    # for a whole class of failures: with no search name, an app is located by
    # its display name, and 135 of those names are a prefix of another app's.
    # Reported exactly as given -- the blank is the finding.
    "SearchAppName",
    "Login_Check",
    "Login Error SS",
    "Fiori_App_execution",
    "Fiori App Error SS",
    "Fiori_App_ID_executed",
    "Fiori_App_ID_error SS",
    "Fiori_gateway_errorlog",
    "Fiori Gateway Error SS",
    "Authorisation check",
    "Auth Error SS",
    # The SU53 `INT4` return code behind a failed authorization check -- 4 (has
    # the object, not the required field values) or 12 (object not in the user's
    # master record). Populated only when `Authorisation check` is Failed; see
    # `AUTH_CODE_NONE` for the one case where a failure carries no code.
    "Auth Error Code",
    # Where the SU53 log for this row was kept (see `fiori/su53_log.py`). Filled
    # only for a row whose SU53 showed return code 4; blank otherwise.
    "SU53 Log File",
)

PASSED = "Passed"
FAILED = "Failed"
NOT_EXECUTED = "Not Executed"
NA = "N/A"

# `Fiori_App_execution` only. The app was never started, because no tile and no
# App Finder result matched the search term.
#
# A fourth value rather than reusing Failed, because the two call for different
# people: "Not Found" is usually the app NAME, which is a defect in the input
# row, while Failed means a real app was reached and would not run. Lumping them
# together is what made the previous reports unreadable -- 841 Failed rows that
# were really two unrelated populations.
#
# Note it is NOT `Not Executed`: that means "this check could not be run", and
# this check ran fine. It looked for the app and established it is not there,
# which is a result.
NOT_FOUND = "Not Found"

# What `Auth Error Code` says when a failure was recorded but SU53 showed no
# INT4 column to read it from -- an older, single-screen SU53, where the result
# wording is all the evidence there is (see fiori/sap_parse.py:su53_row_failed).
#
# Deliberately not blank. Blank means "no failure, so no code", and these rows
# DID fail; writing blank would hide a denial from anyone filtering the sheet by
# this column.
AUTH_CODE_NONE = "N/A"

# Date/time format of the report itself, matching the sample: 05.11.2026, 08:05:22.
REPORT_DATE_FORMAT = "%d.%m.%Y"
REPORT_TIME_FORMAT = "%H:%M:%S"

# Screenshot filename stems, matching the sample's convention.
SS_LOGIN = "LoginErrorScreenshot"
SS_APP = "FioriAppScreenshot"
SS_APP_ID = "FioriAppIDErrorScreenshot"
SS_GATEWAY = "GatewayErrorScreenshot"
SS_AUTH = "AuthErrorScreenshot"


def app_execution_verdict(
    opened: bool, odata_denied: bool, wrong_app: bool, not_found: bool = False
) -> str:
    """What `Fiori_App_execution` says: did the row's declared app run cleanly.

    `not_found` wins over everything else and reports `NOT_FOUND`: no tile and
    no App Finder result matched, so there was never an app to run or deny. It
    is checked first because the other three are all statements about an app
    that was reached, and none of them is meaningful about one that was not.

    Otherwise all three inputs have to be false-y for a `Passed`, and each is a
    different way of not running: the app never opened, it opened but its OData
    calls came back 403, or what opened was a different app than the row
    declared.

    `wrong_app` is the caller's *verdict*, not the `Fiori_App_ID_executed`
    column -- under the default FIORI_ASSERT_APP_ID=false a mismatch notifies
    without failing the row, so it must arrive here as false. This lives out
    here, rather than inline in the test, precisely because it got that wrong
    once: the test read the column directly and failed this column on a
    notify-only run, which is the one column that setting exists to leave alone.
    """
    if not_found:
        return NOT_FOUND
    if opened and not odata_denied and not wrong_app:
        return PASSED
    return FAILED


def auth_error_code(codes: Sequence[int]) -> str:
    """The `Auth Error Code` cell for a row whose authorization check failed.

    Call this ONLY on a Failed row. An empty `codes` here does not mean "no
    failure" -- it means the screen carried no INT4 column to read one from (an
    older, single-screen SU53, where `su53_row_failed` falls back to the result
    wording). That is `AUTH_CODE_NONE`, never blank: blank is this column's
    "nothing was denied", and these rows were denied.

    Several codes are joined rather than reduced to one. A row can record more
    than one failed check, and 4 and 12 call for different fixes -- widening a
    role's field values versus granting the object at all -- so picking either
    would send somebody to do half the work.

    Semicolon-separated, not comma: a comma would need the cell quoted to
    survive the CSV, and an unquoted one would split a single cell across two
    columns and shift every column after it.

    Out here rather than inline in the live test for the same reason
    `app_execution_verdict` is -- it is a decision about what the sheet says,
    it is worth pinning offline, and the live file cannot be run without a
    browser and an SAP system.
    """
    if not codes:
        return AUTH_CODE_NONE
    return ";".join(str(code) for code in codes)


@dataclass
class ResultRow:
    """One row of the report. Defaults are the 'nothing happened' state."""

    test_id: str
    user: str
    business_role: str = ""
    system: str = ""
    url: str = ""
    app_id: str = ""
    app_name: str = ""
    search_name: str = ""
    client: str = ""
    # Carried through so a report fed back in as input still selects its rows.
    test_run: str = "Y"

    execution_date: str = ""
    execution_time: str = ""

    login_check: str = NOT_EXECUTED
    login_ss: str = NA
    app_execution: str = NOT_EXECUTED
    app_ss: str = NA
    app_id_check: str = NOT_EXECUTED
    app_id_ss: str = NA
    gateway_check: str = NOT_EXECUTED
    gateway_ss: str = NA
    auth_check: str = NOT_EXECUTED
    auth_ss: str = NA
    # Blank, not NA: the default state of this column is "there was no failure,
    # so there is no code", and a sheet full of N/A in a column people filter on
    # to find denials would be noise. AUTH_CODE_NONE covers the other case.
    auth_error_code: str = ""
    su53_log: str = ""

    def __post_init__(self) -> None:
        if not self.execution_date or not self.execution_time:
            now = datetime.now()
            self.execution_date = self.execution_date or now.strftime(REPORT_DATE_FORMAT)
            self.execution_time = self.execution_time or now.strftime(REPORT_TIME_FORMAT)

    def to_csv_dict(self) -> dict[str, str]:
        return {
            "TestID": self.test_id,
            "TestRun": self.test_run,
            "Execution_Date": self.execution_date,
            "Execution_Time": self.execution_time,
            "Test User ID": self.user,
            "Business role": self.business_role,
            "System": self.system,
            "Client": self.client,
            "URL": self.url,
            "Login_Check": self.login_check,
            "Login Error SS": self.login_ss or NA,
            "Fiori App ID": self.app_id,
            "Fiori App Name": self.app_name,
            "SearchAppName": self.search_name,
            "Fiori_App_execution": self.app_execution,
            "Fiori App Error SS": self.app_ss or NA,
            "Fiori_App_ID_executed": self.app_id_check,
            "Fiori_App_ID_error SS": self.app_id_ss or NA,
            "Fiori_gateway_errorlog": self.gateway_check,
            "Fiori Gateway Error SS": self.gateway_ss or NA,
            "Authorisation check": self.auth_check,
            "Auth Error SS": self.auth_ss or NA,
            "Auth Error Code": self.auth_error_code,
            "SU53 Log File": self.su53_log,
        }


class ResultWriter:
    """Appends rows to the report as each case finishes.

    Rows are flushed per case rather than at the end of the session so a run
    that crashes or is interrupted still leaves the completed cases on disk.
    """

    def __init__(
        self,
        path: Path,
        screenshot_base: str = "",
        append: bool = False,
        screenshot_dir: Path | None = None,
    ):
        self.path = path
        self.screenshot_base = screenshot_base
        self._counter = 0
        # Where screenshots land if the configured directory cannot be used.
        self.local_screenshot_dir = path.parent
        self.screenshot_dir = Path(screenshot_dir) if screenshot_dir else path.parent
        self.screenshot_dir_warning = ""

        self.local_screenshot_dir.mkdir(parents=True, exist_ok=True)

        # Fail over to the local folder *now*, not on the first failed copy.
        # A share that is unreachable at the start of a run will be unreachable
        # for all of it, and a sheet citing a path that holds no file is worse
        # than one citing a local path.
        if self.screenshot_dir != self.local_screenshot_dir:
            try:
                self.screenshot_dir.mkdir(parents=True, exist_ok=True)
                # The probe filename must be unique per process.
                #
                # It used to be a fixed ".write-probe.tmp", which looks harmless
                # and is fine for one process. Measured with eight parallel
                # workers starting at once: FIVE of them fell back to the local
                # folder. They all wrote the same file and then unlinked it, so
                # whichever arrived second got FileNotFoundError from its own
                # unlink -- an OSError, indistinguishable here from "the share
                # is unreachable". The share was fine; the probe was the bug.
                #
                # The consequence was quiet and expensive: screenshots landed on
                # the local disk instead of the share everyone reads, and the
                # report cited local paths that nobody else can open.
                probe = self.screenshot_dir / f".write-probe-{os.getpid()}.tmp"
                probe.write_text("probe", encoding="utf-8")
                # missing_ok: another process cleaning up a stale probe of ours
                # must not be read as the share being unwritable.
                probe.unlink(missing_ok=True)
            except OSError as exc:
                self.screenshot_dir_warning = (
                    f"Screenshots could not be written to {self.screenshot_dir} "
                    f"({exc.strerror or exc}); falling back to "
                    f"{self.local_screenshot_dir}. The paths cited in the report "
                    "point at the fallback, so they stay valid."
                )
                self.screenshot_dir = self.local_screenshot_dir

        needs_header = True
        if append and path.is_file() and path.stat().st_size > 0:
            needs_header = False
            self._counter = _count_existing_rows(path)

        if needs_header:
            with path.open("w", newline="", encoding="utf-8") as handle:
                csv.DictWriter(handle, fieldnames=list(RESULT_COLUMNS)).writeheader()

    def next_test_id(self) -> str:
        self._counter += 1
        return f"Test{self._counter}"

    def add(self, row: ResultRow) -> None:
        with self.path.open("a", newline="", encoding="utf-8") as handle:
            csv.DictWriter(handle, fieldnames=list(RESULT_COLUMNS)).writerow(row.to_csv_dict())

    def cite_path(self, target: Path) -> str:
        """The path to write in the sheet for a file kept under the screenshot folder."""
        target = Path(target)
        if self.screenshot_base and self.screenshot_dir in target.parents:
            separator = "\\" if "\\" in self.screenshot_base else "/"
            parts = target.relative_to(self.screenshot_dir).parts
            return self.screenshot_base + separator + separator.join(parts)
        return str(target if target.is_absolute() else target.resolve())

    def cite_screenshot(self, source: Path | None, stem: str, test_id: str) -> str:
        """Copy `source` into the report folder and return the path to cite.

        Copies rather than moves: the evidence bundle keeps its own full set of
        screenshots, and this is the flat, conventionally-named copy the report
        points at. Returns "N/A" if there is nothing to copy, so a missing
        screenshot never writes a broken path into the sheet.
        """
        if source is None or not Path(source).is_file():
            return NA

        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        filename = f"{stem}_{test_id}_{timestamp}.png"
        target = self.screenshot_dir / filename
        try:
            shutil.copyfile(source, target)
        except OSError:
            # A share that dropped mid-run. Keep the screenshot rather than lose
            # it, and cite where it really is.
            if self.screenshot_dir == self.local_screenshot_dir:
                return NA
            target = self.local_screenshot_dir / filename
            try:
                shutil.copyfile(source, target)
            except OSError:
                return NA
            return str(target.resolve())

        if self.screenshot_base:
            separator = "\\" if "\\" in self.screenshot_base else "/"
            return f"{self.screenshot_base}{separator}{filename}"
        # Not .resolve(): it rewrites a UNC path into its \\?\UNC\ form on
        # Windows, which is valid for the API but not something you can paste
        # into Explorer -- and this column is read by people.
        return str(target if target.is_absolute() else target.resolve())


def _count_existing_rows(path: Path) -> int:
    """How many data rows the report already holds, so TestID keeps counting."""
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            return sum(1 for _ in csv.DictReader(handle))
    except OSError:
        return 0
