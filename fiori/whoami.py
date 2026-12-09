"""Ask the system who it thinks is logged in.

This exists because of a real failure, and it is the most important guard in
the suite.

The first run against a live system looked like a success: login "passed", the
shell rendered, the tests collected evidence. The header told the truth --
"Profile of <a real person>", not the test user. The launchpad URL had
authenticated the Windows domain user through SSO, and `perform_login` saw a
shell already on screen and returned without ever submitting the test user's
credentials. Every number collected was for the wrong user.

A role test that silently runs as somebody else is worse than a failing one, so
identity is now verified against the server instead of inferred from the fact
that a page loaded.

`/sap/bc/ui2/start_up` is the Fiori launchpad's own bootstrap service. It needs
no special authorization -- any user who can open the launchpad can call it --
and it returns the authenticated user's id, which is exactly what we need.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

START_UP_PATH = "/sap/bc/ui2/start_up"


class WrongUserError(RuntimeError):
    """Raised when the session is authenticated as somebody other than intended."""


@dataclass
class AuthenticatedUser:
    id: str
    first_name: str = ""
    last_name: str = ""
    full_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "first_name": self.first_name,
            "last_name": self.last_name,
            "full_name": self.full_name,
        }


def whoami(
    page: Page,
    base_url: str,
    client: str = "",
    language: str = "",
    timeout: float = 30_000,
) -> AuthenticatedUser | None:
    """The user the server believes this session is.

    Returns None if the service could not be reached or did not return JSON --
    the caller decides whether that is fatal.

    Uses `page.request`, which shares the browser context's cookies and
    credentials, so it reports on the same session the test is driving rather
    than opening a new one.
    """
    params: dict[str, str] = {}
    if client:
        params["sap-client"] = client
    if language:
        params["sap-language"] = language

    try:
        response = page.request.get(
            f"{base_url.rstrip('/')}{START_UP_PATH}", params=params, timeout=timeout
        )
    except PlaywrightError:
        return None

    if not response.ok:
        return None

    try:
        data = response.json()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None

    first = str(data.get("firstName") or "")
    last = str(data.get("lastName") or "")
    return AuthenticatedUser(
        id=str(data.get("id") or ""),
        first_name=first,
        last_name=last,
        full_name=" ".join(part for part in (first, last) if part),
    )


def prime_session(
    page: Page,
    base_url: str,
    client: str = "",
    language: str = "",
) -> AuthenticatedUser | None:
    """Authenticate the browser context as the intended user, before navigating.

    **Call this before the first `page.goto`.** The order is the whole point,
    and it was established by experiment against the live system, where WINUSER
    is the account logged into Windows:

        navigate to the launchpad, then check      -> WINUSER  (wrong user)
        prime with Basic, then navigate, then check -> TEST_APP_USER (correct)

    Why: the launchpad URL answers a browser navigation with an SSO challenge
    that Chromium satisfies using the machine's Windows account, and that
    establishes an SAP session cookie for the wrong user. Everything afterwards
    rides on that cookie, including a logon form that is never shown.

    Issuing this API request first makes the context's `http_credentials`
    answer a Basic challenge instead, which mints the session cookie for the
    intended user. The later navigation then reuses that cookie and SSO never
    gets a say.

    Restricting Chromium's auth schemes (`--auth-schemes`,
    `--auth-server-allowlist`) was also tried and did *not* help, so don't
    reach for those instead of this.
    """
    return whoami(page, base_url, client=client, language=language)


def require_user(
    page: Page,
    expected_user: str,
    base_url: str,
    client: str = "",
    language: str = "",
) -> AuthenticatedUser | None:
    """Verify the session is `expected_user`, or raise WrongUserError.

    Returns the verified user, or None when verification was not possible --
    which the caller should surface as a warning, since an unverified role test
    proves nothing.
    """
    actual = whoami(page, base_url, client=client, language=language)
    if actual is None or not actual.id:
        return None

    if actual.id.strip().upper() != expected_user.strip().upper():
        raise WrongUserError(
            f"Session is authenticated as {actual.id!r}"
            + (f" ({actual.full_name})" if actual.full_name else "")
            + f", not {expected_user!r}.\n"
            "The launchpad authenticated somebody else -- usually Windows/SAML SSO "
            "signing in the machine's domain user before the scripted logon could "
            "run. Any evidence collected like this would describe the wrong user's "
            "authorizations.\n"
            "Fix: make sure the browser context carries this user's credentials "
            "(fiori/sessions.py passes http_credentials), or use a client where "
            "form logon is enforced."
        )
    return actual
