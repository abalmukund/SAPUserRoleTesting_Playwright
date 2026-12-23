"""When the app that opened is not the one the row names, try the next tile.

Several tiles can share a title ("My Situations" and "My Situations - Extended"
are both found by the name "My Situations"), and nothing on the page says which
one is the row's `Fiori App ID`. The About dialog does, once an app is open. So a
positive mismatch is not the end of the row: go back, skip the tile already
tried, and open the next best match, up to a small limit.

Only a *positive* mismatch triggers it -- About naming a different app. An
unreadable About, or an app that did not open at all, is left alone, so this can
never turn a missing app into a found one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

DEFAULT_LIMIT = 4


@dataclass
class Reopened:
    attempt: object
    about: object
    shot: object
    tried: list[str] = field(default_factory=list)   # rendered text of every tile opened
    matched: bool = False


def reopen_until_identity_matches(
    attempt,
    about,
    shot,
    *,
    mismatched: Callable[[object], bool],
    open_again: Callable[[frozenset], object],
    verify: Callable[[], tuple],
    go_home: Callable[[], None],
    note: Callable[..., None] = lambda *a, **k: None,
    limit: int = DEFAULT_LIMIT,
) -> Reopened:
    """Return the attempt/about/shot to report, having tried alternatives if needed."""
    result = Reopened(attempt, about, shot, tried=[attempt.tile_text] if attempt.tile_text else [])
    if not attempt.reached_app or not mismatched(about):
        result.matched = attempt.reached_app and not mismatched(about)
        return result

    for _ in range(limit - 1):
        if not result.tried:           # cannot tell the tiles apart, so cannot skip any
            break
        note("wrong app opened; trying the next matching tile", opened=result.tried[-1])
        go_home()
        again = open_again(frozenset(result.tried))
        if not again.reached_app:      # nothing further to open: keep what we have
            note("no further matching tile", outcome=again.outcome)
            break
        new_about, new_shot = verify()
        result.attempt, result.about, result.shot = again, new_about, new_shot
        if again.tile_text:
            result.tried.append(again.tile_text)
        if not mismatched(new_about):
            result.matched = True
            note("found the app the row names", tile=again.tile_text)
            return result
    return result
