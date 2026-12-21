"""Clearing a modal that blocks the route to the About dialog.

Rule 4 (17/12) says an app that opened must have its App ID checked, and
reports `Failed` when it cannot be. A pop-up over the shell is a known cause:
About is reached through the user-actions menu, and a modal swallows that click.
Without dismissal the row fails for an obstruction one Escape would have cleared.

What these pin is the behaviour that makes that safe to do -- it closes dialogs,
it stops when there are none, and it never raises.
"""

from __future__ import annotations

from fiori.about_dialog import BLOCKING_DIALOG, dismiss_blocking_dialog

DIALOG_WITH_OK = """
<html><body>
  <div class="sapMDialog" style="width:300px;height:120px;">
    <span>Enter an inbound delivery or a supplier</span>
    <button onclick="document.querySelector('.sapMDialog').remove()">OK</button>
  </div>
</body></html>
"""

# No OK/Close/Cancel button, so Escape is the only way out. A keydown handler
# stands in for the UI5 behaviour of closing on Escape.
DIALOG_ESCAPE_ONLY = """
<html><body>
  <div class="sapMMessageBox" style="width:300px;height:120px;">
    <span>No entries found</span>
  </div>
  <script>
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') {
        var box = document.querySelector('.sapMMessageBox');
        if (box) { box.remove(); }
      }
    });
  </script>
</body></html>
"""

NO_DIALOG = """
<html><body><div id="shell-header">just the shell</div></body></html>
"""

# UI5 leaves closed dialogs in the DOM rather than removing them, which is why
# BLOCKING_DIALOG is restricted to visible ones.
HIDDEN_LEFTOVER = """
<html><body>
  <div class="sapMDialog" style="display:none;">a dialog that already closed</div>
</body></html>
"""


def test_a_dialog_with_a_button_is_closed(page):
    page.set_content(DIALOG_WITH_OK)

    dismissed = dismiss_blocking_dialog(page)

    assert len(dismissed) == 1
    assert "inbound delivery" in dismissed[0]
    assert page.locator(BLOCKING_DIALOG).count() == 0


def test_a_dialog_with_no_button_is_closed_with_escape(page):
    page.set_content(DIALOG_ESCAPE_ONLY)

    dismissed = dismiss_blocking_dialog(page)

    assert len(dismissed) == 1
    assert "No entries found" in dismissed[0]
    assert page.locator(BLOCKING_DIALOG).count() == 0


def test_nothing_to_dismiss_is_not_an_error(page):
    """The common case -- it must cost nothing and report nothing."""
    page.set_content(NO_DIALOG)

    assert dismiss_blocking_dialog(page) == []


def test_a_hidden_leftover_dialog_is_ignored(page):
    """A closed dialog still in the DOM is not blocking anything.

    Treating it as blocking would send an Escape on every single row, and the
    shell interprets a stray Escape in ways this suite should not rely on.
    """
    page.set_content(HIDDEN_LEFTOVER)

    assert dismiss_blocking_dialog(page) == []


def test_a_dialog_that_will_not_close_gives_up(page):
    """It must bound its attempts rather than loop on an immovable modal.

    The row then reports Failed with a screenshot, which is the specified
    behaviour -- but it has to get there instead of hanging.
    """
    page.set_content(
        """
        <html><body>
          <div class="sapMDialog" style="width:300px;height:120px;">
            <span>cannot be dismissed</span>
          </div>
        </body></html>
        """
    )

    dismissed = dismiss_blocking_dialog(page, attempts=3)

    assert len(dismissed) == 3, "should try exactly the number of attempts asked for"
    assert page.locator(BLOCKING_DIALOG).count() == 1
