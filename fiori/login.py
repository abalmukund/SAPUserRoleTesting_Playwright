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

# --- CyberSafe TrustBroker "SAP System Sign-On" chooser ----------------------
#
# Some systems front the launchpad with an authentication-method chooser
# ("Please choose an authentication method" -> Active Directory Password / SAP
# Password). Both forms are server-rendered into the DOM from the start, but
# BOTH are collapsed and every field reports visible=False, so the username
# probe below matches nothing and the logon looks like a 120s timeout rather
# than an unhandled page. Clicking the "SAP Password" label adds `open` to
# #sap and reveals its three fields; #ad stays closed.
#
# This is driven as its own scoped path rather than by adding the fields to
# USERNAME_SELECTORS, for two reasons:
#
#   * _first_visible() resolves `page.locator(joined).first` in DOM order and
#     only *then* waits for visibility, so a generic selector like
#     input[type="password"] could latch onto the hidden AD field and time out.
#     Scoping every locator to #sap removes that dependency on DOM order.
#   * the AD fields must never be typed into. The shared test password is an
#     SAP password; posting it to the AD store would fail 7,000 times and
#     risks tripping AD lockout on 37 accounts.
#
# The client field arrives pre-filled from the URL's sap-client, and the hidden
# ffield-auth-method is already "SAP Password" inside this form, so neither
# needs setting.
CHOOSER_EXPAND_SAP = "#sap .closed-msg"
CHOOSER_SAP_USER = "#CSTBocSAPUser"
CHOOSER_SAP_PASSWORD = "#ffield-sap-password"
CHOOSER_SAP_SUBMIT = '#sap input[type="submit"]'

# A logon submit triggers a navigation, and Playwright's click waits for that
# navigation to begin on the page's ACTION budget, not its navigation one. On a
# slow system that wait is what fails -- with the right credential already
# posted -- so these clicks get the navigation budget instead.
#
# Callers pass FioriConfig.nav_timeout. This default keeps the module usable on
# its own, which is the whole point of it not importing config.
NAV_TIMEOUT_DEFAULT = 90_000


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


def expand_sap_auth_method(page: Page, timeout: float = 5_000) -> bool:
    """Pick "SAP Password" on a CyberSafe chooser, if one is on screen.

    Returns True if a chooser was found and its SAP section is now open, False
    on any system that does not use one.

    The absent case is deliberately free: `count()` is an immediate DOM query,
    not a wait. The chooser is server-rendered, so if it is not in the markup
    the moment we look, it is not coming -- and a `wait_for` here would
    otherwise tax every row of a 7,000-row campaign for a page that will never
    appear.
    """
    expander = page.locator(CHOOSER_EXPAND_SAP)
    if expander.count() == 0:
        return False

    target = expander.first
    try:
        target.wait_for(state="visible", timeout=timeout)
    except PlaywrightTimeout:
        # The container exists but its "closed" banner does not -- already
        # expanded, or a variant of this page we do not drive. Either way the
        # generic probe downstream gets its turn.
        return False

    target.click()
    # Revealed by a CSS class change, not a navigation, so wait on the field
    # itself rather than on load state.
    return _first_visible(page, (CHOOSER_SAP_USER,), timeout=10_000) is not None


def scrub_chooser_fields(page: Page) -> None:
    """Blank the chooser's credential boxes. Never raises.

    Called on every failure path *before* the exception propagates, because the
    caller's next move is to screenshot the page into shared evidence storage.
    This page re-renders its rejection message with the user box still
    populated, so without this a logon failure can put credential material into
    a PNG on a team share. Observed for real: a mis-filled form left the
    password sitting in the user box, in clear text, in the evidence bundle.
    """
    for selector in (CHOOSER_SAP_USER, CHOOSER_SAP_PASSWORD):
        try:
            field = page.locator(selector).first
            if field.count() and field.is_visible():
                field.fill("")
        except Exception:
            # Best effort only. A scrub that failed must never mask the real
            # logon error the caller is about to raise.
            pass


def _submit_chooser_sap(
    page: Page,
    user: str,
    password: str,
    nav_timeout: float = NAV_TIMEOUT_DEFAULT,
) -> None:
    """Fill and post the chooser's SAP form. Every locator scoped to #sap."""
    if not (user and password):
        raise RuntimeError(
            f"The CyberSafe SAP logon form is showing at {page.url} but no "
            "credentials were supplied."
        )

    user_field = page.locator(CHOOSER_SAP_USER).first
    password_field = page.locator(CHOOSER_SAP_PASSWORD).first

    # Settle BOTH boxes before touching either. Filling the user box while the
    # password box was still arriving let this page's own scripts move focus,
    # and the password went into the user box appended after the username --
    # which failed the logon and leaked the password into the screenshot.
    user_field.wait_for(state="visible", timeout=15_000)
    password_field.wait_for(state="visible", timeout=15_000)

    user_field.fill(user)
    password_field.fill(password)

    # Check what actually landed, before posting anything. Values are compared,
    # never reported: the whole point of this guard is to keep credentials out
    # of logs and screenshots.
    user_ok = user_field.input_value() == user
    password_ok = bool(password_field.input_value())
    if not (user_ok and password_ok):
        scrub_chooser_fields(page)
        raise RuntimeError(
            f"The CyberSafe SAP form did not fill cleanly for {user}: user box "
            f"{'correct' if user_ok else 'held unexpected content'}, password box "
            f"{'filled' if password_ok else 'empty'}. Nothing was submitted and "
            "both boxes were cleared, so no credential reached the evidence."
        )

    page.locator(CHOOSER_SAP_SUBMIT).first.click(timeout=nav_timeout)


def perform_login(
    page: Page,
    user: str,
    password: str,
    timeout: float = 120_000,
    probe_timeout: float = 8_000,
    nav_timeout: float = NAV_TIMEOUT_DEFAULT,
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

    # Must run before the username probe: on a CyberSafe chooser every field,
    # including the SAP ones, is hidden until a method is picked.
    if expand_sap_auth_method(page):
        _submit_chooser_sap(page, user, password, nav_timeout=nav_timeout)
        if not is_shell_visible(page, timeout=timeout):
            # Scrub first: the rejection page keeps the user box populated, and
            # the caller screenshots this straight into shared evidence.
            scrub_chooser_fields(page)
            raise RuntimeError(
                f"Submitted the CyberSafe SAP logon form but the Fiori shell never "
                f"appeared. Landed on {page.url}. Check the password for {user}, "
                "or whether the account is locked or needs a password change."
            )
        return True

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

    _submit_credentials(page, username_field, user, password, nav_timeout=nav_timeout)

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
    nav_timeout: float = NAV_TIMEOUT_DEFAULT,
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
    # The Web GUI entry points sit behind the same CyberSafe front door, so the
    # chooser can appear here too -- for the diagnostic user reaching SU53 or
    # /IWFND/ERROR_LOG, not just for the launchpad.
    if expand_sap_auth_method(page):
        _submit_chooser_sap(page, user, password, nav_timeout=nav_timeout)
        return True

    username_field = _first_visible(page, USERNAME_SELECTORS, timeout=probe_timeout)
    if username_field is None:
        return False

    _submit_credentials(page, username_field, user, password, nav_timeout=nav_timeout)
    return True


def _submit_credentials(
    page: Page,
    username_field,
    user: str,
    password: str,
    nav_timeout: float = NAV_TIMEOUT_DEFAULT,
) -> None:
    """Fill and submit a logon form, handling two-step and 'stay signed in'."""
    if not (user and password):
        raise RuntimeError(
            f"A logon form is showing at {page.url} but no credentials were supplied."
        )

    username_field.fill(user)

    password_field = _first_visible(page, PASSWORD_SELECTORS, timeout=2_000)
    if password_field is None:
        # Two-step flow: submit the identifier, then wait for the password step.
        _click_submit(page, nav_timeout=nav_timeout)
        password_field = _first_visible(page, PASSWORD_SELECTORS, timeout=30_000)
        if password_field is None:
            raise RuntimeError(
                f"Submitted the username but no password field appeared at {page.url}. "
                "This may be an MFA or passwordless flow -- use scripts/save_auth.py."
            )

    password_field.fill(password)
    _click_submit(page, nav_timeout=nav_timeout)

    # Optional "Stay signed in?" step. Decline it: tests should not mutate
    # long-lived session state on the IdP.
    decline = _first_visible(page, STAY_SIGNED_IN_DECLINE, timeout=5_000)
    if decline is not None:
        decline.click()


def _click_submit(page: Page, nav_timeout: float = NAV_TIMEOUT_DEFAULT) -> None:
    button = _first_visible(page, SUBMIT_SELECTORS, timeout=5_000)
    if button is not None:
        button.click(timeout=nav_timeout)
    else:
        # Plenty of logon forms submit on Enter with no visible button.
        page.keyboard.press("Enter")
