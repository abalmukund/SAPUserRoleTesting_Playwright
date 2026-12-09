"""UI5 readiness helpers.

SAP Fiori apps are SAPUI5 single-page apps. `page.wait_for_load_state()` is
almost useless there: the HTTP document finishes loading long before UI5 has
booted, resolved its OData metadata, and rendered the view. Every flaky Fiori
test traces back to acting too early.

This module polls the UI5 runtime inside the page and only returns once it has
reported "idle" several times in a row.
"""

from __future__ import annotations

import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page

# Evaluated in the page. Must be defensive: it runs while UI5 may not exist yet,
# may be mid-boot, or may be navigating (in which case evaluate() itself throws).
_UI5_IDLE_JS = """
() => {
  const sap = window.sap;
  if (!sap || !sap.ui) return { ready: false, reason: 'ui5-not-loaded' };

  let core = null;
  try {
    // sap.ui.getCore() is deprecated in UI5 2.x but still the only sync probe
    // available from the outside, so we use it when present and degrade safely.
    core = typeof sap.ui.getCore === 'function' ? sap.ui.getCore() : null;
  } catch (e) {
    return { ready: false, reason: 'core-unavailable' };
  }

  if (core && typeof core.isInitial === 'function' && core.isInitial()) {
    return { ready: false, reason: 'core-initial' };
  }

  // Pending rerender of any UIArea.
  if (core && typeof core.getUIDirty === 'function' && core.getUIDirty()) {
    return { ready: false, reason: 'ui-dirty' };
  }

  // In-flight jQuery.ajax calls. Covers OData V2 / classic UI5 model requests.
  if (window.jQuery && window.jQuery.active > 0) {
    return { ready: false, reason: 'xhr-pending(' + window.jQuery.active + ')' };
  }

  // Global busy indicator (sap.ui.core.BusyIndicator) is kept in the DOM and
  // hidden, so presence alone is not enough -- check that it is visible.
  const globalBusy = document.getElementById('sapUiBusyIndicator');
  if (globalBusy && globalBusy.offsetParent !== null) {
    return { ready: false, reason: 'global-busy' };
  }

  // Local busy indicators (control-level busy state) and the modal block layer.
  const localBusy = document.querySelector('.sapUiLocalBusyIndicator');
  if (localBusy && localBusy.offsetParent !== null) {
    return { ready: false, reason: 'local-busy' };
  }

  // sap.m.BusyIndicator -- the three bouncing dots. A different control from
  // the two above, and the one the App Finder uses while searching, so without
  // this a search reads as "no apps found" while it is still running.
  const dots = document.querySelector('.sapMBusyIndicator, .sapMBusyDialog');
  if (dots && dots.offsetParent !== null) {
    return { ready: false, reason: 'busy-indicator' };
  }

  return { ready: true, reason: 'idle' };
}
"""


def wait_for_ui5(
    page: Page,
    timeout: float = 60_000,
    settle_checks: int = 3,
    poll_interval: float = 150,
) -> None:
    """Block until the UI5 runtime looks idle, or raise TimeoutError.

    Args:
        page: Playwright page pointed at a UI5 app.
        timeout: Total budget in milliseconds.
        settle_checks: Consecutive idle polls required. UI5 dips in and out of
            idle between a view rendering and its model firing the next request,
            so a single idle reading is not trustworthy.
        poll_interval: Milliseconds between polls.
    """
    deadline = time.monotonic() + timeout / 1000
    consecutive_idle = 0
    last_reason = "never-polled"

    while True:
        try:
            result = page.evaluate(_UI5_IDLE_JS)
        except PlaywrightError:
            # Navigation destroyed the execution context mid-poll. Not an error,
            # just means we are definitely not idle yet.
            result = {"ready": False, "reason": "context-destroyed"}

        last_reason = result.get("reason", "unknown")

        if result.get("ready"):
            consecutive_idle += 1
            if consecutive_idle >= settle_checks:
                return
        else:
            consecutive_idle = 0

        if time.monotonic() > deadline:
            raise TimeoutError(
                f"UI5 did not become idle within {timeout:.0f}ms "
                f"(last state: {last_reason}, url: {page.url})"
            )

        page.wait_for_timeout(poll_interval)


def ui5_state(page: Page) -> dict:
    """One-shot probe of the UI5 idle state. Useful in failure messages."""
    try:
        return page.evaluate(_UI5_IDLE_JS)
    except PlaywrightError as exc:
        return {"ready": False, "reason": f"probe-failed: {exc}"}


def wait_for_hash_change(page: Page, previous_hash: str, timeout: float = 30_000) -> str:
    """Wait until the Fiori shell's URL hash differs from `previous_hash`.

    Fiori navigation is hash-based (`#SalesOrder-manage`), so the URL changes
    without a page load and no Playwright navigation event fires.
    """
    page.wait_for_function(
        "prev => window.location.hash !== prev",
        arg=previous_hash,
        timeout=timeout,
    )
    return current_hash(page)


def current_hash(page: Page) -> str:
    return page.evaluate("() => window.location.hash")
