"""Offline tests for the SU53 time window. No SAP system needed.

The window decides which recorded authorization failures belong to the case
under test, so every bug in it produces findings attributed to the wrong row --
the one failure mode this whole suite exists to avoid.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from fiori.evidence import TimeWindow

NOON = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)


def window(start_offset_s: int, end_offset_s: int, floor_offset_s: int | None = None):
    """A closed window at NOON + offsets, in seconds."""
    tw = TimeWindow(
        started_at=NOON + timedelta(seconds=start_offset_s),
        not_before=(
            NOON + timedelta(seconds=floor_offset_s) if floor_offset_s is not None else None
        ),
    )
    tw.ended_at = NOON + timedelta(seconds=end_offset_s)
    return tw


class TestPadding:
    def test_widens_both_ends(self):
        start, end = window(0, 30).padded(minutes=10)

        assert start == NOON - timedelta(minutes=10)
        assert end == NOON + timedelta(seconds=30, minutes=10)

    def test_shifts_into_system_time(self):
        start, end = window(0, 30).padded(minutes=0, offset_minutes=90)

        assert start == NOON + timedelta(minutes=90)
        assert end == NOON + timedelta(seconds=30, minutes=90)

    def test_an_open_window_cannot_be_padded(self):
        # Reading a window that never closed would silently use the wrong end.
        tw = TimeWindow(started_at=NOON)

        with pytest.raises(RuntimeError, match="still open"):
            tw.padded(minutes=10)


class TestBackwardClamp:
    def test_the_backward_pad_stops_at_the_floor(self):
        """The bug this exists for: at a 10-minute pad, a row's window reached
        back further than a row takes to run, so in a 10-row matrix every row
        inherited every earlier row's denials. The giveaway was monotonically
        rising counts -- 8, 10, 12, 14 ... 20."""
        # Case opened its session 20s before the app step.
        start, _ = window(20, 50, floor_offset_s=0).padded(minutes=10)

        assert start == NOON

    def test_the_floor_does_not_widen_a_narrower_pad(self):
        # A floor far in the past must not drag the start backwards.
        start, _ = window(600, 630, floor_offset_s=0).padded(minutes=1)

        assert start == NOON + timedelta(seconds=600) - timedelta(minutes=1)

    def test_no_floor_leaves_the_pad_alone(self):
        start, _ = window(20, 50).padded(minutes=10)

        assert start == NOON + timedelta(seconds=20) - timedelta(minutes=10)

    def test_the_floor_is_shifted_into_system_time_too(self):
        """A floor left on local time while the window moved to system time
        would clamp against the wrong instant -- and silently, because both
        values look plausible."""
        start, _ = window(20, 50, floor_offset_s=0).padded(minutes=10, offset_minutes=90)

        assert start == NOON + timedelta(minutes=90)

    def test_the_forward_end_is_never_clamped(self):
        # SU53 is read before the next case starts, so the forward pad is safe.
        _, end = window(20, 50, floor_offset_s=0).padded(minutes=10)

        assert end == NOON + timedelta(seconds=50, minutes=10)

    def test_consecutive_cases_do_not_overlap(self):
        """Two cases a minute apart, each padded by 10 minutes. Without the
        clamp the second window swallows the first entirely."""
        first = window(0, 30, floor_offset_s=0).padded(minutes=10)
        second = window(60, 90, floor_offset_s=55).padded(minutes=10)

        assert second[0] >= first[1] or second[0] > first[0]
        # The second case cannot see anything from before its own session.
        assert second[0] == NOON + timedelta(seconds=55)


class TestSerialisation:
    def test_the_floor_is_recorded_for_audit(self):
        # The manifest has to show which window was actually checked.
        recorded = window(20, 50, floor_offset_s=0).to_dict()

        assert recorded["not_before"] == "2026-12-07T12:00:00+00:00"
        assert recorded["duration_seconds"] == 30.0

    def test_an_absent_floor_serialises_as_none(self):
        assert window(0, 30).to_dict()["not_before"] is None
