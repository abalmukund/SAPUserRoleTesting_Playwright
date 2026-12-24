"""Test configuration, read from environment / .env.

Nothing system-specific is hard-coded in the tests. Copy `.env.example` to
`.env`, fill it in, and the suite points at your system.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

try:  # optional, but convenient
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except ImportError:  # pragma: no cover
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    return int(raw)


def _env_path(name: str) -> Path | None:
    """An optional path setting: project-relative unless already absolute.

    Keeping relative values project-relative is what makes the suite portable.
    Resolving them against the process's working directory instead would mean
    `pytest` from the project root and `pytest` from a parent folder wrote their
    output to different places -- and the second would look like it worked.

    Absolute paths, including UNC shares, are returned untouched.
    """
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    return candidate if candidate.is_absolute() else PROJECT_ROOT / candidate


# Credential settings accept more than one spelling, in this order.
#
# Why aliases: the input sheet's own vocabulary is `SuperUserID`,
# `SuperUserPassword` and `Test Password`, so `SUPER_USER` and
# `TEST_USER_PASSWORD` are what anyone transcribing the sheet into .env will
# reach for first -- and a credential that is set but silently not read is a
# particularly bad failure, because the run then reports logon failures that
# look like real findings. The CSV loader already matches its headers through an
# alias table for the same reason.
#
# The FIORI_-prefixed name is canonical and listed first. The un-prefixed ones
# are accepted because they are the obvious spellings, with the caveat that
# `SUPER_USER` is generic enough to collide with something unrelated on a shared
# machine -- the prefixed name wins wherever both are set.
TEST_PASSWORD_ENVS = (
    "FIORI_DEFAULT_TEST_PASSWORD",
    "FIORI_TEST_PASSWORD",
    "TEST_USER_PASSWORD",
    "TEST_PASSWORD",
)
SUPER_USER_ENVS = ("FIORI_SUPER_USER", "SUPER_USER", "SUPERUSERID")
SUPER_PASSWORD_ENVS = (
    "FIORI_SUPER_PASSWORD",
    "SUPER_USER_PASSWORD",
    "SUPER_PASSWORD",
    "SUPERUSERPASSWORD",
)


def _env_any(names: tuple[str, ...], default: str = "") -> str:
    """First of `names` with a non-empty value."""
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return default


def env_source(names: tuple[str, ...]) -> str:
    """Which of `names` actually supplied the value, for the run header.

    Returns the variable's *name*, never its value: this is reported in
    pytest's header and by check_setup.py, both of which are read over
    shoulders and pasted into tickets.
    """
    for name in names:
        if os.getenv(name, "").strip():
            return name
    return ""


def _env_ints(name: str, default: tuple[int, ...]) -> tuple[int, ...]:
    """Comma-separated integers, e.g. FIORI_SU53_FAILURE_CODES=4,12.

    A value that is set but unparseable falls back to the default rather than
    crashing a campaign hours in -- but it is not silent: the run header prints
    the codes in force, so a typo shows up there.
    """
    raw = os.getenv(name)
    if raw is None:
        return default
    codes = []
    for item in raw.split(","):
        item = item.strip()
        if item.isdigit():
            codes.append(int(item))
    return tuple(codes) if codes else default


def _env_list(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Comma-separated env var as a tuple, upper-cased.

    An explicitly empty value means an empty list, not the default -- that is
    how you switch the SU53 ignore list off entirely.
    """
    raw = os.getenv(name)
    if raw is None:
        return default
    return tuple(item.strip().upper() for item in raw.split(",") if item.strip())


@dataclass(frozen=True)
class FioriConfig:
    # ----------------------------------------------------------------- system
    # Base URL of the system, e.g. https://my123456.s4hana.cloud.sap
    base_url: str = field(default_factory=lambda: os.getenv("FIORI_BASE_URL", "").rstrip("/"))

    # Path to the launchpad home. Common values:
    #   S/4HANA Cloud:      /ui#Shell-home
    #   ABAP on-prem FLP:   /sap/bc/ui2/flp#Shell-home
    #   BTP portal site:    /site#Shell-home
    launchpad_path: str = field(
        default_factory=lambda: os.getenv("FIORI_LAUNCHPAD_PATH", "/sap/bc/ui2/flp#Shell-home")
    )

    # SAP GUI for HTML (Web GUI) endpoint. This is how SU53 and
    # /IWFND/ERROR_LOG are reached -- both are Dynpro transactions, not Fiori apps.
    webgui_path: str = field(
        default_factory=lambda: os.getenv("FIORI_WEBGUI_PATH", "/sap/bc/gui/sap/its/webgui")
    )

    # Client and language are appended to Web GUI URLs. Language matters: the
    # Web GUI helpers locate screen fields by their *label text*, so the logon
    # language must match the labels in fiori/su53.py and fiori/gateway_log.py.
    sap_client: str = field(default_factory=lambda: os.getenv("FIORI_SAP_CLIENT", ""))
    sap_language: str = field(default_factory=lambda: os.getenv("FIORI_SAP_LANGUAGE", "EN"))

    # ------------------------------------------------------------------- auth
    # Generic single-user credentials (used by the plain launchpad tests).
    user: str = field(default_factory=lambda: os.getenv("FIORI_USER", ""))
    password: str = field(default_factory=lambda: os.getenv("FIORI_PASSWORD", ""))

    # The diagnostic user that may run SU53 and /IWFND/ERROR_LOG.
    super_user: str = field(default_factory=lambda: _env_any(SUPER_USER_ENVS))
    super_password: str = field(default_factory=lambda: _env_any(SUPER_PASSWORD_ENVS))

    # The password the test users share. QA systems commonly give every test
    # user the same one, so this is one setting rather than a column in the
    # input sheet -- see fiori/credentials.py.
    default_test_password: str = field(
        default_factory=lambda: _env_any(TEST_PASSWORD_ENVS)
    )

    # Ask for any credential that is still missing, once, before the run starts.
    #
    # Opt-in, and deliberately not inferred from "is there a terminal". That
    # inference was tried and measured wrong: on Windows `getpass` reads the
    # console directly through msvcrt, and under pytest `sys.stdin.isatty()`
    # returns True even with stdin redirected from /dev/null -- so a run with
    # nowhere to read from blocked on the console forever, printing nothing.
    #
    # An unattended campaign that hangs at minute zero is worse than one that
    # refuses to start, so prompting happens only when asked for.
    prompt_credentials: bool = field(
        default_factory=lambda: _env_bool("FIORI_PROMPT", False)
    )

    # Reused browser session, produced by scripts/save_auth.py. Used only by the
    # single-user launchpad tests -- the role tests always log in explicitly,
    # because a captured session would silently pin every case to one user.
    storage_state: Path = field(
        default_factory=lambda: PROJECT_ROOT
        / os.getenv("FIORI_STORAGE_STATE", "auth/storage_state.json")
    )

    # ------------------------------------------------------- role test inputs
    # The test matrix. Carries TestID, both sets of credentials, the launchpad
    # URL, and the app to open -- so the role tests need nothing from .env.
    input_file: Path = field(
        default_factory=lambda: PROJECT_ROOT
        / os.getenv("FIORI_INPUT_FILE", "Input/UserRole_Input.csv")
    )
    evidence_dir: Path = field(
        default_factory=lambda: PROJECT_ROOT / os.getenv("FIORI_EVIDENCE_DIR", "evidence")
    )

    # ------------------------------------------------------------ result sheet
    # The CSV the run reports into, in the agreed column layout.
    result_file: Path = field(
        default_factory=lambda: PROJECT_ROOT
        / os.getenv("FIORI_RESULT_FILE", "Output/UserRole_Result.csv")
    )
    # Where the report's screenshots are actually written. Set it to a UNC share
    # to publish them straight onto it, e.g.
    # \\SERVER\Share\UserRoleAutomation\Output. Blank writes them beside the
    # result file.
    #
    # A relative value is taken as project-relative, like every other path
    # setting here, so it does not depend on which directory pytest was
    # launched from. An absolute path -- including a UNC share -- is used as
    # given: `PROJECT_ROOT / r"\\SERVER\Share"` silently yields the share
    # alone, dropping the directory you asked for.
    screenshot_dir: Path | None = field(
        default_factory=lambda: _env_path("FIORI_SCREENSHOT_DIR")
    )
    # Prefix written into the screenshot columns, when the place the sheet's
    # readers see is not the place the files are written -- a share mounted
    # under a different name, say. Blank cites wherever they were actually
    # written, which is what you want whenever `screenshot_dir` is already the
    # shared location.
    screenshot_base: str = field(
        default_factory=lambda: os.getenv("FIORI_SCREENSHOT_BASE", "").rstrip("\\/")
    )
    # Goes in the "System" column.
    system_label: str = field(default_factory=lambda: os.getenv("FIORI_SYSTEM_LABEL", "S4"))
    # Appended to, rather than replaced, when true. Default false so TestID
    # numbering restarts cleanly at Test1 on every run.
    result_append: bool = field(default_factory=lambda: _env_bool("FIORI_RESULT_APPEND", False))
    # Stamp each run's report with the run time, so a run never overwrites an
    # earlier one's results: UserRole_Result_20260101-090000.csv.
    #
    # The stamp is the run id, which is also the evidence folder's name -- so a
    # report and the evidence behind it carry the same one and can be matched
    # up months later. Set false for a single fixed filename instead, which is
    # what a downstream job watching one path wants.
    result_timestamp: bool = field(
        default_factory=lambda: _env_bool("FIORI_RESULT_TIMESTAMP", True)
    )

    # Date format used when typing into Dynpro selection screens. Must match the
    # system's date format or the selection is rejected. SAP European default.
    sap_date_format: str = field(
        default_factory=lambda: os.getenv("FIORI_SAP_DATE_FORMAT", "%d.%m.%Y")
    )
    sap_time_format: str = field(
        default_factory=lambda: os.getenv("FIORI_SAP_TIME_FORMAT", "%H:%M:%S")
    )

    # --------------------------------------------- single-user launchpad tests
    tile_title: str = field(default_factory=lambda: os.getenv("FIORI_TILE", ""))
    search_term: str = field(default_factory=lambda: os.getenv("FIORI_SEARCH_TERM", ""))
    app_hash: str = field(default_factory=lambda: os.getenv("FIORI_APP_HASH", ""))

    # ------------------------------------------------------- SU53 time scoping
    # SU53 reports timestamps in the SAP system / user timezone, which is often
    # NOT the timezone of the machine running the tests. Set this to
    # (system clock - local clock) in minutes. scripts/probe_webgui.py prints
    # the system time so you can read the offset straight off it.
    # "auto" (or unset): read the system's time zone from SAP itself -- see
    # fiori/system_clock.py. A number overrides that.
    system_tz_offset_minutes: int = field(
        default_factory=lambda: 0
        if os.getenv("FIORI_SYSTEM_TZ_OFFSET_MINUTES", "auto").strip().lower() in ("", "auto")
        else _env_int("FIORI_SYSTEM_TZ_OFFSET_MINUTES", 0)
    )
    system_tz_auto: bool = field(
        default_factory=lambda: os.getenv("FIORI_SYSTEM_TZ_OFFSET_MINUTES", "auto").strip().lower()
        in ("", "auto")
    )
    # Slack on either end of the measured window, to absorb clock skew.
    su53_tolerance_minutes: int = field(
        default_factory=lambda: _env_int("FIORI_SU53_TOLERANCE_MINUTES", 10)
    )
    # Turn off to record the timestamp in the evidence manifest without
    # failing the test on it. Useful on the first run, before the offset is known.
    assert_su53_timestamp: bool = field(
        default_factory=lambda: _env_bool("FIORI_ASSERT_SU53_TIMESTAMP", True)
    )

    # Authorization objects the Fiori *shell* checks on every app load, whoever
    # the user is and whatever the app. They are recorded as evidence like any
    # other denial, but they do not decide the verdict.
    #
    # The default holds exactly one object, and only because it was observed:
    # /UIF/FLEX is the UI-adaptation ("Adapt UI") check the launchpad runs on
    # each navigation. An ordinary business user is not meant to have it, so a
    # correctly-authorized user who opened their app perfectly well still logs
    # four of these -- and the 'Authorisation check' column read Failed because
    # of it, which would mislead anyone auditing the report.
    #
    # Add to it deliberately, not to quieten a failure you have not explained:
    # anything listed here can no longer fail a test.
    # How many times to retry scoping SU53 to the test user before giving up.
    #
    # The failure is a race: SU53's application toolbar paints after the
    # Dynpro body, and under load the 'Display for Different User' entry or
    # the popup's field can miss its wait. Measured at 2 of 43 live cases.
    # Each attempt reopens the transaction first, so a retry starts clean,
    # and waits are stretched on later attempts.
    #
    # Worth retrying rather than accepting: an unfiltered SU53 is reported
    # as Not Executed, and because SU53's data ages out within hours the
    # only recovery is re-running the row.
    su53_filter_attempts: int = field(
        default_factory=lambda: _env_int("FIORI_SU53_FILTER_ATTEMPTS", 3)
    )

    su53_ignore_objects: tuple[str, ...] = field(
        default_factory=lambda: _env_list("FIORI_SU53_IGNORE_OBJECTS", ("/UIF/FLEX",))
    )

    # Which AUTHORITY-CHECK return codes in SU53's `INT4` column count as an
    # authorization failure.
    #
    #   4   the user has the object but not the required field values
    #   12  the object is not in the user's master record at all
    #
    # Those two, and only those two. Other non-zero codes mean something else
    # entirely -- 16 is a missing profile, 24 a field name or value the calling
    # program got wrong, 8 too many parameters -- and reporting one of those as
    # a denial would send somebody granting authorizations that were never the
    # issue. See SU53_FAILURE_CODES in fiori/sap_parse.py.
    su53_failure_codes: tuple[int, ...] = field(
        default_factory=lambda: _env_ints("FIORI_SU53_FAILURE_CODES", (4, 12))
    )

    # Which SU53 return codes make a row's SU53 log worth keeping (fiori/su53_log.py).
    # Only 4 by default: a plain "no authorization".
    su53_log_codes: tuple[int, ...] = field(
        default_factory=lambda: _env_ints("FIORI_SU53_LOG_CODES", (4,))
    )

    # --------------------------------------------------------------- batching
    # Run the campaign in slices instead of one enormous process.
    #
    # A large matrix -- 10,000 rows, say -- works out at roughly 180
    # hours end to end. One pytest process holding that is a bad bet: a hang, a
    # reboot, or a dropped VPN takes the whole thing, and there is no way to
    # retry part of it. Batches of 100 are about 108 minutes each, and each
    # batch is its own process with its own timestamped report, so a lost batch
    # costs one batch.
    #
    # 0 disables batching and runs everything TestRun selected.
    batch_size: int = field(default_factory=lambda: _env_int("FIORI_BATCH_SIZE", 0))
    # Which slice this process runs, 1-based.
    batch: int = field(default_factory=lambda: _env_int("FIORI_BATCH", 1))

    # Restrict this process to these test users. Empty means all of them.
    #
    # This is the axis scripts/run_parallel.py partitions on, and the axis
    # matters: a test user's SU53 data is their own, so workers holding
    # different users cannot read each other's evidence -- while two workers
    # holding the *same* user would overlap each other's measured windows.
    # Keeping all of a user's rows in one process is what makes concurrency
    # safe here.
    users: tuple[str, ...] = field(
        default_factory=lambda: _env_list("FIORI_USERS", ())
    )
    # Shared by every worker in one parallel run, so they write into a single
    # evidence folder and their reports can be matched up. Blank means each
    # process stamps its own.
    run_id: str = field(default_factory=lambda: os.getenv("FIORI_RUN_ID", "").strip())

    # ------------------------------------------------------- App ID validation
    # Read the shell's About dialog after the app opens, to confirm that what
    # opened really is the app the input file's `Fiori App ID` names. Apps are
    # located by *name* (SearchAppName), so without this the ID is a label
    # nobody checked -- a name resolving to the wrong app would be tested
    # silently and reported under an ID that was never verified.
    #
    # Costs one dialog open per case, inside the test user's session but after
    # the SU53 window has closed.
    read_about_dialog: bool = field(
        default_factory=lambda: _env_bool("FIORI_READ_ABOUT", True)
    )
    # Whether a mismatch also FAILS the case, or only notifies.
    #
    # Default false: a mismatch is reported in the `Fiori_App_ID_executed`
    # column, raised as an AppIdMismatch warning in pytest's summary, and
    # recorded in the evidence manifest -- but it does not fail the row and does
    # not touch `Fiori_App_execution`.
    #
    # That default is a measured choice, not caution. An App ID mismatch is a
    # defect in the *input row*, not in the user's authorizations, and the
    # supplied matrix has 135 app names that are a prefix of another app's name
    # (every row also leaves SearchAppName blank, so all of them resolve by
    # name). Failing on those would bury the authorization findings the campaign
    # exists to produce.
    #
    # Set true once the input's App ID column is trustworthy, to make a
    # mismatch stop the row.
    assert_app_id: bool = field(
        default_factory=lambda: _env_bool("FIORI_ASSERT_APP_ID", False)
    )

    # ----------------------------------------------------------------- tuning
    ui5_timeout: int = field(default_factory=lambda: _env_int("FIORI_UI5_TIMEOUT", 60_000))
    login_timeout: int = field(default_factory=lambda: _env_int("FIORI_LOGIN_TIMEOUT", 120_000))
    webgui_timeout: int = field(default_factory=lambda: _env_int("FIORI_WEBGUI_TIMEOUT", 60_000))

    # Page loads and the navigation a logon submit triggers -- NOT element
    # waits, which keep the shorter action budget so a missing app is still
    # detected quickly.
    #
    # Playwright gives a navigation the page's action timeout unless told
    # otherwise, which leaves `goto` on 30s. When a system is under load that,
    # and not the credentials, is what fails first: the symptoms are
    # `Page.goto: Timeout 30000ms exceeded` with nothing ever submitted, and a
    # submit click that landed and is still "waiting for scheduled navigations
    # to finish". Both read as a login failure and neither is one, so the
    # navigation budget is kept separate and generous.
    nav_timeout: int = field(default_factory=lambda: _env_int("FIORI_NAV_TIMEOUT", 90_000))

    # Many corporate SAP systems use internal CA certs.
    ignore_https_errors: bool = field(
        default_factory=lambda: _env_bool("FIORI_IGNORE_HTTPS_ERRORS", True)
    )

    # ------------------------------------------------------------- properties
    def resolved_result_file(self, run_stamp: str) -> Path:
        """Where this run's report goes.

        With `result_timestamp` on (the default) the run stamp is inserted
        before the extension, so each execution writes a new file and no run
        can overwrite another's results. Pass the run id, so the report and its
        evidence folder share a stamp.
        """
        if not self.result_timestamp or not run_stamp:
            return self.result_file
        base = self.result_file
        return base.with_name(f"{base.stem}_{run_stamp}{base.suffix}")

    @property
    def launchpad_url(self) -> str:
        return f"{self._require_base_url()}{self.launchpad_path}"

    def webgui_url(
        self,
        transaction: str,
        base_url: str = "",
        client: str = "",
        language: str = "",
    ) -> str:
        """URL that opens `transaction` directly in SAP GUI for HTML.

        The overrides let a case drive its own host, client, and language,
        which the input file supplies per row. They fall back to .env.
        """
        params = [f"~transaction={quote(transaction)}"]
        effective_client = client or self.sap_client
        effective_language = language or self.sap_language
        if effective_client:
            params.append(f"sap-client={quote(effective_client)}")
        if effective_language:
            params.append(f"sap-language={quote(effective_language)}")
        host = (base_url or self._require_base_url()).rstrip("/")
        return f"{host}{self.webgui_path}?{'&'.join(params)}"

    @property
    def has_input(self) -> bool:
        return self.input_file.is_file()

    def _require_base_url(self) -> str:
        if not self.base_url:
            raise RuntimeError(
                "FIORI_BASE_URL is not set. Copy .env.example to .env and fill it in."
            )
        return self.base_url

    @property
    def has_credentials(self) -> bool:
        return bool(self.user and self.password)

    @property
    def has_super_credentials(self) -> bool:
        return bool(self.super_user and self.super_password)

    @property
    def has_storage_state(self) -> bool:
        return self.storage_state.is_file()


CONFIG = FioriConfig()
