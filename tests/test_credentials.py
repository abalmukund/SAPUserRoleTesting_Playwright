"""Offline tests for credential resolution.

These are the tests for a security boundary, so they are written around the two
failure modes that matter rather than around the happy path: a credential that
leaks into something written down, and a credential that is silently wrong
(which reports as a logon failure and reads in the report as a role finding).
"""

from __future__ import annotations

import io

import pytest

from fiori.cases import RoleCase
from fiori.config import (
    SUPER_PASSWORD_ENVS,
    SUPER_USER_ENVS,
    TEST_PASSWORD_ENVS,
    FioriConfig,
    env_source,
)
from fiori.credentials import (
    SUPER_PASSWORD,
    SUPER_USER,
    TEST_PASSWORD,
    Credentials,
    can_prompt,
    fill_by_prompting,
    from_config,
    resolve,
    sheet_sources,
)


@pytest.fixture(autouse=True)
def _no_ambient_credentials(monkeypatch):
    """Keep whoever's .env out of these tests.

    `FioriConfig` reads the environment in its field factories, so on a machine
    with credentials configured `FioriConfig()` arrives pre-filled -- and three
    of these tests passed or failed depending on whose machine ran them. A test
    about "nothing is configured" has to actually control that.
    """
    for name in (
        *TEST_PASSWORD_ENVS,
        *SUPER_USER_ENVS,
        *SUPER_PASSWORD_ENVS,
        "FIORI_PROMPT",
    ):
        monkeypatch.delenv(name, raising=False)


def case(**kwargs) -> RoleCase:
    base = dict(
        test_id="Test1",
        user="TEST_USER_1",
        url="https://example.invalid/sap/bc/ui2/flp",
        row_number=2,
    )
    base.update(kwargs)
    return RoleCase(**base)


# A sheet in the new format: no credential columns at all.
CLEAN = case()
# A sheet still carrying them, mid-migration.
LEGACY = case(password="sheet-pw", super_user="SHEET_SUPER", super_password="sheet-sup")


# ------------------------------------------------------------ resolution order


def test_the_sheet_wins_where_it_has_a_value():
    """Mid-migration behaviour.

    An 8,419-row sheet cannot be emptied atomically, so a row that still names
    a password must keep using it. Reversing this would let one env var
    override a row that deliberately names a different password.
    """
    creds = Credentials(test_password="env-pw", super_user="ENV", super_password="env")
    assert creds.password_for(LEGACY) == "sheet-pw"
    assert creds.super_user_for(LEGACY) == "SHEET_SUPER"
    assert creds.super_password_for(LEGACY) == "sheet-sup"


def test_the_environment_fills_in_what_the_sheet_left_out():
    creds = Credentials(test_password="env-pw", super_user="ENV", super_password="env")
    assert creds.password_for(CLEAN) == "env-pw"
    assert creds.super_user_for(CLEAN) == "ENV"
    assert creds.super_password_for(CLEAN) == "env"


def test_a_blank_cell_falls_through_to_the_environment():
    """So the columns can be emptied gradually rather than deleted at once."""
    half_migrated = case(password="", super_user="", super_password="")
    creds = Credentials(test_password="env-pw", super_user="ENV", super_password="env")
    assert creds.password_for(half_migrated) == "env-pw"


def test_from_config_records_the_source_not_the_value():
    config = FioriConfig(
        default_test_password="s3cret", super_user="SUPER1", super_password="also-secret"
    )
    creds = from_config(config)

    assert creds.sources[TEST_PASSWORD] == "FIORI_DEFAULT_TEST_PASSWORD"
    assert creds.sources[SUPER_USER] == "FIORI_SUPER_USER"
    summary = creds.summary()
    assert "s3cret" not in summary and "also-secret" not in summary


# ------------------------------------------------------------------ gaps


def test_nothing_is_missing_when_the_environment_supplies_everything():
    creds = Credentials(test_password="pw", super_user="S", super_password="sp")
    assert creds.missing([CLEAN]) == set()
    assert creds.describe_gaps([CLEAN]) == []


def test_a_missing_password_is_reported_per_user():
    creds = Credentials(super_user="S", super_password="sp")
    gaps = creds.missing([CLEAN])

    assert gaps == {TEST_PASSWORD}
    [problem] = creds.describe_gaps([CLEAN])
    assert "TEST_USER_1" in problem
    assert "FIORI_DEFAULT_TEST_PASSWORD" in problem


def test_a_missing_super_user_explains_what_is_lost():
    """Not just "missing": what the run can no longer tell you."""
    creds = Credentials(test_password="pw")
    [problem] = creds.describe_gaps([CLEAN])
    assert "SU53" in problem
    assert "FIORI_SUPER_USER" in problem


def test_a_super_user_with_no_password_is_not_reported_as_a_missing_user():
    """The message has to name the variable that is actually empty.

    This is the state a migrated bundle starts in: the super user's ID carries
    over with the output paths, its password deliberately does not. Saying "no
    diagnostic user" there sends the reader to look for a user ID that is
    already set, and the real fix -- one password -- goes unfound.
    """
    creds = Credentials(test_password="pw", super_user="TEST_DIAG")
    [problem] = creds.describe_gaps([CLEAN])

    assert "no diagnostic user password" in problem
    assert "FIORI_SUPER_PASSWORD" in problem
    assert "FIORI_SUPER_USER." not in problem  # not told to set what is set


def test_a_super_password_with_no_user_names_the_user_variable():
    creds = Credentials(test_password="pw", super_password="sp")
    [problem] = creds.describe_gaps([CLEAN])

    assert "no diagnostic user ID" in problem
    assert "Set FIORI_SUPER_USER." in problem


def test_a_credential_nobody_needs_is_not_missing():
    """A run narrowed to one user must not demand passwords for the rest.

    This is what makes FIORI_USERS-partitioned parallel runs workable: each
    worker only needs what its own partition logs in as.
    """
    creds = Credentials(super_user="S", super_password="sp")
    assert creds.missing([LEGACY]) == set()
    assert creds.describe_gaps([LEGACY]) == []


def test_no_cases_need_nothing():
    assert Credentials().missing([]) == set()


def test_many_users_without_a_password_are_summarised():
    """The message has to stay readable at 8,419 rows."""
    creds = Credentials(super_user="S", super_password="sp")
    cases = [case(test_id=f"Test{i}", user=f"TEST_USER_{i}") for i in range(20)]
    [problem] = creds.describe_gaps(cases)
    assert "20 test user(s)" in problem
    assert "+12 more" in problem


# ------------------------------------------------------------------ prompting


def test_prompting_asks_only_for_what_is_missing():
    asked: list[str] = []

    def ask(prompt):
        asked.append(prompt)
        return "typed-pw"

    creds = Credentials(super_user="S", super_password="sp")
    filled = fill_by_prompting(creds, {TEST_PASSWORD}, ask=ask)

    assert len(asked) == 1
    assert filled.test_password == "typed-pw"
    assert filled.sources[TEST_PASSWORD] == "prompt"
    # Untouched.
    assert filled.super_user == "S"


def test_prompting_does_not_re_ask_for_something_already_known():
    def ask(prompt):  # pragma: no cover -- must not be called
        raise AssertionError(f"asked for {prompt!r} when it was already known")

    creds = Credentials(test_password="env-pw")
    assert fill_by_prompting(creds, {TEST_PASSWORD}, ask=ask).test_password == "env-pw"


def test_a_blank_answer_is_not_stored_as_a_password():
    """The subtle one.

    Storing "" would fail every logon and read in the report as a wrong
    password rather than a missing one -- a configuration error disguised as a
    finding.
    """
    filled = fill_by_prompting(Credentials(), {TEST_PASSWORD}, ask=lambda _: "   ")
    assert filled.test_password == ""
    assert TEST_PASSWORD not in filled.sources


def test_the_answer_is_stripped():
    filled = fill_by_prompting(Credentials(), {TEST_PASSWORD}, ask=lambda _: " pw \n")
    assert filled.test_password == "pw"


def test_the_user_id_is_read_with_echo_but_the_passwords_are_not():
    """A user ID is not a secret and typing it blind invites typos.

    Passwords go through `ask` (getpass, no echo); the ID goes through
    `ask_visible`.
    """
    secret_prompts: list[str] = []
    visible_prompts: list[str] = []
    fill_by_prompting(
        Credentials(),
        {TEST_PASSWORD, SUPER_USER, SUPER_PASSWORD},
        ask=lambda p: secret_prompts.append(p) or "x",
        ask_visible=lambda p: visible_prompts.append(p) or "SUPER1",
    )

    assert len(secret_prompts) == 2
    assert len(visible_prompts) == 1
    assert "user" in visible_prompts[0].lower()


# ------------------------------------------------------- no terminal, no hang


def test_there_is_no_prompt_without_a_terminal():
    """The worst failure of the three if unguarded.

    A scheduled run would block forever reading a stdin nobody is attached to,
    which looks like a slow test rather than a misconfiguration.
    """
    assert not can_prompt(io.StringIO())


def test_a_closed_stream_is_not_a_terminal():
    stream = io.StringIO()
    stream.close()
    assert not can_prompt(stream)


def test_resolve_returns_the_gap_rather_than_prompting_into_the_void():
    def ask(prompt):  # pragma: no cover -- must not be called
        raise AssertionError("prompted with no terminal attached")

    config = FioriConfig(
        default_test_password="", super_user="S", super_password="sp",
        prompt_credentials=True,
    )
    creds = resolve(config, [CLEAN], ask=ask, stdin=io.StringIO())

    # No exception, and the gap is reported for the caller to act on.
    assert creds.missing([CLEAN]) == {TEST_PASSWORD}


def test_resolve_skips_prompting_entirely_when_nothing_is_missing():
    def ask(prompt):  # pragma: no cover -- must not be called
        raise AssertionError("prompted for something already configured")

    config = FioriConfig(
        default_test_password="pw", super_user="S", super_password="sp",
        prompt_credentials=True,
    )
    assert resolve(config, [CLEAN], ask=ask).test_password == "pw"


def test_nothing_is_asked_unless_prompting_was_asked_for():
    """The guard that keeps an unattended run from blocking forever.

    `FIORI_PROMPT` is opt-in rather than inferred from "is there a terminal",
    because that inference was measured wrong: on Windows getpass reads the
    console through msvcrt regardless of stdin, and under pytest
    sys.stdin.isatty() is True even with stdin redirected from /dev/null. A run
    with nowhere to read from blocked on the console, printing nothing.
    """
    def ask(prompt):  # pragma: no cover -- must not be called
        raise AssertionError("prompted without FIORI_PROMPT")

    config = FioriConfig(prompt_credentials=False)
    creds = resolve(config, [CLEAN], ask=ask)

    assert creds.missing([CLEAN]) == {TEST_PASSWORD, SUPER_USER, SUPER_PASSWORD}
    assert "FIORI_PROMPT=1" in creds.describe_gaps([CLEAN])[0]


def test_prompting_happens_when_it_is_asked_for():
    config = FioriConfig(prompt_credentials=True, super_user="S", super_password="sp")
    creds = resolve(config, [CLEAN], ask=lambda _: "typed", stdin=_FakeTty())

    assert creds.test_password == "typed"
    assert creds.sources[TEST_PASSWORD] == "prompt"


class _FakeTty(io.StringIO):
    def isatty(self) -> bool:
        return True


# ---------------------------------------------------------------- disclosure


def test_secrets_are_not_in_the_repr():
    """repr lands in tracebacks and pytest's own output."""
    text = repr(
        Credentials(test_password="s3cret", super_user="S", super_password="also")
    )
    assert "s3cret" not in text
    assert "also" not in text
    # Not a secret, and useful in a traceback.
    assert "S" in text


def test_the_header_summary_names_sources_only():
    creds = Credentials(
        test_password="s3cret",
        super_password="also",
        sources={TEST_PASSWORD: "prompt", SUPER_PASSWORD: "FIORI_SUPER_PASSWORD"},
    )
    summary = creds.summary()

    assert "prompt" in summary
    assert "FIORI_SUPER_PASSWORD" in summary
    assert "s3cret" not in summary and "also" not in summary


def test_a_sheet_still_holding_passwords_is_reported_as_such():
    """So the header shows when the matrix is still a password file."""
    assert sheet_sources([LEGACY])[TEST_PASSWORD] == "input sheet"
    assert sheet_sources([CLEAN]) == {}


# -------------------------------------------------- the loader no longer demands them


def test_a_sheet_with_no_credential_columns_loads(tmp_path):
    """The whole point: a test matrix that is not a password file."""
    from fiori.cases import load_cases

    sheet = tmp_path / "input.csv"
    sheet.write_text(
        "TestID,TestRun,Test User ID,Business role,URL,Fiori App ID,Fiori App Name\n"
        "Test1,Y,TEST_USER_1,Example Business Role,https://example.invalid/flp,F3697,"
        "Manage Direct Activity Allocation\n",
        encoding="utf-8",
    )

    [loaded] = load_cases(sheet)

    assert loaded.user == "TEST_USER_1"
    assert loaded.password == ""
    assert loaded.super_user == ""


def test_a_sheet_missing_the_user_column_is_still_an_error(tmp_path):
    """Dropping the credential requirement must not drop the others."""
    from fiori.cases import load_cases

    sheet = tmp_path / "input.csv"
    sheet.write_text("TestID,URL\nTest1,https://example.invalid/flp\n", encoding="utf-8")

    with pytest.raises(ValueError, match="missing required column"):
        load_cases(sheet)


# ------------------------------------------------------------------- aliases
#
# Each credential accepts several variable names. The input sheet's own
# vocabulary is `SuperUserID`, `SuperUserPassword` and `Test Password`, so the
# un-prefixed spellings are what anyone transcribing the sheet into .env reaches
# for -- and a credential that is set but silently not read is a bad failure,
# because the run then reports logon failures that look like real findings.


@pytest.mark.parametrize("name", TEST_PASSWORD_ENVS)
def test_any_accepted_name_supplies_the_test_password(name, monkeypatch):
    monkeypatch.setenv(name, "from-env")
    assert FioriConfig().default_test_password == "from-env"


@pytest.mark.parametrize("name", SUPER_USER_ENVS)
def test_any_accepted_name_supplies_the_super_user(name, monkeypatch):
    monkeypatch.setenv(name, "SUPER1")
    assert FioriConfig().super_user == "SUPER1"


@pytest.mark.parametrize("name", SUPER_PASSWORD_ENVS)
def test_any_accepted_name_supplies_the_super_password(name, monkeypatch):
    monkeypatch.setenv(name, "from-env")
    assert FioriConfig().super_password == "from-env"


def test_the_prefixed_name_wins_where_both_are_set():
    """`SUPER_USER` is generic enough to collide with something unrelated."""
    assert SUPER_USER_ENVS[0] == "FIORI_SUPER_USER"


def test_the_reported_source_is_the_name_that_supplied_it(monkeypatch):
    """Not the canonical name.

    A header claiming FIORI_SUPER_USER when the value came from SUPER_USER
    sends someone editing a line that is not there.
    """
    monkeypatch.setenv("SUPER_USER", "SUPER1")
    monkeypatch.setenv("TEST_USER_PASSWORD", "pw")

    creds = from_config(FioriConfig())

    assert creds.sources[SUPER_USER] == "SUPER_USER"
    assert creds.sources[TEST_PASSWORD] == "TEST_USER_PASSWORD"
    assert "pw" not in creds.summary()


def test_an_empty_variable_is_not_a_value(monkeypatch):
    """A commented-out or blank line must fall through to the next name."""
    monkeypatch.setenv("FIORI_SUPER_USER", "   ")
    monkeypatch.setenv("SUPER_USER", "SUPER1")

    assert FioriConfig().super_user == "SUPER1"
    assert env_source(SUPER_USER_ENVS) == "SUPER_USER"
