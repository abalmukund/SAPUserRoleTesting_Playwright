"""Where a run's passwords come from, now that the input sheet does not carry them.

The supplied matrix format held three credential columns -- `Test Password`,
`SuperUserID`, `SuperUserPassword` -- in plain text, which made the input file a
password file: gitignored, un-shareable, and impossible to publish next to the
report it produced. Those columns are no longer required. A sheet with no
credentials in it is just a test matrix.

**Resolution order, per value: sheet, then environment, then prompt.**

The sheet still wins when it has a value, and that order is deliberate rather
than careless. An 8,419-row campaign cannot migrate atomically: the file in use
today still has the columns, so a run must keep working while the columns are
emptied, and a half-emptied sheet must behave predictably -- a blank cell falls
through to the environment, a filled one does not. Reversing the order would
make an env var silently override a row that deliberately names a different
password, which is the one thing a per-row column is for.

Once the columns are gone the order is moot, which is the point.

**What the prompt is for.** The test users share one password, so typing it once
per run is less work than storing it anywhere -- and a password typed into
`getpass` is not in the sheet, not in `.env`, not in shell history and not in
the process arguments. The super user's credentials are better off in `.env`
(they are the same for every run and every row), but both are promptable
through one code path rather than two.

**Prompting is opt-in, via `FIORI_PROMPT=1`.** It was tempting to prompt
automatically "whenever there is a terminal", and that was the first design --
but it was measured not to work. On Windows `getpass` reads the console directly
through `msvcrt`, ignoring stdin entirely, and under pytest `sys.stdin.isatty()`
reports **True even when stdin is redirected from /dev/null**. So a run with
nowhere to read from still blocked on the console, forever, with no output: the
exact failure the tty check was supposed to prevent. An unattended campaign that
hangs at minute zero and reports nothing is worse than one that refuses to
start, so the gate is an explicit flag rather than an inference. `can_prompt()`
is still consulted as a second condition, since it costs nothing when it happens
to be right.

Parallel workers never prompt: `scripts/run_parallel.py` asks once in the parent
and passes the answer to its children through the environment.

Nothing here is ever written down. `repr` is suppressed on every secret field,
the values do not reach the evidence manifest or the result sheet, and only the
*source* of each value ("prompt", "FIORI_SUPER_PASSWORD", "input sheet") is
reported in the run header.
"""

from __future__ import annotations

import getpass
import sys
from dataclasses import dataclass, field
from typing import Callable, Iterable

TEST_PASSWORD_ENV = "FIORI_DEFAULT_TEST_PASSWORD"
SUPER_USER_ENV = "FIORI_SUPER_USER"
SUPER_PASSWORD_ENV = "FIORI_SUPER_PASSWORD"

# The three things a case needs that the sheet no longer has to supply.
TEST_PASSWORD = "test_password"
SUPER_USER = "super_user"
SUPER_PASSWORD = "super_password"

PROMPTS = {
    TEST_PASSWORD: "Password for the test users",
    SUPER_USER: "Diagnostic (super) user ID",
    SUPER_PASSWORD: "Password for the diagnostic user",
}

# Which of the three are secret. Only these are read without echo, and only
# these are kept out of `repr`.
SECRETS = (TEST_PASSWORD, SUPER_PASSWORD)


@dataclass(frozen=True)
class Credentials:
    """Run-wide credentials, filling in whatever the sheet left blank.

    Held once per process and consulted per case, rather than baked into
    `RoleCase`: a `RoleCase` is parsed input and gets recorded, compared and
    printed, and the less it knows about secrets the fewer places they can
    surface. `RoleCase` keeps its own credential fields only to read a sheet
    that still has the columns.
    """

    test_password: str = field(default="", repr=False)
    super_user: str = ""
    super_password: str = field(default="", repr=False)

    # Where each value came from, for the run header -- never the value itself.
    sources: dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------- per case
    def password_for(self, case) -> str:
        return case.password or self.test_password

    def super_user_for(self, case) -> str:
        return case.super_user or self.super_user

    def super_password_for(self, case) -> str:
        return case.super_password or self.super_password

    # --------------------------------------------------------- completeness
    def missing(self, cases: Iterable) -> set[str]:
        """Which of the three kinds no source can supply, for some case.

        Asked of the *selected* cases only. A credential nobody needs is not
        missing -- a run narrowed to one user must not demand a password for
        users it will never log in as.
        """
        gaps: set[str] = set()
        for case in cases:
            if not self.password_for(case):
                gaps.add(TEST_PASSWORD)
            if not self.super_user_for(case):
                gaps.add(SUPER_USER)
            if not self.super_password_for(case):
                gaps.add(SUPER_PASSWORD)
        return gaps

    def describe_gaps(self, cases: Iterable) -> list[str]:
        """Readable, per-user reasons a run cannot start.

        Names the users rather than the row count, because the fix is usually
        per user: one test user absent from a shared-password system needs its
        own entry, while a blank super user needs one env var for everybody.
        """
        users_without_password: dict[str, int] = {}
        rows_without_super: list[str] = []
        # Which half is missing, because they are set in different places and
        # the fix differs. Reporting "no diagnostic user" when the user ID is
        # present and only its password is blank sends the reader to the wrong
        # variable -- measured on a migrated bundle, where SUPER_USER carries
        # over with the paths but the password deliberately does not.
        missing_super_user = False
        missing_super_password = False
        for case in cases:
            if not self.password_for(case):
                users_without_password.setdefault(case.user, case.row_number)
            has_user = bool(self.super_user_for(case))
            has_password = bool(self.super_password_for(case))
            if not has_user or not has_password:
                rows_without_super.append(case.test_id)
                missing_super_user = missing_super_user or not has_user
                missing_super_password = missing_super_password or not has_password

        problems: list[str] = []
        if users_without_password:
            listed = ", ".join(sorted(users_without_password)[:8])
            if len(users_without_password) > 8:
                listed += f" (+{len(users_without_password) - 8} more)"
            problems.append(
                f"no password for {len(users_without_password)} test user(s): {listed}.\n"
                f"  Set {TEST_PASSWORD_ENV} (one password shared by every test "
                f"user), or run with FIORI_PROMPT=1 to be asked for it once, or "
                f"give the sheet a 'Test Password' column."
            )
        if rows_without_super:
            if missing_super_user and missing_super_password:
                lacking, fix = "no diagnostic user", f"{SUPER_USER_ENV} and {SUPER_PASSWORD_ENV}"
            elif missing_super_password:
                lacking, fix = "no diagnostic user password", SUPER_PASSWORD_ENV
            else:
                lacking, fix = "no diagnostic user ID", SUPER_USER_ENV
            problems.append(
                f"{lacking} for {len(rows_without_super)} row(s). SU53 and "
                f"/IWFND/ERROR_LOG run as that user, so without it a row can report "
                f"whether the app opened but not why.\n"
                f"  Set {fix}."
            )
        return problems

    def summary(self) -> str:
        """One line for pytest's run header. Sources only, never values."""
        if not self.sources:
            return "none resolved"
        return ", ".join(
            f"{kind}={source}" for kind, source in sorted(self.sources.items())
        )


def from_config(config) -> Credentials:
    """Environment-supplied credentials, before any prompting.

    The reported source is the variable that actually supplied the value, not
    the canonical name: each of these accepts several spellings (see
    fiori/config.py), and a header claiming FIORI_SUPER_USER when the value came
    from SUPER_USER would send someone editing the wrong line.
    """
    from .config import SUPER_PASSWORD_ENVS, SUPER_USER_ENVS, TEST_PASSWORD_ENVS, env_source

    sources: dict[str, str] = {}
    if config.default_test_password:
        sources[TEST_PASSWORD] = env_source(TEST_PASSWORD_ENVS) or TEST_PASSWORD_ENV
    if config.super_user:
        sources[SUPER_USER] = env_source(SUPER_USER_ENVS) or SUPER_USER_ENV
    if config.super_password:
        sources[SUPER_PASSWORD] = env_source(SUPER_PASSWORD_ENVS) or SUPER_PASSWORD_ENV
    return Credentials(
        test_password=config.default_test_password,
        super_user=config.super_user,
        super_password=config.super_password,
        sources=sources,
    )


def can_prompt(stdin=None) -> bool:
    """Is there a terminal to prompt on?

    A second condition, never the only one -- see the module docstring. This
    was measured to return True under pytest on Windows with stdin redirected
    from /dev/null, so on its own it does not prevent a hang.
    """
    stream = sys.stdin if stdin is None else stdin
    try:
        return bool(stream) and stream.isatty()
    except (AttributeError, ValueError):  # closed or replaced stream
        return False


def fill_by_prompting(
    credentials: Credentials,
    needed: Iterable[str],
    ask: Callable[[str], str] = getpass.getpass,
    ask_visible: Callable[[str], str] = input,
) -> Credentials:
    """Ask for exactly the values `needed`, and nothing else.

    `ask` is injected so this is testable without a terminal, and so the caller
    can wrap it in pytest's capture-suspension -- pytest captures stdout at the
    file-descriptor level, and a prompt written into a captured stream is a
    prompt nobody sees.

    A blank answer is not accepted as a value: it would be stored, fail every
    login, and read in the report as a wrong password rather than a missing one.
    """
    values = {
        TEST_PASSWORD: credentials.test_password,
        SUPER_USER: credentials.super_user,
        SUPER_PASSWORD: credentials.super_password,
    }
    sources = dict(credentials.sources)

    for kind in (TEST_PASSWORD, SUPER_USER, SUPER_PASSWORD):
        if kind not in needed or values[kind]:
            continue
        reader = ask if kind in SECRETS else ask_visible
        answer = (reader(f"{PROMPTS[kind]}: ") or "").strip()
        if answer:
            values[kind] = answer
            sources[kind] = "prompt"

    return Credentials(
        test_password=values[TEST_PASSWORD],
        super_user=values[SUPER_USER],
        super_password=values[SUPER_PASSWORD],
        sources=sources,
    )


def resolve(
    config,
    cases: Iterable,
    ask: Callable[[str], str] = getpass.getpass,
    ask_visible: Callable[[str], str] = input,
    stdin=None,
    allow_prompt: bool | None = None,
) -> Credentials:
    """Environment first, then prompt for whatever the selected cases still lack.

    Prompting requires `FIORI_PROMPT` (`config.prompt_credentials`), so a run
    can never block waiting for input that nobody asked it to want.
    `allow_prompt` overrides that, for tests.

    Returns even when something is still missing -- reporting the gap is the
    caller's job, so that a run which cannot start says which users it cannot
    log in as rather than dying inside the first login.
    """
    credentials = from_config(config)
    cases = list(cases)
    needed = credentials.missing(cases)
    if not needed:
        return credentials

    if allow_prompt is None:
        allow_prompt = getattr(config, "prompt_credentials", False)
    if not allow_prompt or not can_prompt(stdin):
        return credentials
    return fill_by_prompting(credentials, needed, ask=ask, ask_visible=ask_visible)


def sheet_sources(cases: Iterable) -> dict[str, str]:
    """Which kinds the sheet itself still supplies, for the run header.

    Worth reporting: a sheet that still carries passwords is the thing this
    module exists to retire, and the header is where someone would notice.
    """
    cases = list(cases)
    sources: dict[str, str] = {}
    if any(case.password for case in cases):
        sources[TEST_PASSWORD] = "input sheet"
    if any(case.super_user for case in cases):
        sources[SUPER_USER] = "input sheet"
    if any(case.super_password for case in cases):
        sources[SUPER_PASSWORD] = "input sheet"
    return sources
