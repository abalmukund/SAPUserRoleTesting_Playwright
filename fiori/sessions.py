"""Browser sessions, one per SAP user.

Every user gets a **fresh browser context**, never a reused one. This matters
more than it looks:

* SAP sessions are sticky. Clicking "Sign Out" in Fiori ends the ABAP session,
  but cookies for the ICF path, SAML artifacts, and any `MYSAPSSO2` ticket can
  survive in ways that silently log you straight back in as the previous user.
  A test that thinks it is the super user while still carrying the test user's
  session produces evidence that looks fine and means nothing.
* `storage_state` from .env is deliberately NOT loaded here. It holds one
  captured user, so loading it would pin every case to that user regardless of
  what the CSV says -- the kind of bug that makes a whole role matrix pass.

The explicit logout still happens as part of the flow under test; the fresh
context is belt-and-braces on top of it.
"""

from __future__ import annotations

import glob
import os
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from playwright.sync_api import Browser, BrowserContext, Page

from .config import FioriConfig
from .evidence import NetworkRecorder
from .launchpad import Launchpad
from .webgui import WebGui
from .whoami import START_UP_PATH, AuthenticatedUser, prime_session, require_user

VIEWPORT = {"width": 1680, "height": 1050}

# Chromium launch flags. Incognito is requested explicitly here, and it is worth
# being precise about what it buys, because it is easy to assume it solves the
# wrong-user problem:
#
#   * Every Playwright `new_context()` is ALREADY incognito-equivalent -- its own
#     cookie jar, no on-disk profile, nothing shared with a previous context. So
#     the per-user isolation this suite depends on was already in place.
#   * `--incognito` does NOT stop Windows integrated authentication. Kerberos /
#     NTLM answer with the OS account regardless of incognito. Measured against
#     the live system, where WINUSER is the account logged into Windows:
#
#         incognito, no credentials, no priming      -> WINUSER  (wrong user)
#         incognito + credentials, no priming        -> WINUSER  (wrong user)
#         incognito + credentials + priming          -> TEST_PCA (correct)
#         no incognito + credentials + priming       -> TEST_PCA (correct)
#
# So the flag is harmless defence-in-depth, but the thing that actually pins the
# session to the intended user is the Basic-auth priming in fiori/whoami.py.
# Do not remove that on the assumption incognito covers it.
INCOGNITO_LAUNCH_ARGS = ["--incognito"]

# A visible run (--headed) opens maximised, so the person watching sees the page
# at the size of their screen. conftest sets this variable when --headed is on.
MAXIMIZED_ENV = "FIORI_MAXIMIZED"
MAXIMIZED_LAUNCH_ARGS = ["--start-maximized"]


def maximized() -> bool:
    return os.environ.get(MAXIMIZED_ENV, "") == "1"


def launch_args() -> list[str]:
    """Chromium flags for this run: incognito always, maximised when watching."""
    return [*INCOGNITO_LAUNCH_ARGS, *(MAXIMIZED_LAUNCH_ARGS if maximized() else [])]


def viewport_options() -> dict:
    """Fixed viewport for headless runs; the real window size when maximised.

    Headless needs a fixed size because Fiori's responsive layout hides tiles
    and the shell search on narrow viewports. A maximised window on a screen
    narrower than about 1600 px can trigger that same collapse, so on a small
    screen prefer a headless run for results you will rely on.
    """
    return {"no_viewport": True} if maximized() else {"viewport": VIEWPORT}


@dataclass
class LaunchpadSession:
    context: BrowserContext
    page: Page
    launchpad: Launchpad
    recorder: NetworkRecorder
    user: str
    password: str = ""
    url: str = ""
    base_url: str = ""
    client: str = ""
    language: str = ""
    verified_user: AuthenticatedUser | None = None
    verification_warning: str = ""

    def login(self) -> Launchpad:
        """Navigate to the launchpad, log in, and verify who we actually are.

        Separate from session creation so the caller can catch a failed logon
        with the page still open, screenshot it, and report it -- rather than
        having the exception escape the context manager with nothing captured.

        The identity check is not optional: see fiori/whoami.py for the failure
        that put it here.
        """
        # Must happen BEFORE the first navigation, or SSO signs in the machine's
        # Windows account and every later request rides on that session.
        # fiori/whoami.py documents the experiment behind this ordering.
        if self.base_url:
            prime_session(
                self.page, self.base_url, client=self.client, language=self.language
            )

        launchpad = self.launchpad.open(
            user=self.user, password=self.password, url=self.url or None
        )

        if self.base_url:
            self.verified_user = require_user(
                self.page,
                self.user,
                self.base_url,
                client=self.client,
                language=self.language,
            )
            if self.verified_user is None:
                self.verification_warning = (
                    f"Could not confirm the session is {self.user!r}: "
                    f"{START_UP_PATH} did not answer. The run continues, but the "
                    "evidence is unverified -- check the user shown in the header "
                    "screenshot before trusting it."
                )
        return launchpad


@dataclass
class WebGuiSession:
    context: BrowserContext
    page: Page
    webgui: WebGui
    recorder: NetworkRecorder
    user: str


def _new_context(
    browser: Browser,
    config: FioriConfig,
    user: str = "",
    password: str = "",
    origin: str = "",
) -> BrowserContext:
    """A clean context, optionally pre-authenticated as `user`.

    `http_credentials` answers the server's Basic challenge as the intended
    user. Without it the launchpad authenticates whoever SSO offers -- on a
    domain machine that is the person running the tests, not the test user.

    `origin` scopes the credentials to that server so they are never sent
    anywhere else.
    """
    kwargs: dict = {
        "ignore_https_errors": config.ignore_https_errors,
        # Fiori's responsive layout hides tiles and the shell search on narrow
        # viewports, which would change what "the tile is missing" means.
        **viewport_options(),
        "locale": "en-US",
    }
    if user and password:
        credentials: dict[str, str] = {"username": user, "password": password}
        if origin:
            credentials["origin"] = origin
        kwargs["http_credentials"] = credentials
    if maximized():
        return _visible_incognito_context(browser, kwargs)
    return browser.new_context(**kwargs)


PROFILE_PREFIX = "fiori-incognito-"


def _remove_profile_soon(profile: str, attempts: int = 10, wait: float = 0.5) -> None:
    """Delete a throwaway profile once Chromium has let go of its files.

    The close event fires while the browser process is still shutting down, so the
    first attempt usually leaves files behind; retry in the background.
    """
    def remove() -> None:
        for _ in range(attempts):
            shutil.rmtree(profile, ignore_errors=True)
            if not os.path.exists(profile):
                return
            time.sleep(wait)

    threading.Thread(target=remove, name="profile-cleanup", daemon=True).start()


def _sweep_old_profiles(max_age_seconds: float = 3600) -> None:
    """Remove profiles a crashed run left behind."""
    cutoff = time.time() - max_age_seconds
    for path in glob.glob(os.path.join(tempfile.gettempdir(), PROFILE_PREFIX + "*")):
        try:
            if os.path.getmtime(path) < cutoff:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass


def _visible_incognito_context(browser: Browser, kwargs: dict) -> BrowserContext:
    """A real, visibly Incognito, maximised window for a watched (headed) run.

    `browser.new_context()` is private in the sense that nothing is shared, but
    Chromium draws it as an ordinary window: no Incognito badge, and the
    `--incognito` launch flag only affects the browser's own first window. A
    persistent context started with `--incognito` is drawn as the real thing --
    measured through UI Automation: only that one carries the "Incognito"
    indicator. It gets a throwaway profile folder that is deleted on close.
    """
    _sweep_old_profiles()
    profile = tempfile.mkdtemp(prefix=PROFILE_PREFIX)
    options = {k: v for k, v in kwargs.items() if k != "viewport"}
    context = browser.browser_type.launch_persistent_context(
        profile, headless=False, args=launch_args(), **options
    )
    context.on("close", lambda *_: _remove_profile_soon(profile))

    # The persistent context opens with a blank tab already. Hand it out as the
    # first page so callers' `context.new_page()` does not leave a stray second tab.
    first = context.pages[0] if context.pages else None
    original = context.new_page

    def new_page():
        nonlocal first
        if first is not None:
            page, first = first, None
            return page
        return original()

    context.new_page = new_page
    return context


@contextmanager
def launchpad_session(
    browser: Browser,
    config: FioriConfig,
    user: str,
    password: str,
    url: str = "",
    base_url: str = "",
    client: str = "",
    language: str = "",
) -> Iterator[LaunchpadSession]:
    """A browser context for `user`, with the launchpad not yet opened.

    Call `session.login()` inside the `with` block. The logon is deliberately
    not done here: a failed logon is a reportable result, and it needs the page
    to still be alive to be screenshotted.
    """
    context = _new_context(browser, config, user=user, password=password, origin=base_url)
    page = context.new_page()
    page.set_default_timeout(30_000)
    # Navigations get a longer budget than element waits: a slow page load must
    # not be reported as a login failure. See FioriConfig.nav_timeout.
    page.set_default_navigation_timeout(config.nav_timeout)
    recorder = NetworkRecorder(page)
    try:
        yield LaunchpadSession(
            context=context,
            page=page,
            launchpad=Launchpad(page, config),
            recorder=recorder,
            user=user,
            password=password,
            url=url,
            base_url=base_url,
            client=client,
            language=language,
        )
    finally:
        recorder.detach()
        context.close()


@contextmanager
def webgui_session(
    browser: Browser,
    config: FioriConfig,
    user: str,
    password: str,
    transaction: str,
    base_url: str = "",
    client: str = "",
    language: str = "",
) -> Iterator[WebGuiSession]:
    """A Web GUI session on `transaction`, logged in as `user`.

    `base_url`, `client` and `language` come from the case, so the diagnostic
    transactions run on the same system and client the test user was on.
    """
    context = _new_context(browser, config, user=user, password=password, origin=base_url)
    page = context.new_page()
    page.set_default_timeout(30_000)
    # Navigations get a longer budget than element waits: a slow page load must
    # not be reported as a login failure. See FioriConfig.nav_timeout.
    page.set_default_navigation_timeout(config.nav_timeout)
    recorder = NetworkRecorder(page)
    # Built before the try block so the finally clause can always reach it,
    # even if open_transaction() raises.
    webgui = WebGui(page, config, base_url=base_url, client=client, language=language)
    try:
        # Same ordering trap as the launchpad: prime the session as the super
        # user before navigating, or SU53 runs as whoever SSO signs in -- and
        # would then report the wrong user's authorization failures.
        if base_url:
            prime_session(page, base_url, client=client, language=language)

        webgui.open_transaction(transaction, user=user, password=password)
        yield WebGuiSession(
            context=context, page=page, webgui=webgui, recorder=recorder, user=user
        )
    finally:
        try:
            webgui.logoff()
        except Exception:
            pass
        recorder.detach()
        context.close()
