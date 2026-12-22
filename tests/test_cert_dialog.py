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
