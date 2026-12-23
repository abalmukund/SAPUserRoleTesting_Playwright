"""Page object for the Fiori Launchpad shell."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeout
from playwright.sync_api import expect

from .config import FioriConfig
from .login import perform_login
from .ui5 import current_hash, ui5_state, wait_for_hash_change, wait_for_ui5

# The shell header, present on every launchpad page and inside every app.
SHELL_HEADER = "#shell-header, .sapUshellShellHead"

# Tile controls. Classic FLP uses sapUshellTile wrappers around sapMGT
# (sap.m.GenericTile); Spaces & Pages and newer releases render sapMGT or cards.
# The App Finder is the exception: it renders sapUshellAppBox, NOT sapMGT, so
# leaving it out makes a full catalog read as zero apps.
TILE = (
    ".sapMGT, .sapUshellTile, .sapUshellLinkTile, "
    ".sapUshellAppBox, .sapUshellAppBoxDisabled"
)

# App Finder specifics.
APP_FINDER_ROOT = ".sapUshellAppFinder, .sapUshellCatalogPage, [id*='appFinder' i]"
APP_FINDER_SEARCH = (
    "[id*='appFinderSearch' i] input, .sapUshellAppFinder input[type='search'], "
    ".sapUshellAppFinder input, input[placeholder*='Search' i]"
)
# "No apps to display" -- also shown before a search completes, so it must
# never be read without first confirming UI5 is idle.
APP_FINDER_EMPTY = ".sapUshellAppFinderNoResults, .sapMIllustratedMessage"

# Where a launched app is mounted. Note the capital "S" in "UShell" -- that is
# SAP's own spelling, not a typo. Classic GUI/Web Dynpro apps mount as an
# <iframe> carrying the same class.
APP_CONTAINER = '.sapUShellApplicationContainer, [id^="application-"]'

# The same selector restricted to VISIBLE matches, which is what any assertion
# about "did the app render" has to use.
#
# On a real launchpad the selector above matches SEVERAL elements -- SAP wraps a
# launched app in an outer container plus an inner `-content` one, and mounts a
# further `application-<intent>-component---<view>` inside that. The OUTER
# wrapper carries the class `hidden` while the app renders in the inner one, so
# taking DOM order picked a deliberately hidden element and reported every app
# as never loaded.
#
# Measured across one multi-thousand-row campaign: every nav_failed row
# in it had reached its declared app's own intent hash, with UI5 reporting
# ready/idle. There were no genuine nav_failed rows at all -- every one was this
# assertion looking at the wrong element. The worked example below had
# 10 matches, the first being
#   <div id="application-Customer-manageLineItems"
#        class="sapUShellApplicationContainer sapUshellDefaultBackground hidden">
#
# Derived from APP_CONTAINER rather than written out so the two cannot drift.
# Splitting on "," is safe only while no part contains a comma inside brackets;
# keep it that way.
APP_CONTAINER_VISIBLE = ", ".join(
    f"{part.strip()}:visible" for part in APP_CONTAINER.split(",")
)

HOME_HASH = "#Shell-home"

# The App Finder: every app the user is authorized for, with its own search box
# that works independently of enterprise search. On a launchpad with no shell
# search this is the only reliable way to reach an app by name.
APP_FINDER_HASH = "#Shell-appfinder"

# Content containers of the home page, for Spaces & Pages and classic groups.
LAUNCHPAD_CONTENT = (
    ".sapUshellPage, .sapFGridContainer, .sapUshellTileContainer, "
    ".sapUshellPageTitle, .sapUshellSpaceContent, .sapUshellAppFinder"
)

# Shown when the user has no apps on the page at all.
EMPTY_PAGE = ".sapUshellEmptyPage, .sapMIllustratedMessage, .sapUshellNoTiles"

# Where Fiori surfaces errors: message dialogs, toasts, and the shell's own
# "could not be opened" page.
ERROR_SURFACES = (
    ".sapMMessageDialog",
    ".sapMDialog .sapMMsgBoxText",
    ".sapMMessageToast",
    ".sapMMessagePage",
    ".sapMIllustratedMessage",
    ".sapUshellAppNotFound",
    ".sapUiMessageError",
)

# Text that marks an error page as an authorization problem rather than, say, a
# network timeout. Lower-cased substring match.
AUTHORIZATION_PHRASES = (
    "not authorized",
    "no authorization",
    "authorization missing",
    "missing authorization",
    "forbidden",
    "access denied",
    "you do not have permission",
    "nicht berechtigt",
)

# Logout controls.
USER_MENU_BUTTON = (
    "#userActionsMenuHeaderButton",
    '[id$="userActionsMenuHeaderButton"]',
    "#shell-header [aria-label*='user' i]",
    ".sapUshellShellHeadAction",
)
SIGN_OUT_ITEM = (
    "#userActionsMenuHeaderButton-signOut",
    '[id$="-signOut"]',
    "li:has-text('Sign Out')",
    "li:has-text('Log Out')",
    ".sapMSLIItem:has-text('Sign Out')",
)
SIGN_OUT_CONFIRM = (
    ".sapMDialog button:has-text('Sign Out')",
    ".sapMDialog button:has-text('Log Out')",
    ".sapMDialog button:has-text('OK')",
    ".sapMDialog button:has-text('Continue')",
)
LOGGED_OFF_MARKERS = (
    "text=/logged off/i",
    "text=/signed out/i",
    "text=/log on again/i",
)

# Outcomes of trying to open an app. These are distinct on purpose: a missing
# tile and a 403 from the app are both "denied", but they are denied at
# different layers and produce different diagnostic evidence.
TILE_MISSING = "tile_missing"          # no catalog/group assignment; no auth check runs
APP_NOT_FOUND = "app_not_found"        # launchpad search returned no matching app
OPENED = "opened"                      # app rendered, no error surfaced
OPENED_WITH_ERROR = "opened_with_error"  # app launched but reported an error
NAV_FAILED = "nav_failed"              # navigation never completed

# Outcomes where the app was never started, so the server ran no authorization
# check and SU53 has nothing to show. Asserting on SU53 for these would fail
# every correctly-unassigned user.
NO_AUTH_CHECK_OUTCOMES = (TILE_MISSING, APP_NOT_FOUND)

# Clickable results, from either the launchpad search page or the App Finder.
#
# TILE is folded in deliberately. Keeping a separate, narrower list here meant
# the App Finder's sapUshellAppBox results were listed by tile_titles() but
# invisible to the matcher -- producing the contradictory
# "no app matching ['Manage Material Valuations'] ... Apps shown:
# ['Manage Material Valuations']".
SEARCH_RESULT_ITEM = (
    ".sapUshellSearchResultListItem, .sapUshellSearchTileContainer .sapMGT, "
    ".sapUshellSearchResultList .sapMGT, .sapUshellSearchCardItem, "
    ".sapUshellAppBox, .sapUshellAppBoxDisabled, .sapMGT"
)


@dataclass
class AppOpenAttempt:
    """What happened when a user tried to open an app."""

    outcome: str
    target: str
    hash_after: str = ""
    error_texts: list[str] = field(default_factory=list)
    detail: str = ""
    # The rendered text of the tile/result that was clicked, so a retry can skip it.
    tile_text: str = ""

    @property
    def reached_app(self) -> bool:
        """True if an authorization check could plausibly have run server-side."""
        return self.outcome in (OPENED, OPENED_WITH_ERROR)

    @property
    def is_authorization_error(self) -> bool:
        blob = " ".join(self.error_texts).lower()
        return any(phrase in blob for phrase in AUTHORIZATION_PHRASES)

    @property
    def looks_denied(self) -> bool:
        return self.outcome in (
            TILE_MISSING,
            APP_NOT_FOUND,
            OPENED_WITH_ERROR,
            NAV_FAILED,
        )

    @property
    def ran_authorization_check(self) -> bool:
        """Whether the server could *plausibly* have logged a check.

        Wider than what the report's `Authorisation check` column is gated on,
        and not interchangeable with it. This is true for `nav_failed` too,
        because a click happened and the backend was contacted.

        The column needs the narrower question -- did the app actually come up
        -- which is `reached_app`, and it asks `_ran_auth_check` in
        tests/test_user_role_authorization.py. Using this property for the
        column put `Passed` on `nav_failed` rows, whose app never appeared.
        """
        return self.outcome not in NO_AUTH_CHECK_OUTCOMES

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "target": self.target,
            "hash_after": self.hash_after,
            "error_texts": self.error_texts,
            "is_authorization_error": self.is_authorization_error,
            "reached_app": self.reached_app,
            "detail": self.detail,
            "tile_text": self.tile_text,
        }


class Launchpad:
    """Drives the launchpad: open it, find apps, launch them, come back."""

    def __init__(self, page: Page, config: FioriConfig):
        self.page = page
        self.config = config

    # ---------------------------------------------------------------- lifecycle

    def open(
        self,
        user: str | None = None,
        password: str | None = None,
        url: str | None = None,
    ) -> "Launchpad":
        """Navigate to the launchpad, log in if needed, and wait for the shell.

        Pass `user`/`password` to log in as someone other than the configured
        default, and `url` to use a launchpad other than the one in .env -- the
        role tests supply both per case from the input file.
        """
        # Explicit, rather than relying on the page's navigation default: this
        # is the call that fails first when the system is slow, and a 30s page
        # load would otherwise be reported as a login failure.
        self.page.goto(
            url or self.config.launchpad_url,
            wait_until="domcontentloaded",
            timeout=self.config.nav_timeout,
        )
        perform_login(
            self.page,
            self.config.user if user is None else user,
            self.config.password if password is None else password,
            timeout=self.config.login_timeout,
            nav_timeout=self.config.nav_timeout,
        )
        self.wait_until_ready()
        return self

    def wait_until_ready(self) -> None:
        """Wait for the shell AND for the home page's content to render.

        Waiting for the shell header alone is not enough, and this is the single
        most important wait in the suite. The header paints within a couple of
        seconds and UI5 then reports idle, but the Spaces & Pages content is
        still loading -- and it loads over OData V4 via fetch(), which neither
        jQuery.active nor a busy indicator reveals. Acting at that moment sees
        an empty launchpad and concludes, wrongly, that the user has no apps.
        """
        expect(self.page.locator(SHELL_HEADER).first).to_be_visible(
            timeout=self.config.login_timeout
        )
        wait_for_ui5(self.page, timeout=self.config.ui5_timeout)
        self.wait_for_content()

    def wait_for_content(self, timeout: float | None = None) -> str:
        """Wait until the page body shows something, and say what.

        Returns the marker that resolved: "tiles", "page", "empty", or "none".
        Does not raise on "none" -- an empty launchpad is a legitimate finding
        for a user with no catalog assignments, and the caller decides what it
        means.
        """
        timeout = timeout or self.config.ui5_timeout
        markers = (
            ("tiles", TILE),
            ("page", LAUNCHPAD_CONTENT),
            ("empty", EMPTY_PAGE),
        )
        try:
            self.page.locator(
                ", ".join(selector for _, selector in markers)
            ).first.wait_for(state="visible", timeout=timeout)
        except (PlaywrightTimeout, AssertionError):
            return "none"

        for name, selector in markers:
            try:
                if self.page.locator(selector).first.is_visible():
                    return name
            except (PlaywrightTimeout, AssertionError):
                continue
        return "none"

    # ----------------------------------------------------------------- locators

    @property
    def shell_header(self) -> Locator:
        return self.page.locator(SHELL_HEADER).first

    @property
    def app_container(self) -> Locator:
        """The first VISIBLE application container.

        Visible-only, not DOM-first: see APP_CONTAINER_VISIBLE. This is also the
        right element for reading the app's text -- a hidden wrapper's
        `inner_text` is not what the user would see on screen.
        """
        return self.page.locator(APP_CONTAINER_VISIBLE).first

    @property
    def tiles(self) -> Locator:
        return self.page.locator(TILE)

    def tile(self, title: str) -> Locator:
        """Locate a tile by its visible title.

        Prefers an exact text match and falls back to a substring match, because
        tiles often append a KPI value or a subtitle to the title text.
        """
        exact = self.tiles.filter(has=self.page.get_by_text(title, exact=True))
        if exact.count() > 0:
            return exact.first
        return self.tiles.filter(has_text=title).first

    def tile_titles(self) -> list[str]:
        """Titles of the tiles currently rendered. Used for error messages."""
        titles = []
        for handle in self.tiles.all():
            try:
                text = handle.inner_text(timeout=1_000).strip()
            except PlaywrightTimeout:
                continue
            if text:
                titles.append(" / ".join(line for line in text.splitlines() if line.strip()))
        return titles

    # --------------------------------------------------------------- navigation

    def open_tile(self, title: str) -> str:
        """Click a tile and wait for the app behind it to come up.

        Returns the intent hash the launchpad navigated to.
        """
        tile = self.tile(title)
        if tile.count() == 0:
            available = self.tile_titles()
            raise AssertionError(
                f"No tile matching {title!r} on {current_hash(self.page) or 'the launchpad'}.\n"
                f"Tiles currently visible ({len(available)}): {available}\n"
                "If the app lives on another space/page, navigate there first, or launch it "
                "directly with open_app_by_hash()."
            )

        hash_before = current_hash(self.page)
        tile.scroll_into_view_if_needed()
        tile.click()

        new_hash = wait_for_hash_change(self.page, hash_before, timeout=self.config.ui5_timeout)
        self.wait_for_app_loaded()
        return new_hash

    def open_app_by_hash(self, app_hash: str) -> str:
        """Launch an app by its intent hash, e.g. '#SalesOrder-manage'.

        More robust than clicking a tile -- it does not care which space, page,
        or group the tile sits on, or whether the user has it on their home page.
        """
        if not app_hash.startswith("#"):
            app_hash = "#" + app_hash

        hash_before = current_hash(self.page)
        if hash_before == app_hash:
            self.wait_for_app_loaded()
            return app_hash

        # Set the hash rather than goto(): a full reload would re-boot the whole
        # shell, which is slow and loses the session's in-memory state.
        self.page.evaluate("h => { window.location.hash = h; }", app_hash)
        new_hash = wait_for_hash_change(self.page, hash_before, timeout=self.config.ui5_timeout)
        self.wait_for_app_loaded()
        return new_hash

    def go_home(self) -> None:
        self.page.evaluate("h => { window.location.hash = h; }", HOME_HASH)
        wait_for_ui5(self.page, timeout=self.config.ui5_timeout)
        expect(self.tiles.first).to_be_visible(timeout=self.config.ui5_timeout)

    def _container_census(self) -> str:
        """How many containers matched, how many are visible, and any iframe.

        Put in the failure message because the previous one asserted a CAUSE it
        had not checked -- it told the reader to look inside
        `iframe.sapUShellApplicationContainer` whatever had happened. On
        one such row the only iframe on the page was a `display:none` help
        widget and the app was ordinary UI5, so the advice sent debugging down a
        path that did not exist. Counts are observations; they cannot be wrong
        the way a guessed cause can.

        Never raises: this runs while building an error, and a diagnostic that
        throws would replace the real failure with its own.
        """
        try:
            matched = self.page.locator(APP_CONTAINER).count()
            visible = self.page.locator(APP_CONTAINER_VISIBLE).count()
            frames = self.page.locator("iframe.sapUShellApplicationContainer").count()
        except Exception as exc:  # noqa: BLE001 - diagnostics must not mask the failure
            return f"(container census unavailable: {exc!r})"

        census = f"{matched} container(s) matched, {visible} visible"
        if frames:
            census += (
                f"; {frames} of them are iframes, so this app is likely SAP GUI "
                "or Web Dynpro -- assert inside "
                "page.frame_locator('iframe.sapUShellApplicationContainer')"
            )
        elif matched and not visible:
            census += (
                "; every match is hidden, which usually means the shell created "
                "the container but rendered something else (check the screenshot "
                "-- a search results page is the common one)"
            )
        return census

    def wait_for_app_loaded(self) -> None:
        """Wait until a launched app has actually rendered.

        Checks the app container, not just UI5 idleness: the shell itself is idle
        while an app is still resolving its intent.

        The container is the first VISIBLE match, not the first in DOM order --
        see APP_CONTAINER_VISIBLE for the 27 rows that cost.
        """
        wait_for_ui5(self.page, timeout=self.config.ui5_timeout)
        try:
            expect(self.app_container).to_be_visible(timeout=self.config.ui5_timeout)
        except AssertionError as exc:
            raise AssertionError(
                f"No visible app container after navigating to "
                f"{current_hash(self.page)!r}. UI5 state: {ui5_state(self.page)}. "
                f"{self._container_census()}."
            ) from exc

    # ------------------------------------------------------------------- search

    def search(self, term: str) -> Locator:
        """Search the launchpad and return the locator for the result list.

        Falls back to the search intent hash if the shell's search box cannot be
        driven -- the box is hidden on narrow viewports and in some shell
        configurations, whereas `#Action-search` is always available.
        """
        if not self._search_via_box(term):
            quoted = quote(term, safe="")
            self.page.evaluate(
                "h => { window.location.hash = h; }", f"#Action-search&/searchTerm={quoted}"
            )

        wait_for_ui5(self.page, timeout=self.config.ui5_timeout)
        return self.page.locator(
            ".sapUshellSearchResultList, .sapUiSearchResult, "
            '[id*="searchResult" i], .sapUshellSearchTileContainer'
        ).first

    def _search_via_box(self, term: str) -> bool:
        """Type `term` into the shell search box. False if it is not usable."""
        # Every alternative here must be a fillable element. UI5 renders
        # sap.m.Input as a wrapper <div id="X-input"> around the real
        # <input id="X-input-inner">, and `.first` takes DOCUMENT order -- so a
        # selector matching the wrapper always beat the input it contains, and
        # fill() died with "Element is not an <input>". The `-inner` suffix is
        # the same UI5 convention the logon selectors in fiori/login.py use.
        search_input = self.page.locator(
            '#searchFieldInShell-input-inner, input[id*="searchField" i]'
        ).first
        try:
            if not search_input.is_visible():
                toggle = self.page.locator(
                    '#sf, [id$="-searchButton"], #shell-header [aria-label*="Search" i]'
                ).first
                if toggle.count() == 0:
                    return False
                toggle.click()
                search_input.wait_for(state="visible", timeout=10_000)

            search_input.click()
            search_input.fill(term)
            search_input.press("Enter")
            return True
        # PlaywrightError, not PlaywrightTimeout: TimeoutError is a SUBCLASS of
        # Error, so catching the timeout alone let every other Playwright error
        # escape -- and this method's whole contract is "False if the box is not
        # usable", with search() falling back to the #Action-search hash. A
        # non-timeout error (an unfillable element, a detached node) skipped
        # that fallback and aborted the row instead.
        except (PlaywrightError, AssertionError):
            return False

    def open_app_finder(self) -> bool:
        """Open the App Finder. False if it does not come up.

        Readiness is judged on the search box being *visible* and the container
        merely being *attached*. The container reports zero size even once the
        App Finder is working -- waiting for it to be visible times out on a
        page that is in fact perfectly usable, which is how a working App Finder
        first got reported as "unavailable".
        """
        self.page.evaluate("h => { window.location.hash = h; }", APP_FINDER_HASH)
        wait_for_ui5(self.page, timeout=self.config.ui5_timeout)
        try:
            self.page.locator(APP_FINDER_ROOT).first.wait_for(
                state="attached", timeout=self.config.ui5_timeout
            )
            self.page.locator(APP_FINDER_SEARCH).first.wait_for(
                state="visible", timeout=self.config.ui5_timeout
            )
            return True
        except (PlaywrightTimeout, AssertionError):
            return False

    def attempt_open_via_app_finder(self, search_term: str, *names: str,
                                    exclude: frozenset[str] = frozenset()) -> AppOpenAttempt:
        """Find an app in the App Finder and open it.

        This is the path to use on a launchpad whose home page carries no tiles
        and whose shell has no search box -- and it is the most appropriate tool
        for role testing anyway, because the App Finder lists precisely the apps
        the user is authorized for.
        """
        target = next((name for name in names if name), search_term)

        if not self.open_app_finder():
            return AppOpenAttempt(
                outcome=NAV_FAILED,
                target=target,
                hash_after=current_hash(self.page),
                detail="The App Finder (#Shell-appfinder) did not open.",
            )

        search = self.page.locator(APP_FINDER_SEARCH).first
        try:
            search.wait_for(state="visible", timeout=self.config.ui5_timeout)
            search.click()
            search.fill(search_term)
            search.press("Enter")
        except (PlaywrightTimeout, AssertionError) as exc:
            return AppOpenAttempt(
                outcome=NAV_FAILED,
                target=target,
                hash_after=current_hash(self.page),
                detail=f"Could not drive the App Finder search box: {exc}"[:500],
            )

        # Essential: the App Finder shows "No apps to display" *while* it
        # searches. Reading the result before UI5 goes idle reports every app
        # as missing.
        wait_for_ui5(self.page, timeout=self.config.ui5_timeout)

        hit = self._search_hit(*names, search_term, exclude=exclude)
        if hit is None:
            return AppOpenAttempt(
                outcome=APP_NOT_FOUND,
                target=target,
                hash_after=current_hash(self.page),
                detail=(
                    f"App Finder search for {search_term!r} returned no app matching "
                    f"{[n for n in names if n]}. "
                    f"Apps shown: {self.tile_titles()[:20]}"
                ),
            )

        return self._click_and_wait(hit, target)

    def attempt_open_by_search(self, search_term: str, *names: str,
                               exclude: frozenset[str] = frozenset()) -> AppOpenAttempt:
        """Search for an app and open the matching result, without raising.

        `names` are the titles to match a result against, tried in order. The
        input file's app name and its search name can differ -- one row names an
        app "Calculate Work in Process  - - Collective" but searches for
        "Calculate Work in Process - Collective" -- so both are accepted.
        """
        target = next((name for name in names if name), search_term)

        try:
            self.search(search_term)
        # Same reasoning as _search_via_box: this method promises "without
        # raising", so it has to catch the base Error, not just the timeout.
        # With only the timeout caught, a search failure aborted the row and the
        # report showed nothing at all rather than NAV_FAILED.
        except (PlaywrightError, AssertionError, TimeoutError) as exc:
            return AppOpenAttempt(
                outcome=NAV_FAILED,
                target=target,
                hash_after=current_hash(self.page),
                error_texts=self.collect_error_texts(),
                detail=f"Launchpad search for {search_term!r} failed: {exc}"[:1000],
            )

        hit = self._search_hit(*names, search_term, exclude=exclude)
        if hit is None:
            return AppOpenAttempt(
                outcome=APP_NOT_FOUND,
                target=target,
                hash_after=current_hash(self.page),
                detail=(
                    f"Searched for {search_term!r} but no result matched "
                    f"{[n for n in names if n]}. "
                    f"Results on screen: {self._visible_result_titles()[:20]}"
                ),
            )

        return self._click_and_wait(hit, target)

    def _click_and_wait(self, hit: Locator, target: str) -> AppOpenAttempt:
        """Click a result and report whether the app came up."""
        hash_before = current_hash(self.page)
        try:
            tile_text = " ".join(hit.inner_text(timeout=1_000).split()).casefold()
        except (PlaywrightTimeout, AssertionError, PlaywrightError):
            tile_text = ""
        try:
            hit.scroll_into_view_if_needed()
            hit.click()
            new_hash = wait_for_hash_change(
                self.page, hash_before, timeout=self.config.ui5_timeout
            )
            self.wait_for_app_loaded()
        except (AssertionError, PlaywrightTimeout, TimeoutError) as exc:
            return AppOpenAttempt(
                outcome=NAV_FAILED,
                target=target,
                hash_after=current_hash(self.page),
                error_texts=self.collect_error_texts(),
                detail=str(exc)[:1000],
                tile_text=tile_text,
            )

        error_texts = self.collect_error_texts()
        return AppOpenAttempt(
            outcome=OPENED_WITH_ERROR if error_texts else OPENED,
            target=target,
            hash_after=new_hash,
            error_texts=error_texts,
            tile_text=tile_text,
        )

    def _search_hit(self, *names: str, exclude: frozenset[str] = frozenset()) -> Locator | None:
        """First visible search result matching any of `names`.

        `names` is expected most-specific-first (see `cases.search_candidates`),
        and **the name is the outer loop**: every strategy is exhausted on
        "Sales Volume Flexible Analysis" before "Sales Volume" is tried at all.

        That order is the whole precision guarantee, and getting it backwards is
        not a subtle failure. With the strategies outermost, an exact
        accessible-name match on the bare title won at the third strategy before
        the specific candidate ever reached the one that can match a subtitle.
        Measured on 16 rows across three collision groups: every row in a group
        opened the FIRST tile, and the About dialog named it --

            QE25, QGA2, QE06, QE13, QE19  all opened QE03
            F2235, F2270, F2271, F5310    all opened F1250
            QVM2, QVM3, QA33              all opened QVM1

        -- while the apps themselves were perfectly distinguishable. A row that
        opens a sibling app reports that sibling's authorizations under this
        row's app id, which is a wrong answer rather than a missing one.
        """
        page = self.page
        # `.strip()`, not just truthiness. A whitespace-only name is matched by
        # the role strategies against an accessible name that normalises to the
        # same thing -- so a row with a blank app name opened whichever tile
        # happened to be first.
        wanted = [name for name in names if name.strip()]

        # A retry after the identity check found the wrong app: the same results,
        # best match first, skipping every tile already opened. Only rendered text
        # is used, because it is the one thing that tells the tiles apart.
        if exclude:
            # Only the most specific name that matches anything is used. Falling on
            # to the later, looser candidates -- for "Stock - Single Material" the
            # bare "Stock" -- would open siblings the row never named, and the " - "
            # rule (title plus subtitle, the bare title only as a last resort) must
            # keep deciding what counts as the row's tile.
            for name in wanted:
                ranked = self._ranked_results(name)
                if ranked:
                    for _, text, item in ranked:
                        if text not in exclude:
                            return item
                    return None
            return None

        # App Finder results are not links or buttons -- they are AppBox
        # controls with an "option" role -- so role-based matching alone misses
        # them, and the container-plus-text strategies carry the load.
        strategies = (
            lambda name: page.get_by_role("link", name=name, exact=True),
            lambda name: page.get_by_role("button", name=name, exact=True),
            lambda name: page.get_by_role("option", name=name, exact=True),
            lambda name: page.locator(SEARCH_RESULT_ITEM).filter(
                has=page.get_by_text(name, exact=True)
            ),
            lambda name: page.get_by_role("link", name=name),
            lambda name: page.get_by_role("button", name=name),
            lambda name: page.get_by_role("option", name=name),
            lambda name: page.locator(SEARCH_RESULT_ITEM).filter(has_text=name),
        )

        # Scanned once on first use, then reused for every remaining name: the
        # page does not change while this runs, and reading inner_text off 60
        # tiles per candidate would cost more than the search did.
        rendered: list[tuple[Locator, str]] | None = None

        def first_visible(chosen) -> Locator | None:
            for strategy in chosen:
                try:
                    candidate = strategy(name).first
                    if candidate.count() > 0 and candidate.is_visible():
                        return candidate
                except (PlaywrightTimeout, AssertionError):
                    continue
            return None

        for name in wanted:
            # Exact accessible-name matches first. The loose, substring ones come only
            # after the rendered-title comparison below: a substring match takes
            # whichever tile is first in the page, and "My Situations" is a substring
            # of "My Situations - Extended".
            hit = first_visible(strategies[:3])
            if hit is not None:
                return hit
            if rendered is None:
                rendered = self._rendered_results()
            ranked = self._ranked_results(name, rendered)
            # The tile whose whole text is the name beats one that merely has the name
            # as its title and then adds a subtitle -- even when that one comes first.
            for rank, _, item in ranked:
                if rank == 0:
                    return item
            hit = first_visible(strategies[3:4])
            if hit is not None:
                return hit
            for rank, _, item in ranked:
                if rank == 1:
                    return item
            hit = first_visible(strategies[4:])
            if hit is not None:
                return hit

            # Then this name against each result's own RENDERED text. This is
            # what finds a title-plus-subtitle tile, and none of the strategies
            # above can, because a tile renders the two as separate elements:
            #
            #     <div>Where-Used List</div><div>Profit Centers</div>
            #
            # Every strategy above matches on text the browser joins with
            # nothing between -- "Where-Used ListProfit Centers" -- so looking
            # for the name as one string fails on the missing space, while
            # `exact=True` fails because neither element holds the whole name.
            # Measured, not theorised: the App Finder listed "Where-Used List /
            # Profit Centers" in the same error that said no app matched it.
            #
            # inner_text reflects what is *rendered*, so the element boundary
            # comes back as a newline and collapses to a space.
            if rendered is None:
                rendered = self._rendered_results()
            folded = " ".join(name.split()).casefold()
            # Equality before containment, so a tile titled exactly "Stock
            # Single Material" is preferred to one merely containing it.
            for item, text in rendered:
                if text == folded:
                    return item
            for item, text in rendered:
                if folded in text:
                    return item

        return None

    def _ranked_results(self, name: str, rendered=None):
        """(rank, text, item) for every rendered result that fits `name`, best first.

        rank 0  the whole tile text is the name
        rank 1  the tile's title line is the name (a subtitle follows)
        rank 2  the text begins with the name        ("My Situations - Extended")
        rank 3  the name appears somewhere in it
        Ties keep page order, so the choice is stable.
        """
        folded = " ".join(name.split()).casefold()
        if rendered is None:
            rendered = self._rendered_results()
        ranked = []
        for position, (item, text) in enumerate(rendered):
            if text == folded:
                rank = 0
            elif text.startswith(folded + " ") and self._title_line(item) == folded:
                rank = 1
            elif text.startswith(folded):
                rank = 2
            elif folded in text:
                rank = 3
            else:
                continue
            ranked.append((rank, position, text, item))
        ranked.sort(key=lambda entry: (entry[0], entry[1]))
        return [(rank, text, item) for rank, _, text, item in ranked]

    @staticmethod
    def _title_line(item: Locator) -> str:
        """The first rendered line of a result: its title, without the subtitle."""
        try:
            lines = [line.strip() for line in item.inner_text(timeout=1_000).splitlines() if line.strip()]
        except (PlaywrightTimeout, AssertionError, PlaywrightError):
            return ""
        return " ".join(lines[0].split()).casefold() if lines else ""

    def _rendered_results(self) -> list[tuple[Locator, str]]:
        """Every visible search result, with its rendered text, in page order.

        Hidden results are dropped: an App Finder keeps filtered-out tiles in
        the DOM, and matching one would click a tile the user cannot see -- on a
        launchpad that hides what a user is not authorized for, that would
        report access to an app they do not have.

        Where several results are rendered identically -- the App Finder listed
        three "Stock / Single Material" apps for one row -- the first wins,
        because nothing on the page distinguishes them. The `Fiori App ID` check
        is what then reports whether the one opened was the one meant.
        """
        items = self.page.locator(SEARCH_RESULT_ITEM)
        try:
            count = min(items.count(), 60)
        except (PlaywrightTimeout, AssertionError):
            return []

        rendered: list[tuple[Locator, str]] = []
        for index in range(count):
            item = items.nth(index)
            try:
                if not item.is_visible():
                    continue
                text = " ".join(item.inner_text(timeout=1_000).split())
            except (PlaywrightTimeout, AssertionError):
                continue
            if text:
                rendered.append((item, text.casefold()))
        return rendered

    def _visible_result_titles(self) -> list[str]:
        """Titles of the search results on screen, for error messages."""
        titles: list[str] = []
        items = self.page.locator(SEARCH_RESULT_ITEM)
        try:
            count = min(items.count(), 30)
        except PlaywrightTimeout:
            return titles
        for index in range(count):
            try:
                text = items.nth(index).inner_text(timeout=1_000).strip()
            except (PlaywrightTimeout, AssertionError):
                continue
            if text:
                flattened = " / ".join(
                    line.strip() for line in text.splitlines() if line.strip()
                )
                if flattened not in titles:
                    titles.append(flattened)
        return titles

    # ----------------------------------------------------- authorization probe

    def attempt_open(self, tile: str = "", app_hash: str = "") -> AppOpenAttempt:
        """Try to open an app and report what happened, without raising.

        This is the authorization probe: a denial is a *result*, not an error,
        so the caller can compare it against the expected outcome and still go
        on to collect SU53 evidence.
        """
        target = tile or app_hash

        if tile and self.tile(tile).count() == 0:
            return AppOpenAttempt(
                outcome=TILE_MISSING,
                target=target,
                hash_after=current_hash(self.page),
                detail=(
                    "Tile is not on the launchpad for this user. "
                    f"Visible tiles: {self.tile_titles()[:20]}"
                ),
            )

        try:
            if tile:
                new_hash = self.open_tile(tile)
            else:
                new_hash = self.open_app_by_hash(app_hash)
        except (AssertionError, PlaywrightTimeout, TimeoutError) as exc:
            return AppOpenAttempt(
                outcome=NAV_FAILED,
                target=target,
                hash_after=current_hash(self.page),
                error_texts=self.collect_error_texts(),
                detail=str(exc)[:1000],
            )

        error_texts = self.collect_error_texts()
        return AppOpenAttempt(
            outcome=OPENED_WITH_ERROR if error_texts else OPENED,
            target=target,
            hash_after=new_hash,
            error_texts=error_texts,
        )

    def collect_error_texts(self) -> list[str]:
        """Visible text from any error dialog, toast, or error page on screen."""
        texts: list[str] = []
        for selector in ERROR_SURFACES:
            locator = self.page.locator(selector)
            try:
                count = locator.count()
            except PlaywrightTimeout:
                continue
            for index in range(min(count, 5)):
                item = locator.nth(index)
                try:
                    if not item.is_visible():
                        continue
                    text = item.inner_text(timeout=2_000).strip()
                except (PlaywrightTimeout, AssertionError):
                    continue
                if text and text not in texts:
                    texts.append(text)

        if texts:
            return texts

        # Nothing on a known error surface. Some apps render an authorization
        # message as ordinary content, so scan the app body for the phrases --
        # but keep only the matching lines, not the whole page.
        try:
            body = self.app_container.inner_text(timeout=3_000)
        except (PlaywrightTimeout, AssertionError):
            return texts
        for line in body.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if any(phrase in stripped.lower() for phrase in AUTHORIZATION_PHRASES):
                texts.append(stripped)
        return texts[:5]

    # ------------------------------------------------------------------ logout

    def logout(self) -> bool:
        """Sign out through the shell's user menu.

        Returns True if a logged-off state was confirmed. Returns False rather
        than raising: the caller discards the browser context afterwards
        anyway, so a failed logout is a warning, not a lost run.
        """
        # Short per-selector timeouts on purpose. These are lists of candidate
        # selectors for the same control, so most will miss by design -- at 10s
        # each that cost a minute per case. The menu and its items render in
        # well under two seconds once the shell is up.
        if not self._click_first(USER_MENU_BUTTON, timeout=4_000):
            return False
        if not self._click_first(SIGN_OUT_ITEM, timeout=2_000):
            return False

        # Confirmation dialog is release-dependent.
        self._click_first(SIGN_OUT_CONFIRM, timeout=2_000)

        for marker in LOGGED_OFF_MARKERS:
            try:
                self.page.locator(marker).first.wait_for(state="visible", timeout=4_000)
                return True
            except PlaywrightTimeout:
                continue

        # Some systems bounce straight back to the logon page instead of
        # showing a "you have been logged off" page. An absent shell is enough.
        try:
            self.shell_header.wait_for(state="hidden", timeout=10_000)
            return True
        except (PlaywrightTimeout, AssertionError):
            return False

    def _click_first(self, selectors: tuple[str, ...], timeout: float) -> bool:
        """Click the first selector in `selectors` that is visible."""
        for selector in selectors:
            locator = self.page.locator(selector).first
            try:
                locator.wait_for(state="visible", timeout=timeout)
                locator.click()
                return True
            except (PlaywrightTimeout, AssertionError):
                continue
        return False
