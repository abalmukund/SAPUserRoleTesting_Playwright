"""Automatic SAP-vs-local clock offset. No network: the info document is supplied."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from fiori import system_clock as sc


def doc(tzone, dayst=""):
    return f"<RFCSI><RFCTZONE>{tzone}</RFCTZONE><RFCDAYST>{dayst}</RFCDAYST></RFCSI>"


class TestParse:
    def test_utc_system(self):
        assert sc.parse_info(doc(0)) == 0

    def test_seconds_west_become_minutes_east(self):
        assert sc.parse_info(doc(18000)) == -300      # UTC-5
        assert sc.parse_info(doc(-3600)) == 60        # UTC+1

    def test_daylight_saving_adds_an_hour(self):
        assert sc.parse_info(doc(-3600, "X")) == 120
        assert sc.parse_info(doc(18000, "X")) == -240

    def test_a_document_without_the_zone_is_unknown(self):
        assert sc.parse_info("<RFCSI></RFCSI>") is None
        assert sc.parse_info("<html>login</html>") is None


class TestLocal:
    def test_follows_the_machines_current_offset(self):
        plus_two = datetime(2026, 7, 1, 12, tzinfo=timezone(timedelta(hours=2)))
        assert sc.local_utc_offset_minutes(plus_two) == 120
        assert sc.local_utc_offset_minutes(datetime(2026, 1, 1, tzinfo=timezone.utc)) == 0


class FakeResponse:
    def __init__(self, body): self.body = body.encode()
    def read(self, n=-1): return self.body
    def __enter__(self): return self
    def __exit__(self, *a): return False


class TestDetect:
    def test_system_minus_local(self, monkeypatch):
        monkeypatch.setattr(sc.urllib.request, "urlopen", lambda *a, **k: FakeResponse(doc(0)))
        local_plus_one = datetime(2026, 12, 22, tzinfo=timezone(timedelta(hours=1)))
        # SAP on UTC, this machine on UTC+1 -> SAP is 60 minutes behind
        assert sc.detect("https://sap.example.net:8011/sap/bc/x", now=local_plus_one) == -60

    def test_an_unreachable_info_service_is_unknown(self, monkeypatch):
        def boom(*a, **k): raise OSError("no route")
        monkeypatch.setattr(sc.urllib.request, "urlopen", boom)
        assert sc.detect("https://sap.example.net:8011/", now=datetime.now().astimezone()) is None

    def test_a_non_http_url_is_unknown_and_makes_no_request(self, monkeypatch):
        monkeypatch.setattr(sc.urllib.request, "urlopen", lambda *a, **k: pytest.fail("requested"))
        assert sc.detect("about:blank") is None


class Cfg:
    def __init__(self, auto, explicit=0):
        self.system_tz_auto, self.system_tz_offset_minutes = auto, explicit


class TestEffective:
    @pytest.fixture(autouse=True)
    def clean(self):
        sc._cache.clear(); sc._noted.clear()

    def test_auto_uses_the_detected_value(self, monkeypatch):
        monkeypatch.setattr(sc, "detect", lambda url, *a, **k: -60)
        assert sc.effective_offset(Cfg(True), "https://sap.example.net/") == -60

    def test_auto_falls_back_to_zero_and_says_so(self, monkeypatch, capsys):
        monkeypatch.setattr(sc, "detect", lambda url, *a, **k: None)
        assert sc.effective_offset(Cfg(True), "https://sap.example.net/") == 0
        assert "Could not read" in capsys.readouterr().out

    def test_an_explicit_number_wins(self, monkeypatch):
        monkeypatch.setattr(sc, "detect", lambda url, *a, **k: -60)
        assert sc.effective_offset(Cfg(False, 30), "https://sap.example.net/") == 30

    def test_an_explicit_number_that_disagrees_is_called_out_once(self, monkeypatch, capsys):
        monkeypatch.setattr(sc, "detect", lambda url, *a, **k: -60)
        for _ in range(3):
            sc.effective_offset(Cfg(False, 0), "https://sap.example.net/")
        assert capsys.readouterr().out.count("[clock]") == 1

    def test_an_explicit_number_that_agrees_is_silent(self, monkeypatch, capsys):
        monkeypatch.setattr(sc, "detect", lambda url, *a, **k: -60)
        sc.effective_offset(Cfg(False, -60), "https://sap.example.net/")
        assert capsys.readouterr().out == ""


class TestConfig:
    @pytest.mark.parametrize("value,auto,number", [
        (None, True, 0), ("", True, 0), ("auto", True, 0), ("AUTO", True, 0),
        ("-60", False, -60), ("0", False, 0), ("120", False, 120),
    ])
    def test_the_setting(self, monkeypatch, value, auto, number):
        from fiori.config import FioriConfig
        if value is None:
            monkeypatch.delenv("FIORI_SYSTEM_TZ_OFFSET_MINUTES", raising=False)
        else:
            monkeypatch.setenv("FIORI_SYSTEM_TZ_OFFSET_MINUTES", value)
        cfg = FioriConfig()
        assert (cfg.system_tz_auto, cfg.system_tz_offset_minutes) == (auto, number)
