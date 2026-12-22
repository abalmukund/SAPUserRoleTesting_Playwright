"""Matching and settings for the certificate-box answerer. The desktop part is not testable offline."""

from __future__ import annotations

import pytest

from fiori import cert_dialog as cd


@pytest.mark.parametrize("title,cls,expected", [
    ("Select a certificate", "Chrome_WidgetWin_1", True),
    ("Select a Certificate - Google Chrome for Testing", "Chrome_WidgetWin_1", True),
    ("Select a certificate", "#32770", True),
    ("Untitled - Google Chrome for Testing", "Chrome_WidgetWin_1", False),
    ("Select a certificate", "Notepad", False),   # same words, wrong kind of window
    ("", "Chrome_WidgetWin_1", False),
    ("Certificate Manager - Notes.docx", "OpusApp", False),
])
def test_only_the_certificate_picker_matches(title, cls, expected):
    assert cd.is_certificate_dialog(title, cls) is expected


@pytest.mark.parametrize("value,expected", [(None, "ok"), ("cancel", "cancel"), ("OFF", "off"), ("junk", "ok")])
def test_mode(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv(cd.ENV, raising=False)
    else:
        monkeypatch.setenv(cd.ENV, value)
    assert cd.mode() == expected


def test_off_starts_nothing(monkeypatch):
    assert cd.start("off") is None
