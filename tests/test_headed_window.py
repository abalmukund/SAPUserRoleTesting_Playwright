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
