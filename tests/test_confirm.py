"""Tests of confirm.py: block text (model or provider change), single-query marker."""
import re

import pytest


@pytest.mark.parametrize("value, expected", [
    ("1", True), ("true", True), ("YES", True), (" on ", True),
    ("0", False), ("", False), ("no", False),
])
def test_single_query_env_fallback(env, monkeypatch, value, expected):
    # No approval.context nor tools.approval_context in the fakes: the import fails and the env marker decides.
    monkeypatch.setenv("HERMES_SINGLE_QUERY_SESSION", value)
    assert env.plugin._single_query() is expected



@pytest.mark.parametrize("module", ["approval.context", "tools.approval_context"])
def test_single_query_reads_hermes_marker_at_its_new_or_old_place(env, monkeypatch, module):
    import sys
    import types

    monkeypatch.setenv("HERMES_SINGLE_QUERY_SESSION", "")
    for name in (module.split(".")[0], module):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setattr(sys.modules[module], "_is_single_query_approval_context", lambda: True, raising=False)
    assert env.plugin._single_query() is True

# --- block text ---------------------------------------------------------------- #

CHANGE = "[CACHEGUARD] BLOCKED · 13:05 · model changed p/old → p/new · ~32k tokens may be rebilled"
RETRY = "To send it anyway: /retry, or send it again."
NEW = "Or start /new and paste it."


@pytest.fixture(autouse=True)
def _fixed_clock(env, monkeypatch):
    monkeypatch.setattr(env.plugin, "_clock", lambda: "13:05")


def kw_what(args):
    return {"what": args["what"]} if "what" in args else {}


def _text(env, **kw):
    args = dict(size=31521, model="p/new", prev="p/old", session_id="local-6f04")
    args.update(kw)
    return env.plugin._block_text(args["size"], args["model"], args["prev"], args["session_id"], **kw_what(args))


def test_clock_is_hours_and_minutes(env, monkeypatch):
    monkeypatch.undo()  # the real clock, not the fixed one
    assert re.fullmatch(r"\d\d:\d\d", env.plugin._clock())


def test_block_text_is_three_lines(env):
    assert _text(env).split("\n") == [CHANGE, RETRY, NEW + " Session ID: local-6f04"]


def test_provider_block_text_says_provider(env):
    assert _text(env, what="provider").split("\n")[0] == CHANGE.replace("model changed", "provider changed")


def test_block_text_without_session_id(env):
    assert _text(env, session_id=None).split("\n")[2] == NEW


def test_block_text_session_id_stays_on_one_line(env):
    assert len(_text(env, session_id="a\nb").split("\n")) == 3


def test_block_text_starts_with_the_time_and_is_recognized_by_history_cleaning(env):
    text = _text(env)
    assert text.startswith(env.plugin._BLOCKED_PREFIX + "13:05 · ")
    assert env.plugin._is_blocked_reply({"role": "assistant", "content": text})
