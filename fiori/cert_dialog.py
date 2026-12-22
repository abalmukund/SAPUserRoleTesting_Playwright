"""Answer Chromium's "Select a certificate" box during a visible (headed) run.

When the SAP server asks for a client certificate, a visible Chromium opens a
native box listing the certificates in the Windows store and waits for a person.
Headless Chromium never shows it. This watcher presses the default button (OK) or
Escape (Cancel) for you so a headed run does not stall on it.

Know what OK does: it offers YOUR Windows certificate to the SAP server. The
suite still sends each test user's credentials itself, which is what pins the
session to that user, but if the server prefers the certificate you could be
signed in as yourself. Check the user shown in the result before trusting a
headed run; use `cancel`, or headless, if in doubt.

FIORI_CERT_DIALOG = ok (default when headed) | cancel | off.
Windows only; elsewhere it does nothing. Only a window whose title names a
certificate is touched, and only while that window is the foreground window.
"""

from __future__ import annotations

import os
import sys
import threading
import time

ENV = "FIORI_CERT_DIALOG"
ACTIONS = {"ok": 0x0D, "cancel": 0x1B}  # Enter, Escape (virtual-key codes)
TITLE_WORDS = ("select a certificate", "select certificate")


def mode() -> str:
    value = os.environ.get(ENV, "ok").strip().lower()
    return value if value in ("ok", "cancel", "off") else "ok"


def is_certificate_dialog(title: str, class_name: str) -> bool:
    """A browser or dialog window whose title is the certificate picker's."""
    if class_name not in ("Chrome_WidgetWin_1", "#32770"):
        return False
    t = (title or "").lower()
    return any(word in t for word in TITLE_WORDS)


def start(action: str | None = None, interval: float = 0.5) -> threading.Thread | None:
    """Begin watching in a daemon thread. Returns None if there is nothing to do."""
    action = action or mode()
    if sys.platform != "win32" or action == "off":
        return None
    thread = threading.Thread(target=_watch, args=(action, interval), name="cert-dialog", daemon=True)
    thread.start()
    return thread


def _watch(action: str, interval: float) -> None:  # pragma: no cover - needs a desktop
    import ctypes
    from ctypes import wintypes as w

    user32 = ctypes.windll.user32
    last_answered: dict[int, float] = {}
    key = ACTIONS[action]

    def titles() -> list[tuple[int, str, str]]:
        found: list[tuple[int, str, str]] = []

        @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        def visit(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                if n:
                    text = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, text, n + 1)
                    cls = ctypes.create_unicode_buffer(256)
                    user32.GetClassNameW(hwnd, cls, 256)
                    found.append((hwnd, text.value, cls.value))
            return True

        user32.EnumWindows(visit, 0)
        return found

    while True:
        time.sleep(interval)
        for hwnd, title, cls in titles():
            if not is_certificate_dialog(title, cls):
                continue
            if time.time() - last_answered.get(hwnd, 0) < 3:
                continue
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.3)
            if user32.GetForegroundWindow() != hwnd:  # never type into some other window
                continue
            user32.keybd_event(key, 0, 0, 0)
            user32.keybd_event(key, 0, 2, 0)
            last_answered[hwnd] = time.time()
            print(f"\n[cert] answered the certificate box with {action.upper()}", flush=True)
