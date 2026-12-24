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
from fiori.reopen import reopen_until_identity_matches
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
    auth_error_code,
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
# Users first, so a worker can be both partitioned and batched: "TESTUSER33's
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
    # When this row started, recorded before the logon is attempted. `window` is
    # only opened once login succeeds, so on a failed logon this is the only
    # thing that can date the row -- and the Gateway log is read for those rows
    # too, so it needs a window to ask about. See `_diagnostic_window`.
    started_at: datetime | None = None
    app_screenshot: Path | None = None
    network: dict[str, Any] = field(default_factory=dict)
    about: AboutInfo | None = None
    about_screenshot: Path | None = None


@pytest.mark.parametrize("case", CASE_PARAMS)
def test_user_role_authorization(
    case: RoleCase, browser, fiori_config, run_id, result_writer, credentials, su53_logs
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
        # `search_name` records the term ACTUALLY TYPED, not the input cell.
        # On a row that left SearchAppName blank this is the app name with every
        # " - " replaced by a space (see `cases.normalised_search_name`); on a
        # row that filled it, it is that value verbatim.
        #
        # It used to be echoed raw, so a blank cell meant "located by app name"
        # and the reader had to re-derive the typed term to understand an
        # app_not_found. Writing the resolved value makes the column answer the
        # question it is named for -- what was searched for at runtime -- for
        # every row rather than only the ones that pre-filled it.
        search_name=case.search_term,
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

    # Constructed here rather than inside _run_as_test_user so that a crash
    # part way through that function still leaves this one holding whatever it
    # managed to establish. Without it, an exception after a successful login
    # propagated out with the phase object still local to the callee, and the
    # `finally` below wrote Login_Check at its "Not Executed" default for a row
    # whose login demonstrably worked.
    phase = UserPhase()

    # Raised by the test-user phase, re-raised after the diagnostics have run.
    # Holding it rather than letting it propagate is what keeps the Gateway log
    # readable on a row that died mid-way -- 11 rows of the last campaign.
    case_error: BaseException | None = None

    try:
        try:
            _run_as_test_user(
                case, browser, fiori_config, evidence, credentials, phase
            )
            evidence.record("login_ok", phase.login_ok)

            if phase.login_ok:
                row.login_check = PASSED
                odata_403s = phase.network.get("odata_auth_failures", [])

                # Was it the declared app, and did it run? Two columns, because
                # the two questions need different people to act on them: a
                # wrong app is a defect in the input row, a denied app is a
                # role problem.
                _fill_app_id_column(row, case, phase, fiori_config, result_writer)

                # An App ID mismatch counts against this column only in strict
                # mode, which is why this asks `_app_identity_failed` rather
                # than reading the column it just filled. The two say different
                # things on purpose: the App ID column always reports what About
                # saw, while this column follows FIORI_ASSERT_APP_ID. Reading
                # `row.app_id_check` here instead failed `Fiori_App_execution`
                # on a notify-only run -- the one column the notify-only setting
                # exists to leave alone.
                row.app_execution = app_execution_verdict(
                    opened=phase.attempt.outcome == OPENED,
                    odata_denied=bool(odata_403s),
                    wrong_app=_app_identity_failed(case, phase, fiori_config),
                    # Reports "Not Found" rather than "Failed": the app was
                    # never located, so there was no app to run or deny.
                    not_found=_app_not_found(phase.attempt),
                )
                # Screenshot on anything that is not a pass -- Failed AND
                # Not Found. For a Not Found row it shows the search results
                # the launchpad actually returned, which is what tells you
                # whether the term was wrong or the app is genuinely unassigned.
                if row.app_execution != PASSED:
                    row.app_ss = result_writer.cite_screenshot(
                        phase.app_screenshot, SS_APP, case.test_id
                    )
            else:
                # The logon failed. Every column the test-user session would
                # have filled stays Not Executed -- but the diagnostics below
                # still run, because the Gateway log does not depend on this
                # user having got in.
                row.login_check = FAILED
                row.login_ss = result_writer.cite_screenshot(
                    phase.login_screenshot, SS_LOGIN, case.test_id
                )
                evidence.record("login_error", phase.login_error)
        except Exception as exc:  # noqa: BLE001
            # Deliberately broad, and deliberately not re-raised here. Whatever
            # went wrong, the Gateway log for this row's window is still
            # readable and is still wanted; the error is re-raised below, once
            # the diagnostics and the row have been recorded, so pytest still
            # reports the row as failed with this traceback.
            #
            # `Exception`, not `BaseException`, and that matters in both
            # directions. pytest's own `fail`/`skip` derive from BaseException
            # precisely so they are not caught like this, so they still cut
            # straight out -- which is why the login-failure `pytest.fail` is
            # placed AFTER the diagnostics below rather than here. KeyboardInterrupt
            # also still stops the run immediately, as it should.
            case_error = exc
            evidence.step(
                "ERROR in the test-user phase; collecting diagnostics anyway "
                "before reporting it",
                error=str(exc)[:300],
            )

        # ----------------------------------------------- gated diagnostics
        # Both the SU53 and the Gateway check are gated now -- see
        # `_diagnostics_apply`. A failed logon or an app that was never found
        # skips the super-user phase entirely, which is also the expensive part
        # of a row: two logons, two transactions and a logout.
        if _diagnostics_apply(phase):
            su53_result, gateway_result = _run_as_super_user(
                case,
                browser,
                fiori_config,
                evidence,
                _diagnostic_window(phase),
                credentials,
            )
            _fill_diagnostic_columns(
                row,
                su53_result,
                gateway_result,
                evidence,
                result_writer,
                case.test_id,
                ran_auth_check=_ran_auth_check(phase.attempt),
            )
            # SU53 forgets: keep its text now if this user was denied with code 4.
            try:
                saved = su53_logs.record(case, su53_result)
                if saved:
                    row.su53_log = result_writer.cite_path(saved)
                    evidence.step("SU53 log kept (return code 4)", file=row.su53_log)
            except OSError as exc:
                evidence.step("WARNING: could not write the SU53 log", error=str(exc)[:200])
        else:
            # Default-constructed results, so the evidence manifest still
            # records the two keys with `transaction_opened` false rather than
            # dropping them -- a reader can then tell "not attempted" from
            # "attempted and found nothing", which a missing key cannot.
            su53_result = su53.Su53Result(user=case.user)
            # No `user` field on this one -- the Gateway log is system-wide and
            # records which users it saw rather than being scoped to one.
            gateway_result = gateway_log.GatewayLogResult()
            row.auth_check = NOT_EXECUTED
            row.gateway_check = NOT_EXECUTED
            evidence.step(
                "SU53 and Gateway checks skipped: "
                + (
                    "the logon failed"
                    if not phase.login_ok
                    else "the app was never found, so nothing server-side was "
                         "asked about it"
                )
                + " -- both columns are Not Executed"
            )

        evidence.record("time_window", phase.window)
        evidence.record("network", phase.network)
        evidence.record("su53", su53_result)
        evidence.record("gateway_log", gateway_result)

        if case_error is not None:
            raise case_error
        if not phase.login_ok:
            pytest.fail(
                f"{case.user} could not log in to {case.launchpad_url}, so no "
                f"authorization evidence could be collected. The SU53 and "
                f"Gateway checks were skipped for this row and both columns "
                f"read Not Executed.\n{phase.login_error}\n"
                f"Evidence: {evidence.dir}"
            )

        # Notifies on a wrong app; only fails the row if FIORI_ASSERT_APP_ID
        # is set. Runs before the authorization assertions either way, so that
        # in strict mode the "you tested the wrong app" message is the one the
        # reader sees first.
        _report_app_identity(case, phase, fiori_config, evidence)

        _assert_expected_outcome(
            case, phase.attempt, phase.network, su53_result, fiori_config, evidence
        )
    finally:
        # A crash between a successful login and the first assertion must not
        # cost the row the one step it did complete. This only ever promotes
        # the default: it cannot overwrite the Failed set deliberately above,
        # nor the Passed set on the normal path, because both leave this cell
        # something other than NOT_EXECUTED.
        if phase.login_ok and row.login_check == NOT_EXECUTED:
            row.login_check = PASSED
        evidence.record("result_row", row.to_csv_dict())
        result_writer.add(row)
        manifest = evidence.write_manifest()
        print(f"\n[evidence] {case} -> {manifest.parent}")


# --------------------------------------------------------------------- phases


def _open_app(launchpad, case, evidence, exclude=frozenset()):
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
        case.search_term, *case.match_names, exclude=exclude
    )
    if attempt.outcome == NAV_FAILED:
        # The App Finder itself was unavailable, which says nothing about the
        # user's authorizations -- fall back to shell search before concluding.
        evidence.step(
            "App Finder unavailable, falling back to shell search",
            detail=attempt.detail[:200],
        )
        fallback = launchpad.attempt_open_by_search(
            case.search_term, *case.match_names, exclude=exclude
        )
        if fallback.outcome != NAV_FAILED:
            return fallback
    return attempt


def _retry_other_tiles(session, case, config, evidence, phase, case_started_at) -> None:
    """If About names a different app, open the next matching tile and look again.

    Several tiles can answer to one name; only the app's own ID says which is the
    row's. See fiori/reopen.py. The diagnostic window is re-measured around the
    tile that is finally reported, so SU53 looks at that app and not the wrong one.
    """
    def mismatched(about) -> bool:
        return identity_failed(declared=case.app_id, about=about, reached_app=True)

    def open_again(exclude):
        phase.window = TimeWindow(started_at=datetime.now().astimezone(), not_before=case_started_at)
        session.recorder.reset()
        again = _open_app(session.launchpad, case, evidence, exclude)
        phase.window.close()
        evidence.record("app_open_attempt", again)
        phase.app_screenshot = evidence.screenshot(session.page, APP_SHOT + "-retry")
        return again

    outcome = reopen_until_identity_matches(
        phase.attempt, phase.about, phase.about_screenshot,
        mismatched=mismatched,
        open_again=open_again,
        verify=lambda: _verify_app_identity(session.page, case, config, evidence),
        go_home=session.launchpad.go_home,
        note=lambda message, **fields: evidence.step(message, **fields),
    )
    phase.attempt, phase.about, phase.about_screenshot = outcome.attempt, outcome.about, outcome.shot
    if len(outcome.tried) > 1:
        evidence.step("tiles tried for this row", tiles=outcome.tried, matched=outcome.matched)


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


def _run_as_test_user(
    case, browser, config, evidence, credentials, phase=None
) -> UserPhase:
    """Steps 1-3: log in as the test user, open the app, log out.

    The password comes from `credentials`, not from `case`: the sheet no longer
    has to carry one. `credentials.password_for` still prefers a sheet value
    where there is one -- see fiori/credentials.py for why that order.
    """
    # The caller owns this object where it passed one in, so that a later
    # exception out of this function does not take the phase with it.
    phase = UserPhase() if phase is None else phase
    # Floor for the SU53 window. Nothing this case did can predate the moment
    # its own session was opened, and without that floor the backward pad
    # reaches into the previous case -- see TimeWindow.padded.
    case_started_at = datetime.now().astimezone()
    # Published on the phase so the caller can still date this row if the logon
    # fails: the Gateway log is read in that case too.
    phase.started_at = case_started_at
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
            # Recorded the moment it becomes true, not once this function
            # returns: an exception later in it must not cost the manifest a
            # fact that was already established.
            evidence.record("login_ok", True)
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
            if config.assert_app_id and case.app_id and not case.app_hash and not case.tile:
                _retry_other_tiles(session, case, config, evidence, phase, case_started_at)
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


def _diagnostic_window(phase) -> TimeWindow:
    """A closed window to ask the Gateway log about, for any row at all.

    Normally `phase.window` -- the interval around the app-open step, which is
    the only part of the row SU53 should answer for.

    Where that was never opened -- a failed logon, or a crash before the app
    step -- the window spans from when the row started until now. The Gateway
    log is still read for those rows, and a row with no window cannot be asked
    about at all. A logon that fails against the launchpad can itself produce
    Gateway entries, so this is not an empty gesture.
    """
    if phase.window is not None:
        if phase.window.ended_at is None:
            phase.window.close()
        return phase.window
    started = phase.started_at or datetime.now().astimezone()
    return TimeWindow(started_at=started, not_before=started).close()


def _run_as_super_user(case, browser, config, evidence, window, credentials):
    """Steps 4-7: log in as the super user, capture SU53 and the Gateway log.

    The diagnostic user is the same for every row of a campaign, so it normally
    comes from FIORI_SUPER_USER / FIORI_SUPER_PASSWORD rather than from thousands of
    repetitions of itself in the sheet.

    Called only when `_diagnostics_apply` says so, so both captures always run
    together. There used to be a `capture_su53=False` mode for a row whose test
    user never logged in -- it read the Gateway log and skipped SU53. The 17/12
    rules skip BOTH on a failed logon, so that mode became unreachable and is
    gone rather than left looking like live policy.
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

    As of 17/12 the rule is: **if the app opened, this check is answered.** An
    app that opened and would not tell us what it is reports `Failed`, with a
    screenshot, rather than `Not Executed` -- because something is stopping the
    check from running and a screenshot is how it gets diagnosed. A pop-up
    sitting over the shell is a known cause, and `read_about` now tries to clear
    one before giving up (see `fiori.about_dialog.dismiss_blocking_dialog`).

    `Not Executed` is left for the cases where no verdict is POSSIBLE and
    nothing is wrong with the app:

        reader switched off      FIORI_READ_ABOUT=false; this is a config choice
        the app did not open     rule 3 -- there is nothing to identify
        no App ID declared       the input row names nothing to compare against

    That last one is an input gap, not an app defect. Reporting it `Failed`
    would send somebody hunting a role problem on a row that never asked a
    question.
    """
    reached = phase.attempt is not None and phase.attempt.reached_app
    state = identity_state(
        declared=case.app_id,
        about=phase.about,
        reached_app=reached,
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
    elif not reached or phase.about is None or not case.app_id:
        row.app_id_check = NOT_EXECUTED
    else:
        # The app opened, an App ID was declared, the reader ran -- and the
        # dialog still named nothing. Rule 4: that is a Failed.
        row.app_id_check = FAILED
        # Prefer the About screenshot; fall back to the app itself, because the
        # usual reason there is no About shot is that the dialog never opened --
        # and then the app screenshot is the one that shows what blocked it.
        row.app_id_ss = writer.cite_screenshot(
            phase.about_screenshot or phase.app_screenshot, SS_APP_ID, case.test_id
        )


def _app_not_found(attempt) -> bool:
    """Whether the app was never located -- no tile, no App Finder result.

    `NO_AUTH_CHECK_OUTCOMES` is exactly (tile_missing, app_not_found), so this
    reads it rather than restating the pair and letting the two drift.
    """
    return attempt is not None and attempt.outcome in NO_AUTH_CHECK_OUTCOMES


def _diagnostics_apply(phase) -> bool:
    """Whether the SU53 and Gateway checks run for this row at all.

    The rule:

        login failed            neither runs -- there is no session to have
                                produced anything
        app not found           neither runs -- the app was never started, so
                                nothing server-side was asked about it
        app opened              both run
        unable to open the app  both run -- navigation reached the backend, and
                                whatever stopped it may be exactly what SU53 or
                                the Gateway log has recorded

    This supersedes an earlier rule that read the Gateway log on every row
    including failed logons. That rule was right about the mechanics -- the
    Gateway log is system-wide and selected by time window, so it can be read
    without the test user's session -- but it produced a `Passed` on rows where
    nothing about this row had been exercised, which is the unearned cell this
    report keeps trying to avoid.

    Skipping it also skips the whole super-user phase for those rows, which is
    the expensive part: two logons, two transactions and a logout each.
    """
    if not phase.login_ok:
        return False
    if phase.attempt is None:
        return False
    return not _app_not_found(phase.attempt)


def _ran_auth_check(attempt) -> bool:
    """Whether `Authorisation check` can be judged for this attempt.

    As of 17/12 the app must have opened OR have failed to open:

        opened              judged
        opened_with_error   judged -- the app launched and rendered; the error
                            it then showed may itself BE the denial, which makes
                            this the likeliest place in the suite to find one
        nav_failed          judged -- navigation reached the app's own intent,
                            so the server did run checks for it
        tile_missing        Not Executed -- the app was never started
        app_not_found       Not Executed -- likewise

    `nav_failed` moved back in, and the evidence says it belongs there: in one
    large campaign every nav_failed row had reached its declared
    app's own intent hash with UI5 reporting ready/idle. They were not rows
    where nothing happened; they were rows where the container assertion looked
    at the wrong element. Calling those `Not Executed` discarded an
    authorization result that had genuinely been exercised.

    That makes this exactly `AppOpenAttempt.ran_authorization_check`, and it is
    written in terms of that property so the two cannot drift.
    """
    return attempt is not None and attempt.ran_authorization_check


def _fill_diagnostic_columns(
    row,
    su53_result,
    gateway_result,
    evidence,
    writer,
    test_id,
    ran_auth_check=True,
):
    """Set the SU53 and Gateway columns from what was actually observed.

    "Not Executed" is used where the result cannot be attributed to this user --
    an unfiltered screen lists everyone's entries, so neither a hit nor a miss
    means anything, and reporting either would be a lie.

    `ran_auth_check` is the same idea one step earlier -- see `_ran_auth_check`.
    When the app did not open, the server had no chance to log an authorization
    failure, so an empty SU53 is not evidence that the user was authorized. It
    is evidence of nothing. Reporting `Passed` there was the single most
    misleading cell in this report: on the first campaign it put `Passed` on
    58% of rows whose app had not opened at all.

    Note what that gate does NOT do: it never suppresses a denial SU53 actually
    recorded for an app that opened. `opened_with_error` is judged, so the app
    that launched and then showed an authorization error reports `Failed` with
    its code through the ordinary path below -- no special case needed.
    """
    if not ran_auth_check:
        row.auth_check = NOT_EXECUTED
        evidence.step(
            "'Authorisation check' is Not Executed -- the app did not open, "
            "so no authorization check could run server-side and an empty SU53 "
            "says nothing about this user's roles"
        )
    elif not su53_result.user_filter_applied:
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
        # Set only on this branch. A code beside anything other than a Failed
        # would be read as a denial that the verdict column does not report --
        # and `Not Executed` above means SU53 was never attributable to this
        # user, so any code on screen belongs to somebody else's row.
        row.auth_error_code = auth_error_code(su53_result.failure_codes_in_window)
        evidence.step(
            f"'Authorisation check' is Failed, INT4 code(s) "
            f"{row.auth_error_code}, object(s) "
            f"{su53_result.failing_objects_in_window[:5] or '(not named)'}"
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
    * **About unreadable.** Reported `Failed` with a screenshot -- never
      silently treated as a match, because an unverified app and a confirmed one
      must not produce the same report. An app that opened and would not say
      what it is has something to look at, which is what the screenshot is for.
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
            "Failed, with a screenshot, and the authorization result below is "
            "about whatever app the name resolved to."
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
