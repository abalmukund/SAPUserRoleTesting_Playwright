"""Retrying with the next tile when About names a different app."""

from __future__ import annotations

from fiori.launchpad import APP_NOT_FOUND, OPENED, AppOpenAttempt
from fiori.reopen import reopen_until_identity_matches


def attempt(text, outcome=OPENED):
    return AppOpenAttempt(outcome=outcome, target="t", tile_text=text)


class World:
    """Tiles in best-first order; each opens an app with a known id."""

    def __init__(self, tiles):
        self.tiles = tiles            # [(text, app_id)]
        self.opened = None
        self.homes = 0
        self.steps = []

    def open_again(self, exclude):
        for text, app_id in self.tiles:
            if text not in exclude:
                self.opened = app_id
                return attempt(text)
        return attempt("", APP_NOT_FOUND)

    def verify(self):
        return self.opened, "shot-" + self.opened

    def go_home(self):
        self.homes += 1


def run(world, declared, first, **kw):
    world.opened = first[1]
    return reopen_until_identity_matches(
        attempt(first[0]), first[1], "shot-" + first[1],
        mismatched=lambda about: about != declared,
        open_again=world.open_again, verify=world.verify, go_home=world.go_home,
        note=lambda m, **k: world.steps.append(m), **kw)


def test_a_matching_first_tile_is_left_alone():
    w = World([("a", "F1")])
    r = run(w, "F1", ("a", "F1"))
    assert r.matched and r.tried == ["a"] and w.homes == 0


def test_the_next_tile_is_tried_after_a_wrong_one():
    w = World([("my situations - extended", "F4537"), ("my situations", "F4154")])
    r = run(w, "F4154", ("my situations - extended", "F4537"))
    assert r.matched and r.about == "F4154" and r.shot == "shot-F4154"
    assert r.tried == ["my situations - extended", "my situations"] and w.homes == 1


def test_it_gives_up_after_the_limit_and_still_reports_a_mismatch():
    w = World([(f"t{i}", f"F{i}") for i in range(10)])
    r = run(w, "FX", ("t0", "F0"), limit=3)
    assert not r.matched and len(r.tried) == 3 and w.homes == 2


def test_it_stops_when_there_is_nothing_left_to_try():
    w = World([("only", "F9")])
    r = run(w, "F1", ("only", "F9"))
    assert not r.matched and r.about == "F9" and w.homes == 1


def test_an_app_that_never_opened_is_not_retried():
    w = World([("a", "F1")])
    r = reopen_until_identity_matches(
        attempt("a", APP_NOT_FOUND), None, None, mismatched=lambda a: True,
        open_again=w.open_again, verify=w.verify, go_home=w.go_home)
    assert not r.matched and w.homes == 0


def test_an_unreadable_about_is_not_treated_as_a_mismatch():
    w = World([("a", "F1"), ("b", "F2")])
    r = reopen_until_identity_matches(
        attempt("a"), None, None, mismatched=lambda about: about is not None and about != "F2",
        open_again=w.open_again, verify=w.verify, go_home=w.go_home)
    assert r.matched and w.homes == 0


def test_without_a_tile_text_it_cannot_skip_so_it_does_not_loop():
    w = World([("b", "F2")])
    r = run(w, "F1", ("", "F9"))
    assert not r.matched and w.homes == 0
