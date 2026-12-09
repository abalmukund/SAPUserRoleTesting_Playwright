"""Self-check for the UI5 readiness helpers.

These run against a stubbed UI5 runtime in a blank page -- no SAP system needed.
Run them once after setup to confirm the install works, and after any change to
fiori/ui5.py.
"""

from __future__ import annotations

import time

import pytest

from fiori.ui5 import current_hash, ui5_state, wait_for_hash_change, wait_for_ui5

# A fake sap.ui.getCore() whose UI stays "dirty" until `window.__goIdle` flips.
STUB_UI5 = """
<!doctype html>
<html><body>
<div id="sapUiBusyIndicator" style="display:none"></div>
<script>
  window.__goIdle = false;
  window.sap = {
    ui: {
      getCore: function () {
        return {
          isInitial: function () { return false; },
          getUIDirty: function () { return !window.__goIdle; }
        };
      }
    }
  };
</script>
</body></html>
"""


def test_reports_not_loaded_on_plain_page(page):
    page.set_content("<html><body>no ui5 here</body></html>")

    state = ui5_state(page)

    assert state["ready"] is False
    assert state["reason"] == "ui5-not-loaded"


def test_waits_until_core_stops_being_dirty(page):
    page.set_content(STUB_UI5)
    page.evaluate("() => { setTimeout(() => { window.__goIdle = true; }, 1200); }")

    started = time.monotonic()
    wait_for_ui5(page, timeout=15_000)
    elapsed = time.monotonic() - started

    assert elapsed >= 1.2, (
        f"returned after {elapsed:.2f}s -- it did not actually wait for UI5 to settle"
    )
    assert ui5_state(page)["ready"] is True


def test_times_out_when_ui5_never_settles(page):
    page.set_content(STUB_UI5)  # __goIdle stays False forever

    with pytest.raises(TimeoutError) as excinfo:
        wait_for_ui5(page, timeout=2_000)

    assert "ui-dirty" in str(excinfo.value), (
        f"timeout message should name the blocking state, got: {excinfo.value}"
    )


def test_visible_busy_indicator_blocks_readiness(page):
    page.set_content(STUB_UI5)
    page.evaluate(
        """() => {
            window.__goIdle = true;
            const busy = document.createElement('div');
            busy.className = 'sapUiLocalBusyIndicator';
            document.body.appendChild(busy);
            setTimeout(() => busy.remove(), 1000);
        }"""
    )

    assert ui5_state(page)["reason"] == "local-busy"
    wait_for_ui5(page, timeout=10_000)
    assert ui5_state(page)["ready"] is True


def test_pending_xhr_blocks_readiness(page):
    page.set_content(STUB_UI5)
    page.evaluate("() => { window.__goIdle = true; window.jQuery = { active: 2 }; }")

    assert ui5_state(page)["reason"] == "xhr-pending(2)"


def test_hash_change_detection(page):
    page.set_content(STUB_UI5)
    before = current_hash(page)
    page.evaluate("() => { setTimeout(() => { window.location.hash = '#SalesOrder-manage'; }, 300); }")

    after = wait_for_hash_change(page, before, timeout=10_000)

    assert after == "#SalesOrder-manage"
    assert after != before
