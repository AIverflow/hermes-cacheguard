"""Tests of measure.py: observations, verdicts, causes, TTL 10%."""
import json

import pytest
from conftest import _gap_rows, _journal_row, _warmup, exact_row, observation


def test_cache_lost_is_one_rule_for_every_turn(env):
    assert env.plugin._cache_lost(30, 100) and not env.plugin._cache_lost(29, 100)


def test_unknown_domain_never_produces_a_verdict(env):
    rows = [exact_row(api_mode=None, cause=None),
            exact_row(model='unknown/m', cause=None), exact_row(model='p/unknown', cause=None)]
    assert all(not r['evaluable'] for r in env.plugin.evaluate_observations(rows))


def test_malformed_new_domain_is_skipped_with_visible_diagnostic(env):
    p = env.plugin
    p._obs_path().write_text(json.dumps(exact_row(api_mode=None, cause=None)) + '\n'
                             + json.dumps(exact_row()) + '\n')
    assert len(p._load_observations()) == 1
    assert 'some records were damaged and skipped' in p._health_text()


def attempt(**overrides):
    data = {
        "ts": 20, "dispatch_ts": 15, "session_id": "s", "model": "p/m",
        "api_mode": "anthropic", "api_request_id": "r",
        "prompt_tokens": 100, "cache_read_tokens": 90, "cache_write_tokens": 0,
    }
    data.update(overrides)
    return data


def exact_session(**overrides):
    data = {"last_api_ts": 10, "model": "p/m", "api_mode": "anthropic"}
    data.update(overrides)
    return data


def test_model_key_qualifies_missing_provider(env):
    assert env.plugin._model_key("", "m") == "unknown/m"


def test_detection_returns_exact_schema_and_marks_first_call_start(env):
    row = env.plugin.detect_observation({"session": {}}, attempt())
    assert list(row) == ["ts", "model", "api_mode", "gap_s",
                         "prompt_tokens", "cache_read_tokens", "cache_write_tokens",
                         "prev_prompt_tokens", "cause"]
    assert row["gap_s"] is None and row["prev_prompt_tokens"] is None and row["cause"] == "start"


def test_detection_uses_previous_domain_prompt_and_response_to_dispatch_gap(env):
    state = {"session": exact_session(prompt_tokens=100)}
    row = env.plugin.detect_observation(state, attempt(dispatch_ts=17, ts=21))
    assert row["gap_s"] == 7 and row["prev_prompt_tokens"] == 100 and row["cause"] is None


def test_detection_usage_missing_wins_and_nulls_all_usage(env):
    row = env.plugin.detect_observation(
        {"session": exact_session(prompt_tokens=100)},
        attempt(prompt_tokens=None, cache_read_tokens=None, cache_write_tokens=None),
    )
    assert row["cause"] == "usage_missing"
    assert row["prompt_tokens"] is row["cache_read_tokens"] is row["cache_write_tokens"] is None


def test_detection_marks_rewrite_and_api_mode_switch(env):
    state = {"session": exact_session(prompt_tokens=100)}
    shrink = env.plugin.detect_observation(state, attempt(prompt_tokens=80))
    mode = env.plugin.detect_observation(state, attempt(api_mode="openai", model="p/m"))
    assert shrink["cause"] == "rewrite"
    assert mode["cause"] == "model_switch" and mode["prev_prompt_tokens"] is None and mode["gap_s"] == 5


def test_small_trim_after_long_pause_is_judged_for_cache_loss(env):
    state = {"session": exact_session(last_api_ts=10, prompt_tokens=85179)}
    row = env.plugin.detect_observation(state, attempt(prompt_tokens=85013, cache_read_tokens=25275,
                                                       dispatch_ts=3942, ts=3943))
    assert row["cause"] is None and row["gap_s"] == 3932
    verdict = env.plugin.evaluate_observations([exact_row(prompt_tokens=85179), row])[-1]
    assert env.plugin._lost_tokens(verdict) == ("pause", verdict["miss_delta"])
    assert verdict["miss_delta"] > 50000


def test_two_percent_trim_with_full_cache_read_is_judged_as_reused(env):
    state = {"session": exact_session(last_api_ts=10, prompt_tokens=85179)}
    row = env.plugin.detect_observation(state, attempt(prompt_tokens=83475, cache_read_tokens=83000))
    assert row["cause"] is None
    verdict = env.plugin.evaluate_observations([exact_row(prompt_tokens=85179), row])[-1]
    assert env.plugin._lost_tokens(verdict) is None


def test_twenty_percent_drop_is_still_context_changed(env):
    state = {"session": exact_session(last_api_ts=10, prompt_tokens=85179)}
    row = env.plugin.detect_observation(state, attempt(prompt_tokens=68143, cache_read_tokens=68000))
    assert row["cause"] == "rewrite"
    verdict = env.plugin.evaluate_observations([exact_row(prompt_tokens=85179), row])[-1]
    assert env.plugin._lost_tokens(verdict) is None  # reloaded 143 of 68143: the cache was kept


def test_legacy_session_state_has_no_exact_baseline(env):
    row = env.plugin.detect_observation(
        {"session": {"last_api_ts": 10, "model": "p/m", "prompt_tokens": 100}}, attempt()
    )
    assert row["gap_s"] is None and row["prev_prompt_tokens"] is None and row["cause"] == "start"


def test_evaluation_classifies_delta_at_thirty_percent_and_is_read_only(env):
    rows = [exact_row(), exact_row(ts=20, cause=None, prev_prompt_tokens=100, prompt_tokens=110,
                                  cache_read_tokens=69)]
    snapshot = [dict(r) for r in rows]
    result = env.plugin.evaluate_observations(rows)
    assert result[1]["evaluable"] is True and result[1]["miss_delta"] == 31 and result[1]["cold"] is True
    assert rows == snapshot


def test_zero_uses_two_profile_wide_hits_across_sessions(env):
    positives = [exact_row(ts=i, cache_read_tokens=90) for i in range(2)]
    target = exact_row(ts=4, cause=None, cache_read_tokens=0, prev_prompt_tokens=100)
    result = env.plugin.evaluate_observations(positives + [target])[-1]
    assert result["evaluable"] is True and result["miss_delta"] == 100 and result["cold"] is True
    assert result["needs_hits"] == 0
    unpromoted = env.plugin.evaluate_observations([exact_row(cache_read_tokens=90), target])[-1]
    assert unpromoted["evaluable"] is False and unpromoted["cold"] is None and unpromoted["needs_hits"] == 1


def test_noncomparable_rows_are_non_evaluable(env):
    failed = exact_row(ts=2, cause="start", prev_prompt_tokens=100)
    (failed_result,) = env.plugin.evaluate_observations([failed])
    assert failed_result["evaluable"] is False and failed_result["cold"] is None


def test_zero_baseline_and_missing_usage_do_not_score(env):
    zero = exact_row(cause=None, prev_prompt_tokens=0)
    missing = exact_row(cause="usage_missing", prompt_tokens=None, cache_read_tokens=None)
    results = env.plugin.evaluate_observations([zero, missing])
    assert all(not row["evaluable"] and row["miss_delta"] is None and row["cold"] is None for row in results)


def test_missing_usage_keeps_the_last_known_prompt_as_baseline(env):
    # The session file keeps the last prompt that was reported: a call without usage does not replace it.
    state = {"session": exact_session(last_api_ts=12, prompt_tokens=145)}
    after = env.plugin.detect_observation(state, attempt(prompt_tokens=150, dispatch_ts=13))
    assert after["cause"] is None and after["prev_prompt_tokens"] == 145


def test_model_switch_has_no_baseline_from_the_old_model(env):
    state = {"session": exact_session(model="q/m", last_api_ts=12, prompt_tokens=80)}
    back = env.plugin.detect_observation(state, attempt(model="p/m", prompt_tokens=190, dispatch_ts=15))
    assert back["cause"] == "model_switch" and back["prev_prompt_tokens"] is None and back["gap_s"] == 3


def test_api_mode_switch_has_no_baseline_from_the_old_mode(env):
    state = {"session": exact_session(api_mode="openai", last_api_ts=12, prompt_tokens=145)}
    back = env.plugin.detect_observation(state, attempt(api_mode="anthropic", dispatch_ts=15))
    assert back["cause"] == "model_switch" and back["prev_prompt_tokens"] is None


def test_gap_requires_finite_exact_session_timestamp_and_clamps_negative(env):
    for bad_ts in (None, float("nan"), float("inf"), -1):
        row = env.plugin.detect_observation(
            {"session": exact_session(last_api_ts=bad_ts, prompt_tokens=100)}, attempt()
        )
        assert row["gap_s"] is None and row["prev_prompt_tokens"] is None and row["cause"] == "start"
    empty_mode = env.plugin.detect_observation(
        {"session": exact_session(api_mode="", prompt_tokens=100)}, attempt()
    )
    assert empty_mode["gap_s"] is None and empty_mode["prev_prompt_tokens"] is None
    negative = env.plugin.detect_observation(
        {"session": exact_session(last_api_ts=20, prompt_tokens=100)}, attempt(dispatch_ts=15)
    )
    assert negative["gap_s"] == 0
    nonfinite_dispatch = env.plugin.detect_observation(
        {"session": exact_session(prompt_tokens=100)}, attempt(dispatch_ts=float("nan"))
    )
    assert nonfinite_dispatch["gap_s"] is None


@pytest.mark.parametrize('other_fields', [
    {'model': 'q/m'}, {'model': 'p/other'}, {'api_mode': 'openai'},
])
def test_promotion_excludes_legacy_and_other_routes(env, other_fields):
    old = {"model": "p/m", "cache_read_tokens": 90}
    other = exact_row(cache_read_tokens=90, **other_fields)
    rows = [old, other, exact_row(cache_read_tokens=90),
            exact_row(cause=None, cache_read_tokens=0, prev_prompt_tokens=100)]
    candidate = env.plugin.evaluate_observations(rows)[-1]
    assert not candidate["evaluable"]


def test_zero_target_does_not_count_its_own_or_later_positive_reads(env):
    target = exact_row(ts=1, cause=None, cache_read_tokens=0, prev_prompt_tokens=100)
    later = [exact_row(ts=i, cache_read_tokens=90) for i in range(2, 5)]
    result = env.plugin.evaluate_observations([target, *later])[0]
    assert not result["evaluable"] and result["miss_delta"] is None


def test_verdict_exact_threshold_and_floored_deficit(env):
    at_threshold = exact_row(cause=None, prev_prompt_tokens=100, cache_read_tokens=70)
    below_threshold = exact_row(cause=None, prev_prompt_tokens=100, cache_read_tokens=71)
    overread = exact_row(cause=None, prev_prompt_tokens=100, cache_read_tokens=110)
    result = env.plugin.evaluate_observations([at_threshold, below_threshold, overread])
    assert result[0]["cold"] is True and result[0]["miss_delta"] == 30
    assert result[1]["cold"] is False and result[1]["miss_delta"] == 29
    assert result[2]["cold"] is False and result[2]["miss_delta"] == 0


@pytest.mark.parametrize("count,text", [
    (0, "0"), (999, "999"), (1000, "1k"), (1499, "1k"), (1500, "2k"), (23_400, "23k"),
    (999_499, "999k"), (999_500, "1.0M"), (1_234_567, "1.2M")])
def test_short_tokens(env, count, text):
    assert env.plugin._short_tokens(count) == text


def test_a_change_after_a_long_pause_is_filed_under_its_cause(env):
    # No relabelling as `pause`: the cache loss goes to the change that is named.
    rows = [
        exact_row(cause="model_switch", gap_s=7200, prompt_tokens=1000, cache_read_tokens=0),
        exact_row(cause="rewrite", part="tools", gap_s=7200, prompt_tokens=1000, cache_read_tokens=0),
        exact_row(cause="rewrite", gap_s=7200, prompt_tokens=1000, cache_read_tokens=0, prev_prompt_tokens=1000),
    ]
    assert [env.plugin._lost_tokens(r) for r in rows] == [
        ("model changed", 1000), ("tools changed", 1000), ("context changed", 1000)]


def test_a_loss_with_no_cause_is_pause_or_unexplained(env):
    lost = dict(cause=None, prompt_tokens=1000, cache_read_tokens=0, prev_prompt_tokens=1000, evaluable=True, cold=True,
                miss_delta=1000)
    assert env.plugin._lost_tokens(exact_row(gap_s=60, **lost)) == ("pause", 1000)
    assert env.plugin._lost_tokens(exact_row(gap_s=59, **lost)) == ("unexplained", 1000)


@pytest.mark.parametrize("row, expected", [
    (exact_row(cause=None, prev_prompt_tokens=2000, prompt_tokens=2000, cache_read_tokens=0), True),  # a 2k loss counts
    (exact_row(cause=None, prev_prompt_tokens=2000, prompt_tokens=2000, cache_read_tokens=2000), False),
    (exact_row(cause="model_switch", prompt_tokens=2000, cache_read_tokens=0), True),
    (exact_row(cause="model_switch", prompt_tokens=2000, cache_read_tokens=2000), False),
    (exact_row(cause="start", prompt_tokens=2000, cache_read_tokens=0), False),
    (exact_row(cause="usage_missing", prompt_tokens=None, cache_read_tokens=None, cache_write_tokens=None), False),
])
def test_maybe_lost_is_a_cheap_look_with_no_size_floor(env, row, expected):
    assert env.plugin._maybe_lost(row) is expected


# ---- suggested pause column -------------------------------------------------
def test_rebilled_count_is_capped_by_what_was_sent(env):
    rows = [observation(prompt=95000, read=1, expected=100000)]
    verdict = env.plugin.evaluate_observations(rows)[0]
    assert verdict['evaluable'] and verdict['cold']
    assert verdict['miss_delta'] <= 94999
    assert env.plugin._lost_tokens(verdict) == ("pause", verdict['miss_delta'])


def test_loss_blocks_are_monotone_and_merge_a_violating_pair(env):
    blocks = env.plugin._loss_blocks([(100, True), (200, False), (300, False), (400, True)])
    assert [(b[0], b[1], b[3]) for b in blocks] == [(100, 300, 3), (400, 400, 1)]
    assert blocks[0][2] == pytest.approx(1 / 3) and blocks[1][2] == 1.0
    shares = [b[2] for b in env.plugin._loss_blocks(
        [(g, (g * 7) % 3 == 0) for g in range(60, 1000, 13)])]
    assert shares == sorted(shares)
    assert env.plugin._loss_blocks([]) == []


def test_loss_blocks_without_violation_stay_apart(env):
    blocks = env.plugin._loss_blocks([(100, False), (200, False), (300, True)])
    assert [(b[0], b[1], b[2]) for b in blocks] == [(100, 100, 0.0), (200, 200, 0.0), (300, 300, 1.0)]


def test_short_pause_text(env):
    f = env.plugin._short_pause
    assert [f(s) for s in (300, 960, 3600, 4800, 3660, 7200)] == ["5m", "16m", "1h", "1h20", "1h01", "2h"]


def test_suggested_pause_all_kept_is_the_longest_pause_with_plus(env):
    pts = [(300.0 + 60 * i, False) for i in range(25)]
    assert env.plugin._suggested_pause(pts) == "25m+"  # the 5th longest pause: 5 calls reach it


def test_suggested_pause_needs_five_calls_at_or_past_it(env):
    pts = [(60.0 + i, False) for i in range(19)] + [(3 * 3600.0, False)]
    assert env.plugin._suggested_pause(pts) == "1m+"  # one call at 3 h is not enough


def test_suggested_pause_has_no_plus_when_a_later_block_exceeds(env):
    pts = [(300.0 + 10 * i, False) for i in range(30)] + [(1000.0 + i, True) for i in range(10)]
    assert env.plugin._suggested_pause(pts) == "9m"


def test_suggested_pause_stops_before_the_losses(env):
    pts = [(300.0 + 10 * i, False) for i in range(30)] + [(1000.0 + i, True) for i in range(10)]
    assert env.plugin._suggested_pause(pts) == "9m"  # last kept pause 590 s


def test_suggested_pause_none_for_early_losses(env):
    pts = [(100.0 + i, True) for i in range(5)] + [(200.0 + i, False) for i in range(20)]
    assert env.plugin._suggested_pause(pts) == "none"


def test_suggested_pause_needs_twenty_calls(env):
    assert env.plugin._suggested_pause([(300.0 + i, False) for i in range(19)]) == "—"
    assert env.plugin._suggested_pause([(300.0 + i, False) for i in range(20)]) == "5m+"


def test_journal_row_holds_the_session_id_and_old_rows_without_it_are_read(env):
    p = env.plugin
    ctx = dict(session_id="s-42", platform="cli", provider="p", model="m1", api_mode="chat_completions",
               api_request_id="s-42:a:api:1", task_id="s-42")
    p._record_response(ctx, {"usage": {"prompt_tokens": 1000, "cache_read_tokens": 1000}}, 999.0, 1000.0, True)
    p._record_response(ctx, {"usage": {"prompt_tokens": 1000, "cache_read_tokens": 0}}, 5999.0, 6000.0, True)  # cache lost
    with p._obs_path().open("a") as fh:  # a row written before the session id was kept
        fh.write(json.dumps(_journal_row(ts=2.0)) + "\n")
    rows = p._load_observations()
    assert [r.get("session") for r in rows] == ["s-42", None]
