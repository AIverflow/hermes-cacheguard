"""Tests of guard.py: the middleware, result lines, history cleaning, prefix hash."""
import json
import sys
import time
import types

import pytest
from conftest import (
    _run_counting,
    big_request,
    put_session,
    run_middleware,
    seed_session,
)

# ------------------------------------------------------------- formatting --


@pytest.fixture(autouse=True)
def _fixed_clock(env, monkeypatch):
    monkeypatch.setattr(env.plugin, "_clock", lambda: "13:05")


def _usage(prompt, cached):
    return {"prompt_tokens": prompt, "cache_read_tokens": cached}


def _send_observed(env, **kwargs):
    from types import SimpleNamespace
    response = SimpleNamespace(usage=kwargs.pop("usage", None))
    kwargs.update(next_call=lambda: response, request={}, api_call_count=2, api_mode="chat_completions")
    return env.plugin._on_llm_execution(**kwargs)


def _turn(env, monkeypatch, *, prompt=60000, cached=1000, model="m1", platform="cli", gap=3600, **extra):
    """A baseline call that read its cache, then a call `gap` seconds later on the same chat.
    Returns how many times the provider was called by the second one."""
    from types import SimpleNamespace
    calls = []
    now = [100.0]
    monkeypatch.setattr(env.plugin.time, "time", lambda: now[0])
    _send_observed(env, session_id="s1", model="m1", provider="p", platform=platform, usage=_usage(prompt, prompt - 1000))
    now[0] += gap
    response = SimpleNamespace(usage=_usage(prompt, cached))
    env.plugin._on_llm_execution(next_call=lambda: (calls.append(1), response)[1], request=big_request(),
                                 session_id="s1", model=model, provider="p", api_call_count=1,
                                 api_mode="chat_completions", platform=platform, **extra)
    return calls


def _lose_cache(env, monkeypatch, cached=1000, **kw):
    return _turn(env, monkeypatch, cached=cached, **kw)


def _no_line(env):
    """No result line is waiting (a line says `rebilled`; the no-usage notice of a bare test response is not one)."""
    return not any("rebilled" in text for text in env.plugin._PENDING.values())


def _reply(env, text="Hello", session_id="s1"):
    return env.plugin._transform_llm_output(
        response_text=text, session_id=session_id, model="p/m1", platform="cli", turn_id="t1")


# ------------------------------------------------------------ result line --


def test_a_loss_gets_a_result_line_after_the_reply(env, monkeypatch):
    assert _lose_cache(env, monkeypatch) == [1]
    assert env.posted == [] and env.plugin._PENDING["s1"] == RESULT_LINE  # nothing shown before the reply
    assert _reply(env) is None and env.posted == [RESULT_LINE]
    assert _reply(env) is None and env.posted == [RESULT_LINE]  # once


def test_a_2k_token_chat_loss_gets_a_line(env, monkeypatch):
    _turn(env, monkeypatch, prompt=2000, cached=100)
    assert _reply(env) is None and env.posted == ["CGUARD 13:05 2k rebilled, pause 1 h — s1"]


def test_a_small_loss_in_a_big_chat_gets_a_line(env, monkeypatch):
    _turn(env, monkeypatch, prompt=60000, cached=40000)  # 20k reloaded: no size floor either way
    _reply(env)
    assert env.posted == ["CGUARD 13:05 20k rebilled, pause 1 h — s1"]


def test_a_loss_after_a_short_pause_is_unexplained(env, monkeypatch):
    _turn(env, monkeypatch, gap=30, cached=1000)
    _reply(env)
    assert env.posted == ["CGUARD 13:05 59k rebilled, unexplained — s1"]


def test_a_kept_cache_shows_no_line(env, monkeypatch):
    assert _turn(env, monkeypatch, cached=59000) == [1]
    assert _no_line(env) and _reply(env) is None and env.posted == []


def test_a_zero_read_with_no_history_shows_no_line(env, monkeypatch):
    _turn(env, monkeypatch, cached=0)  # too new to judge
    assert _no_line(env) and _reply(env) is None and env.posted == []


def test_model_changed_with_a_lost_cache_gets_a_line(env, monkeypatch):
    _turn(env, monkeypatch, model="m2", cached=0)
    _reply(env)
    assert env.posted == ["CGUARD 13:05 60k rebilled, model changed — s1"]


def test_model_changed_with_a_kept_cache_shows_no_line(env, monkeypatch):
    _turn(env, monkeypatch, model="m2", cached=59000)
    assert _no_line(env) and _reply(env) is None


def test_model_change_after_a_call_gets_a_result_line(env, monkeypatch):
    """A call that succeeded on another model than the last one: line after the reply, no warning before."""
    from types import SimpleNamespace
    clock = [100.0]
    monkeypatch.setattr(env.plugin.time, "time", lambda: clock[0])
    _send_observed(env, session_id="s1", model="m1", provider="p", usage=_usage(60000, 59000))
    clock[0] += 10
    response = SimpleNamespace(usage=_usage(60000, 0))
    env.plugin._on_llm_execution(next_call=lambda: response, request=big_request(), session_id="s1",
                                 model="m2", provider="p", api_call_count=1,
                                 api_mode="chat_completions", platform="cli")
    assert _reply(env) is None
    assert env.posted == ["CGUARD 13:05 60k rebilled, model changed — s1"]


@pytest.mark.parametrize("platform", ["cli", "tui", "local", "desktop", "webui", "acp", "telegram", "discord", "some-new-chat-app"])
def test_every_surface_gets_the_same_line(env, monkeypatch, platform):
    _lose_cache(env, monkeypatch, platform=platform)
    assert _reply(env) is None and env.posted == [RESULT_LINE]


def test_mode_log_records_and_shows_nothing(env, monkeypatch):
    env.config["mode"] = "log"
    assert _lose_cache(env, monkeypatch) == [1]
    assert _no_line(env) and _reply(env) is None and env.posted == []
    assert len(env.plugin._load_observations()) == 1  # still recorded


def test_a_small_chat_loss_is_recorded_after_a_pause_whatever_its_size(env, monkeypatch):
    _turn(env, monkeypatch, prompt=2000, cached=100)
    assert len(env.plugin._load_observations()) == 1


def test_log_mode_posts_no_notice_at_all(env, monkeypatch):
    env.config["mode"] = "log"
    env.plugin._notice("something broke")
    assert _reply(env) is None and env.posted == []
    assert "something broke" in env.plugin._health_text() or env.notices == ["something broke"]


@pytest.mark.parametrize("platform", ["cron", "kanban", "subagent", "curator", "api_server", "webhook", "msgraph_webhook"])
@pytest.mark.parametrize("mode", ["log", "on"])
def test_unattended_platforms_are_pure_pass_through(env, platform, mode):
    env.config["mode"] = mode
    seed_session(env, ago=3600)
    before = env.plugin._read_session("s1")
    out, called, sentinel = run_middleware(env, platform=platform, model="new")
    assert called and out is sentinel
    assert "s1" not in env.plugin._PENDING
    assert env.plugin._read_observations() == [] and env.plugin._read_session("s1") == before
    env.plugin._PENDING["s1"] = "[CACHEGUARD] stale"
    assert env.plugin._transform_llm_output(
        response_text="hi", session_id="s1", platform=platform) is None


MINTED = "3f2b8c1e-7a4d-4e6b-9c1a-0d5e2f8a1b34"  # Hermes mints a uuid4 when run_conversation gets no task_id


def _resume_quiet(env, task_id=MINTED, **extra):
    # `hermes chat -c NAME -Q` / `hermes -z -c NAME`: resumed session, minted task id.
    seed_session(env, ago=3600)
    extra.setdefault("api_request_id", f"s1:{task_id}:abcd1234:api:1")
    return run_middleware(env, task_id=task_id, **extra)


def test_quiet_resume_with_minted_task_id_passes_through(env):
    # One-shot runs (`-Q`, `-z`) get a minted task id: they count as background calls.
    out, called, sentinel = _resume_quiet(env)
    assert called and out is sentinel and "s1" not in env.plugin._PENDING
    assert env.plugin._load_observations() == []  # background calls leave no row


@pytest.mark.parametrize("task", ["bg_101500_ab12cd", "subagent-0-1a2b3c4d"])
def test_named_task_id_stays_auxiliary(env, task):
    out, called, sentinel = _resume_quiet(env, task_id=task)
    assert called and out is sentinel and env.plugin._load_observations() == []


@pytest.mark.parametrize("mark", ["kanban", "cron"])
def test_kanban_and_cron_workers_on_cli_are_left_alone(env, monkeypatch, mark):
    if mark == "kanban":
        monkeypatch.setenv("HERMES_KANBAN_TASK", "t_42")
    else:
        env.cron_run = types.SimpleNamespace(job_id="j1")
    seed_session(env, ago=3600)
    out, called, sentinel = run_middleware(env, platform="cli", model="new")
    assert called and out is sentinel and env.plugin._read_observations() == []


def test_error_in_the_check_sends_once(env, monkeypatch):
    seed_session(env, ago=3600)
    monkeypatch.setattr(env.plugin, "_cfg", lambda: 1 / 0)
    out, calls, sentinel = _run_counting(env)
    assert calls == 1 and out is sentinel


def test_error_in_recording_sends_once(env, monkeypatch):
    seed_session(env, ago=3600)
    monkeypatch.setattr(env.plugin.measure, "_record_response", lambda *a, **k: 1 / 0)
    out, calls, sentinel = _run_counting(env)
    assert calls == 1 and out is sentinel


# ------------------------------------------------- own session file only --


def test_unknown_session_means_no_line_even_when_hermes_has_history(env):
    con = env.db()
    con.execute("INSERT INTO messages(session_id, role, content, timestamp) VALUES ('s1','assistant','a',?)",
                (time.time() - 7200,))
    con.execute("INSERT INTO session_model_usage VALUES ('s1','','deepinfra','old',1.0)")
    con.commit()
    con.close()
    out, called, sentinel = run_middleware(env, model="new", provider="p")
    assert called and out is sentinel and _no_line(env)


@pytest.mark.parametrize("content", ["not json", "[1, 2]", ""])
def test_broken_session_file_means_no_line(env, content):
    env.plugin._session_file("s1").write_text(content)
    out, called, sentinel = run_middleware(env, model="new", provider="p")
    assert called and out is sentinel and _no_line(env)


def test_last_time_in_the_future_means_no_line(env):
    seed_session(env, ago=-86400)  # clock went back: stored time is a day ahead, the pause is unknown
    out, called, sentinel = run_middleware(env)
    assert called and out is sentinel and _no_line(env)


def test_failing_primary_with_a_working_fallback_is_never_flagged(env, monkeypatch):
    """Primary fails every call, the fallback answers: three turns, no line for the fallback."""
    from types import SimpleNamespace
    clock = [100.0]
    monkeypatch.setattr(env.plugin.time, "time", lambda: clock[0])

    def failing():
        raise RuntimeError("HTTP 400")

    for _turn_no in range(3):
        clock[0] += 10
        with pytest.raises(RuntimeError):
            env.plugin._on_llm_execution(next_call=failing, request=big_request(), session_id="s1",
                                         model="primary", provider="p", api_call_count=1,
                                         api_mode="chat_completions", platform="cli")
        response = SimpleNamespace(usage=_usage(20000, 19000))
        env.plugin._on_llm_execution(next_call=lambda response=response: response, request=big_request(), session_id="s1",
                                     model="fb", provider="or", api_call_count=1,
                                     api_mode="chat_completions", platform="cli")
        assert _reply(env) is None
    assert env.posted == []


# ----------------------------------------------------------- model change --


def test_model_change_is_not_blocked_by_the_middleware(env):
    seed_session(env, ago=10, model="p/old")
    out, called, sentinel = run_middleware(env, model="new")
    assert called and out is sentinel and _no_line(env)


# ------------------------------------------------- models with no cache use --


def test_a_model_that_reports_no_cache_gets_one_notice(env):
    seed_session(env, ago=3600)
    for _ in range(3):
        _send_observed(env, session_id="s1", model="m1", provider="p", usage=None)
        assert _reply(env) is None
    assert env.posted == ["CGUARD 13:05 no cache numbers from m1 — s1"]
    _send_observed(env, session_id="s2", model="m1", provider="p", usage=None)
    _reply(env, session_id="s2")  # the same model in another chat: already told
    assert env.posted == ["CGUARD 13:05 no cache numbers from m1 — s1"]
    _send_observed(env, session_id="s2", model="m2", provider="p", usage=None)
    _reply(env, session_id="s2")  # a second such model is told too
    assert env.posted == ["CGUARD 13:05 no cache numbers from m1 — s1",
                          "CGUARD 13:05 no cache numbers from m2 — s2"]


def test_mode_log_posts_no_notice_for_a_model_with_no_cache_use(env):
    env.config["mode"] = "log"
    seed_session(env, ago=3600)
    _send_observed(env, session_id="s1", model="m1", provider="p", usage=None)
    assert _reply(env) is None and env.posted == []


def test_outcome_stays_for_its_own_turn(env, monkeypatch):
    real = env.plugin._queue_note
    monkeypatch.setattr(env.plugin, "_queue_note",
                        lambda sid, text, turn_id=None: real(sid, text, "t1"))
    _lose_cache(env, monkeypatch)
    other = env.plugin._transform_llm_output(
        response_text="side answer", session_id="s1", model="p/m1", platform="cli", turn_id="t2")
    assert other is None and "s1" in env.plugin._PENDING
    assert _reply(env) is None and env.posted == [RESULT_LINE]


def test_stale_outcome_from_no_text_turn_is_dropped(env, monkeypatch):
    _lose_cache(env, monkeypatch)  # turn ends without final text: line never shown
    assert "s1" in env.plugin._PENDING
    from types import SimpleNamespace
    env.plugin._on_llm_execution(next_call=lambda: SimpleNamespace(usage=_usage(60000, 59000)),
                                 request=big_request(), session_id="s1", model="m1", provider="p",
                                 api_call_count=1, api_mode="chat_completions", platform="cli")
    assert _reply(env) is None


def test_outcome_is_per_session(env, monkeypatch):
    _lose_cache(env, monkeypatch)
    _reply(env, session_id="other")
    assert env.posted == []
    _reply(env)
    assert env.posted == [RESULT_LINE]


def test_transform_never_breaks_reply(env, monkeypatch):
    _lose_cache(env, monkeypatch)
    assert env.plugin._transform_llm_output(response_text=None, session_id="s1") is None
    assert env.plugin._transform_llm_output(session_id=["bad"]) is None
    monkeypatch.setattr(env.plugin, "_PENDING", None)
    assert env.plugin._transform_llm_output(response_text="x", session_id="s1") is None


def test_no_line_when_nothing_was_lost(env):
    _send_observed(env, session_id="s1", model="m1", provider="p", usage=_usage(60000, 59000))
    assert _reply(env) is None and env.posted == []


def _blocked(p):
    """A BLOCKED reply an older version saved in the chat."""
    return p._BLOCKED_PREFIX + "13:05 · model changed p/old → p/new · ~60k tokens may be rebilled" + RETRY_LINE


def _req(p, msgs, key="messages"):
    return p._on_llm_request(request={"model": "m", key: msgs}, session_id="s1", platform="cli")


# ------------------------------------------- llm_request: lines kept out of the model's view --


def test_request_blocked_pair_removed_and_normal_pairs_kept(env):
    p = env.plugin
    msgs = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "A"},
            {"role": "user", "content": HELD}, {"role": "assistant", "content": _blocked(p)},
            {"role": "user", "content": "b"}, {"role": "assistant", "content": "B"}]
    out = _req(p, msgs)["request"]["messages"]
    assert [m["content"] for m in out] == ["a", "A", "b", "B"]


def test_request_blocked_looking_reply_after_a_real_question_is_kept(env):
    """A model can write the BLOCKED text itself: it is ours only right after Hermes's withheld row."""
    p = env.plugin
    msgs = [{"role": "user", "content": "what does the block say?"}, {"role": "assistant", "content": _blocked(p)},
            {"role": "user", "content": "thanks"}]
    assert _req(p, msgs) is None


def test_request_blocked_looking_reply_at_the_start_is_kept(env):
    p = env.plugin
    msgs = [{"role": "assistant", "content": _blocked(p)}, {"role": "user", "content": "b"}]
    assert _req(p, msgs) is None


def test_request_is_idempotent_and_prefix_stable(env):
    p = env.plugin
    h1 = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "A"},
          {"role": "user", "content": HELD}, {"role": "assistant", "content": _blocked(p)}]
    h2 = h1 + [{"role": "user", "content": "c"}, {"role": "assistant", "content": "C"}]
    c1 = _req(p, h1)["request"]["messages"]
    assert _req(p, c1) is None  # already clean
    c2 = _req(p, h2)["request"]["messages"]
    assert c2[:len(c1)] == c1 and c1 == _req(p, h1)["request"]["messages"]


def test_request_user_message_with_label_kept(env):
    p = env.plugin
    msgs = [{"role": "user", "content": p._PREFIX + " BLOCKED · message not sent"},
            {"role": "assistant", "content": "ok"}]
    assert _req(p, msgs) is None


def test_request_error_leaves_request_unchanged(env, monkeypatch):
    p = env.plugin
    monkeypatch.setattr(p, "_clean_history", lambda items: 1 / 0)
    assert _req(p, [{"role": "user", "content": "a"}]) is None


def test_request_unattended_untouched(env):
    p = env.plugin
    msgs = [{"role": "assistant", "content": _blocked(p)}]
    assert p._on_llm_request(request={"messages": msgs}, session_id="s1", platform="cron") is None


def test_request_part_lists_chat_and_anthropic(env):
    p = env.plugin
    def parts(t):
        return [{"type": "text", "text": t}]
    msgs = [{"role": "user", "content": parts("a")}, {"role": "assistant", "content": parts("A")},
            {"role": "user", "content": parts(HELD)}, {"role": "assistant", "content": parts(_blocked(p))}]
    out = _req(p, msgs)["request"]["messages"]
    assert out == [msgs[0], msgs[1]]


def test_request_codex_input_shapes(env):
    p = env.plugin
    def ot(t):
        return [{"type": "output_text", "text": t}]
    items = [{"role": "user", "content": "a"},
             {"type": "message", "role": "assistant", "status": "completed", "content": ot("A")},
             {"role": "user", "content": [{"type": "input_text", "text": HELD}]},
             {"type": "message", "role": "assistant", "content": ot(_blocked(p))},
             {"type": "function_call_output", "call_id": "c", "output": "x"}]
    out = _req(p, items, key="input")["request"]["input"]
    assert out == [items[0], items[1], items[4]]


def test_request_tool_result_before_blocked_is_kept(env):
    p = env.plugin
    msgs = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "r"}]},
            {"role": "user", "content": HELD}, {"role": "assistant", "content": _blocked(p)}]
    out = _req(p, msgs)["request"]["messages"]
    assert len(out) == 1 and out[0]["role"] == "user"


RESULT_LINE = "CGUARD 13:05 59k rebilled, pause 1 h — s1"


# --- notices: posted outside the model context -------------------------------- #


def test_result_line_is_posted_and_the_reply_is_left_alone(env, monkeypatch):
    _lose_cache(env, monkeypatch)
    assert _reply(env) is None
    assert env.posted == [RESULT_LINE]
    assert "s1" not in env.plugin._PENDING


def test_result_line_is_posted_once(env, monkeypatch):
    _lose_cache(env, monkeypatch)
    _reply(env)
    _reply(env)
    assert env.posted == [RESULT_LINE]


def test_note_waits_for_its_own_turn(env, monkeypatch):
    real = env.plugin._queue_note
    monkeypatch.setattr(env.plugin, "_queue_note", lambda sid, text, turn_id=None: real(sid, text, "t1"))
    _lose_cache(env, monkeypatch)
    other = env.plugin._transform_llm_output(
        response_text="side answer", session_id="s1", model="p/m1", platform="cli", turn_id="t2")
    assert other is None and env.posted == [] and "s1" in env.plugin._PENDING
    assert _reply(env) is None and env.posted == [RESULT_LINE]


@pytest.mark.parametrize("failure", [False, RuntimeError("boom")])
def test_post_message_failing_never_raises_and_shows_nothing(env, monkeypatch, failure):
    env.post_ok = failure
    _lose_cache(env, monkeypatch)
    env.plugin._notice("something broke")
    assert _reply(env) is None
    assert "s1" not in env.plugin._PENDING  # no fallback: the line is dropped
    assert env.posted == []


def test_without_post_message_nothing_is_shown_and_health_says_so(env, monkeypatch):
    del env.plugin._CTX.post_message
    _lose_cache(env, monkeypatch)
    env.plugin._run_health()
    assert env.plugin._HEALTH_EFFECTS["post_message"] in env.notices
    assert "post_message: missing or changed" in env.plugin._health_text()
    assert _reply(env) is None and "s1" not in env.plugin._PENDING


def test_notice_is_posted_once_in_the_process(env):
    env.plugin._notice("something broke")
    assert env.posted == []  # waits for a chat turn
    assert _reply(env, session_id="s1") is None
    assert env.posted == ["CGUARD something broke"]
    assert _reply(env, session_id="s1") is None
    assert env.posted == ["CGUARD something broke"]
    _reply(env, session_id="s2")  # retired: another chat gets nothing
    assert env.posted == ["CGUARD something broke"]
    assert env.notices == []


def test_posted_notice_drops_the_cacheguard_prefix(env):
    env.plugin._notice("cacheguard: gateway in config.yaml is not off, warn or block; using warn.")
    _reply(env, session_id="s1")
    assert env.posted == ["CGUARD gateway in config.yaml is not off, warn or block; using warn."]


def test_same_notice_is_queued_once_per_process(env):
    env.plugin._notice("something broke")
    env.plugin._notice("something broke")
    assert env.notices == ["something broke"]


def test_notice_comes_before_the_result_line(env, monkeypatch):
    _lose_cache(env, monkeypatch)
    env.plugin._notice("something broke")
    _reply(env)
    assert env.posted == ["CGUARD something broke", RESULT_LINE]


def test_a_failed_notice_post_is_retried_in_the_next_chat(env):
    env.plugin._notice("something broke")
    env.post_ok = False
    _reply(env, session_id="s1")
    assert env.posted == [] and "something broke" in env.notices  # still waiting
    env.post_ok = True
    _reply(env, session_id="s2")
    assert env.posted == ["CGUARD something broke"]
    assert env.notices == []


def test_unattended_posts_nothing(env, monkeypatch):
    _lose_cache(env, monkeypatch)
    env.plugin._notice("something broke")
    out = env.plugin._transform_llm_output(
        response_text="hi", session_id="s1", platform="cron", turn_id="t1")
    assert out is None and env.posted == [] and "s1" in env.plugin._PENDING


# --- short posted lines ------------------------------------------------------- #


@pytest.mark.parametrize("seconds,text", [
    (0, "0 s"), (45, "45 s"), (60, "1 min"), (600, "10 min"), (59 * 60, "59 min"),
    (60 * 60, "1 h"), (179 * 60, "2 h"), (180 * 60, "3 h"), (47 * 3600, "47 h"), (48 * 3600, "2 d")])
def test_compact_pause(env, seconds, text):
    assert env.plugin._compact_pause(seconds) == text


def _short_row(**over):
    row = {"evaluable": True, "cold": False, "prompt_tokens": 60000, "cache_read_tokens": 23000,
           "miss_delta": 0, "gap_s": 60.0, "model": "p/m1", "api_mode": "chat_completions", "cause": None}
    row.update(over)
    return row


def _line(env, row, sid="s1"):
    env.plugin._PENDING.clear()
    env.plugin._queue_outcome({"session_id": sid}, row)
    return env.plugin._PENDING.get(sid)


@pytest.mark.parametrize("row,text", [
    (_short_row(), None),  # kept
    (_short_row(cold=True, miss_delta=23000, gap_s=600.0), "CGUARD 13:05 23k rebilled, pause 10 min — s1"),
    (_short_row(cold=True, miss_delta=23000, gap_s=59.0), "CGUARD 13:05 23k rebilled, unexplained — s1"),
    (_short_row(cold=True, miss_delta=2000, gap_s=3600.0), "CGUARD 13:05 2k rebilled, pause 1 h — s1"),
    (_short_row(evaluable=False, cause="model_switch", cache_read_tokens=58000), None),
    (_short_row(evaluable=False, cause="model_switch", prompt_tokens=None), None),
    (_short_row(evaluable=False, cause="model_switch", cache_read_tokens=0), "CGUARD 13:05 60k rebilled, model changed — s1"),
    (_short_row(evaluable=False, cause="start"), None),
    (_short_row(evaluable=False, cause="rewrite"), "CGUARD 13:05 37k rebilled, context changed — s1"),
    (_short_row(evaluable=False, cause="rewrite", prompt_tokens=40000, prev_prompt_tokens=100000, cache_read_tokens=0),
     "CGUARD 13:05 40k rebilled, Hermes compacted — s1"),
    (_short_row(evaluable=False, api_mode="unknown"), None),
    (_short_row(evaluable=False, cache_read_tokens=0, needs_hits=2), None),  # too new: no line
    (_short_row(evaluable=False, cache_read_tokens=0), None),
])
def test_result_line_text(env, row, text):
    assert _line(env, row) == text


def test_result_lines_fit_the_status_bar_before_the_chat_name(env):
    assert len(_line(env, _short_row(cold=True, miss_delta=23000, gap_s=600.0)).split(" — ")[0]) <= 45
    line = _line(env, _short_row(evaluable=False, cause="rewrite", part="reasoning", cache_read_tokens=0))
    assert len(line.split(" — ")[0]) <= 45


def _titled(env, sid, title):
    con = env.db()
    con.execute("create table if not exists sessions (id text, title text)")
    con.execute("insert into sessions values (?, ?)", (sid, title))
    con.commit()
    con.close()


_LOSS = _short_row(cold=True, miss_delta=23000, gap_s=600.0)


def test_result_line_names_the_chat_by_its_title(env):
    _titled(env, "s1", "Refactor the  parser\n")
    assert _line(env, _LOSS) == 'CGUARD 13:05 23k rebilled, pause 10 min — "Refactor the parser"'


def test_a_long_chat_title_is_cut_to_40_characters(env):
    _titled(env, "s1", "A very long chat title that goes on and on about the report")
    name = _line(env, _LOSS).split(" — ")[1]
    assert name == '"A very long chat title that goes on and…"' and len(name) == 42


def test_the_no_cache_notice_names_the_chat_too(env):
    _titled(env, "s1", "Try the new model")
    row = _short_row(evaluable=False, cause="usage_missing", prompt_tokens=None, cache_read_tokens=None)
    assert _line(env, row) == 'CGUARD 13:05 no cache numbers from m1 — "Try the new model"'


@pytest.mark.parametrize("sid, shown", [
    ("20261212_202250_0a0701", "20261212_202250_0a0701"),  # a terminal chat: whole, it holds its start time
    ("local-bcbd1d3d6378c349118b56fb316ea9315bc0a6153bf4d83e31e0ad7a64508258", "local-bcbd1d3d"),  # Desktop
])
def test_a_chat_with_no_title_gets_its_short_id(env, sid, shown):
    assert not env.plugin._state_db_path().exists()
    assert _line(env, _LOSS, sid=sid).endswith(f" — {shown}")
    _titled(env, "other", "Another chat")  # a state.db without this chat
    assert _line(env, _LOSS, sid=sid).endswith(f" — {shown}")


def test_a_broken_state_db_still_gives_the_line(env):
    env.plugin._state_db_path().write_text("not a database", encoding="utf-8")
    assert _line(env, _LOSS) == "CGUARD 13:05 23k rebilled, pause 10 min — s1"


def test_a_row_with_no_usage_queues_the_notice_once_per_model(env):
    row = _short_row(evaluable=False, cause="usage_missing", prompt_tokens=None, cache_read_tokens=None)
    assert _line(env, row) == "CGUARD 13:05 no cache numbers from m1 — s1"
    assert _line(env, row) is None
    assert _line(env, row, sid="s2") is None  # same model, another chat: nothing
    assert _line(env, {**row, "model": "p/m2"}, sid="s3") == "CGUARD 13:05 no cache numbers from m2 — s3"


def _msgs(n, mid="middle"):
    out = [{"role": "system", "content": "You are helpful."}]
    for i in range(n):
        out.append({"role": "user" if i % 2 == 0 else "assistant",
                    "content": (mid if i == 3 else f"message {i} " + "x" * 400)})
    return out


def _call(env, msgs, n, session_id="s", prompt=1000, cached=1000, **extra):
    """One call: the llm_request hook, then the answer is recorded. Returns the observation row."""
    p = env.plugin
    ctx = dict(session_id=session_id, platform="cli", provider="p", model="m1", api_mode="chat_completions",
               api_request_id=f"{session_id}:{session_id}:api:{n}", task_id=session_id, **extra)
    p._on_llm_request(request={"model": "m1", "messages": msgs}, **ctx)
    return p._record_response(ctx, {"usage": {"prompt_tokens": prompt, "cache_read_tokens": cached}},
                              1000.0 * n - 1, 1000.0 * n, True)


def _rec(env, session_id="s"):
    return env.plugin._get_session(session_id)


def test_same_prefix_and_new_message_is_not_marked(env):
    h = _msgs(6)
    assert _call(env, h, 1)["cause"] == "start"
    row = _call(env, h + [{"role": "user", "content": "next"}], 2)
    assert row["cause"] is None and row["cache_read_tokens"] == 1000


def test_hash_is_saved_in_the_session_file_next_to_the_rest(env):
    h = _msgs(6)
    _call(env, h, 1)
    rec = _rec(env)
    kept = rec["prefix"]
    assert len(kept["messages"]) == len(h) - 1  # the system message has its own hash
    assert all(len(digest) == 16 and chars > 0 for digest, chars in kept["messages"])
    assert len(kept["tools"]) == len(kept["system"]) == len(kept["reasoning"]) == 16
    assert rec["model"] == "p/m1" and rec["prompt_tokens"] == 1000  # the rest of the record is kept
    assert "x" * 50 not in json.dumps(rec)  # a fingerprint, not the chat


def test_small_edit_in_the_middle_is_context_changed(env):
    h = _msgs(8)
    _call(env, h, 1)
    edited = _msgs(8, mid="middle!")  # a few bytes out of thousands: far below 5 %
    row = _call(env, edited + [{"role": "user", "content": "next"}], 2, prompt=1000, cached=0)
    assert row["cause"] == "rewrite"
    verdict = env.plugin.evaluate_observations([row])[0]
    assert verdict["evaluable"] is False and verdict["cold"] is None
    assert env.plugin._lost_tokens({**row, **verdict, "prompt_tokens": 1000}) == ("messages changed", 1000)


def test_next_call_after_a_change_is_judged_again(env):
    _call(env, _msgs(8), 1)
    edited = _msgs(8, mid="other")
    assert _call(env, edited, 2)["cause"] == "rewrite"
    assert _call(env, edited + [{"role": "user", "content": "go"}], 3)["cause"] is None


def test_leftover_cacheguard_line_in_the_prefix_is_context_changed(env):
    p = env.plugin
    h = _msgs(8)
    _call(env, h, 1)
    # The same chat, but an old user message now carries one of our lines (the cleaner only cuts replies).
    dirty = [dict(m) for m in h]
    dirty[3] = {**h[3], "content": h[3]["content"] + "\n" + p._PREFIX + " leftover"}
    assert p._clean_history(dirty)[3] == dirty[3]
    row = _call(env, dirty + [{"role": "user", "content": "next"}], 2, prompt=1000, cached=900)
    assert row["cause"] == "rewrite"


def test_cache_markers_moving_between_calls_are_not_a_change(env):
    def marked(msgs, upto):
        out = [dict(m) for m in msgs]
        for i in range(upto, len(out)):  # the marker window: a string becomes a one-part list
            out[i] = {**out[i], "content": [{"type": "text", "text": out[i]["content"],
                                              "cache_control": {"type": "ephemeral"}}]}
        return out
    h = _msgs(8)
    _call(env, marked(h, 6), 1)
    row = _call(env, marked(h + [{"role": "user", "content": "n"}], 8), 2)
    assert row["cause"] is None


def test_fewer_messages_than_before_is_a_change(env):
    h = _msgs(8)
    _call(env, h, 1)
    assert _call(env, h[:4], 2)["cause"] == "rewrite"


def test_the_5_percent_rule_works_without_a_fingerprint_and_not_with_one(env):
    h = _msgs(6)
    _call(env, h, 1, prompt=1000)
    assert _call(env, h + [{"role": "user", "content": "n"}], 2, prompt=800, cached=800)["cause"] is None
    rec = _rec(env)
    del rec["prefix"]  # a chat file from before the fingerprints
    put_session(env.plugin, "s", dict(rec, prefix_n=7, prefix_hash="0" * 64))
    row = _call(env, h, 3, prompt=600, cached=600)
    assert row["cause"] == "rewrite" and "part" not in row
    assert "prefix_n" not in _rec(env) and "prefix_hash" not in _rec(env)


def test_hash_error_gives_todays_result(env):
    h = _msgs(8)
    _call(env, h, 1)
    before = _rec(env)["prefix"]
    bad = _msgs(8, mid="changed") + [{"role": "user", "content": object()}]  # not JSON data
    row = _call(env, bad, 2, prompt=1000, cached=0)
    assert row["cause"] is None and "part" not in row  # judged as before (read 0 is a plain miss)
    assert _rec(env)["prefix"] == before  # the old fingerprint is kept


def test_hash_function_crash_does_not_touch_the_request(env, monkeypatch):
    p = env.plugin
    monkeypatch.setattr(p, "_fingerprint", lambda *a: 1 / 0)
    msgs = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "A"},
            {"role": "user", "content": HELD}, {"role": "assistant", "content": _blocked(p)}]
    out = p._on_llm_request(request={"messages": msgs}, session_id="s", platform="cli")
    assert out["request"]["messages"] == msgs[:2]  # still cleaned
    assert _call(env, _msgs(4), 1)["cause"] == "start"


def test_broken_session_file_gives_todays_result(env):
    h = _msgs(8)
    _call(env, h, 1)
    env.plugin._session_file("s").write_text("{not json", encoding="utf-8")
    assert _call(env, _msgs(8, mid="changed"), 2)["cause"] == "start"  # no baseline at all, as before
    # the file is whole again afterwards, with a new fingerprint
    assert len(_rec(env)["prefix"]["messages"]) == 8


@pytest.mark.parametrize("broken", [
    "many", {}, {"tools": "a", "system": "b", "reasoning": "c"}, {"tools": "a", "system": "b", "messages": []},
    {"tools": "a", "system": "b", "reasoning": "c", "messages": "many"},
    {"tools": "a", "system": "b", "reasoning": "c", "messages": [["x"]]},
    {"tools": "a", "system": "b", "reasoning": "c", "messages": [[5, True]]},
])
def test_unreadable_hash_fields_are_ignored(env, broken):
    _call(env, _msgs(8), 1)
    put_session(env.plugin, "s", dict(_rec(env), prefix=broken))
    assert _call(env, _msgs(8, mid="changed"), 2)["cause"] is None


def test_new_session_id_has_no_hash_and_starts_clean(env):
    h = _msgs(8)
    _call(env, h, 1, session_id="old")
    row = _call(env, _msgs(8, mid="summary"), 1, session_id="new")
    assert row["cause"] == "start"
    assert len(_rec(env, "old")["prefix"]["messages"]) == len(h) - 1  # the old chat is untouched


def test_background_calls_neither_read_nor_move_the_hash(env):
    h = _msgs(8)
    _call(env, h, 1)
    before = _rec(env)
    p = env.plugin
    aux = dict(session_id="s", platform="cli", provider="p", model="m1", api_mode="chat_completions",
               api_request_id="s:other:api:1", task_id="other")
    p._on_llm_request(request={"messages": [{"role": "user", "content": "title?"}]}, **aux)
    p._record_response(aux, {"usage": {"prompt_tokens": 50, "cache_read_tokens": 0}}, 1500.0, 1501.0, False)
    after = _rec(env)
    assert after["prefix"] == before["prefix"]
    assert _call(env, h + [{"role": "user", "content": "n"}], 2)["cause"] is None


def test_background_call_does_not_read_nor_change_the_pending_hash(env, monkeypatch):
    _call(env, _msgs(8), 1)
    p = env.plugin
    monkeypatch.setattr(p, "_get_session", lambda sid: 1 / 0)  # a read would raise
    before = dict(p._PREFIX_PENDING)
    p._note_prefix({"session_id": "s", "task_id": "other", "api_request_id": "r"}, {}, _msgs(8, mid="aux"))
    assert before == p._PREFIX_PENDING


def test_call_without_a_session_id_notes_no_hash(env):
    env.plugin._note_prefix({"api_request_id": "r"}, {}, _msgs(4))
    env.plugin._note_prefix({"session_id": "", "api_request_id": "r"}, {}, _msgs(4))
    assert env.plugin._PREFIX_PENDING == {}


def test_failed_provider_call_does_not_move_the_hash(env):
    p = env.plugin
    h = _msgs(8)
    _call(env, h, 1)
    ctx = dict(session_id="s", platform="cli", provider="p", model="m1", api_mode="chat_completions",
               api_request_id="s:s:api:2", task_id="s")
    before = _rec(env)["prefix"]
    p._on_llm_request(request={"messages": _msgs(8, mid="never answered")}, **ctx)  # no answer recorded
    assert _rec(env)["prefix"] == before
    # the retry still sees the change against the last answered call
    assert _call(env, _msgs(8, mid="never answered"), 3)["cause"] == "rewrite"


def test_unattended_calls_store_nothing(env):
    p = env.plugin
    p._on_llm_request(request={"messages": _msgs(4)}, session_id="s", platform="cron", api_request_id="r")
    assert p._PREFIX_PENDING == {}


def test_codex_input_list_is_hashed_too(env):
    p = env.plugin
    ctx = dict(session_id="s", platform="cli", provider="p", model="m1", api_mode="codex_responses",
               api_request_id="s:s:api:1", task_id="s")
    p._on_llm_request(request={"input": _msgs(4)}, **ctx)
    p._record_response(ctx, {"usage": {"prompt_tokens": 10, "cache_read_tokens": 0}}, 1.0, 2.0, False)
    assert len(_rec(env)["prefix"]["messages"]) == 4


def test_hash_is_stable_and_order_of_keys_does_not_matter(env):
    p = env.plugin
    def one(message):
        return p._fingerprint({}, [message])["messages"]
    a = one({"role": "user", "content": "é", "name": "n"})
    assert a == one({"name": "n", "content": "é", "role": "user"})
    assert a != one({"role": "user", "content": "e", "name": "n"})


# ---- which part changed ------------------------------------------------------
def _send_request(env, request, n, api_mode="chat_completions", prompt=1000, cached=1000, session_id="s"):
    """One call with a whole request, then the answer is recorded. Returns the observation row."""
    p = env.plugin
    ctx = dict(session_id=session_id, platform="cli", provider="p", model="m1", api_mode=api_mode,
               api_request_id=f"{session_id}:{session_id}:api:{n}", task_id=session_id)
    p._on_llm_request(request=request, **ctx)
    return p._record_response(ctx, {"usage": {"prompt_tokens": prompt, "cache_read_tokens": cached}},
                              1000.0 * n - 1, 1000.0 * n, True)


def _chat_request(**extra):
    return dict({"model": "m1", "messages": _msgs(10), "tool_choice": "auto",
                 "tools": [{"type": "function", "function": {"name": "search", "parameters": {}}}]}, **extra)


def _anthropic_request(**extra):
    return dict({"model": "m1", "messages": _msgs(10)[1:], "tool_choice": {"type": "auto"},
                 "system": [{"type": "text", "text": "You are helpful.", "cache_control": {"type": "ephemeral"}}],
                 "tools": [{"name": "search", "input_schema": {}}]}, **extra)


_SHAPES = [("chat_completions", _chat_request), ("anthropic_messages", _anthropic_request)]


@pytest.mark.parametrize("mode, make", _SHAPES)
def test_a_message_added_at_the_end_is_no_cause(env, mode, make):
    _send_request(env, make(), 1, mode)
    request = make()
    request["messages"] = [*request["messages"], {"role": "user", "content": "next"}]
    row = _send_request(env, request, 2, mode)
    assert row["cause"] is None and "part" not in row


@pytest.mark.parametrize("mode, make", _SHAPES)
@pytest.mark.parametrize("change", [{"tools": [{"name": "other"}]}, {"tool_choice": "none"}])
def test_changed_tools_are_named(env, mode, make, change):
    _send_request(env, make(), 1, mode)
    row = _send_request(env, make(**change), 2, mode)
    assert (row["cause"], row["part"]) == ("rewrite", "tools")
    assert "first_msg" not in row and "chars_before" not in row


@pytest.mark.parametrize("mode, request_, key, new", [
    ("anthropic_messages", _anthropic_request, "system", [{"type": "text", "text": "Be brief."}]),
    ("codex_responses", lambda **extra: dict({"input": _msgs(4)[1:], "instructions": "Help."}, **extra),
     "instructions", "Be brief."),
])
def test_a_changed_top_level_system_is_named(env, mode, request_, key, new):
    _send_request(env, request_(), 1, mode)
    row = _send_request(env, request_(**{key: new}), 2, mode)
    assert (row["cause"], row["part"]) == ("rewrite", "system")


def test_a_changed_system_message_is_named(env):
    _send_request(env, _chat_request(), 1)
    messages = [{"role": "system", "content": "Be brief."}, *_msgs(10)[1:]]
    row = _send_request(env, _chat_request(messages=messages), 2)
    assert row["part"] == "system" and "first_msg" not in row


def test_tools_win_over_system_and_system_over_messages(env):
    messages = [{"role": "system", "content": "Be brief."}, *_msgs(10, mid="other")[1:]]
    _send_request(env, _chat_request(), 1)
    assert _send_request(env, _chat_request(messages=messages, tools=[]), 2)["part"] == "tools"
    _send_request(env, _chat_request(), 3)
    assert _send_request(env, _chat_request(messages=messages), 4)["part"] == "system"


def test_moving_cache_markers_in_tools_and_system_are_not_a_change(env):
    _send_request(env, _anthropic_request(), 1, "anthropic_messages")
    row = _send_request(env, _anthropic_request(
        system=[{"type": "text", "text": "You are helpful."}],
        tools=[{"name": "search", "input_schema": {}, "cache_control": {"type": "ephemeral"}}]),
        2, "anthropic_messages")
    assert row["cause"] is None


def _chars(*messages):
    return sum(len(json.dumps(m, sort_keys=True, ensure_ascii=False, separators=(",", ":"))) for m in messages)


def test_an_edited_message_gives_its_place_and_size(env):
    _send_request(env, _chat_request(), 1)
    messages = _msgs(10)
    old = messages[3]  # index 0 is the system message: this is message 3
    messages[3] = {**old, "content": "short"}
    messages.append({"role": "user", "content": "next"})
    row = _send_request(env, _chat_request(messages=messages), 2)
    assert (row["cause"], row["part"], row["first_msg"], row["msgs_changed"]) == ("rewrite", "messages", 3, 1)
    assert (row["chars_before"], row["chars_after"]) == (_chars(old), _chars(messages[3]))
    assert env.plugin._load_observations()[-1]["first_msg"] == 3


def test_a_chat_cut_from_the_start_counts_the_removed_messages(env):
    _send_request(env, _chat_request(), 1)
    messages = _msgs(10)
    row = _send_request(env, _chat_request(messages=[messages[0], *messages[4:]]), 2)
    assert (row["part"], row["first_msg"], row["msgs_changed"]) == ("messages", 1, 3)
    assert (row["chars_before"], row["chars_after"]) == (_chars(*messages[1:4]), 0)


def test_a_chat_cut_at_the_end_counts_the_removed_messages(env):
    _send_request(env, _chat_request(), 1)
    messages = _msgs(10)
    row = _send_request(env, _chat_request(messages=messages[:9]), 2)
    assert (row["first_msg"], row["msgs_changed"], row["chars_after"]) == (9, 2, 0)


def test_messages_added_after_an_edited_last_one_are_not_counted_as_its_new_size(env):
    _send_request(env, _chat_request(), 1)
    messages = _msgs(10)
    messages[10] = {**messages[10], "content": "edited"}
    added = [{"role": "user", "content": "n" * 900}, {"role": "assistant", "content": "m" * 900}]
    row = _send_request(env, _chat_request(messages=messages + added), 2)
    assert (row["first_msg"], row["msgs_changed"], row["chars_after"]) == (10, 1, _chars(messages[10]))


def test_a_hash_that_raises_sends_the_message_with_no_part(env, monkeypatch):
    p = env.plugin
    _send_request(env, _chat_request(), 1)
    monkeypatch.setattr(p, "_fingerprint", lambda *a: 1 / 0)
    request = _chat_request(tools=[])
    assert p._on_llm_request(request=request, session_id="s", platform="cli", api_request_id="r") is None
    row = _send_request(env, request, 2)
    assert row["cause"] is None and "part" not in row
    _, called, _ = run_middleware(env, session_id="s", request=request)
    assert called


@pytest.mark.parametrize("mode, before, after", [
    ("chat_completions", {"reasoning_effort": "low"}, {"reasoning_effort": "high"}),
    ("chat_completions", {"verbosity": "low"}, {"verbosity": "high"}),
    ("chat_completions", {"extra_body": {"reasoning": {"enabled": True, "effort": "low"}}},
     {"extra_body": {"reasoning": {"enabled": False, "effort": "none"}}}),
    ("chat_completions", {"extra_body": {"thinking": {"type": "enabled"}}},
     {"extra_body": {"thinking": {"type": "disabled"}}}),
    ("chat_completions", {}, {"extra_body": {"think": False}}),
    ("chat_completions", {}, {"extra_body": {"thinking_config": {"thinking_budget": 100}}}),
    ("chat_completions", {}, {"extra_body": {"extra_body": {"google": {"thinking_config": {"thinking_budget": 1}}}}}),
    ("anthropic_messages", {"thinking": {"type": "enabled", "budget_tokens": 4000}},
     {"thinking": {"type": "enabled", "budget_tokens": 8000}}),
    ("anthropic_messages", {"output_config": {"effort": "low"}}, {"output_config": {"effort": "max"}}),
    ("codex_responses", {"reasoning": {"effort": "low"}}, {"reasoning": {"effort": "high"}}),
    ("bedrock_converse", {}, {"additionalModelRequestFields": {"thinking": {"type": "enabled"}}}),
])
def test_a_changed_reasoning_setting_is_named(env, mode, before, after):
    _send_request(env, _chat_request(**before), 1, mode)
    row = _send_request(env, _chat_request(**after), 2, mode)
    assert (row["cause"], row["part"]) == ("rewrite", "reasoning")


def test_other_request_settings_are_not_reasoning(env):
    _send_request(env, _chat_request(max_tokens=100, extra_body={"provider": {"only": ["a"]}}), 1)
    row = _send_request(env, _chat_request(max_tokens=900, extra_body={"provider": {"only": ["b"]}},
                                           output_config={"format": "json"}), 2)
    assert row["cause"] is None


def test_reasoning_comes_after_system_and_before_messages(env):
    messages = _msgs(10, mid="other")
    _send_request(env, _chat_request(), 1)
    row = _send_request(env, _chat_request(messages=messages, reasoning_effort="high"), 2)
    assert row["part"] == "reasoning"
    _send_request(env, _chat_request(), 3)
    system = [{"role": "system", "content": "Be brief."}, *_msgs(10)[1:]]
    assert _send_request(env, _chat_request(messages=system, reasoning_effort="high"), 4)["part"] == "system"


# ---- Hermes compaction -------------------------------------------------------
def _compacted(env, kind="summarize", session_id="s", **extra):
    env.plugin._on_post_compaction(session_id=session_id, old_session_id="", kind=kind, reason="manual", **extra)


@pytest.mark.parametrize("kind", ["summarize", "prune_tool_results"])
def test_the_change_after_a_hermes_compaction_is_named_once(env, kind):
    _send_request(env, _chat_request(), 1)
    _compacted(env, kind)
    row = _send_request(env, _chat_request(messages=_msgs(4)), 2)
    assert (row["cause"], row["part"]) == ("rewrite", "compaction")
    assert "first_msg" not in row and "msgs_changed" not in row
    assert "compacted" not in _rec(env)
    assert _send_request(env, _chat_request(messages=_msgs(2)), 3)["part"] == "messages"


def test_the_compaction_mark_waits_for_the_call_that_changed(env):
    _send_request(env, _chat_request(), 1)
    _compacted(env)
    assert _send_request(env, _chat_request(), 2)["cause"] is None
    assert _send_request(env, _chat_request(messages=_msgs(4)), 3)["part"] == "compaction"


def test_the_compaction_mark_is_dropped_by_a_call_with_nothing_to_compare(env):
    _send_request(env, _chat_request(), 1)
    rec = _rec(env)
    del rec["prefix"]
    put_session(env.plugin, "s", rec)
    _compacted(env)
    _send_request(env, _chat_request(messages=_msgs(4)), 2)  # its fingerprint is already the compacted chat
    assert _send_request(env, _chat_request(messages=_msgs(2)), 3)["part"] == "messages"


def test_an_unanswered_call_keeps_the_compaction_mark(env):
    _send_request(env, _chat_request(), 1)
    _compacted(env)
    env.plugin._on_llm_request(request=_chat_request(messages=_msgs(4)), session_id="s", task_id="s",
                               platform="cli", api_request_id="lost")
    assert _send_request(env, _chat_request(messages=_msgs(4)), 2)["part"] == "compaction"


@pytest.mark.parametrize("kwargs", [
    {"kind": "other"}, {"session_id": ""}, {"session_id": None}, {"session_id": "unseen"},
])
def test_a_compaction_with_nothing_to_mark_writes_nothing(env, kwargs):
    _send_request(env, _chat_request(), 1)
    before = sorted(f.name for f in env.plugin._sessions_dir().iterdir())
    _compacted(env, **kwargs)
    assert "compacted" not in _rec(env)
    assert sorted(f.name for f in env.plugin._sessions_dir().iterdir()) == before


def test_the_compaction_hook_never_raises(env, monkeypatch):
    monkeypatch.setattr(env.plugin, "_read_session", lambda sid: 1 / 0)
    _compacted(env)


def test_a_compaction_with_a_new_session_id_stays_as_before(env):
    """Rotation (in_place: false) is not handled: no mark; the first call after it is a background call
    to cacheguard (task_id is the old id), so no row and no chat file; the next one is a first call."""
    p = env.plugin
    _send_request(env, _chat_request(), 1, session_id="old")
    env.plugin._on_post_compaction(session_id="new", old_session_id="old", kind="summarize",
                                   reason="turn_start_threshold")
    assert "compacted" not in _rec(env, "old") and _rec(env, "new") == {}
    ctx = dict(session_id="new", task_id="old", platform="cli", provider="p", model="m1",
               api_mode="chat_completions", api_request_id="new:old:api:2")
    request = _chat_request(messages=_msgs(4))
    p._on_llm_request(request=request, **ctx)
    assert p._record_response(ctx, {"usage": {"prompt_tokens": 100, "cache_read_tokens": 0}},
                              1999.0, 2000.0, True) is None
    assert _rec(env, "new") == {}
    assert _send_request(env, request, 3, session_id="new")["cause"] == "start"


# ---- the result line names the part ------------------------------------------
@pytest.mark.parametrize("part, label", [
    ("tools", "tools changed"), ("system", "system changed"), ("messages", "messages changed"),
    ("compaction", "Hermes compacted"), ("reasoning", "reasoning changed"),
])
@pytest.mark.parametrize("prompt, read, text", [
    (195000, 0, "CGUARD 13:05 195k rebilled, "), (151000, 150000, None),
])
def test_the_result_line_names_the_changed_part(env, part, label, prompt, read, text):
    row = {"cause": "rewrite", "part": part, "prompt_tokens": prompt, "cache_read_tokens": read,
           "evaluable": False, "cold": None, "gap_s": 600.0}
    if part == "messages":
        row["first_msg"] = 12
    line = _line(env, row)
    assert line == (text + label + " — s1" if text else None)
    assert line is None or len(line.split(" — ")[0]) <= 45


def test_bedrock_cache_point_moving_between_calls_is_not_a_change(env):
    def converse(n, marked):  # Hermes adds a cachePoint block to the second-to-last message only
        out = [{"role": "user" if i % 2 == 0 else "assistant", "content": [{"text": f"m{i}"}]} for i in range(n)]
        out[marked]["content"].append({"cachePoint": {"type": "default"}})
        return out
    _call(env, converse(4, 2), 1)
    assert _call(env, converse(6, 4), 2)["cause"] is None


def _history(p):
    """A realistic chat: text and list contents, a tool call, a BLOCKED pair, notes on replies."""
    note = "\n\n" + p._PREFIX + " result: 5k reused"
    blocked = _blocked(p)
    return [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Plan the trip."},
        {"role": "assistant", "content": "Sure.\n\n- day 1\n- day 2" + note},
        {"role": "user", "content": [{"type": "text", "text": "Now list hotels"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Hotels:\n1. Ace\n2. Bay" + note}]},
        {"role": "user", "content": "Book the cheapest one."},
        {"role": "user", "content": p._WITHHELD},
        {"role": "assistant", "content": blocked},
        {"role": "user", "content": "Book the cheapest one."},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "search", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "result: 3 hotels\nprice: 80"},
        {"role": "assistant", "content": "Booked Ace." + note},
    ]


def _dump(items):
    return json.dumps(items, sort_keys=True)


def test_cleaning_twice_equals_cleaning_once(env):
    p = env.plugin
    raw = _history(p)
    once = p._clean_history(raw)
    assert once != raw  # the fixture really has lines to remove
    assert _dump(p._clean_history(once)) == _dump(once)


def test_cleaning_equal_inputs_gives_identical_bytes(env):
    p = env.plugin
    raw = _history(p)
    before = _dump(raw)
    first = _dump(p._clean_history(raw))
    assert _dump(p._clean_history(raw)) == first
    assert _dump(p._clean_history(_history(p))) == first
    assert _dump(raw) == before  # cleaning does not change the history it was given


def test_growing_history_keeps_identical_cleaned_prefix(env):
    p = env.plugin
    full = _history(p) + [
        {"role": "user", "content": "Thanks"},
        {"role": "assistant", "content": "Welcome." + "\n\n" + p._PREFIX + " result: 2k reused"},
        {"role": "user", "content": "Bye"},
        {"role": "user", "content": p._WITHHELD},
        {"role": "assistant", "content": _blocked(p)},
        {"role": "user", "content": "Bye"},
        {"role": "assistant", "content": "Bye!"},
    ]
    whole = p._clean_history(full)
    checked = 0
    # Cut only after an assistant reply: a BLOCKED pair removes the user message before it,
    # so a cut right after a user message is not a prefix the provider ever saw.
    for k in range(1, len(full) + 1):
        if full[k - 1]["role"] != "assistant":
            continue
        short = p._clean_history(full[:k])
        assert _dump(whole[:len(short)]) == _dump(short)
        checked += 1
    assert checked >= 5


def test_every_provider_return_is_recorded_before_intake_even_without_usage(env, monkeypatch):
    from types import SimpleNamespace
    p = env.plugin
    put_session(p, 's', {'last_api_ts': 1.0, 'model': 'p/m', 'api_mode': 'chat_completions'})
    now = [1000.0]
    monkeypatch.setattr(p.time, 'time', lambda: now[0])
    for i, response in enumerate((SimpleNamespace(usage=None, refusal=True),
                                  {'usage': None, 'finish_reason': 'length'}, object())):
        now[0] += 1000
        result = p._on_llm_execution(next_call=lambda response=response: response, request={}, session_id='s',
                                    model='m', provider='p', api_mode='chat_completions',
                                    api_request_id=str(i), api_call_count=2)
        assert result is response
    rows = p._load_observations()
    assert len(rows) == 3 and all(r['cause'] == 'usage_missing' for r in rows)
    assert all(r['prompt_tokens'] is None and r['cache_read_tokens'] is None for r in rows)


def install_normalizer(monkeypatch):
    from types import ModuleType, SimpleNamespace
    calls = []
    def normalize(raw, *, provider, api_mode):
        calls.append((raw, provider, api_mode))
        return SimpleNamespace(prompt_tokens=raw.get('prompt_tokens', 0),
                               cache_read_tokens=raw.get('cached', 0),
                               cache_write_tokens=raw.get('written', 0))
    mod = ModuleType('agent.usage_pricing')
    mod.normalize_usage = normalize
    monkeypatch.setitem(sys.modules, 'agent.usage_pricing', mod)
    return calls


def send(env, usage=None, **kw):
    from types import SimpleNamespace
    response = SimpleNamespace(usage=usage)
    payload = dict(request={}, session_id='s', model='m', provider='p', api_mode='chat_completions',
                   api_call_count=1, api_request_id='r')
    payload.update(kw)
    return env.plugin._on_llm_execution(next_call=lambda: response, **payload)


@pytest.mark.parametrize('task', ['background_review', 'security', 'memory', 'skills'])
def test_background_return_does_not_replace_main_baseline_or_timer(env, monkeypatch, task):
    install_normalizer(monkeypatch)
    p = env.plugin
    now = [100.0]
    monkeypatch.setattr(p.time, 'time', lambda: now[0])
    send(env, {'prompt_tokens': 18731, 'cached': 11776}, task_id='s')
    before = p._get_session('s')
    now[0] = 110.0
    send(env, {'prompt_tokens': 20944, 'cached': 18560}, task_id=task,
         api_request_id=f's:{task}:turn:api:1')
    after = p._get_session('s')
    assert after == before
    assert p._load_observations() == []  # the background call left no row
    now[0] = 200.0
    send(env, {'prompt_tokens': 18752, 'cached': 18560}, task_id='s')
    rows = p._load_observations()
    row = rows[-1]
    assert len(rows) == 1 and row['gap_s'] == 100.0 and row['prev_prompt_tokens'] == 18731
    verdict = p.evaluate_observations(rows)[-1]
    assert row['cause'] is None and verdict['evaluable'] and not verdict['cold']


@pytest.mark.parametrize('cached', [40000, 640])
def test_background_cache_read_does_not_move_the_main_chat(env, monkeypatch, cached):
    install_normalizer(monkeypatch)
    p = env.plugin
    now = [100.0]
    monkeypatch.setattr(p.time, 'time', lambda: now[0])
    send(env, {'prompt_tokens': 50000, 'cached': 49000}, task_id='s')
    before = p._get_session('s')
    now[0] = 100.0 + 1800
    send(env, {'prompt_tokens': 52000, 'cached': cached}, task_id='review')
    assert p._get_session('s') == before
    now[0] = 100.0 + 1860
    send(env, {'prompt_tokens': 50500, 'cached': 50000}, task_id='s')
    assert p._load_observations()[-1]['gap_s'] == 1860.0  # stats measure the pause between main calls


def test_background_calls_never_show_main_guard(env, monkeypatch):
    install_normalizer(monkeypatch)
    seed_session(env, ago=3600, prompt_tokens=60000)
    before = env.plugin._get_session('s1')
    send(env, {'prompt_tokens': 61000, 'cached': 0}, session_id='s1', task_id='security',
         model='other-model', request=big_request(), api_request_id='s1:security:turn:api:1')
    assert env.plugin._get_session('s1') == before
    assert not env.notices


def test_background_returns_without_usage_and_concurrent_returns_are_preserved(env, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    install_normalizer(monkeypatch)
    p = env.plugin
    send(env, {'prompt_tokens':18731, 'cached':11776}, task_id='s')
    before = p._get_session('s')
    send(env, None, task_id='memory')
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: send(env, {'prompt_tokens':21000+i,'cached':19000},
                                    task_id=f'worker-{i}',api_request_id=f'worker-{i}'),range(12)))
    assert p._load_observations() == []  # no background call leaves a row
    after = p._get_session('s')
    assert after == before


def test_main_task_identity_wins_over_arbitrary_or_conflicting_request_id(env, monkeypatch):
    install_normalizer(monkeypatch)
    send(env, {'prompt_tokens':100,'cached':90}, task_id='s',
         api_request_id='s:worker:turn:api:1')
    # The recorder trusts the explicit current task identity, not an ID inference.
    assert env.plugin._get_session('s')['prompt_tokens'] == 100


def test_present_empty_usage_stays_zero_and_missing_usage_stays_null(env, monkeypatch):
    calls = install_normalizer(monkeypatch)
    p = env.plugin
    put_session(p, 's', {'last_api_ts': 1.0, 'model': 'p/m', 'api_mode': 'chat_completions'})
    now = [1000.0]
    monkeypatch.setattr(p.time, 'time', lambda: now[0])
    send(env, {})
    now[0] += 1000
    send(env, None)
    rows = env.plugin._load_observations()
    assert rows[0]['prompt_tokens'] == rows[0]['cache_read_tokens'] == rows[0]['cache_write_tokens'] == 0
    assert rows[1]['prompt_tokens'] is rows[1]['cache_read_tokens'] is rows[1]['cache_write_tokens'] is None
    assert len(calls) == 1


def test_post_call_storage_error_never_replays_provider(env, monkeypatch):
    install_normalizer(monkeypatch)
    p = env.plugin
    called = []
    response = {'usage': {'prompt_tokens': 5}}
    def fail(*a):
        raise OSError('disk failed')
    monkeypatch.setattr(p, '_write_observation', fail)
    result = p._on_llm_execution(next_call=lambda: (called.append(1), response)[1], request={},
                                session_id='s', model='m', provider='p', api_call_count=2)
    assert result is response and called == [1]


def test_error_recording_the_reply_still_returns_it_without_a_second_call(env, monkeypatch):
    seen = []
    monkeypatch.setattr(env.plugin, "_record_response", lambda *a: (seen.append(1), 1 / 0))
    out, calls, sentinel = _run_counting(env)
    assert seen == [1] and calls == 1 and out is sentinel


def test_failed_attempt_is_not_recorded_and_retry_return_is_recorded(env, monkeypatch):
    import pytest
    install_normalizer(monkeypatch)
    p = env.plugin
    def fail():
        raise RuntimeError('provider failed')
    with pytest.raises(RuntimeError, match='provider failed'):
        p._on_llm_execution(next_call=fail, request={}, session_id='s', api_request_id='retry')
    assert p._load_observations() == []
    put_session(p, 's', {'last_api_ts': 1.0, 'model': 'p/m', 'api_mode': 'chat_completions'})
    send(env, {'prompt_tokens': 100}, api_request_id='retry')
    assert len(p._load_observations()) == 1


def test_concurrent_returns_have_complete_rows_and_atomic_session_state(env, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    install_normalizer(monkeypatch)
    for i in range(30):
        put_session(env.plugin, f's{i}', {'last_api_ts': 1.0, 'model': 'p/m', 'api_mode': 'chat_completions'})
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: send(env, {'prompt_tokens': 100 + i, 'cached': 90}, session_id=f's{i}',
                                    api_call_count=2, api_request_id=str(i)), range(30)))
    rows = env.plugin._load_observations()
    assert len(rows) == 30 and len({r['ts'] for r in rows}) > 1 and {r['prompt_tokens'] for r in rows} == set(range(100, 130))
    for i in range(30):
        rec = env.plugin._get_session(f's{i}')
        assert rec['prompt_tokens'] == 100 + i and rec['last_api_ts'] in {r['ts'] for r in rows}
    assert not list((env.home/'cacheguard/sessions').glob('*.tmp'))


# -------------------------------- history cleaning: old BLOCKED replies and withheld lines --

HELD = "[Message withheld: a pre_llm_call policy hook blocked it.]"
RETRY_LINE = "\nTo send it anyway: /retry, or send it again.\nOr start /new and paste it. Session ID: s1"


def _marks(env, *texts):
    """Write blocked.json the way an older version did: the hashes of its provider BLOCKED replies."""
    (env.plugin._state_dir() / "blocked.json").write_text(
        json.dumps({"hashes": [env.plugin._text_hash(text.strip()) for text in texts]}), encoding="utf-8")


def test_a_pause_alone_sends(env):
    seed_session(env, ago=3600, prompt_tokens=60000)
    out, called, sentinel = run_middleware(env)
    assert called and out is sentinel


def test_clean_history_drops_a_withheld_message_and_our_reply(env):
    reply = env.plugin._BLOCKED_PREFIX + "model changed p/old → p/new · ~60k tokens may be rebilled" + RETRY_LINE
    items = [
        {"role": "user", "content": "hello"}, {"role": "assistant", "content": "pong"},
        {"role": "user", "content": HELD}, {"role": "assistant", "content": reply},
        {"role": "user", "content": "question two"},
    ]
    assert env.plugin._clean_history(items) == [items[0], items[1], items[4]]
    request = {"messages": items}
    out = env.plugin._on_llm_request(request=request, session_id="s1", platform="cli")
    assert out["request"]["messages"] == [items[0], items[1], items[4]]
    assert "withheld" not in json.dumps(out["request"])


def test_clean_history_drops_the_web_ui_typed_row_too(env):
    """The web UI saves the typed text, then the placeholder, then the BLOCKED reply: both rows go."""
    reply = env.plugin._BLOCKED_PREFIX + "model changed p/old → p/new · ~60k tokens may be rebilled" + RETRY_LINE
    items = [
        {"role": "user", "content": "hello"}, {"role": "assistant", "content": "pong"},
        {"role": "user", "content": "boooo23"}, {"role": "user", "content": HELD},
        {"role": "assistant", "content": reply}, {"role": "user", "content": "question two"},
    ]
    assert env.plugin._clean_history(items) == [items[0], items[1], items[5]]


def test_clean_history_drops_only_the_withheld_row_and_the_typed_row_above(env):
    reply = env.plugin._BLOCKED_PREFIX + "model changed p/old → p/new · ~60k tokens may be rebilled" + RETRY_LINE
    items = [{"role": "user", "content": "unanswered"}, {"role": "user", "content": "typed"},
             {"role": "user", "content": HELD}, {"role": "assistant", "content": reply}]
    assert env.plugin._clean_history(items) == [items[0]]


def test_withheld_line_matches_hermes_text(env):
    assert HELD == env.plugin._WITHHELD


@pytest.mark.parametrize("content, want", [
    ("second\n\n[Workspace::v1: /w]\n" + HELD, "second"),
    ("second\n\n" + HELD, "second"),
    ("a\n\nb\n\n" + HELD, "a\n\nb"),
])
def test_clean_history_cuts_the_withheld_line_out_of_a_merged_row(env, content, want):
    row = {"role": "user", "content": content, "extra": 1}
    out = env.plugin._clean_history([row])
    assert out == [{"role": "user", "content": want, "extra": 1}]
    assert row["content"] == content  # the input is not changed


def test_clean_history_cuts_the_withheld_line_out_of_text_parts(env):
    row = {"role": "user", "content": [{"type": "text", "text": "second\n\n" + HELD,
                                        "cache_control": {"type": "ephemeral"}}]}
    out = env.plugin._clean_history([row])
    assert out == [{"role": "user", "content": [{"type": "text", "text": "second",
                                                 "cache_control": {"type": "ephemeral"}}]}]
    assert row["content"][0]["text"] == "second\n\n" + HELD
    row = {"role": "user", "content": [{"type": "input_text", "text": "second\n\n" + HELD}]}
    assert env.plugin._clean_history([row])[0]["content"] == [{"type": "input_text", "text": "second"}]


def test_clean_history_drops_a_part_that_was_only_the_withheld_line(env):
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}
    row = {"role": "user", "content": [{"type": "text", "text": "look"}, image, {"type": "text", "text": HELD}]}
    assert env.plugin._clean_history([row])[0]["content"] == [{"type": "text", "text": "look"}, image]


def test_clean_history_keeps_a_row_that_is_only_the_withheld_line(env):
    rows = [{"role": "user", "content": HELD}, {"role": "user", "content": "[Workspace::v1: /w]\n" + HELD},
            {"role": "user", "content": [{"type": "text", "text": HELD}]}]
    out = env.plugin._clean_history(rows)
    assert all(a is b for a, b in zip(out, rows, strict=True))


def test_clean_history_leaves_other_rows_alone(env):
    rows = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "pong " + HELD},
            {"role": "assistant", "content": "x\n\n" + HELD},
            {"role": "tool", "tool_call_id": "c1", "content": "x\n\n" + HELD},
            {"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    out = env.plugin._clean_history(rows)
    assert all(a is b for a, b in zip(out, rows, strict=True))


def test_clean_history_drops_a_merged_row_above_a_blocked_reply(env):
    reply = env.plugin._BLOCKED_PREFIX + "model changed p/old → p/new · ~60k tokens may be rebilled" + RETRY_LINE
    items = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "pong"},
             {"role": "user", "content": "x\n\n" + HELD}, {"role": "assistant", "content": reply},
             {"role": "user", "content": "next"}]
    assert env.plugin._clean_history(items) == [items[0], items[1], items[4]]


def test_llm_request_returns_the_request_without_the_withheld_line(env):
    items = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "pong"},
             {"role": "user", "content": "second\n\n" + HELD}]
    out = env.plugin._on_llm_request(request={"messages": items}, session_id="s1", platform="cli")
    assert out["request"]["messages"] == [items[0], items[1], {"role": "user", "content": "second"}]
    assert env.plugin._on_llm_request(request={"messages": items[:2]}, session_id="s1", platform="cli") is None


# ------------------------------------- llm_request: old provider BLOCKED replies --


def _clean(env, messages, session_id="s1"):
    out = env.plugin._on_llm_request(request={"messages": messages}, session_id=session_id, task_id=session_id,
                                     platform="cli")
    return out["request"]["messages"] if out else messages


@pytest.mark.parametrize("as_parts", [False, True])
def test_the_model_never_sees_an_old_provider_block(env, as_parts):
    """A blocked.json left by an older version still names its provider BLOCKED replies."""
    text = _blocked(env.plugin)
    _marks(env, text)
    content = [{"type": "text", "text": text}] if as_parts else text + "\n"
    keep = [{"role": "system", "content": "s"}, {"role": "user", "content": "one"}, {"role": "assistant", "content": "two"}]
    pair = [{"role": "user", "content": "SECRET"}, {"role": "assistant", "content": content}]
    after = [{"role": "user", "content": "three"}]
    # also from another chat id (/branch copies the history): the mark is in a file
    assert _clean(env, keep + pair + after, "branched") == keep + after


def test_a_reply_that_only_looks_like_a_provider_block_is_kept(env):
    text = _blocked(env.plugin)
    _marks(env, text)
    messages = [{"role": "user", "content": "quote it"},
                {"role": "assistant", "content": "[CACHEGUARD] BLOCKED · other text"},
                {"role": "user", "content": "again"},
                {"role": "assistant", "content": "It said: " + text}]
    assert _clean(env, messages) == messages


def test_only_the_message_before_a_provider_block_goes_with_it(env):
    text = _blocked(env.plugin)
    _marks(env, text)
    messages = [{"role": "tool", "tool_call_id": "1", "content": "r"}, {"role": "assistant", "content": text}]
    assert _clean(env, messages) == messages[:1]


@pytest.mark.parametrize("content", ["", "not json", "{}", '{"hashes": 3}'])
def test_a_broken_mark_file_leaves_the_other_cleaning_working(env, content):
    (env.plugin._state_dir() / "blocked.json").write_text(content)
    messages = [{"role": "user", "content": "a"}, {"role": "user", "content": HELD},
                {"role": "assistant", "content": "[CACHEGUARD] BLOCKED · x"}, {"role": "user", "content": "b"}]
    assert _clean(env, messages) == [messages[-1]]


# ---- the hygiene cut and the loss line --------------------------------------
def test_the_hygiene_cut_is_filed_as_the_messages_part(env):
    """Each first call of a turn drops the oldest messages: only system + tools are read (2026-11-04 case)."""
    p = env.plugin
    _send_request(env, _chat_request(), 1, prompt=200000, cached=200000)
    messages = _msgs(10)
    row = _send_request(env, _chat_request(messages=[messages[0], *messages[4:]]), 2, prompt=195000, cached=15360)
    assert (row["cause"], row["part"], row["first_msg"]) == ("rewrite", "messages", 1)
    verdict = p.evaluate_observations([row])[0]
    assert p._lost_tokens(verdict) == ("messages changed", 195000 - 15360)


def _quick_call(env, prompt, cached, ts_gap=30, **extra):
    """The first call fills the session, then the call under test, ts_gap seconds later. Returns its verdict."""
    p = env.plugin
    ctx = dict(session_id="s", platform="cli", provider="p", model="m1", api_mode="chat_completions",
               task_id="s", **extra)
    request = _chat_request()
    for i, (pr, ca) in enumerate([(prompt, prompt), (prompt, cached)], 1):
        p._on_llm_request(request=request, api_request_id=f"s:s:api:{i}", **ctx)
        row = p._record_response(ctx, {"usage": {"prompt_tokens": pr, "cache_read_tokens": ca}},
                                 1000.0 + ts_gap * i - 1, 1000.0 + ts_gap * i, True)
    return row


def test_a_loss_at_a_short_pause_gets_a_result_line(env):
    p = env.plugin
    verdict = _quick_call(env, 60000, 30000)  # 30k lost, 29 s gap: nothing explains it
    assert p._lost_tokens(verdict) == ("unexplained", 30000)


def test_a_small_loss_gets_no_result_line(env):
    assert env.plugin._lost_tokens(_quick_call(env, 60000, 55000)) is None  # 5k of 60k: not a loss


def test_a_2k_chat_loss_gets_a_result_line(env):
    assert env.plugin._lost_tokens(_quick_call(env, 2000, 100)) == ("unexplained", 1900)


# ---- review fixes: off group, small chats, Hermes' own return, labels --------
def _model_change(env, monkeypatch, *, prompt=60000, **cfg):
    """A call on m1, then one on m2 that reloads everything. Returns env.posted."""
    from types import SimpleNamespace
    env.config.update(cfg)
    clock = [100.0]
    monkeypatch.setattr(env.plugin.time, "time", lambda: clock[0])
    _send_observed(env, session_id="s1", model="m1", provider="p", usage=_usage(prompt, prompt - 1000))
    clock[0] += 10
    response = SimpleNamespace(usage=_usage(prompt, 0))
    env.plugin._on_llm_execution(next_call=lambda: response, request=big_request(), session_id="s1",
                                 model="m2", provider="p", api_call_count=1,
                                 api_mode="chat_completions", platform="cli")
    _reply(env)
    return env.posted


def test_model_change_line_is_not_shown_in_mode_log(env, monkeypatch):
    assert _model_change(env, monkeypatch, mode="log") == []


def test_model_change_line_is_shown_in_a_small_chat(env, monkeypatch):
    assert _model_change(env, monkeypatch, prompt=3000) == ["CGUARD 13:05 3k rebilled, model changed — s1"]


def test_model_change_line_is_shown_in_a_big_chat(env, monkeypatch):
    assert _model_change(env, monkeypatch) == ["CGUARD 13:05 60k rebilled, model changed — s1"]


def test_unnamed_rewrite_label(env):
    row = _short_row(cause="rewrite", evaluable=False, cache_read_tokens=0)
    assert _line(env, row) == "CGUARD 13:05 60k rebilled, context changed — s1"


def test_a_message_inserted_in_the_middle_counts(env):
    _send_request(env, _chat_request(), 1)
    messages = _msgs(10)
    inserted = messages[:5] + [{"role": "user", "content": "steer " * 50}] + messages[5:]
    row = _send_request(env, _chat_request(messages=inserted), 2)
    assert (row["first_msg"], row["msgs_changed"], row["chars_before"]) == (5, 1, 0)
    assert row["chars_after"] > 0


def test_micro_summarize_marks_the_chat_as_compacted(env):
    _send_request(env, _chat_request(), 1)
    _compacted(env, "micro_summarize")
    assert _send_request(env, _chat_request(messages=_msgs(4)), 2)["part"] == "compaction"


# ------------------------------------------------------------ usage --


@pytest.mark.parametrize("mode", ["log", "on"])
def test_a_watched_call_is_counted_in_the_usage_counter(env, mode):
    env.config["mode"] = mode
    _send_observed(env, session_id="s1", model="m1", provider="p", usage=_usage(60000, 59000))
    day = env.plugin._usage_day(time.time())
    assert env.plugin._usage_by_day() == ({day: 1}, {day: 60000})


@pytest.mark.parametrize("platform", ["cron", "kanban", "api_server"])
def test_an_unattended_call_is_not_counted_as_usage(env, platform):
    _send_observed(env, session_id="s1", model="m1", provider="p", platform=platform, usage=_usage(60000, 59000))
    assert env.plugin._usage_by_day() == ({}, {})


def test_a_background_call_of_a_chat_is_not_counted_as_usage(env):
    _send_observed(env, session_id="s1", task_id="review", model="m1", provider="p", usage=_usage(60000, 59000))
    assert env.plugin._usage_by_day() == ({}, {})


def test_a_usage_write_error_does_not_reach_the_call(env, monkeypatch):
    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(env.plugin.os, "replace", fail)
    out = _send_observed(env, session_id="s1", model="m1", provider="p", usage=_usage(60000, 59000))
    assert out is not None  # the provider's answer came back
    assert env.plugin._usage_by_day() == ({}, {})
