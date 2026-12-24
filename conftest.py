"""Pytest fixtures. Builds on pytest-playwright's browser/context fixtures."""

from __future__ import annotations

from datetime import datetime

import pytest

from fiori.config import CONFIG, PROJECT_ROOT


def pytest_report_header(config) -> list[str]:
    """Say what the TestRun column selected, before anything runs.

    Worth a header line rather than leaving it implicit: a row held back by
    TestRun is simply absent from the results, so without this you cannot tell
    "I deselected it" from "it never got collected". Printing the selection up
    front makes the run self-documenting -- and makes an accidental `N` obvious
    while you are still watching.
    """
    try:
        from fiori.cases import (
            batch_count,
            load_cases,
            read_input_text,
            select_batch,
            select_users,
        )

        if not CONFIG.has_input:
            return []
        _text, encoding = read_input_text(CONFIG.input_file)
        cases = load_cases(CONFIG.input_file)
    except Exception:
        # The test module reports load failures properly; don't duplicate them
        # here, and never let a header crash the run.
        return []

    selected = [case for case in cases if case.should_run]
    held = [case for case in cases if not case.should_run]

    # Each narrowing reports its own count, against the count it narrowed. A
    # single "selected" number that silently meant something different once
    # FIORI_USERS was set would be worse than no number at all -- on a
    # partitioned run it is the only way to see that a worker got its share.
    lines = [f"Input:   {len(cases)} row(s), read as {encoding}"]
    lines.append(f"TestRun: {len(selected)} of {len(cases)} row(s) selected")

    running = selected
    if CONFIG.users:
        try:
            running = select_users(running, CONFIG.users)
        except ValueError as exc:
            return lines + [f"  USERS ERROR: {exc}"]
        lines.append(
            f"Users:   {len(CONFIG.users)} of this run's partition "
            f"({', '.join(CONFIG.users[:6])}"
            f"{' ...' if len(CONFIG.users) > 6 else ''}): "
            f"{len(running)} of {len(selected)} row(s)"
        )

    if CONFIG.batch_size > 0:
        total = batch_count(len(running), CONFIG.batch_size)
        before = len(running)
        try:
            running = select_batch(running, CONFIG.batch_size, CONFIG.batch)
        except ValueError as exc:
            return lines + [f"  BATCH ERROR: {exc}"]
        lines.append(
            f"Batch:   {CONFIG.batch} of {total} (size {CONFIG.batch_size}): "
            f"{len(running)} of {before} row(s)"
        )

    # Where the credentials come from -- sources, never values. Worth a header
    # line because "input sheet" is the state being retired: if it appears, the
    # matrix still holds plaintext passwords and is still a password file.
    lines.extend(_credential_summary(running))

    # Abbreviated on purpose. Printing every TestID would bury the rest of the
    # header; the first and last are what identify a batch.
    lines.extend(_id_summary("  running:   ", running))
    lines.extend(_id_summary("  held back: ", held))
    return lines


def _credential_summary(cases: list) -> list[str]:
    """One header line naming where each credential will come from."""
    try:
        from fiori import credentials as creds

        resolved = creds.from_config(CONFIG)
        sources = dict(resolved.sources)
        # The sheet wins where it has a value, so it is reported as the source.
        sources.update(creds.sheet_sources(cases))
        gaps = sorted(resolved.missing(cases) - set(sources))
    except Exception:
        return []

    if not sources and not gaps:
        return []
    parts = [f"{kind}={source}" for kind, source in sorted(sources.items())]
    if gaps:
        parts.append(f"will prompt for: {', '.join(gaps)}")
    return [f"Creds:   {'; '.join(parts)}"]


def _id_summary(label: str, cases: list) -> list[str]:
    """One line naming `cases`, collapsed to first..last when there are many."""
    if not cases:
        return []
    ids = [case.test_id for case in cases]
    if len(ids) <= 12:
        return [f"{label}{', '.join(ids)}"]
    return [f"{label}{ids[0]} .. {ids[-1]} ({len(ids)} rows)"]


@pytest.fixture(scope="session")
def fiori_config():
    return CONFIG


@pytest.fixture(scope="session")
def credentials(request, fiori_config):
    """The run's credentials, resolved once: environment, then a prompt.

    Session-scoped because the prompt must happen once, not once per row, and
    because asking per case would interleave prompts with test output.

    Two details that are easy to get wrong:

    * **Capture is suspended with `in_=True`.** pytest captures at the
      file-descriptor level and replaces `sys.stdin` with a stub that refuses
      reads. Suspending capture the usual way -- `global_and_fixture_disabled()`
      -- restores stdout but *not* stdin, because `suspend_global_capture`
      defaults to `in_=False`. Measured under pytest on Windows: captured,
      `sys.stdin` is neither the real stdin nor a tty; with `in_=False` it is
      still neither; only `in_=True` restores both. Without it the prompt could
      never run, and on Windows it matters twice over, since `getpass` only
      reads the console directly while `sys.stdin is sys.__stdin__`.
    * **It fails here, not inside the first login.** A missing password would
      otherwise surface as a failed logon on case 1, which reads in the report
      exactly like a wrong password or a locked account. Naming the users it
      cannot log in as, before the browser starts, is the difference between a
      configuration error and a false finding.
    """
    from fiori import credentials as creds

    cases = _selected_cases()

    manager = request.config.pluginmanager.getplugin("capturemanager")
    if manager is not None:
        manager.suspend_global_capture(in_=True)
        try:
            resolved = creds.resolve(fiori_config, cases)
        finally:
            manager.resume_global_capture()
    else:  # pragma: no cover -- no capture plugin at all
        resolved = creds.resolve(fiori_config, cases)

    problems = resolved.describe_gaps(cases)
    if problems:
        raise pytest.UsageError(
            "This run has no credentials for some of its cases, so it would "
            "report logon failures that are really configuration errors:\n  - "
            + "\n  - ".join(problems)
        )
    return resolved


def _selected_cases() -> list:
    """The cases this process will actually run, for credential resolution.

    Narrowed the same way the test module narrows them, so a run restricted to
    one user is not blocked by a missing password for users it will never touch.
    Returns [] on any load problem: the test module reports those properly, and
    a credential check is not the place to re-report them.
    """
    try:
        from fiori.cases import load_cases, select_batch, select_users

        if not CONFIG.has_input:
            return []
        cases = [case for case in load_cases(CONFIG.input_file) if case.should_run]
        return select_batch(
            select_users(cases, CONFIG.users), CONFIG.batch_size, CONFIG.batch
        )
    except Exception:
        return []


@pytest.fixture(scope="session")
def run_id() -> str:
    """Timestamp shared by every case in one run.

    Names the evidence folder *and* stamps the report file, deliberately the
    same value: `Output/UserRole_Result_<run_id>.csv` sits alongside
    `evidence/<run_id>/`, so a report and the evidence behind it can still be
    matched up long after the run. Two independent timestamps would drift by a
    second and lose that.

    FIORI_RUN_ID overrides it, which is how the parallel runner gets four
    worker processes to agree: without it each worker stamps its own clock and
    the one logical run fragments into four evidence folders named seconds
    apart.
    """
    return CONFIG.run_id or datetime.now().strftime("%Y%m%d-%H%M%S")


@pytest.fixture(scope="session")
def result_writer(fiori_config, run_id):
    """The report writer, shared by every case in the run.

    Session-scoped and lazy, so TestID numbering is continuous across cases and
    a fully skipped run never creates an empty report.

    The filename carries `run_id` unless FIORI_RESULT_TIMESTAMP=false, so one
    execution never overwrites another's results.
    """
    from fiori.result_csv import ResultWriter

    path = fiori_config.resolved_result_file(run_id)
    writer = ResultWriter(
        path=path,
        screenshot_base=fiori_config.screenshot_base,
        append=fiori_config.result_append,
        screenshot_dir=fiori_config.screenshot_dir,
    )
    if writer.screenshot_dir_warning:
        # Loud, because the whole point of pointing at a share is that somebody
        # else can open the screenshots from it.
        print(f"\n[result] WARNING: {writer.screenshot_dir_warning}")
    yield writer
    print(f"\n[result] report written to {path}")
    print(f"[result] screenshots written to {writer.screenshot_dir}")


def pytest_configure(config):
    """Remember that the run is visible, so every context opens maximised."""
    import os

    if config.getoption("headed", default=False):
        os.environ["FIORI_MAXIMIZED"] = "1"
        from fiori import cert_dialog

        cert_dialog.start()


@pytest.fixture(scope="session")
def su53_logs(fiori_config, run_id, result_writer):
    """Writes the per-user SU53 log for rows denied with return code 4."""
    from fiori.su53_log import Su53LogWriter

    return Su53LogWriter(result_writer.screenshot_dir, run_id, fiori_config.su53_log_codes)


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    """Launch Chromium in incognito mode.

    See INCOGNITO_LAUNCH_ARGS in fiori/sessions.py for what this does and does
    not achieve -- in short, it does not replace the Basic-auth priming that
    pins each session to the intended SAP user.
    """
    from fiori.sessions import launch_args

    return {
        **browser_type_launch_args,
        "args": [*browser_type_launch_args.get("args", []), *launch_args()],
    }


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args, fiori_config):
    """Extend pytest-playwright's context options for Fiori systems.

    This applies to the single-user launchpad tests, which use the stock `page`
    fixture. The role tests build their own contexts in fiori/sessions.py and
    deliberately do not load `storage_state` -- see the note in that module.
    """
    from fiori.sessions import viewport_options

    args = {
        **{k: v for k, v in browser_context_args.items() if k not in ("viewport", "no_viewport")},
        # Corporate SAP systems commonly use an internal CA.
        "ignore_https_errors": fiori_config.ignore_https_errors,
        # Fiori's responsive layout collapses tiles and hides the shell search
        # on narrow viewports, which changes the DOM the tests assert on.
        **viewport_options(),
        "locale": "en-US",
    }
    if fiori_config.has_storage_state:
        args["storage_state"] = str(fiori_config.storage_state)
    return args


@pytest.fixture
def launchpad(page, fiori_config):
    """An opened, logged-in launchpad for the single-user tests."""
    from fiori.launchpad import Launchpad

    page.set_default_timeout(30_000)
    page.set_default_navigation_timeout(fiori_config.nav_timeout)
    return Launchpad(page, fiori_config).open()


@pytest.fixture(autouse=True)
def screenshot_on_failure(request):
    """Dump a screenshot and the URL when a test using `page` fails.

    Fiori failures are hard to read from a stack trace alone -- the screenshot
    usually shows the real cause (an error dialog, a logon screen, an empty
    page) in one glance.

    Reads `page` out of funcargs rather than requesting it as a parameter: the
    role tests manage their own contexts, and requesting it here would spin up
    an unused browser page for every one of them.
    """
    yield

    report = getattr(request.node, "rep_call", None)
    if report is None or not report.failed:
        return

    page = request.node.funcargs.get("page")
    if page is None:
        return

    artifacts = PROJECT_ROOT / "artifacts"
    artifacts.mkdir(exist_ok=True)
    safe_name = request.node.name.replace("/", "_").replace("[", "_").replace("]", "_")
    target = artifacts / f"{safe_name}.png"
    try:
        page.screenshot(path=str(target), full_page=True)
        print(f"\n[fiori] failure screenshot: {target}\n[fiori] url at failure: {page.url}")
    except Exception as exc:  # the page may already be closed
        print(f"\n[fiori] could not capture screenshot: {exc}")


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    """Expose each phase's result to fixtures as rep_setup / rep_call / rep_teardown."""
    outcome = yield
    report = outcome.get_result()
    setattr(item, "rep_" + report.when, report)
