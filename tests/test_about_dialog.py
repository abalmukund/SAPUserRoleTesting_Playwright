"""Offline tests for the About-dialog reader.

The two fixtures below are verbatim captures from the live system -- a native
Fiori app and a classic transaction launched through the shell -- because the
whole point of this module is that those two render *differently*, and a
hand-written fixture would have agreed with whatever I assumed.
"""

from __future__ import annotations

import pytest

from fiori.about_dialog import (
    CONFIRMED,
    MISMATCH,
    UNVERIFIED,
    AboutInfo,
    app_id_candidates,
    id_matches,
    identity_failed,
    identity_state,
    parse_about_text,
)

# Captured from F3697 "Manage Direct Activity Allocation" (UI5).
# Note `ID` carries the Fiori app id and `Technical Component ID` the namespace.
UI5_ABOUT = """About
Application
Title
Manage Direct Activity Allocation
ID
F3697
Version
12.0.4
Component
CO-FIO-CCA-TRA
Technical Component ID
fin.co.directactivityallocation.manage
Framework ID
UI5
Framework Version
1.120.43 (202602250926)
System
Product Version
SAP GLOBAL BATCH TRACE 3.0
ARIBA CLOUD INT S/4HANA 1.0
SAP S/4HANA 2023
ABAP PLATFORM 2023
Environment
Device Type
Combi Device
Theme
Axial_Quartz_Theme
Optimized for Touch Input
No
Touch Input Supported
Yes
User Agent
Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36
"""

# Captured from KSPI "Run Plan Price Calculation - Cost Centers" (GUI).
# There is NO `ID` field at all; the transaction code is the technical id.
GUI_ABOUT = """About
Application
Title
Run Plan Price Calculation - Cost Centers
Component
CO-OM-CCA
Technical Component ID
KSPI
Framework ID
GUI
System
Product Version
SAP S/4HANA 2023
ABAP PLATFORM 2023
Environment
Device Type
Combi Device
Theme
Axial_Quartz_Theme
User Agent
Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36
Close
"""


# ------------------------------------------------------------------ parsing


def test_reads_the_fiori_app_id_from_a_ui5_app():
    fields = parse_about_text(UI5_ABOUT)
    assert fields["id"] == "F3697"
    assert fields["technical component id"] == "fin.co.directactivityallocation.manage"
    assert fields["title"] == "Manage Direct Activity Allocation"
    assert fields["framework id"] == "UI5"


def test_reads_the_transaction_code_from_a_gui_app():
    fields = parse_about_text(GUI_ABOUT)
    assert fields["technical component id"] == "KSPI"
    assert fields["framework id"] == "GUI"
    # The crux: a GUI app has no `ID` row, so anything demanding one would
    # report every classic-transaction row as unverifiable.
    assert "id" not in fields


def test_section_headings_do_not_steal_the_next_fields_value():
    """`Application`, `System` and `Environment` are headings with no value.

    If a heading absorbed the following line, `Application` would come out as
    "Title" and every field after it would shift by one.
    """
    fields = parse_about_text(UI5_ABOUT)
    assert fields["application"] == ""
    assert fields["system"] == ""
    assert fields["environment"] == ""


def test_a_multi_line_value_is_kept_whole():
    """Product Version lists a dozen components under one label."""
    fields = parse_about_text(UI5_ABOUT)
    lines = fields["product version"].splitlines()
    assert "SAP S/4HANA 2023" in lines
    assert "ABAP PLATFORM 2023" in lines
    assert len(lines) == 4


def test_a_value_containing_a_colon_survives():
    """Why pairs are read by line and not split on a separator."""
    fields = parse_about_text(GUI_ABOUT)
    assert fields["user agent"].startswith("Mozilla/5.0 (Windows NT 10.0;")


def test_unknown_text_does_not_invent_fields():
    assert parse_about_text("Some unrelated dialog\nwith no labels at all") == {}


def test_empty_text_is_not_an_error():
    assert parse_about_text("") == {}


# --------------------------------------------------------------- candidates


def test_the_fiori_app_id_is_preferred_over_the_component_namespace():
    """Both are present on a UI5 app; `ID` is the one the input file declares."""
    candidates = app_id_candidates(parse_about_text(UI5_ABOUT))
    assert candidates[0] == "F3697"
    assert "fin.co.directactivityallocation.manage" in candidates


def test_a_gui_app_falls_back_to_the_technical_component_id():
    assert app_id_candidates(parse_about_text(GUI_ABOUT)) == ["KSPI"]


def test_no_candidates_when_the_dialog_named_no_app():
    assert app_id_candidates({"title": "Home", "framework id": "UI5"}) == []


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize(
    "declared, observed",
    [
        ("F3697", "F3697"),
        ("f3697", "F3697"),          # case
        ("KSPI", "KSPI"),
        (" KSPI ", "KSPI"),          # stray whitespace from a spreadsheet cell
        ("KSPI.", "KSPI"),           # trailing punctuation
        ("W0165", "W0165 (Web Dynpro)"),  # id rendered with a suffix
    ],
)
def test_matching_ids_are_accepted(declared, observed):
    assert id_matches(declared, observed)


@pytest.mark.parametrize(
    "declared, observed",
    [
        ("F2680", "F3697"),
        ("", "F3697"),
        ("F3697", ""),
        # The important negative: a prefix is a different app. A substring test
        # would accept this and report confidence it has not earned.
        ("F268", "F2680"),
        ("KSPI", "KSPI2"),
        ("KS", "KSPI"),
    ],
)
def test_non_matching_ids_are_rejected(declared, observed):
    assert not id_matches(declared, observed)


# ----------------------------------------------------------- AboutInfo logic


def _info(text: str, **kwargs) -> AboutInfo:
    fields = parse_about_text(text)
    return AboutInfo(
        dialog_opened=True,
        raw_text=text,
        fields=fields,
        candidates=app_id_candidates(fields),
        **kwargs,
    )


def test_a_ui5_app_confirms_its_declared_f_number():
    about = _info(UI5_ABOUT, manifest_id="fin.co.directactivityallocation.manage")
    assert about.confirms("F3697")
    assert about.matching_reading("F3697") == "F3697"
    assert about.observed_id == "F3697"


def test_a_gui_app_confirms_its_declared_transaction_code():
    about = _info(GUI_ABOUT)
    assert about.confirms("KSPI")
    assert about.observed_id == "KSPI"


def test_a_declared_id_naming_another_app_is_not_confirmed():
    about = _info(UI5_ABOUT)
    assert not about.confirms("F2680")
    assert "MISMATCH" in about.describe("F2680")


def test_every_reading_is_checked_not_just_the_best_one():
    """A row may declare the namespace rather than the F-number.

    The first candidate is F3697, so checking only that would reject a
    perfectly correct declaration.
    """
    about = _info(UI5_ABOUT)
    assert about.confirms("fin.co.directactivityallocation.manage")


def test_the_ui5_api_reading_counts_when_the_dialog_named_nothing():
    about = AboutInfo(dialog_opened=True, manifest_id="fin.co.something.manage")
    assert about.is_readable
    assert about.confirms("fin.co.something.manage")


def test_an_unreadable_dialog_is_never_a_match():
    """The failure mode worth guarding: silence must not read as success."""
    about = AboutInfo(dialog_opened=False)
    assert not about.is_readable
    assert not about.confirms("F3697")
    assert "did not open" in about.describe("F3697")


def test_an_opened_but_silent_dialog_says_so():
    about = _info("About\nApplication\nTitle\nHome\n")
    assert about.dialog_opened
    assert not about.is_readable
    assert "named no app id" in about.describe("F3697")


def test_the_manifest_is_not_in_the_report_twice():
    """`all_readings` de-duplicates, so the message does not repeat itself."""
    about = _info(GUI_ABOUT, manifest_id="KSPI")
    assert about.all_readings == ["KSPI"]


# ----------------------------------- the Fiori_App_ID_executed column decision
#
# `identity_state` drives that column, the `Fiori_App_execution` column and the
# pytest assertion, so these cases are really about what the result sheet is
# allowed to claim. The split that matters is MISMATCH vs UNVERIFIED: the first
# means the wrong app was tested, the second that nobody knows -- and they need
# different people to act.


def test_the_right_app_is_confirmed():
    assert identity_state("F3697", _info(UI5_ABOUT), reached_app=True) == CONFIRMED
    assert identity_state("KSPI", _info(GUI_ABOUT), reached_app=True) == CONFIRMED


def test_a_wrong_app_is_a_mismatch():
    """The case the column exists for: F2680 declared, F3697 opened."""
    assert identity_state("F2680", _info(UI5_ABOUT), reached_app=True) == MISMATCH
    assert identity_failed("F2680", _info(UI5_ABOUT), reached_app=True)


def test_an_unreadable_dialog_is_unverified_not_a_mismatch():
    """The distinction that matters most.

    Marking this Failed would send someone hunting a role problem that does not
    exist -- the app may well have been the right one.
    """
    for about in (
        AboutInfo(dialog_opened=False),
        _info("About\nApplication\nTitle\nHome\n"),
    ):
        assert identity_state("F2680", about, reached_app=True) == UNVERIFIED


def test_an_app_that_never_opened_is_unverified():
    """The open outcome is the finding there, and is asserted separately."""
    assert identity_state("F2680", _info(UI5_ABOUT), reached_app=False) == UNVERIFIED


def test_a_row_with_no_declared_id_is_unverified():
    assert identity_state("", _info(UI5_ABOUT), reached_app=True) == UNVERIFIED


def test_no_about_reading_at_all_is_unverified():
    """FIORI_READ_ABOUT=false leaves `about` as None."""
    assert identity_state("F2680", None, reached_app=True) == UNVERIFIED


def test_the_state_reports_what_is_true_with_no_switch_to_soften_it():
    """FIORI_ASSERT_APP_ID governs the *verdict*, never this reading.

    A mismatch must stay a mismatch here even when the suite is configured only
    to notify: the `Fiori_App_ID_executed` column has to distinguish "wrong
    app" from "could not check", and a switch that collapsed the first into the
    second would destroy exactly that distinction.
    """
    assert identity_state("F2680", _info(UI5_ABOUT), reached_app=True) == MISMATCH
    assert identity_state("F3697", _info(UI5_ABOUT), reached_app=True) == CONFIRMED
