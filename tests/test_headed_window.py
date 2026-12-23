"""A visible run opens incognito and maximised; a headless run keeps its fixed size."""

from __future__ import annotations

import pytest

from fiori import sessions


def test_headless_is_incognito_with_a_fixed_viewport(monkeypatch):
    monkeypatch.delenv(sessions.MAXIMIZED_ENV, raising=False)
    assert sessions.launch_args() == ["--incognito"]
    assert sessions.viewport_options() == {"viewport": sessions.VIEWPORT}


def test_headed_is_incognito_and_maximised_with_the_real_window_size(monkeypatch):
    monkeypatch.setenv(sessions.MAXIMIZED_ENV, "1")
    assert sessions.launch_args() == ["--incognito", "--start-maximized"]
    assert sessions.viewport_options() == {"no_viewport": True}


@pytest.mark.parametrize("value", ["", "0", "true"])
def test_only_an_explicit_one_turns_it_on(monkeypatch, value):
    monkeypatch.setenv(sessions.MAXIMIZED_ENV, value)
    assert sessions.maximized() is False


class _FakeContext:
    def __init__(self):
        self.pages = ["blank-tab"]
        self.created = 0
        self.handlers = {}

    def new_page(self):
        self.created += 1
        return f"new-{self.created}"

    def on(self, event, handler):
        self.handlers[event] = handler


class _FakeBrowserType:
    def __init__(self):
        self.calls = []
        self.context = _FakeContext()

    def launch_persistent_context(self, profile, **kwargs):
        self.calls.append((profile, kwargs))
        return self.context


class _FakeBrowser:
    def __init__(self):
        self.browser_type = _FakeBrowserType()
        self.new_context_calls = []

    def new_context(self, **kwargs):
        self.new_context_calls.append(kwargs)
        return "plain-context"


def _config():
    return type("C", (), {"ignore_https_errors": True})()


def test_a_headless_run_still_uses_a_plain_context(monkeypatch):
    monkeypatch.delenv(sessions.MAXIMIZED_ENV, raising=False)
    browser = _FakeBrowser()
    assert sessions._new_context(browser, _config()) == "plain-context"
    assert browser.browser_type.calls == []


def test_a_headed_run_gets_a_real_incognito_window_with_no_stray_tab(monkeypatch):
    monkeypatch.setenv(sessions.MAXIMIZED_ENV, "1")
    browser = _FakeBrowser()

    context = sessions._new_context(browser, _config(), user="U", password="p", origin="https://sap.example.net")

    (profile, kwargs), = browser.browser_type.calls
    assert kwargs["headless"] is False and "--incognito" in kwargs["args"] and "--start-maximized" in kwargs["args"]
    assert kwargs["no_viewport"] is True and "viewport" not in kwargs
    assert kwargs["http_credentials"] == {"username": "U", "password": "p", "origin": "https://sap.example.net"}
    assert context.new_page() == "blank-tab"   # the tab it opened with, not a second one
    assert context.new_page() == "new-1"        # later pages are real new pages
    assert browser.new_context_calls == []
    browser.browser_type.context.handlers["close"]()   # leave nothing behind


def test_the_throwaway_profile_is_deleted_when_the_context_closes(monkeypatch):
    monkeypatch.setenv(sessions.MAXIMIZED_ENV, "1")
    browser = _FakeBrowser()
    sessions._new_context(browser, _config())
    profile = browser.browser_type.calls[0][0]
    import os
    assert os.path.isdir(profile)
    browser.browser_type.context.handlers["close"]()
    for _ in range(40):
        if not os.path.exists(profile):
            break
        sessions.time.sleep(0.05)
    assert not os.path.exists(profile)


def test_a_profile_left_by_a_crashed_run_is_swept(tmp_path, monkeypatch):
    import os, time
    monkeypatch.setattr(sessions.tempfile, "tempdir", str(tmp_path))
    old = tmp_path / (sessions.PROFILE_PREFIX + "old"); old.mkdir()
    fresh = tmp_path / (sessions.PROFILE_PREFIX + "fresh"); fresh.mkdir()
    other = tmp_path / "somebody-elses-folder"; other.mkdir()
    long_ago = time.time() - 7200
    os.utime(old, (long_ago, long_ago))
    sessions._sweep_old_profiles()
    assert not old.exists() and fresh.exists() and other.exists()
