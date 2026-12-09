"""Launchpad navigation tests.

Each test skips itself when the matching .env value is missing, so you can fill
in the config piece by piece instead of all at once.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from fiori.config import CONFIG
from fiori.ui5 import current_hash

pytestmark = pytest.mark.skipif(
    not CONFIG.base_url,
    reason="FIORI_BASE_URL not set -- copy .env.example to .env and fill it in",
)


def test_launchpad_loads(launchpad):
    """The shell comes up, lands on the home hash, and renders tiles."""
    expect(launchpad.shell_header).to_be_visible()

    assert "Shell-home" in current_hash(launchpad.page) or current_hash(launchpad.page) == "", (
        f"Expected to land on the launchpad home, got hash {current_hash(launchpad.page)!r}"
    )

    expect(launchpad.tiles.first).to_be_visible()
    assert launchpad.tiles.count() > 0, "Launchpad loaded but no tiles are assigned to this user"


@pytest.mark.skipif(not CONFIG.tile_title, reason="FIORI_TILE not set")
def test_open_tile_launches_app(launchpad):
    """Clicking a tile navigates away from home and mounts the app."""
    app_hash = launchpad.open_tile(CONFIG.tile_title)

    assert app_hash and "Shell-home" not in app_hash, (
        f"Clicking the tile did not navigate into an app (hash is {app_hash!r})"
    )
    expect(launchpad.app_container).to_be_visible()
    # The shell header stays put while an app runs -- that is how you know you
    # are inside the launchpad and not on a standalone page.
    expect(launchpad.shell_header).to_be_visible()


@pytest.mark.skipif(not CONFIG.app_hash, reason="FIORI_APP_HASH not set")
def test_open_app_by_intent_hash(launchpad):
    """Direct intent navigation reaches the app without touching a tile."""
    resulting_hash = launchpad.open_app_by_hash(CONFIG.app_hash)

    assert CONFIG.app_hash.lstrip("#") in resulting_hash, (
        f"Asked for {CONFIG.app_hash!r} but the shell resolved to {resulting_hash!r}. "
        "An unresolvable intent silently redirects to the home page or an error page."
    )
    expect(launchpad.app_container).to_be_visible()


@pytest.mark.skipif(
    not (CONFIG.tile_title or CONFIG.app_hash),
    reason="needs FIORI_TILE or FIORI_APP_HASH",
)
def test_back_to_home_after_app(launchpad):
    """After launching an app, the shell can return to the home page."""
    if CONFIG.tile_title:
        launchpad.open_tile(CONFIG.tile_title)
    else:
        launchpad.open_app_by_hash(CONFIG.app_hash)

    launchpad.go_home()

    assert "Shell-home" in current_hash(launchpad.page)
    expect(launchpad.tiles.first).to_be_visible()


@pytest.mark.skipif(not CONFIG.search_term, reason="FIORI_SEARCH_TERM not set")
def test_search_returns_results(launchpad):
    """The shell search box returns a non-empty result list."""
    results = launchpad.search(CONFIG.search_term)

    expect(results).to_be_visible()
    assert results.inner_text().strip(), (
        f"Search for {CONFIG.search_term!r} rendered an empty result container"
    )
