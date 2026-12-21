"""The Gateway log must be selected for ONE user, server-side.

Two things are covered here:

  * `WebGui.fill_dynpro_field`, against the real markup of
    /IWFND/ERROR_LOG's selection popup -- where the caption lives in an
    `lsdata` JSON attribute and no label-based strategy can reach the input.
  * `apply_selection` and `is_attributable`, which decide whether a verdict was
    earned or whether the column has to say `Not Executed`.

Why it matters beyond correctness: the screenshot is published to a shared drive
as the evidence for one row. An unfiltered capture is a wall of other users'
entries, and nobody reading it can tell which line belongs to the row it was
taken for.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from fiori import gateway_log
from fiori.gateway_log import (
    FIELD_DATE_FROM,
    FIELD_DATE_TO,
    FIELD_TIME_FROM,
    FIELD_TIME_TO,
    FIELD_USER,
    GatewayLogResult,
    apply_selection,
)
from fiori.webgui import WebGuiError

WINDOW_START = datetime(2026, 12, 18, 12, 8, 22)
WINDOW_END = datetime(2026, 12, 18, 12, 9, 30)


@pytest.fixture
def webgui_on_page(page):
    """A WebGui driving the test page directly.

    `frame()` falls back to the main frame when no Web GUI iframe is present,
    which is what a `set_content` page is -- so the Dynpro field lookup can be
    exercised against real markup without a live SAP system.
    """
    from fiori.config import CONFIG
    from fiori.webgui import WebGui

    return WebGui(page, CONFIG)


# --------------------------------------------------------------- the real DOM

# Captured from a live Re-Select screen, via scripts/probe_gateway_reselect.py.
# The label and the input are separate elements; the caption "User Name" appears
# ONLY inside lsdata, which is the whole reason fill_field could not find it.
SELECTION_POPUP = """
<html><body>
  <span id="M1:46:::4:5-r" class="lsDynproTextField--root">
    <label ct="DTF" lsdata='{"0":"M1:46:::4:5","1":"User Name","7":false,
        "15":{"SID":"wnd[1]/usr/lblUSER_TEXT","Type":"GuiLabel"}}'></label>
  </span>
  <input type="text" id="M1:46:::4:31" name="InputField" value=""
     lsdata='{"0":"M1:46:::4:31","15":{"SID":"wnd[1]/usr/ctxtIP_USER","Type":"GuiCTextField"}}'>
  <input type="text" id="M1:46:::2:13" name="InputField" value="21.12.2026" title="System Date"
     lsdata='{"0":"M1:46:::2:13","15":{"SID":"wnd[1]/usr/ctxtIP_FDAT","Type":"GuiCTextField"}}'>
  <input type="text" id="M1:46:::2:37" name="InputField" value="21.12.2026" title="System Date"
     lsdata='{"0":"M1:46:::2:37","15":{"SID":"wnd[1]/usr/ctxtIP_TDAT","Type":"GuiCTextField"}}'>
  <input type="text" id="M1:46:::5:31" name="InputField" value=""
     lsdata='{"0":"M1:46:::5:31","15":{"SID":"wnd[1]/usr/ctxtIP_SPACE","Type":"GuiCTextField"}}'>
</body></html>
"""


class TestFillDynproField:
    """Against the markup the live popup actually renders."""

    def test_the_caption_is_not_in_any_text_node(self, page):
        """Pinned: this is why label-based lookup fails, not a guess."""
        page.set_content(SELECTION_POPUP)

        assert page.get_by_label("User Name").count() == 0
        assert page.get_by_title("User Name").count() == 0
        # The caption exists -- in an attribute.
        assert "User Name" in page.content()

    def test_the_input_is_found_by_its_abap_name(self, webgui_on_page):
        webgui_on_page.page.set_content(SELECTION_POPUP)

        webgui_on_page.fill_dynpro_field(FIELD_USER, "TESTUSER9")

        assert (
            webgui_on_page.page.locator("#M1\\:46\\:\\:\\:4\\:31").input_value()
            == "TESTUSER9"
        )

    def test_a_prefix_is_not_enough_to_confuse_it(self, webgui_on_page):
        """IP_SPACE must not be reached by asking for IP_S... or vice versa.

        The match is a substring of the SID, so a field whose name is a prefix
        of another's would be a real hazard. IP_USER and IP_SPACE share no
        prefix, but IP_FDAT and IP_TDAT differ by one character and both exist.
        """
        page = webgui_on_page.page
        page.set_content(SELECTION_POPUP)

        webgui_on_page.fill_dynpro_field(FIELD_DATE_FROM, "18.12.2026")
        webgui_on_page.fill_dynpro_field(FIELD_DATE_TO, "19.12.2026")

        assert page.locator("#M1\\:46\\:\\:\\:2\\:13").input_value() == "18.12.2026"
        assert page.locator("#M1\\:46\\:\\:\\:2\\:37").input_value() == "19.12.2026"

    def test_an_absent_field_raises_rather_than_filling_the_wrong_one(
        self, webgui_on_page
    ):
        """The failure that must never be silent.

        Filling a neighbouring field would submit a selection for the wrong
        criteria and the grid would look perfectly normal.
        """
        webgui_on_page.page.set_content(SELECTION_POPUP)

        with pytest.raises(WebGuiError, match="IP_NOSUCH"):
            webgui_on_page.fill_dynpro_field("IP_NOSUCH", "x")

        assert webgui_on_page.page.locator("#M1\\:46\\:\\:\\:4\\:31").input_value() == ""


# ------------------------------------------------------------ apply_selection


class FakeFrame:
    def __init__(self, visible_texts):
        self.visible_texts = set(visible_texts)
        self.clicked: list[str] = []

    def get_by_text(self, text, exact=True):
        frame = self

        class _Locator:
            @property
            def first(self):
                return self

            def count(self):
                return 1 if text in frame.visible_texts else 0

            def is_visible(self):
                return text in frame.visible_texts

            def click(self):
                frame.clicked.append(text)

        return _Locator()


class FakeWebGui:
    """Only what apply_selection touches."""

    def __init__(self, visible_texts=("Re-Select", "Continue"), missing_fields=()):
        self._frame = FakeFrame(visible_texts)
        self.missing_fields = set(missing_fields)
        self.filled: dict[str, str] = {}
        self.screens_waited = 0

    def frame(self):
        return self._frame

    def wait_for_screen(self, timeout=None):
        self.screens_waited += 1

    def title_text(self):
        return "SAP Gateway: Error Log"

    def fill_dynpro_field(self, sid_name, value, timeout=0):
        if sid_name in self.missing_fields:
            raise WebGuiError(f"No Dynpro field named {sid_name!r}")
        self.filled[sid_name] = value

    @property
    def clicked(self):
        return self._frame.clicked


class TestApplySelection:
    def test_the_user_and_the_window_are_submitted(self):
        webgui = FakeWebGui()
        result = GatewayLogResult()

        applied = apply_selection(
            webgui, "TESTUSER9", WINDOW_START, WINDOW_END, result
        )

        assert applied is True
        assert result.selection_applied is True
        assert webgui.filled == {
            FIELD_USER: "TESTUSER9",
            FIELD_DATE_FROM: "18.12.2026",
            FIELD_TIME_FROM: "12:08:22",
            FIELD_DATE_TO: "18.12.2026",
            FIELD_TIME_TO: "12:09:30",
        }
        assert webgui.clicked == ["Re-Select", "Continue"]

    def test_the_window_is_used_as_given_not_reconverted(self):
        """The timezone trap.

        `TimeWindow.padded` has already shifted the window into SAP system time
        before this runs. Converting again here would move it by another hour --
        the defect that produced 0 auth failures across 11,472 rows while the
        denials were really there.
        """
        webgui = FakeWebGui()

        apply_selection(webgui, "U", WINDOW_START, WINDOW_END, GatewayLogResult())

        assert webgui.filled[FIELD_TIME_FROM] == WINDOW_START.strftime("%H:%M:%S")
        assert webgui.filled[FIELD_DATE_FROM] == WINDOW_START.strftime("%d.%m.%Y")

    def test_a_window_spanning_midnight_keeps_both_dates(self):
        webgui = FakeWebGui()

        apply_selection(
            webgui,
            "U",
            datetime(2026, 12, 18, 23, 59, 30),
            datetime(2026, 12, 19, 0, 1, 0),
            GatewayLogResult(),
        )

        assert webgui.filled[FIELD_DATE_FROM] == "18.12.2026"
        assert webgui.filled[FIELD_DATE_TO] == "19.12.2026"

    def test_no_reselect_control_falls_back_rather_than_failing(self):
        """Another release may not have the button; the row still reports."""
        webgui = FakeWebGui(visible_texts=())
        result = GatewayLogResult()

        applied = apply_selection(webgui, "U", WINDOW_START, WINDOW_END, result)

        assert applied is False
        assert result.selection_applied is False
        assert webgui.filled == {}
        assert any("Re-Select" in w for w in result.warnings)

    def test_a_missing_user_field_cancels_instead_of_submitting(self):
        """The dangerous case.

        A popup without IP_USER is not the screen expected. Submitting it would
        select by whatever else got filled -- a window with no user -- and the
        grid would look like a clean per-user result while holding everybody.
        """
        webgui = FakeWebGui(
            visible_texts=("Re-Select", "Continue", "Cancel"),
            missing_fields=(FIELD_USER,),
        )
        result = GatewayLogResult()

        applied = apply_selection(webgui, "U", WINDOW_START, WINDOW_END, result)

        assert applied is False
        assert "Cancel" in webgui.clicked
        assert "Continue" not in webgui.clicked
        assert any(FIELD_USER in w for w in result.warnings)

    def test_a_missing_date_field_still_submits_the_user(self):
        """Partial is better than nothing: the window is applied in Python too."""
        webgui = FakeWebGui(missing_fields=(FIELD_TIME_TO,))
        result = GatewayLogResult()

        applied = apply_selection(webgui, "TESTUSER9", WINDOW_START, WINDOW_END, result)

        assert applied is True
        assert result.selection_values[FIELD_USER] == "TESTUSER9"
        assert FIELD_TIME_TO not in result.selection_values
        assert any(FIELD_TIME_TO in w for w in result.warnings)

    def test_nothing_to_submit_with_is_not_reported_as_applied(self):
        webgui = FakeWebGui(visible_texts=("Re-Select",))
        result = GatewayLogResult()

        applied = apply_selection(webgui, "U", WINDOW_START, WINDOW_END, result)

        assert applied is False
        assert result.selection_applied is False
        assert any("submit" in w for w in result.warnings)


# ----------------------------------------------------------- is_attributable


def readable(**kwargs) -> GatewayLogResult:
    base = {"transaction_opened": True, "user_filter_applied": True}
    return GatewayLogResult(**{**base, **kwargs})


class TestIsAttributable:
    def test_a_server_side_selection_needs_no_page_coverage(self):
        """The 11-row fix.

        With the server asked for this user and window, an empty grid is a real
        'no Gateway errors'. There is nothing for an entry to hide behind.
        """
        result = readable(selection_applied=True, page_covers_window=False)

        assert result.has_entries_in_window is False
        assert result.is_attributable is True

    def test_the_client_side_path_is_still_guarded(self):
        """Without a server-side selection the old condition must still hold."""
        result = readable(selection_applied=False, page_covers_window=False)

        assert result.is_attributable is False

    def test_finding_entries_is_conclusive_either_way(self):
        for applied in (True, False):
            result = readable(
                selection_applied=applied,
                page_covers_window=False,
                timestamps_in_window=[WINDOW_START],
            )
            assert result.is_attributable is True, f"selection_applied={applied}"

    def test_an_unopened_transaction_is_never_attributable(self):
        result = GatewayLogResult(transaction_opened=False, selection_applied=True)

        assert result.is_attributable is False

    def test_an_unreadable_grid_is_never_attributable(self):
        """selection_applied must not override a grid that could not be read."""
        result = GatewayLogResult(
            transaction_opened=True, user_filter_applied=False, selection_applied=True
        )

        assert result.is_attributable is False

    def test_the_evidence_dict_records_how_it_was_filtered(self):
        """Whoever reads the evidence has to be able to tell the paths apart."""
        payload = readable(
            selection_applied=True, selection_values={FIELD_USER: "TESTUSER9"}
        ).to_dict()

        assert payload["selection_applied"] is True
        assert payload["selection_values"] == {FIELD_USER: "TESTUSER9"}


def test_the_field_names_are_the_ones_the_probe_found():
    """Guards a typo in a constant that would silently select nothing."""
    assert (
        gateway_log.FIELD_USER,
        gateway_log.FIELD_DATE_FROM,
        gateway_log.FIELD_DATE_TO,
        gateway_log.FIELD_TIME_FROM,
        gateway_log.FIELD_TIME_TO,
    ) == ("IP_USER", "IP_FDAT", "IP_TDAT", "IP_FTIM", "IP_TTIM")
