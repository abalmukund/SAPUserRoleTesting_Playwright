"""Answer Chromium's "Select a certificate" box during a visible (headed) run.

When the SAP server asks for a client certificate, a visible Chromium shows a box
listing the certificates in the Windows store and waits for a person. Headless
Chromium never shows it. This watcher presses OK (or Cancel) for you so a headed
run does not stall on it.

The box is drawn inside the browser window, not as a window of its own, so it is
found through Windows UI Automation (pywinauto): a "Select a certificate" element
inside a "... Chrome for Testing" window, then its OK / Cancel button is invoked.
Nothing is typed, and no other window is touched.

Know what OK does: it offers YOUR Windows certificate to the SAP server. The
suite still sends each test user's credentials itself, which is what pins the
session to that user, but if the server prefers the certificate you could be
signed in as yourself. Check the user shown in the result before trusting a
headed run; use `cancel`, or headless, if in doubt.

FIORI_CERT_DIALOG = ok (default when headed) | cancel | off.
Windows only, and needs `pip install pywinauto` (in requirements.txt); without
it the watcher says so once and does nothing.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ENV = "FIORI_CERT_DIALOG"
BUTTONS = {"ok": "OK", "cancel": "Cancel"}
DIALOG_TITLE = "Select a certificate"
# Playwright's own browser. A user's everyday Chrome/Edge/VS Code windows are
# never inspected, so the watcher cannot reach into them.
BROWSER_TITLES = ("Chrome for Testing", "Chromium")


def mode() -> str:
    value = os.environ.get(ENV, "ok").strip().lower()
    return value if value in ("ok", "cancel", "off") else "ok"


def is_automation_browser(title: str) -> bool:
    """True for a window title belonging to Playwright's browser."""
    t = title or ""
    return any(name in t for name in BROWSER_TITLES)


LOG_PATH = Path(__file__).resolve().parent.parent / "Output" / "cert_dialog.log"


def log(message: str) -> None:
    """Append to Output/cert_dialog.log (unattended runs show no console)."""
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")
    except OSError:
        pass
    print(f"[cert] {message}", flush=True)


def start(action: str | None = None, interval: float = 0.5) -> threading.Thread | None:
    """Begin watching in a daemon thread. Returns None if there is nothing to do."""
    action = action or mode()
    if sys.platform != "win32" or action == "off":
        return None
    log(f"watcher started (mode={action}, python {sys.version.split()[0]})")
    thread = threading.Thread(target=_watch, args=(action, interval), name="cert-dialog", daemon=True)
    thread.start()
    return thread


def _process_image(pid: int) -> str:  # pragma: no cover - needs Windows
    """Full path of the program behind a process id, or ''."""
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = ctypes.c_ulong(1024)
        buffer = ctypes.create_unicode_buffer(1024)
        ok = kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        return buffer.value if ok else ""
    finally:
        kernel32.CloseHandle(handle)


def is_playwright_browser(title: str, image_path: str) -> bool:
    """Playwright's browser, by title or by where its program lives."""
    return is_automation_browser(title) or "ms-playwright" in (image_path or "").lower()


def _watch(action: str, interval: float) -> None:  # pragma: no cover - needs a desktop
    try:
        from pywinauto import Desktop
    except ImportError:
        log("pywinauto is NOT installed, so the certificate box will not be answered. "
            "Run: pip install -r requirements.txt")
        return

    desktop = Desktop(backend="uia")
    seen: set[str] = set()
    button_name = BUTTONS[action]

    def note(message: str) -> None:   # each distinct message once, not every half second
        if message not in seen:
            seen.add(message)
            log(message)

    while True:
        time.sleep(interval)
        try:
            found = []
            for window in desktop.windows(class_name="Chrome_WidgetWin_1"):
                title = window.window_text()
                if not is_playwright_browser(title, _process_image(window.process_id())):
                    continue
                found.append(title)
                spec = desktop.window(handle=window.handle)
                # "Select a certificate" names both the box and its heading, so more than
                # one element matches: take the first rather than demanding exactly one.
                dialog = spec.child_window(title=DIALOG_TITLE, found_index=0)
                if not dialog.exists(timeout=0):
                    continue
                button = dialog.child_window(title=button_name, control_type="Button", found_index=0)
                if not button.exists(timeout=0):
                    button = spec.child_window(title=button_name, control_type="Button", found_index=0)
                button.invoke()
                log(f"answered the certificate box with {button_name.upper()}")
                time.sleep(1.5)
            note(f"automation browser windows seen: {sorted(set(found))[:5] or 'none'}")
        except Exception as exc:
            note(f"scan error: {type(exc).__name__} {str(exc)[:120]}")
            continue  # a window closed mid-scan, or the tree was not ready: try again
