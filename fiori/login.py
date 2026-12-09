"""Pluggable logon step.

You said the auth flow is not pinned down yet, so this tries, in order:

1. Nothing -- if the shell is already up (reused storage_state, or Kerberos /
   silent SSO), it returns immediately.
2. A generic form login that recognises the usual SAP and IdP field names,
   including two-step flows (email -> Next -> password -> Sign in) and the
   "Stay signed in?" prompt.

If your system does something this does not cover, replace `perform_login` --
it is the only place the tests touch credentials.
"""

from __future__ import annotations

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout

# Ordered most-specific first. SAP's own logon pages come before generic IdPs so
# a UI5 logon screen is not mistaken for a plain HTML form.
USERNAME_SELECTORS = (
    'input[name="sap-user"]',                 # ABAP / ICF logon
    "#USERNAME_FIELD-inner",                  # UI5-rendered logon (SAP IAS)
    "#j_username",                            # Java / NetWeaver AS
    'input[name="j_username"]',
    'input[name="loginfmt"]',                 # Microsoft Entra ID
    'input[name="identifier"]',               # Okta / Google
    'input[name="username"]',
    'input[type="email"]',
)

PASSWORD_SELECTORS = (
    'input[name="sap-password"]',
    "#PASSWORD_FIELD-inner",
    "#j_password",
    'input[name="j_password"]',
    'input[name="passwd"]',                   # Microsoft Entra ID
    'input[name="password"]',
    'input[type="password"]',
)

SUBMIT_SELECTORS = (
    "#LOGIN_LINK",                            # SAP IAS UI5 logon button
    "#LOGON_BUTTON",
    'input[type="submit"]',
    'button[type="submit"]',
    "#idSIButton9",                           # Microsoft Entra Next/Sign in
    'button:has-text("Log On")',
    'button:has-text("Log on")',
    'button:has-text("Sign in")',
    'button:has-text("Continue")',
)

# "Stay signed in?" / "Remain logged in?" interstitials.
STAY_SIGNED_IN_DECLINE = ("#idBtn_Back", 'button:has-text("No")')

# Anything that proves we reached the launchpad shell.
SHELL_READY_SELECTORS = (
    "#shell-header",
    ".sapUshellShellHead",
    '[id^="shell-header"]',
)


def _first_visible(page: Page, selectors, timeout: float):
    """Return the first selector from `selectors` that becomes visible.

    Races all candidates at once rather than waiting `timeout` on each, so a
    page using the last selector in the list is not punished with a long wait.
    """
    joined = ", ".join(selectors)
    locator = page.locator(joined).first
    try:
        locator.wait_for(state="visible", timeout=timeout)
    except PlaywrightTimeout:
        return None
    return locator


def is_shell_visible(page: Page, timeout: float = 3_000) -> bool:
    return _first_visible(page, SHELL_READY_SELECTORS, timeout) is not None


def perform_login(
    page: Page,
    user: str,
    password: str,
    timeout: float = 120_000,
    probe_timeout: float = 8_000,
) -> bool:
    """Log in if a logon form is present.

    Returns True if credentials were submitted, False if no logon form appeared
    (already authenticated). Raises if a form appeared but no credentials were
    configured.
    """
    # Already in? Check for the shell before poking at login fields, otherwise a
    # reused session wastes `probe_timeout` on every test.
    if is_shell_visible(page, timeout=probe_timeout):
        return False

    username_field = _first_visible(page, USERNAME_SELECTORS, timeout=probe_timeout)
    if username_field is None:
        # Neither shell nor logon form. Could be a slow boot -- give the shell
        # the full budget before declaring failure, so the caller gets a useful
        # error rather than a mis-attributed login failure.
        if is_shell_visible(page, timeout=timeout):
            return False
        raise RuntimeError(
            f"Neither the Fiori shell nor a recognised logon form appeared at {page.url}. "
            "Add your field selectors to fiori/login.py, or capture a session with "
            "scripts/save_auth.py."
        )

    _submit_credentials(page, username_field, user, password)

    if not is_shell_visible(page, timeout=timeout):
        raise RuntimeError(
            f"Login submitted but the Fiori shell never appeared. Landed on {page.url}. "
            "Check the credentials, or whether an MFA challenge is pending."
        )
    return True


def login_if_form_present(
    page: Page,
    user: str,
    password: str,
    probe_timeout: float = 5_000,
) -> bool:
    """Submit a logon form only if one is actually on screen.

    For pages that are not the Fiori launchpad -- SAP GUI for HTML, above all.
    `perform_login` insists on finding either a Fiori shell or a logon form, and
    a Dynpro screen is neither, so it wrongly reported a perfectly good Web GUI
    session as a failure once the Basic-auth priming meant no form was shown.

    Returns True if credentials were submitted, False if no form appeared. A
    False is normal and expected when the session is already authenticated; the
    caller decides whether the page it wanted actually rendered.
    """
    username_field = _first_visible(page, USERNAME_SELECTORS, timeout=probe_timeout)
    if username_field is None:
        return False

    _submit_credentials(page, username_field, user, password)
    return True


def _submit_credentials(page: Page, username_field, user: str, password: str) -> None:
    """Fill and submit a logon form, handling two-step and 'stay signed in'."""
    if not (user and password):
        raise RuntimeError(
            f"A logon form is showing at {page.url} but no credentials were supplied."
        )

    username_field.fill(user)

    password_field = _first_visible(page, PASSWORD_SELECTORS, timeout=2_000)
    if password_field is None:
        # Two-step flow: submit the identifier, then wait for the password step.
        _click_submit(page)
        password_field = _first_visible(page, PASSWORD_SELECTORS, timeout=30_000)
        if password_field is None:
            raise RuntimeError(
                f"Submitted the username but no password field appeared at {page.url}. "
                "This may be an MFA or passwordless flow -- use scripts/save_auth.py."
            )

    password_field.fill(password)
    _click_submit(page)

    # Optional "Stay signed in?" step. Decline it: tests should not mutate
    # long-lived session state on the IdP.
    decline = _first_visible(page, STAY_SIGNED_IN_DECLINE, timeout=5_000)
    if decline is not None:
        decline.click()


def _click_submit(page: Page) -> None:
    button = _first_visible(page, SUBMIT_SELECTORS, timeout=5_000)
    if button is not None:
        button.click()
    else:
        # Plenty of logon forms submit on Enter with no visible button.
        page.keyboard.press("Enter")
