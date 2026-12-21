"""Which checks run for which outcome -- the 17/12 rules, pinned.

The rules, as specified:

  1. login fails           -> no Auth, no Gateway
  2. app not found         -> "Not Found" + screenshot; no Auth, no Gateway
  3. unable to open        -> Failed + screenshot; no Fiori ID check
  4. app opened            -> always do the Fiori ID check
  5. ID does not match     -> Failed + screenshot
  6. opened OR unable      -> check Auth and Gateway

Rule 6 is the one that reverses an earlier decision twice over, so it is worth
stating plainly: `nav_failed` now DOES get the authorization checks, because
every nav_failed row of one large campaign had reached its declared app's own
intent hash. Rules 1 and 2 supersede the 15/12 "read the Gateway log on every
row" instruction.
"""

from __future__ import annotations

import pytest

from fiori.launchpad import (
    APP_NOT_FOUND,
    NAV_FAILED,
    OPENED,
    OPENED_WITH_ERROR,
    TILE_MISSING,
    AppOpenAttempt,
)

# Plain import, not relative: `tests/` has no __init__.py, so it is not a
# package. pytest's default import mode puts this directory on sys.path, which
# is what makes the bare module name resolve.
from test_user_role_authorization import (  # noqa: E402
    UserPhase,
    _app_not_found,
    _diagnostics_apply,
    _ran_auth_check,
)

REACHED = (OPENED, OPENED_WITH_ERROR)
NEVER_STARTED = (TILE_MISSING, APP_NOT_FOUND)


def attempt(outcome: str) -> AppOpenAttempt:
    return AppOpenAttempt(outcome=outcome, target="An App")


def phase(login_ok: bool = True, outcome: str | None = OPENED) -> UserPhase:
    return UserPhase(
        login_ok=login_ok,
        attempt=None if outcome is None else attempt(outcome),
    )


class TestAppNotFound:
    @pytest.mark.parametrize("outcome", NEVER_STARTED)
    def test_the_app_was_never_started(self, outcome):
        assert _app_not_found(attempt(outcome))

    @pytest.mark.parametrize("outcome", [*REACHED, NAV_FAILED])
    def test_anything_that_reached_the_backend_is_not_not_found(self, outcome):
        assert not _app_not_found(attempt(outcome))

    def test_no_attempt_at_all_is_not_not_found(self):
        """A row that died before trying has nothing to say about the app.

        `_diagnostics_apply` rejects it on the `attempt is None` branch instead,
        so this must not claim the app was searched for and missed.
        """
        assert not _app_not_found(None)


class TestDiagnosticsApply:
    """Rules 1, 2 and 6: when SU53 and the Gateway log are read at all."""

    @pytest.mark.parametrize("outcome", [*REACHED, NAV_FAILED])
    def test_opened_or_unable_to_open_gets_both_checks(self, outcome):
        assert _diagnostics_apply(phase(outcome=outcome))

    @pytest.mark.parametrize("outcome", NEVER_STARTED)
    def test_app_not_found_gets_neither(self, outcome):
        assert not _diagnostics_apply(phase(outcome=outcome))

    @pytest.mark.parametrize("outcome", [*REACHED, NAV_FAILED, *NEVER_STARTED])
    def test_a_failed_logon_gets_neither_whatever_else_happened(self, outcome):
        """Rule 1 wins outright.

        This supersedes the 15/12 rule that read the Gateway log even on a
        failed logon. That rule was right that the log CAN be read without the
        test user's session -- it is system-wide and selected by time window --
        but reading it put a Passed on rows where nothing had been exercised.
        """
        assert not _diagnostics_apply(phase(login_ok=False, outcome=outcome))

    def test_no_attempt_gets_neither(self):
        assert not _diagnostics_apply(phase(outcome=None))


class TestRanAuthCheck:
    """Rule 6, one level in: whether `Authorisation check` can be judged."""

    @pytest.mark.parametrize("outcome", [*REACHED, NAV_FAILED])
    def test_opened_or_unable_to_open_is_judged(self, outcome):
        assert _ran_auth_check(attempt(outcome))

    @pytest.mark.parametrize("outcome", NEVER_STARTED)
    def test_never_started_is_not_judged(self, outcome):
        """An empty SU53 here is evidence of nothing.

        The server never ran a check, so a clean screen says nothing about this
        user's roles. Reporting Passed was the single most misleading cell the
        report has had -- 58% of rows on the first campaign.
        """
        assert not _ran_auth_check(attempt(outcome))

    def test_nav_failed_is_judged_again(self):
        """The reversal, called out on its own because it has moved twice.

        It was judged, then was not, and now is again -- on evidence: all 27
        nav_failed rows of one large campaign had reached their declared app's
        own intent hash with UI5 reporting ready/idle. The container assertion
        was looking at the wrong element; the authorization checks had genuinely
        run.
        """
        assert _ran_auth_check(attempt(NAV_FAILED))

    def test_no_attempt_is_not_judged(self):
        assert not _ran_auth_check(None)


def test_the_two_gates_agree_on_every_outcome():
    """`_diagnostics_apply` must never skip a row `_ran_auth_check` would judge.

    If it did, the Auth column would be set from a default-constructed SU53
    result that was never captured -- the shape of bug that produced 11,472
    unearned Passed cells. Checked across every outcome rather than argued.
    """
    for outcome in (*REACHED, NAV_FAILED, *NEVER_STARTED):
        if _ran_auth_check(attempt(outcome)):
            assert _diagnostics_apply(phase(outcome=outcome)), (
                f"{outcome} would be judged but its diagnostics never ran"
            )
