"""Matching and settings for the certificate-box answerer. The desktop part is not testable offline."""

from __future__ import annotations

import pytest

from fiori import cert_dialog as cd


@pytest.mark.parametrize("title,expected", [
    ("about:blank - Google Chrome for Testing", True),
    ("Search - Google Chrome for Testing", True),
    ("Chromium", True),
    ("Inbox - Google Chrome", False),            # a person's own browser is never inspected
    ("Python installation - Visual Studio Code", False),
    ("", False),
])
def test_only_the_automation_browser_is_inspected(title, expected):
    assert cd.is_automation_browser(title) is expected


@pytest.mark.parametrize("value,expected", [(None, "ok"), ("cancel", "cancel"), ("OFF", "off"), ("junk", "ok")])
def test_mode(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv(cd.ENV, raising=False)
    else:
        monkeypatch.setenv(cd.ENV, value)
    assert cd.mode() == expected


def test_off_starts_nothing(monkeypatch):
    assert cd.start("off") is None


def test_the_watcher_leaves_a_log_line_so_an_unattended_run_can_be_diagnosed(tmp_path, monkeypatch):
    monkeypatch.setattr(cd, "LOG_PATH", tmp_path / "Output" / "cert_dialog.log")
    cd.log("answered the certificate box with OK")
    text = (tmp_path / "Output" / "cert_dialog.log").read_text(encoding="utf-8")
    assert "answered the certificate box with OK" in text


@pytest.mark.parametrize("title,image,expected", [
    ("about:blank", "/home/u/ms-playwright/chromium-1/chrome-win/chrome", True),
    ("Whatever", "/opt/google/chrome/chrome", False),
    ("about:blank - Google Chrome for Testing", "", True),
    ("Inbox", "", False),
])
def test_the_browser_is_recognised_by_title_or_location(title, image, expected):
    assert cd.is_playwright_browser(title, image) is expected
