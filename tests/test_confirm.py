"""Tests of confirm.py: the clock shown in cacheguard's short lines."""
import re


def test_clock_is_hours_and_minutes(env):
    assert re.fullmatch(r"\d\d:\d\d", env.plugin._clock())
