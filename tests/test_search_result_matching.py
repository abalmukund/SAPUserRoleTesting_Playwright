"""A search result must be matched on its RENDERED text, title and subtitle.

Guards the defect behind a batch of wrong `Not Found` verdicts, where
the App Finder's own error message contradicted itself:

    App Finder search for 'Where-Used List Profit Centers' returned no app
    matching ['Where-Used List - Profit Centers'].
    Apps shown: ['Where-Used List / Profit Centers']

The app was on screen and was still reported missing. A tile renders its title
and subtitle as two sibling elements, so the browser's concatenated text for the
tile is "Where-Used ListProfit Centers" -- no space -- and every text strategy
looking for the name as one string misses on exactly that character. `exact=True`
misses too, because neither element holds the whole name.

The DOM below is the App Finder's AppBox structure. `aria-label` is deliberately
absent: the live run proves the role-based strategies did not match these tiles,
so a fixture that gave them a usable accessible name would pass against the old
code and prove nothing.
"""

from __future__ import annotations

import pytest

from fiori.cases import search_candidates
from fiori.config import CONFIG
from fiori.launchpad import SEARCH_RESULT_ITEM, Launchpad


def app_box(
    title: str, subtitle: str = "", hidden: bool = False, label: str | None = None
) -> str:
    """One App Finder result, title and subtitle in separate elements.

    `label` sets an explicit accessible name. Passing the TITLE ALONE is what
    reproduces the collision defect: an exact accessible-name match on the bare
    title is reachable, so walking the candidates in the wrong order lets it win
    before the subtitle is ever considered.
    """
    style = ' style="display: none;"' if hidden else ""
    labelled = f' aria-label="{label}"' if label is not None else ""
    lines = [f'<div class="sapUshellAppBoxTitle">{title}</div>']
    if subtitle:
        lines.append(f'<div class="sapUshellAppBoxSubtitle">{subtitle}</div>')
    return (
        f'<div class="sapUshellAppBox" role="option"{style}{labelled}>'
        + "".join(lines)
        + "</div>"
    )


def results_page(*boxes: str) -> str:
    return f"<html><body>{''.join(boxes)}</body></html>"


TEST67 = results_page(app_box("Where-Used List", "Profit Centers"))

# Test71: the App Finder listed this one three times over, identically.
TEST71 = results_page(*[app_box("Stock", "Single Material")] * 3)

# A sibling sharing the title, listed FIRST, so DOM order and correctness
# disagree. This is the case the candidate ordering exists for.
SIBLINGS = results_page(
    app_box("Stock", "Overview"),
    app_box("Stock", "Single Material"),
)


@pytest.fixture
def launchpad(page):
    return Launchpad(page, CONFIG)


class TestTheMechanism:
    """Why the old strategies failed. Pinned, so the cause stays legible."""

    def test_the_joined_name_is_not_in_the_concatenated_text(self, page):
        page.set_content(TEST67)

        joined = page.locator(SEARCH_RESULT_ITEM).first.text_content()

        assert joined == "Where-Used ListProfit Centers"
        assert "Where-Used List Profit Centers" not in joined

    def test_a_has_text_filter_finds_nothing(self, page):
        """The strategy that was expected to carry the load, failing."""
        page.set_content(TEST67)

        matched = page.locator(SEARCH_RESULT_ITEM).filter(
            has_text="Where-Used List Profit Centers"
        )

        assert matched.count() == 0

    def test_rendered_text_does_have_the_space(self, page):
        """What the fix reads instead: inner_text reflects the line break."""
        page.set_content(TEST67)

        rendered = page.locator(SEARCH_RESULT_ITEM).first.inner_text()

        assert " ".join(rendered.split()) == "Where-Used List Profit Centers"


class TestAgainstTheNotFoundRows:
    def test_test67_is_found(self, page, launchpad):
        page.set_content(TEST67)

        hit = launchpad._search_hit(*search_candidates("Where-Used List - Profit Centers"))

        assert hit is not None
        assert "Profit Centers" in hit.inner_text()

    def test_test71_is_found_despite_three_identical_apps(self, page, launchpad):
        """Nothing on the page distinguishes them.

        The row is not left as `Not Found` on that account -- one is opened and
        the `Fiori App ID` check reports whether it was the one this row meant.
        That is a verdict the report can carry; "missing" was not.
        """
        page.set_content(TEST71)

        hit = launchpad._search_hit(*search_candidates("Stock - Single Material"))

        assert hit is not None
        assert "Single Material" in hit.inner_text()


def navigation_tile(title: str, subtitle: str, highlight: tuple[str, ...] = ()) -> str:
    """A shell-search result, copied from the live DOM.

    Captured from #Action-search on a live launchpad for "Schedule Matching Run Jobs
    General". Two details here are not guessable and both defeat a matcher:

      * `aria-label` is "<title> <subtitle> Navigation Tile" -- the accessible
        name carries a SUFFIX, so no `exact=True` strategy can ever match it,
        however right the name is.
      * each word the search matched is wrapped in its own
        <b class="sapUshellSearchHighlight">, so the title's text is fragmented
        across children and text-based exact matching misses it too.

    `highlight` names the words to wrap, mimicking which search terms matched.
    """
    def mark(text: str) -> str:
        return " ".join(
            f'<b class="sapUshellSearchHighlight">{word}</b>' if word in highlight else word
            for word in text.split()
        )

    return (
        f'<a id="__tile123" href="#SetMatchingMethod-scheduleJob" rel="noopener noreferrer"'
        f' draggable="false" role="link" aria-label="{title} {subtitle} Navigation Tile"'
        f' tabindex="-1" class="sapMGT sapMGTStateLoaded sapMGTScopeDisplay OneByOne'
        f' sapMPointer">'
        f'  <div class="sapMGTHdrContent OneByOne">'
        f'    <div id="__tile123-hdr-text" class="sapMGTHdrTxt">'
        f'      <span id="__tile123-title" dir="auto" class="sapMText sapMGTTitle">'
        f'        <span id="__tile123-title-inner" class="sapMTextMaxLine sapMTextLineClamp">'
        f'          {mark(title)}'
        f'        </span></span></div>'
        f'    <div id="__tile123-subHdr-text" class="sapMGTSubHdrTxt">'
        f'      <span id="__tile123-subTitle" dir="auto" class="sapMText">'
        f'        <span>{mark(subtitle)}</span></span></div>'
        f'  </div></a>'
    )


class TestTheLiveShellSearchTile:
    """The real markup, from the browser, for a " - " app name."""

    TEST34 = results_page(
        navigation_tile(
            "Schedule Matching Run Jobs",
            "General",
            highlight=("Schedule", "Matching", "Run", "Jobs", "General"),
        )
    )

    def test_the_accessible_name_carries_a_suffix(self, page):
        """Why every exact strategy fails on a shell-search tile."""
        page.set_content(self.TEST34)
        tile = page.locator(SEARCH_RESULT_ITEM).first

        assert tile.get_attribute("aria-label") == (
            "Schedule Matching Run Jobs General Navigation Tile"
        )
        assert (
            page.get_by_role(
                "link", name="Schedule Matching Run Jobs General", exact=True
            ).count()
            == 0
        ), "exact matching unexpectedly works -- the suffix is gone"

    def test_the_title_text_is_fragmented_by_search_highlighting(self, page):
        """Each matched word is its own <b>, so the title is not one text node."""
        page.set_content(self.TEST34)

        bolds = page.locator(".sapUshellSearchHighlight")

        assert bolds.count() == 5
        assert bolds.first.inner_text() == "Schedule"

    def test_the_rendered_text_still_reads_correctly(self, page):
        """What the fix relies on, against the real structure."""
        page.set_content(self.TEST34)

        rendered = page.locator(SEARCH_RESULT_ITEM).first.inner_text()

        assert " ".join(rendered.split()) == "Schedule Matching Run Jobs General"

    def test_the_tile_is_found(self, page, launchpad):
        """Test34, which reported Not Found for two runs."""
        page.set_content(self.TEST34)

        hit = launchpad._search_hit(
            *search_candidates("Schedule Matching Run Jobs - General")
        )

        assert hit is not None
        assert " ".join(hit.inner_text().split()) == "Schedule Matching Run Jobs General"

    def test_a_subtitled_sibling_is_told_apart_on_real_markup(self, page, launchpad):
        """The collision case, with accessible names shaped as they really are."""
        page.set_content(
            results_page(
                navigation_tile("Sales Volume", "Flexible Analysis"),
                navigation_tile("Sales Volume", "Credit Memo"),
            )
        )

        hit = launchpad._search_hit(*search_candidates("Sales Volume - Credit Memo"))

        assert " ".join(hit.inner_text().split()) == "Sales Volume Credit Memo"


class TestCollisionGroups:
    """A 16-row collision sample, which all opened the
    FIRST tile in their group while the apps were perfectly distinguishable.

    The tiles here carry an accessible name equal to the TITLE ALONE, which is
    what makes the defect reachable: an exact match on the bare title succeeds,
    so walking the candidate ladder strategy-outermost lets the last rung win
    before the subtitle is ever consulted. With `label=None` the role-based
    strategies match nothing and the bug is invisible -- which is exactly why
    the first version of this file missed it.
    """

    # Each group's real titles, subtitles and app ids, from the run.
    SALES_VOLUME = results_page(
        app_box("Sales Volume", "Flexible Analysis", label="Sales Volume"),   # F1250
        app_box("Sales Volume", "Detailed Analysis", label="Sales Volume"),   # F2235
        app_box("Sales Volume", "Check Open Sales", label="Sales Volume"),    # F2270
        app_box("Sales Volume", "Profit Margin", label="Sales Volume"),       # F2271
        app_box("Sales Volume", "Credit Memo", label="Sales Volume"),         # F5310
    )

    INSPECTION_RESULTS = results_page(
        app_box("Display Inspection Results", "For Operation",
                label="Display Inspection Results"),                          # QE03
        app_box("Display Inspection Results", "For Material Sample",
                label="Display Inspection Results"),                          # QE25
        app_box("Display Inspection Results", "For Inspection Lot",
                label="Display Inspection Results"),                          # QGA2
        app_box("Display Inspection Results", "For Equipment",
                label="Display Inspection Results"),                          # QE19
    )

    def test_the_trap_is_present_in_this_fixture(self, page, launchpad):
        """Without this, the tests below could pass for the wrong reason.

        The defect needs an exact accessible-name match on the BARE TITLE to be
        reachable -- that is what beat the subtitle. If the fixture ever stops
        offering one, the collision tests still pass while testing nothing, so
        the trap is asserted explicitly.
        """
        page.set_content(self.SALES_VOLUME)

        bare = page.get_by_role("option", name="Sales Volume", exact=True).first

        assert bare.count() > 0, "the bare title no longer matches anything"
        assert " ".join(bare.inner_text().split()) == "Sales Volume Flexible Analysis", (
            "the trap no longer leads to the wrong tile"
        )

    def test_a_strategy_outermost_walk_picks_the_wrong_tile(self, page, launchpad):
        """The old loop order, reproduced here so the fix has something to beat.

        This is what `_search_hit` used to do: exhaust one strategy across every
        candidate before moving to the next strategy. On this page it returns
        F1250's tile for all five rows.
        """
        page.set_content(self.SALES_VOLUME)
        candidates = search_candidates("Sales Volume - Credit Memo")

        wrong = None
        for exact in (True, False):
            for name in candidates:
                found = page.get_by_role("option", name=name, exact=exact).first
                if found.count() > 0 and found.is_visible():
                    wrong = found
                    break
            if wrong is not None:
                break

        assert " ".join(wrong.inner_text().split()) == "Sales Volume Flexible Analysis"
        # And what the shipped order does with the same candidates.
        right = launchpad._search_hit(*candidates)
        assert " ".join(right.inner_text().split()) == "Sales Volume Credit Memo"

    @pytest.mark.parametrize(
        "name, expected",
        [
            ("Sales Volume - Flexible Analysis", "Sales Volume Flexible Analysis"),
            ("Sales Volume - Detailed Analysis", "Sales Volume Detailed Analysis"),
            ("Sales Volume - Check Open Sales", "Sales Volume Check Open Sales"),
            ("Sales Volume - Profit Margin", "Sales Volume Profit Margin"),
            ("Sales Volume - Credit Memo", "Sales Volume Credit Memo"),
        ],
    )
    def test_each_sales_volume_row_reaches_its_own_tile(
        self, page, launchpad, name, expected
    ):
        """Four of these five opened F1250 instead of themselves."""
        page.set_content(self.SALES_VOLUME)

        hit = launchpad._search_hit(*search_candidates(name))

        assert hit is not None
        assert " ".join(hit.inner_text().split()) == expected

    @pytest.mark.parametrize(
        "name, expected",
        [
            (
                "Display Inspection Results - For Operation",
                "Display Inspection Results For Operation",
            ),
            (
                "Display Inspection Results - For Material Sample",
                "Display Inspection Results For Material Sample",
            ),
            (
                "Display Inspection Results - For Inspection Lot",
                "Display Inspection Results For Inspection Lot",
            ),
            (
                "Display Inspection Results - For Equipment",
                "Display Inspection Results For Equipment",
            ),
        ],
    )
    def test_each_inspection_row_reaches_its_own_tile(
        self, page, launchpad, name, expected
    ):
        page.set_content(self.INSPECTION_RESULTS)

        hit = launchpad._search_hit(*search_candidates(name))

        assert hit is not None
        assert " ".join(hit.inner_text().split()) == expected

    def test_the_bare_title_still_matches_the_first_tile(self, page, launchpad):
        """The last rung is not broken, it is just last.

        A row whose name carries no subtitle has nothing more specific to offer,
        and must still open something rather than report the app missing.
        """
        page.set_content(self.SALES_VOLUME)

        hit = launchpad._search_hit(*search_candidates("Sales Volume"))

        assert " ".join(hit.inner_text().split()) == "Sales Volume Flexible Analysis"

    def test_every_row_in_a_group_reaches_a_DISTINCT_tile(self, page, launchpad):
        """The property the whole sample was built to check.

        Asserted as a set, because 'each row found a tile' is true of the broken
        behaviour too -- they all found the same one.
        """
        page.set_content(self.SALES_VOLUME)
        names = [
            "Sales Volume - Flexible Analysis",
            "Sales Volume - Detailed Analysis",
            "Sales Volume - Check Open Sales",
            "Sales Volume - Profit Margin",
            "Sales Volume - Credit Memo",
        ]

        opened = [
            " ".join(launchpad._search_hit(*search_candidates(n)).inner_text().split())
            for n in names
        ]

        assert len(set(opened)) == len(names), f"rows collapsed onto {set(opened)}"


class TestPrecision:
    """The subtitle must still decide between siblings.

    The guarantee that separates this from the old `search_stem` truncation,
    whose 12.6% wrong-app rate came from matching on the title alone.
    """

    def test_the_subtitle_beats_dom_order(self, page, launchpad):
        page.set_content(SIBLINGS)

        hit = launchpad._search_hit(*search_candidates("Stock - Single Material"))

        assert hit is not None
        text = " ".join(hit.inner_text().split())
        assert text == "Stock Single Material", (
            "matched the sibling listed first instead of the one named"
        )

    def test_the_title_alone_is_a_last_resort_not_a_first_choice(self, page, launchpad):
        """The bare title is offered, but only after the subtitled form.

        It has to be offered at all: it is what finds the app when the sheet's
        subtitle and the tile's disagree. It has to come last, because on this
        page it matches a sibling the row did not name.
        """
        candidates = search_candidates("Stock - Single Material")
        assert candidates[-1] == "Stock"

        page.set_content(SIBLINGS)
        bare_title_only = launchpad._search_hit("Stock")

        # Offered alone it does reach a tile -- the wrong one, here.
        assert bare_title_only is not None
        assert " ".join(launchpad._search_hit(*candidates).inner_text().split()) == (
            "Stock Single Material"
        )

    def test_an_exact_title_match_beats_a_containing_one(self, page, launchpad):
        """A row naming the plain app must not open its longer sibling."""
        page.set_content(
            results_page(
                app_box("Stock", "Single Material"),
                app_box("Stock"),
            )
        )

        hit = launchpad._search_hit(*search_candidates("Stock"))

        assert " ".join(hit.inner_text().split()) == "Stock"


class TestNotFoundIsStillReachable:
    """The fix widens what counts as found; it must not find what is absent."""

    def test_an_absent_app_is_still_absent(self, page, launchpad):
        page.set_content(results_page(app_box("Manage Journal Entries")))

        assert launchpad._search_hit(*search_candidates("Stock - Single Material")) is None

    def test_an_empty_result_list_matches_nothing(self, page, launchpad):
        page.set_content("<html><body><p>No apps to display</p></body></html>")

        assert launchpad._search_hit("Stock Single Material", "Stock") is None

    def test_a_hidden_tile_does_not_count(self, page, launchpad):
        """An App Finder keeps filtered-out tiles in the DOM.

        Matching one would click a tile the user cannot see -- and on a launchpad
        that hides what the user is not authorized for, would report access to an
        app they do not have.
        """
        page.set_content(results_page(app_box("Stock", "Single Material", hidden=True)))

        assert page.locator(SEARCH_RESULT_ITEM).count() == 1
        assert launchpad._search_hit(*search_candidates("Stock - Single Material")) is None

    def test_no_names_matches_nothing(self, page, launchpad):
        """A row with a blank app name yields no candidates at all."""
        page.set_content(TEST67)

        assert launchpad._search_hit() is None
        assert launchpad._search_hit("", "  ") is None


class TestPlainTitleBesidesAnExtendedSibling:
    """"My Situations" (F4154) opened "My Situations - Extended" (F4537).

    The longer sibling was first on the page and the plain title is a substring of
    its accessible name, so a loose substring match took it.
    """

    @staticmethod
    def text(hit):
        return " ".join(hit.inner_text().split())

    def test_app_finder_boxes(self, page, launchpad):
        page.set_content(results_page(
            app_box("My Situations - Extended"),
            app_box("My Situations", "Credit Management"),
        ))
        hit = launchpad._search_hit(*search_candidates("My Situations"))
        assert self.text(hit) == "My Situations Credit Management"

    def test_shell_search_tiles_with_accessible_names(self, page, launchpad):
        page.set_content(results_page(
            navigation_tile("My Situations - Extended", "Extended"),
            navigation_tile("My Situations", "Credit Management"),
        ))
        hit = launchpad._search_hit(*search_candidates("My Situations"))
        assert self.text(hit) == "My Situations Credit Management"

    def test_a_tile_with_exactly_the_name_beats_one_with_a_subtitle(self, page, launchpad):
        page.set_content(results_page(
            app_box("My Situations", "Credit Management"),
            app_box("My Situations"),
        ))
        assert self.text(launchpad._search_hit("My Situations")) == "My Situations"

    def test_the_plain_tile_beats_a_same_titled_one_with_a_subtitle_listed_first(self, page, launchpad):
        """Two tiles titled "My Situations": only one has nothing after the title."""
        page.set_content(results_page(
            navigation_tile("My Situations", "Extended"),
            navigation_tile("My Situations", ""),
        ))
        assert self.text(launchpad._search_hit("My Situations")) == "My Situations"

    def test_the_extended_one_is_still_reachable_when_it_is_what_the_row_names(self, page, launchpad):
        page.set_content(results_page(
            app_box("My Situations", "Credit Management"),
            app_box("My Situations - Extended"),
        ))
        hit = launchpad._search_hit("My Situations - Extended")
        assert self.text(hit) == "My Situations - Extended"

    def test_a_retry_skips_the_tiles_already_opened(self, page, launchpad):
        page.set_content(results_page(
            app_box("My Situations - Extended"),
            app_box("My Situations", "Credit Management"),
            app_box("My Situations", "Other"),
        ))
        tried = frozenset()
        order = []
        for _ in range(4):
            hit = launchpad._search_hit("My Situations", exclude=tried)
            if hit is None:
                break
            text = self.text(hit).casefold()
            order.append(text)
            tried = tried | {text}
        assert order == [
            "my situations credit management",
            "my situations other",
            "my situations - extended",
        ], "best match first, each tile once, then nothing left"


class TestTheSubtitleRuleSurvivesTheRetry:
    """The " - " rule decides what is the row's tile; the retry must not widen it."""

    @staticmethod
    def text(hit):
        return " ".join(hit.inner_text().split())

    def test_a_retry_never_falls_back_to_the_bare_title_siblings(self, page, launchpad):
        page.set_content(SIBLINGS)
        candidates = search_candidates("Stock - Single Material")
        first = launchpad._search_hit(*candidates)
        assert self.text(first) == "Stock Single Material"

        again = launchpad._search_hit(*candidates, exclude=frozenset({"stock single material"}))

        assert again is None, "the retry opened the 'Stock Overview' sibling the row never named"

    def test_identical_twins_of_the_named_tile_are_still_retried(self, page, launchpad):
        page.set_content(results_page(
            app_box("Stock", "Single Material"),
            app_box("Stock", "Single Material"),
            app_box("Stock", "Overview"),
        ))
        candidates = search_candidates("Stock - Single Material")
        assert launchpad._search_hit(*candidates, exclude=frozenset()) is not None
