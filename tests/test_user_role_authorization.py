"""The authorization flow, once per row of Input/UserRole_Input.csv.

Per row:

  1. Open the row's launchpad URL and log in as its Test User ID.
  2. Search for SearchAppName and open the matching app, recording a
     wall-clock window.
  3. Log out of the test user.
  4. Log in as the row's SuperUserID, in a fresh browser context.
  5. Open SU53 and capture authorization diagnostic evidence for the test user,
     validated against the window from step 2.
  6. Open /IWFND/ERROR_LOG and capture Gateway error-log evidence.
  7. Log out of the super user.

Two outputs, deliberately different in kind:

* **Output/UserRole_Result.csv** -- one row per TestID, in the agreed column
  layout. Its Passed/Failed columns are factual observations, not verdicts.
  See fiori/result_csv.py.
* **evidence/<run>/<case>/** -- screenshots, screen text, network failures, and
  a manifest tying them to the user, app, and measured window.

The pytest pass/fail is the verdict. The input file has no `expected` column, so
every row is treated as `allowed` -- the user should reach the app. Add an
`expected` column with `denied` to assert the opposite.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from fiori import gateway_log, su53
from fiori.about_dialog import (
    CONFIRMED,
    MISMATCH,
    AboutInfo,
    AppIdMismatch,
    identity_failed,
    identity_state,
    read_about,
)
from fiori.cases import RoleCase, load_cases, select_batch, select_users
from fiori.config import CONFIG
from fiori.evidence import EvidenceBundle, TimeWindow
from fiori.launchpad import (
    NAV_FAILED,
    NO_AUTH_CHECK_OUTCOMES,
    OPENED,
    AppOpenAttempt,
)
from fiori.result_csv import (
    FAILED,
    NOT_EXECUTED,
    PASSED,
    SS_APP,
    SS_APP_ID,
    SS_AUTH,
    SS_GATEWAY,
    SS_LOGIN,
    ResultRow,
    app_execution_verdict,
)
from fiori.sessions import launchpad_session, webgui_session

APP_SHOT = "02-after-open"
ABOUT_SHOT = "02b-about"
SU53_SHOT = "03-su53"
GATEWAY_SHOT = "04-gateway-log"


def _load_cases() -> tuple[list[RoleCase], str]:
    if not CONFIG.has_input:
        return [], f"{CONFIG.input_file} not found"
    try:
        return load_cases(CONFIG.input_file), ""
    except (ValueError, FileNotFoundError) as exc:
        return [], str(exc)


ALL_CASES, CASES_PROBLEM = _load_cases()

# The TestRun column decides what runs. Deselected rows are not collected at
# all, rather than reported as "Not Executed": that value means a step could not
# run when it should have -- a login failure, a transaction that would not open
# -- and a row you chose to hold back is not a finding. Mixing the two would
# cost the audit column its meaning.
SELECTED = [case for case in ALL_CASES if case.should_run]
HELD_BACK = [case for case in ALL_CASES if not case.should_run]

# Then two independent narrowings decide what *this process* runs:
#
#   FIORI_USERS       which test users -- the parallel runner's partition axis
#   FIORI_BATCH_SIZE  which slice of what is left -- the batch runner's
#
# Users first, so a worker can be both partitioned and batched: "TEST_USER_33's
# rows, in batches of 100". An error in either must surface as a collection
# error rather than a quietly empty run.
if not CASES_PROBLEM:
    try:
        CASES = select_batch(
            select_users(SELECTED, CONFIG.users), CONFIG.batch_size, CONFIG.batch
        )
    except ValueError as exc:
        CASES, CASES_PROBLEM = [], str(exc)
else:
    CASES = []

if CASES:
    CASE_PARAMS = [pytest.param(case, id=case.case_id) for case in CASES]
else:
    # Surface *why* there are no cases instead of pytest's opaque
    # "got empty parameter set" message.
    #
    # Order matters: a load failure or a bad batch number is the real reason and
    # must win over "all rows are held back", which would otherwise be reported
    # for a file whose rows are fine and whose batch number is simply wrong.
    if CASES_PROBLEM:
        reason = CASES_PROBLEM
    elif HELD_BACK:
        reason = (
            f"all {len(HELD_BACK)} row(s) are held back by the TestRun column "
            f"({', '.join(case.test_id for case in HELD_BACK[:10])}). "
            "Set TestRun to Y on the rows you want to run."
        )
    else:
        reason = "input file has no rows"
    CASE_PARAMS = [pytest.param(None, id="no-cases", marks=pytest.mark.skip(reason=reason))]


@dataclass
class UserPhase:
    """What steps 1-3 produced."""

    login_ok: bool = False
    verified_user: object | None = None
    login_error: str = ""
    login_screenshot: Path | None = None
    attempt: AppOpenAttempt | None = None
    window: TimeWindow | None = None
    app_screenshot: Path | None = None
    network: dict[str, Any] = field(default_factory=dict)
    about: AboutInfo | None = None
    about_screenshot: Path | None = None


@pytest.mark.parametrize("case", CASE_PARAMS)
def test_user_role_authorization(
    case: RoleCase, browser, fiori_config, run_id, result_writer, credentials
):
    evidence = EvidenceBundle(fiori_config.evidence_dir, run_id, case.case_id)

    row = ResultRow(
        test_id=case.test_id,
        user=case.user,
        business_role=case.business_role,
        system=case.system or fiori_config.system_label,
        url=case.launchpad_url,
        app_id=case.app_id,
        app_name=case.app_name or case.target,
        # Carried over from the input row, so the report is a superset of the
        # sheet that produced it: a failure can be diagnosed, and a filtered
        # report re-run, without going back to the input file.
        #
        # `search_name` is recorded raw -- blank when the row left it blank,
        # rather than falling back to `case.target` like `app_name` does above.
        # The blank IS the finding: it means the app was located by its name,
        # which is how a row ends up testing a different app of a similar name.
        search_name=case.search_name,
        client=case.client,
        # TestRun is deliberately NOT copied from the input row. It is left at
        # "Y", because a reported row is by definition one that ran -- and a
        # sheet with no TestRun column leaves `case.test_run` empty, which on
        # the way back in means "hold this row back". Echoing it would produce
        # a report that selects nothing when fed back as input.
    )

    # Note the absence of any password: these land in a file on disk.
    evidence.record("case", {
        "test_id": case.test_id,
        "user": case.user,
        "super_user": credentials.super_user_for(case),
        "business_role": case.business_role,
        "system": case.system,
        "client": case.client,
        "language": case.language,
        "connection_name": case.connection_name,
        "url": case.launchpad_url,
        "app_id": case.app_id,
        "app_name": case.app_name,
        "search_name": case.search_name,
        "expected": case.expected,
        "notes": case.notes,
        "input_row": case.row_number,
    })

    try:
        phase = _run_as_test_user(
            case, browser, fiori_config, evidence, credentials
        )
        evidence.record("login_ok", phase.login_ok)

        if not phase.login_ok:
            # Login failed, so nothing downstream ran. Matches the sample
            # report: every later column stays "Not Executed".
            row.login_check = FAILED
            row.login_ss = result_writer.cite_screenshot(
                phase.login_screenshot, SS_LOGIN, case.test_id
            )
            evidence.record("login_error", phase.login_error)
            pytest.fail(
                f"{case.user} could not log in to {case.launchpad_url}, so no "
                f"authorization evidence could be collected.\n{phase.login_error}\n"
                f"Evidence: {evidence.dir}"
            )

        row.login_check = PASSED
        odata_403s = phase.network.get("odata_auth_failures", [])

        # Was it the declared app, and did it run? Two columns, because the two
        # questions need different people to act on them: a wrong app is a
        # defect in the input row, a denied app is a role problem.
        _fill_app_id_column(row, case, phase, fiori_config, result_writer)

        # An App ID mismatch counts against this column only in strict mode,
        # which is why this asks `_app_identity_failed` rather than reading the
        # column it just filled. The two say different things on purpose: the
        # App ID column always reports what About saw, while this column follows
        # FIORI_ASSERT_APP_ID. Reading `row.app_id_check` here instead failed
        # `Fiori_App_execution` on a notify-only run -- the one column the
        # notify-only setting exists to leave alone.
        row.app_execution = app_execution_verdict(
            opened=phase.attempt.outcome == OPENED,
            odata_denied=bool(odata_403s),
            wrong_app=_app_identity_failed(case, phase, fiori_config),
        )
        if row.app_execution != PASSED:
            row.app_ss = result_writer.cite_screenshot(
                phase.app_screenshot, SS_APP, case.test_id
            )

        su53_result, gateway_result = _run_as_super_user(
            case, browser, fiori_config, evidence, phase.window, credentials
        )

        _fill_diagnostic_columns(
            row, su53_result, gateway_result, evidence, result_writer, case.test_id
        )

        evidence.record("time_window", phase.window)
        evidence.record("network", phase.network)
        evidence.record("su53", su53_result)
        evidence.record("gateway_log", gateway_result)

        # Notifies on a wrong app; only fails the row if FIORI_ASSERT_APP_ID
        # is set. Runs before the authorization assertions either way, so that
        # in strict mode the "you tested the wrong app" message is the one the
        # reader sees first.
        _report_app_identity(case, phase, fiori_config, evidence)

        _assert_expected_outcome(
            case, phase.attempt, phase.network, su53_result, fiori_config, evidence
        )
    finally:
        evidence.record("result_row", row.to_csv_dict())
        result_writer.add(row)
        manifest = evidence.write_manifest()
        print(f"\n[evidence] {case} -> {manifest.parent}")


# --------------------------------------------------------------------- phases


def _open_app(launchpad, case, evidence):
    """Open the case's app by whichever route this launchpad supports.

    Order matters. An explicit intent hash or tile title in the input wins,
    because it is a direct instruction. Otherwise the App Finder is tried before
    shell search: it lists exactly what the user is authorized for, and it works
    on launchpads that have no shell search box at all -- which is the case on
    the system this was built against.
    """
    if case.app_hash:
        return launchpad.attempt_open(app_hash=case.app_hash)
    if case.tile:
        return launchpad.attempt_open(tile=case.tile)

    attempt = launchpad.attempt_open_via_app_finder(
        case.search_term, case.app_name, case.search_name
    )
    if attempt.outcome == NAV_FAILED:
        # The App Finder itself was unavailable, which says nothing about the
        # user's authorizations -- fall back to shell search before concluding.
        evidence.step(
            "App Finder unavailable, falling back to shell search",
            detail=attempt.detail[:200],
        )
        fallback = launchpad.attempt_open_by_search(
            case.search_term, case.app_name, case.search_name
        )
        if fallback.outcome != NAV_FAILED:
            return fallback
    return attempt


def _app_identity_failed(case, phase, config) -> bool:
    """True only when About positively named a *different* app than this row's.

    Thin adapter over `fiori.about_dialog.identity_failed`, which holds the
    reasoning and is tested offline. Read by the `Fiori_App_execution` column
    and by the assertion, so the two cannot disagree.
    """
    if not config.assert_app_id:
        return False
    return identity_failed(
        declared=case.app_id,
        about=phase.about,
        reached_app=phase.attempt is not None and phase.attempt.reached_app,
    )


def _verify_app_identity(page, case, config, evidence) -> tuple[AboutInfo | None, Path | None]:
    """Confirm the app that opened is the one the row's `Fiori App ID` names.

    Read from the shell's own About dialog (user menu -> About), which names the
    running app: `ID` carries the Fiori app id on native Fiori apps, and
    `Technical Component ID` carries the transaction code on classic ones. Those
    are the two forms the input file's column actually holds.

    Deliberately run **after the SU53 window has closed**. Opening the dialog is
    a navigation inside the shell, and anything it checks would otherwise land
    inside the window and be reported as an authorization finding against the
    app under test.
    """
    if not config.read_about_dialog:
        return None, None

    # Captured through a list because `on_open` fires inside read_about, while
    # the dialog is still on screen -- which is the only moment the screenshot
    # is worth anything.
    shots: list[Path | None] = []
    about = read_about(
        page,
        timeout=config.ui5_timeout,
        on_open=lambda: shots.append(evidence.screenshot(page, ABOUT_SHOT)),
    )
    evidence.record("about", about)
    evidence.step(f"app identity: {about.describe(case.app_id)}")
    for warning in about.warnings:
        evidence.step(f"WARNING: {warning}")
    return about, (shots[0] if shots else None)


def _run_as_test_user(case, browser, config, evidence, credentials) -> UserPhase:
    """Steps 1-3: log in as the test user, open the app, log out.

    The password comes from `credentials`, not from `case`: the sheet no longer
    has to carry one. `credentials.password_for` still prefers a sheet value
    where there is one -- see fiori/credentials.py for why that order.
    """
    phase = UserPhase()
    # Floor for the SU53 window. Nothing this case did can predate the moment
    # its own session was opened, and without that floor the backward pad
    # reaches into the previous case -- see TimeWindow.padded.
    case_started_at = datetime.now().astimezone()
    evidence.step("logging in as test user", user=case.user, url=case.launchpad_url)

    with launchpad_session(
        browser,
        config,
        case.user,
        credentials.password_for(case),
        url=case.launchpad_url,
        base_url=case.base_url,
        client=case.client,
        language=case.language,
    ) as session:
        try:
            session.login()
            phase.login_ok = True
            phase.verified_user = session.verified_user
            if session.verification_warning:
                evidence.step(f"WARNING: {session.verification_warning}")
            else:
                evidence.step(
                    "identity verified against the server",
                    authenticated_as=session.verified_user.id
                    if session.verified_user
                    else None,
                )
            evidence.record(
                "verified_user",
                session.verified_user.to_dict() if session.verified_user else None,
            )
        except Exception as exc:
            # A failed logon is a reported result, not a crash. Capture it here,
            # while the page is still open and shows why.
            phase.login_error = str(exc)[:1000]
            phase.login_screenshot = evidence.screenshot(session.page, "00-login-failed")
            evidence.step("login FAILED", user=case.user, error=phase.login_error[:200])
            return phase

        evidence.screenshot(session.page, "01-launchpad")

        # Only the app-open step should land inside the window handed to SU53;
        # login noise before it would widen the range for no reason.
        session.recorder.reset()
        phase.window = TimeWindow(
            started_at=datetime.now().astimezone(), not_before=case_started_at
        )

        evidence.step(
            "opening app", search=case.search_term, app_name=case.app_name
        )
        phase.attempt = _open_app(session.launchpad, case, evidence)

        phase.window.close()
        # Recorded immediately: if a later step throws, the manifest must still
        # say what happened when the app was opened.
        evidence.record("app_open_attempt", phase.attempt)
        evidence.step(
            "app attempted",
            outcome=phase.attempt.outcome,
            hash=phase.attempt.hash_after,
        )

        phase.app_screenshot = evidence.screenshot(session.page, APP_SHOT)
        evidence.save_html(session.page, APP_SHOT)

        phase.network = session.recorder.to_dict()
        phase.network["odata_auth_failures"] = session.recorder.odata_auth_failures
        evidence.save_json("network-failures", phase.network)

        if phase.attempt.reached_app:
            phase.about, phase.about_screenshot = _verify_app_identity(
                session.page, case, config, evidence
            )
        else:
            # Nothing opened, so About would describe the launchpad rather than
            # the app. Reading it would cost a dialog and record a value that
            # looks like a finding and is not.
            evidence.step(
                "app identity not checked: nothing opened to identify",
                outcome=phase.attempt.outcome,
            )

        if session.launchpad.logout():
            evidence.step("logged out of test user", user=case.user)
        else:
            evidence.step(
                "WARNING: could not confirm logout through the shell user menu; "
                "the browser context is discarded anyway, so the next user starts clean"
            )

    return phase


def _run_as_super_user(case, browser, config, evidence, window, credentials):
    """Steps 4-7: log in as the super user, capture SU53 and the Gateway log.

    The diagnostic user is the same for every row of a campaign, so it normally
    comes from FIORI_SUPER_USER / FIORI_SUPER_PASSWORD rather than from 8,419
    repetitions of itself in the sheet.
    """
    super_user = credentials.super_user_for(case)
    evidence.step("logging in as super user", user=super_user)

    with webgui_session(
        browser,
        config,
        super_user,
        credentials.super_password_for(case),
        transaction=su53.TRANSACTION,
        base_url=case.base_url,
        client=case.client,
        language=case.language,
    ) as session:
        su53_result = su53.capture(
            session.webgui, config, case.user, window, evidence, name=SU53_SHOT
        )
        gateway_result = gateway_log.capture(
            session.webgui, config, case.user, window, evidence, name=GATEWAY_SHOT
        )
        # webgui_session logs off in its teardown (step 7).

    evidence.step("logged out of super user", user=super_user)
    return su53_result, gateway_result


# ------------------------------------------------------------- report columns


def _fill_app_id_column(row, case, phase, config, writer):
    """Set `Fiori_App_ID_executed` from what the About dialog reported.

    Uses all three values, and the distinction between the last two is the
    reason the column is worth having:

        Passed        About names the declared app
        Failed        About names a different app -- the wrong app was tested
        Not Executed  the check could not run at all

    `Not Executed` covers four causes, none of them a finding about this user's
    roles: the reader was switched off, nothing opened so there was nothing to
    identify, the row declares no App ID, or the dialog could not be read.
    Reporting any of those as `Failed` would send somebody hunting for a role
    problem that does not exist.
    """
    state = identity_state(
        declared=case.app_id,
        about=phase.about,
        reached_app=phase.attempt is not None and phase.attempt.reached_app,
    )

    if state == CONFIRMED:
        row.app_id_check = PASSED
    elif state == MISMATCH:
        row.app_id_check = FAILED
        # The About dialog is the evidence here: it names the app that really
        # opened, which a screenshot of the app itself does not.
        row.app_id_ss = writer.cite_screenshot(
            phase.about_screenshot, SS_APP_ID, case.test_id
        )
    else:
        row.app_id_check = NOT_EXECUTED


def _fill_diagnostic_columns(row, su53_result, gateway_result, evidence, writer, test_id):
    """Set the SU53 and Gateway columns from what was actually observed.

    "Not Executed" is used where the result cannot be attributed to this user --
    an unfiltered screen lists everyone's entries, so neither a hit nor a miss
    means anything, and reporting either would be a lie.
    """
    if not su53_result.user_filter_applied:
        row.auth_check = NOT_EXECUTED
        evidence.step(
            "WARNING: 'Authorisation check' is Not Executed -- "
            + _why_not_executed(su53_result, "SU53", "it could not be filtered to the test user")
        )
    elif su53_result.has_failure_in_window:
        row.auth_check = FAILED
        row.auth_ss = writer.cite_screenshot(
            evidence.dir / f"{SU53_SHOT}.png", SS_AUTH, test_id
        )
    else:
        row.auth_check = PASSED

    if not gateway_result.is_attributable:
        row.gateway_check = NOT_EXECUTED
        evidence.step(
            "WARNING: 'Fiori_gateway_errorlog' is Not Executed -- "
            + _why_not_executed(
                gateway_result,
                "/IWFND/ERROR_LOG",
                "its grid could not be read and attributed to the test user",
            )
        )
    elif gateway_result.has_entries_in_window:
        row.gateway_check = FAILED
        row.gateway_ss = writer.cite_screenshot(
            evidence.dir / f"{GATEWAY_SHOT}.png", SS_GATEWAY, test_id
        )
    else:
        row.gateway_check = PASSED


def _why_not_executed(result, transaction: str, default_reason: str) -> str:
    """The real reason a diagnostic column is Not Executed.

    Worth the indirection because the two causes need different people to act.
    "The transaction never opened" is the *diagnostic* user's authorizations --
    a setup problem. "It opened but could not be filtered" is a selector
    problem in this suite. Reporting the second when the first happened sent
    the reader looking in the wrong place entirely.
    """
    if not getattr(result, "transaction_opened", True):
        reason = f"{transaction} never opened, so the step did not run at all"
    else:
        reason = default_reason

    detail = result.warnings[0].splitlines()[0] if result.warnings else ""
    return f"{reason}. {detail}".strip()


# ----------------------------------------------------------------- assertions


def _report_app_identity(case, phase, config, evidence):
    """Notify when About names a different app than the row's `Fiori App ID`.

    **Notifies by default; does not fail.** A mismatch is a defect in the input
    *row*, not in the user's authorizations, so stopping the case would bury the
    finding the campaign exists to produce. It is reported three ways instead:

      * `Fiori_App_ID_executed` = `Failed` in the result sheet
      * an `AppIdMismatch` warning, which pytest collects into its summary so a
        long run surfaces every affected row in one place at the end
      * the full reading in the evidence manifest

    Set `FIORI_ASSERT_APP_ID=true` to make it fail the row as well, once the
    input's App ID column is trustworthy enough for that to be useful.

    Each of these is a different situation and only one is a defect:

    * **The app never opened.** Nothing to identify; the open outcome is the
      finding and is asserted separately.
    * **No App ID declared.** Nothing to check against. The observed id is
      recorded anyway, which is the cheapest way to fill the column in.
    * **About unreadable.** The check did not run -- never silently treated as
      a match, because an unverified app and a confirmed one must not produce
      the same report.
    * **About names a different app.** Notified, and failed only in strict mode.
    """
    about = phase.about
    if about is None:
        return
    if phase.attempt is None or not phase.attempt.reached_app:
        return
    if not case.app_id:
        evidence.step(
            f"row declares no Fiori App ID; About reports {about.observed_id!r} "
            f"({about.fields.get('title', '')!r})"
        )
        return
    if not about.is_readable:
        evidence.step(
            f"WARNING: could not confirm this is {case.app_id} -- "
            f"{about.describe(case.app_id)}. 'Fiori_App_ID_executed' is "
            "Not Executed, and the authorization result below is about whatever "
            "app the name resolved to."
        )
        return

    state = identity_state(case.app_id, about, phase.attempt.reached_app)
    if state == CONFIRMED:
        return

    detail = (
        f"{case.test_id} declares Fiori App ID {case.app_id!r}, but the app that "
        f"opened identifies itself as {about.observed_id!r} "
        f"({about.fields.get('title', '')!r}), so this row tested a different app.\n"
        f"  searched for:   {case.search_term!r}\n"
        f"  intent opened:  {phase.attempt.hash_after}\n"
        f"  About ID:       {about.fields.get('id', '') or '(not shown)'}\n"
        f"  About tech ID:  {about.fields.get('technical component id', '')!r}\n"
        f"  framework:      {about.fields.get('framework id', '')!r}\n"
        "Either correct the Fiori App ID column, or set SearchAppName to the "
        "app that ID denotes -- on this input every row leaves SearchAppName "
        "blank, and 135 app names are a prefix of another app's name.\n"
        f"Evidence: {evidence.dir}"
    )

    evidence.step(f"APP ID MISMATCH: {about.describe(case.app_id)}")
    # Carried to pytest's warnings summary, so one long run reports every
    # affected row together instead of one line buried per case.
    warnings.warn(AppIdMismatch(detail), stacklevel=2)

    if config.assert_app_id:
        raise AssertionError(
            detail + "\nFIORI_ASSERT_APP_ID is set, so this fails the row."
        )


def _assert_expected_outcome(case, attempt, network, su53_result, config, evidence):
    odata_403s = network.get("odata_auth_failures", [])
    where = f"\nEvidence: {evidence.dir}"

    if case.expects_access:
        assert attempt.outcome == OPENED, (
            f"{case.user} ({case.business_role}) should be able to open "
            f"{case.target!r} [{case.app_id}] but the outcome was {attempt.outcome!r}.\n"
            f"Errors on screen: {attempt.error_texts or 'none'}\n"
            f"Detail: {attempt.detail}{where}"
        )
        assert not odata_403s, (
            f"{case.user} opened {case.target!r}, but {len(odata_403s)} OData request(s) "
            f"were rejected with 401/403, so the app is only partly authorized:\n"
            + "\n".join(f"  {r['status']} {r['url']}" for r in odata_403s[:5])
            + where
        )
        assert not su53_result.has_failure_in_window, (
            f"{case.user} opened {case.target!r}, but SU53 records a failed authorization "
            f"check inside the test window. The app loaded, but something it called was "
            f"denied -- a partial-authorization finding.\n"
            f"  objects denied in-window: {su53_result.failing_objects_in_window[:5]}\n"
            + "".join(
                f"  {row['timestamp']}  {row['object'] or '(object not named)'}  "
                f"{row['result_lines'][:1]}\n"
                for row in su53_result.significant_failing_rows[:5]
            )
            + where
        )
        return

    # expected == denied
    denied_somehow = attempt.looks_denied or bool(odata_403s)
    assert denied_somehow, (
        f"{case.user} was expected to be DENIED {case.target!r}, but the app opened "
        f"cleanly with no authorization errors and no rejected OData calls. "
        f"This is an over-authorization finding: check the roles assigned to "
        f"{case.user}.{where}"
    )

    if attempt.outcome in NO_AUTH_CHECK_OUTCOMES:
        # Correct and expected: the app was never started, so the server ran no
        # authorization check and SU53 has nothing to show. Asserting on SU53
        # here would fail every correctly-unassigned user.
        evidence.step(
            f"denial confirmed at the launchpad layer ({attempt.outcome}); "
            "no SU53 entry is expected because no authorization check ran"
        )
        return

    if not su53_result.user_filter_applied:
        evidence.step(
            "WARNING: SU53 could not be filtered to the test user, so its contents are "
            "not asserted. Review the SU53 screenshot by hand, or switch to STAUTHTRACE."
        )
        return

    if not config.assert_su53_timestamp:
        evidence.step(
            "SU53 timestamp assertion disabled (FIORI_ASSERT_SU53_TIMESTAMP=false); "
            f"recorded objects: {su53_result.authorization_objects[:5]}"
        )
        return

    assert su53_result.has_failure_in_window, (
        f"{case.user} was denied {case.target!r} as expected, but SU53 shows no failed "
        f"authorization check inside the measured window.\n"
        f"  window checked:   {su53_result.window_checked}\n"
        f"  rows read:        {su53_result.rows_read}\n"
        f"  timestamps found: {[t.isoformat() for t in su53_result.timestamps[:5]] or 'none'}\n"
        f"  objects found:    {su53_result.authorization_objects[:5] or 'none'}\n"
        f"  failure lines:    {su53_result.failure_lines[:3] or 'none'}\n"
        f"  SU53 status bar:  {su53_result.status_text!r}\n"
        f"  warnings:         {su53_result.warnings}\n"
        "If timestamps were found but fell outside the window, this is a clock offset "
        "between the SAP system and this machine: set FIORI_SYSTEM_TZ_OFFSET_MINUTES "
        "(scripts/probe_webgui.py prints the system time)." + where
    )
