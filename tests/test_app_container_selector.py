"""The app container selector must find the RENDERED app, not the first match.

Guards the defect behind every nav_failed row of one large campaign: the
launchpad wraps a launched app in several nested containers, the outermost
carrying the class `hidden`, and asserting on DOM order therefore reported
fully-loaded apps as never having rendered.

The DOM here is copied from
a captured post-open page -- the
declared app F0711 "Manage Customer Line Items", which had reached its own
intent hash `#Customer-manageLineItems` with UI5 reporting ready/idle and was
still recorded as nav_failed.
"""

from __future__ import annotations

from fiori.launchpad import APP_CONTAINER, APP_CONTAINER_VISIBLE

# `.hidden` is a real launchpad class; a bare page has no stylesheet, so the
# rule SAP ships is restated here. Without it the class is inert and the test
# would pass against the OLD code too, proving nothing.
TEST4_DOM = """
<html><head><style>
  .hidden { display: none; }
</style></head><body>
  <div id="application-Customer-manageLineItems"
       class="sapUShellApplicationContainer sapUshellDefaultBackground hidden"
       style="height: 100%; width: 100%;">
    <div id="application-Customer-manageLineItems-content"
         class="sapUiComponentContainer sapUShellApplicationContainer"
         style="width: 100%; height: 100%;">inner, but inside a hidden parent</div>
  </div>
  <div id="application-Customer-manageLineItems-visible"
       class="sapUShellApplicationContainer"
       style="width: 300px; height: 200px;">the app the user can actually see</div>
</body></html>
"""

ALL_HIDDEN_DOM = """
<html><head><style>
  .hidden { display: none; }
</style></head><body>
  <div id="application-Customer-manageLineItems"
       class="sapUShellApplicationContainer hidden">created but never shown</div>
</body></html>
"""


class TestVisibleSelector:
    def test_every_part_is_restricted_to_visible(self):
        """Derived, not hand-written -- the two must not drift apart."""
        parts = [part.strip() for part in APP_CONTAINER_VISIBLE.split(",")]
        assert parts, "selector is empty"
        for part in parts:
            assert part.endswith(":visible"), f"{part!r} is not restricted to visible"
        assert len(parts) == len(APP_CONTAINER.split(",")), (
            "a selector part was dropped or added while deriving the visible form"
        )


class TestAgainstTest4Dom:
    def test_the_first_match_in_dom_order_is_hidden(self, page):
        """The old behaviour, pinned so the regression is unmistakable.

        If this ever starts failing, the launchpad markup changed and the
        comment on APP_CONTAINER_VISIBLE needs revisiting -- it does not mean
        the fix is wrong.
        """
        page.set_content(TEST4_DOM)

        assert not page.locator(APP_CONTAINER).first.is_visible(), (
            "the outer wrapper is supposed to be hidden in this fixture"
        )

    def test_the_visible_selector_finds_the_rendered_app(self, page):
        page.set_content(TEST4_DOM)

        container = page.locator(APP_CONTAINER_VISIBLE).first

        assert container.is_visible()
        assert "actually see" in container.inner_text()

    def test_no_visible_container_still_fails(self, page):
        """A genuine failure must stay a failure.

        The fix widens what counts as loaded; it must not make "nothing
        rendered" pass. With every container hidden there is no visible match.
        """
        page.set_content(ALL_HIDDEN_DOM)

        assert page.locator(APP_CONTAINER).count() > 0, "fixture should match something"
        assert page.locator(APP_CONTAINER_VISIBLE).count() == 0
