"""Tests of commands.py: the /cacheguard command."""
import inspect
import re
import sys

import pytest
from conftest import (
    _cold_history,
    _recent,
    _warmup,
    append_observation,
    observation,
    put_session,
    seed_session,
)

# --------------------------------------------------------- /cacheguard -----


def test_empty_summary_has_no_table_and_no_empty_fence(env, monkeypatch):
    _surface(monkeypatch)
    for platform in ("", "telegram"):
        out = env.plugin._cmd_show(platform=platform)
        assert out.endswith("/cacheguard report")
        assert "cause" not in out and "```" not in out


def test_a_typo_is_not_taken_for_a_model_filter(env):
    _seed_rows(env, ["p/model-a"], per=5)
    for word in ("stup", "setup"):  # `setup` is gone
        out = env.plugin._cmd_show(word)
        assert out == f"No recorded model matches {word}. /cacheguard help lists commands."


def test_cmd_empty_table(env):
    out = env.plugin._cmd_show()
    assert "0 measured pauses" in out and "calls recorded" not in out
    assert out.endswith("What lost the cache and what to change: /cacheguard report") and "pause length (all" not in out
    assert "predicted" not in out and "probability" not in out
    assert "Loss = at least 30%" not in out and "Each bucket is separate" not in out
    assert "2/5 = losses/calls" not in out
    assert out.splitlines()[0] == ("cacheguard  ·  mode on  ·  0 measured pauses")
    assert out.splitlines()[1] == "help: /cacheguard help"
    assert "setup" not in out and "suggested" not in out and "health:" not in out


def _lose_the_cache(env):
    """A recent call that lost the cache, so the summary has a causes table."""
    rows = [*_warmup(), _recent(gap=400, read=0)]
    env.plugin._load_observations = lambda: rows


def _surface(monkeypatch, **env):
    monkeypatch.delenv("HERMES_PLATFORM", raising=False)
    monkeypatch.delenv("HERMES_INTERACTIVE", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("surface", ["telegram", "discord", "slack", "webui", "Telegram"])
def test_table_is_fenced_on_markdown_surfaces(env, monkeypatch, surface):
    _lose_the_cache(env)
    _surface(monkeypatch)
    lines = env.plugin._cmd_entry("", platform=surface).splitlines()
    start = lines.index("```")
    assert lines[start + 1].startswith("cause") and lines[start + 2].startswith("pause")
    assert lines.count("```") == 2 and lines[lines.index("```", start + 1)] == "```"
    assert lines.index("Tokens rebilled, last 30 days") < start


@pytest.mark.parametrize("platform, env_vars", [
    (None, {}),                                       # classic CLI process before Hermes names a surface
    ("", {"HERMES_INTERACTIVE": "1"}),                # classic CLI with the terminal flag
    ("cli", {}),
    ("tui", {}),
    ("desktop", {}),
    ("sms", {}),                                      # unknown renderer: stay plain
])
def test_table_stays_plain_on_raw_surfaces(env, monkeypatch, platform, env_vars):
    _lose_the_cache(env)
    _surface(monkeypatch, **env_vars)
    out = env.plugin._cmd_entry("", platform=platform)
    assert "```" not in out and "cause   " in out


def test_summary_shows_the_mode(env, monkeypatch):
    assert env.plugin._cmd_show().splitlines()[0].startswith("cacheguard  ·  mode on  ·  ")
    monkeypatch.setattr(env.plugin, "_cfg", lambda: {"mode": "log"})
    assert env.plugin._cmd_show().splitlines()[0].startswith("cacheguard  ·  mode log  ·  0 measured")


@pytest.mark.parametrize("surface", ["telegram", "webui"])
def test_help_is_fenced_on_markdown_surfaces(env, monkeypatch, surface):
    _surface(monkeypatch)
    assert env.plugin._cmd_show("help", platform=surface) == f"```\n{env.plugin._HELP_TEXT}\n```"
    assert env.plugin._cmd_show("help", platform="cli") == env.plugin._HELP_TEXT


def test_webui_without_a_named_surface_is_a_markdown_surface(env, monkeypatch):
    import types
    _lose_the_cache(env)
    _surface(monkeypatch)
    fake = types.SimpleNamespace(execute_plugin_command=lambda command: "")
    monkeypatch.setitem(sys.modules, "api.commands", fake)
    assert "```" in env.plugin._cmd_show()
    monkeypatch.setenv("HERMES_INTERACTIVE", "1")  # a terminal process is never the web UI
    assert "```" not in env.plugin._cmd_show()


def test_command_takes_the_platform_the_way_hermes_passes_it(env):
    # Hermes calls a handler with the keywords it names; `platform` must be one of them.
    import inspect
    params = inspect.signature(env.plugin._cmd_entry).parameters
    assert params["platform"].kind is inspect.Parameter.KEYWORD_ONLY


def test_cmd_one_row_hides_old_rows(env):
    append_observation(env.plugin, {"model": "p/old", "gap_s": 400.0, "bucket": 2, "cold": True})
    _cold_history(env.plugin, cold=2, warm=3, gap=400)
    out = env.plugin._cmd_show()
    assert out.splitlines()[0].endswith("5 measured pauses")
    assert "p/old" not in out and "historical" not in out


def test_cmd_reset(env):
    p = env.plugin
    append_observation(p, {"model": "m", "gap_s": 1.0})
    seed_session(env)
    assert "cacheguard: stats and chat tracking cleared. Settings kept." in p._cmd_show("reset")
    assert p._load_observations() == [] and p._get_session("s1") == {}


class _FakeCtx:
    def __init__(self, env, fail=False):
        self.env, self.fail, self.calls = env, fail, []

    def set_config(self, key, value):
        if self.fail:
            raise PermissionError("managed install")
        self.calls.append((key, value))
        self.env.settings[key] = value

    def get_config(self, key, default=None):
        return self.env.settings.get(key, default)


def _with_ctx(env, **kw):
    ctx = _FakeCtx(env, **kw)
    env.plugin._CTX = ctx
    return ctx


# ------------------------------------------------------ /cacheguard set -----


@pytest.mark.parametrize("args,expected", [
    ("mode log", ("mode", "log")),
    ("mode on", ("mode", "on")),
    ("MODE LOG", ("mode", "log")),
])
def test_set_writes_and_takes_effect(env, args, expected):
    ctx = _with_ctx(env)
    out = env.plugin._cmd_show("set " + args)
    assert "saved" in out and ctx.calls == [expected]
    assert env.plugin._cfg()[expected[0]] == expected[1]


@pytest.mark.parametrize("args", ["", "mode", "mode maybe", "mode off", "mode warn", "mode on extra", "block_model_change",
                                  "block_model_change true", "bogus 1", "tokens 30",
                                  "cli block", "gateway warn", "pause_m 10", "size_k 30", "journal_rows 5000", "chat_files 50",
                                  "display_on_success on", "block_images on", "tiny_block on", "model mode on", "model reset"])
def test_set_rejects_bad_input_without_writing(env, args):
    ctx = _with_ctx(env)
    out = env.plugin._cmd_show(("set " + args).strip())
    assert "usage:" in out and ctx.calls == []


def test_set_write_failure_is_reported_not_raised(env):
    _with_ctx(env, fail=True)
    assert "could not write" in env.plugin._cmd_show("set mode log")


def _fake_settings_writer(env):
    """Records the (key, value) pairs written through ctx.set_config."""
    return _with_ctx(env).calls


def test_set_without_context_is_reported_not_raised(env):
    env.plugin._CTX = None
    assert "could not write" in env.plugin._cmd_show("set mode log")


def test_set_writes_through_the_context(env, monkeypatch):
    saved = _fake_settings_writer(env)
    out = env.plugin._cmd_show("set mode log")
    assert "saved" in out and saved == [("mode", "log")]


def test_summary_shows_health_only_when_degraded(env):
    assert "health:" not in env.plugin._cmd_show()
    env.plugin._H["checks"]["usage_api"] = (False, "missing or changed")
    assert "health: degraded" in env.plugin._cmd_show()


def test_summary_counts_the_measured_pauses_of_the_filtered_models(env):
    _cold_history(env.plugin, cold=1, warm=1)
    assert env.plugin._cmd_show().splitlines()[0].endswith("2 measured pauses")
    assert env.plugin._cmd_show("p/m1").splitlines()[0].endswith("2 measured pauses")
    assert "p/m1" not in env.plugin._cmd_show()


def test_summary_shows_help_line(env):
    assert "help: /cacheguard help" in env.plugin._cmd_show()


@pytest.mark.parametrize("args", ["help", "HELP"])
def test_help_text_for_help(env, args):
    assert env.plugin._cmd_show(args) == env.plugin._HELP_TEXT


def test_help_lists_every_command(env):
    text = env.plugin._HELP_TEXT
    for line in ("/cacheguard all","/cacheguard <model>",
                 "/cacheguard set <name>", "/cacheguard reset",
                 "/cacheguard help"):
        assert line in text


def test_cacheguard_subcommands_are_frozen(env):
    # A new command or alias needs the maintainer's explicit OK (AGENTS.md): change this list only when asked.
    src = inspect.getsource(env.plugin._cmd_show)
    assert set(re.findall(r'== "(\w+)"', src)) == {"help", "set", "reset", "report", "all"}
    assert '"?"' not in src and '"clear"' not in src


def test_help_covers_every_subcommand_handled_by_show(env):
    # Any new `/cacheguard <word>` branch in _cmd_show must be documented in help.
    src = inspect.getsource(env.plugin._cmd_show)
    words = set(re.findall(r'== "(\w+)"', src)) | set(re.findall(r'"(reset)"', src))
    assert {"set", "reset", "report", "all"} <= words
    for word in words:
        assert f"/cacheguard {word}" in env.plugin._HELP_TEXT


def test_help_lists_every_set_name(env):
    samples = {"mode": "log"}
    for name, raw in samples.items():
        assert env.plugin._parse_setting(name, raw)[0] is not None
        assert f"  {name} " in env.plugin._HELP_TEXT
    assert "setup" not in env.plugin._HELP_TEXT and "set model" not in env.plugin._HELP_TEXT


def test_reset_with_extra_arguments_is_refused(env, monkeypatch):
    saved = _fake_settings_writer(env)
    assert env.plugin._cmd_show("reset now") == "usage: /cacheguard reset"
    assert saved == []


def test_unknown_arguments_are_named(env):
    _seed_rows(env, ["p/model-a"], per=5)
    unknown = "cacheguard: unknown argument '{}'. Try /cacheguard help."
    assert env.plugin._cmd_show("all foo bar") == unknown.format("foo")
    assert env.plugin._cmd_show("foo") == "No recorded model matches foo. /cacheguard help lists commands."
    assert env.plugin._cmd_show("model-a foo") == unknown.format("foo")
    assert env.plugin._cmd_show("help me") == unknown.format("me")
    assert env.plugin._cmd_show("MODEL-A").splitlines()[0].endswith("5 measured pauses")  # a recorded model filters
    assert env.plugin._cmd_show("all").splitlines()[0].endswith("5 measured pauses")
    assert env.plugin._cmd_show("report now") == unknown.format("now")


def test_bad_input_on_every_subcommand_gets_usage(env):
    assert env.plugin._cmd_show("set").startswith("usage: /cacheguard set")
    assert env.plugin._cmd_show("set mode maybe").startswith("cacheguard: mode must be one of log, on.")
    unknown = env.plugin._cmd_show("set block_model_change maybe")  # names the setting it does not know
    assert unknown.startswith("cacheguard: no setting named 'block_model_change'.") and "usage:" in unknown


def _seed_rows(env, models, per=1):
    for m in models:
        for i in range(per):
            append_observation(env.plugin, {"ts": i, "session_id": "x", "model": m, "api_mode": "anthropic",
                                            "api_request_id": f"{m}-{i}", "gap_s": 400.0,
                                            "prompt_tokens": 1000, "cache_read_tokens": 900,
                                            "cache_write_tokens": 0, "prev_prompt_tokens": 1000,
                                            "cause": None})


def test_show_docs_first_and_report_hint(env):
    _seed_rows(env, [f"p/model-{i}" for i in range(15)])
    out = env.plugin._cmd_show("")
    assert out.index("help:") < out.index("/cacheguard report")
    assert "p/model-" not in out and "15 measured pauses" in out  # the pause table lives in the report


def test_show_all_and_filter_count_their_own_models(env):
    _seed_rows(env, [f"p/model-{i}" for i in range(15)] + ["openrouter/deepseek/v4"], per=5)
    assert env.plugin._cmd_show("all").splitlines()[0].endswith("80 measured pauses")
    assert env.plugin._cmd_show("DeepSeek").splitlines()[0].endswith("5 measured pauses")
    assert env.plugin._cmd_show("zzz") == "No recorded model matches zzz. /cacheguard help lists commands."


def test_parse_setting_values(env):
    assert env.plugin._parse_setting("mode", "log")[0] == ("mode", "log", "log")
    assert env.plugin._parse_setting("mode", "warn")[0] is None
    for gone in ("block_model_change", "cli", "desktop", "gateway", "pause_m", "size_k", "tiny_block", "show_model"):
        assert env.plugin._parse_setting(gone, "on")[0] is None


def test_superscript_digits_in_command_args_do_not_crash(env):
    assert "usage:" in env.plugin._cmd_show("set tokens ²")


def test_help_examples_are_commands_that_exist(env):
    for example in ("/cacheguard set mode log", "/cacheguard set mode on"):
        assert example in env.plugin._HELP_TEXT


def test_cacheguard_command_hint_names_no_removed_command(env):
    import types
    seen = {}
    ctx = types.SimpleNamespace(register_command=lambda *a, **k: seen.update(k), register_middleware=lambda *a: None,
                                register_hook=lambda *a: None)
    env.plugin.register(ctx)
    assert "setup" not in seen["description"] + seen["args_hint"]


def test_reset_clears_observations_and_sessions(env):
    p = env.plugin
    append_observation(p, observation())
    put_session(p, "s", {"last_api_ts": 1})
    assert "cleared" in p._cmd_show("reset")
    assert not p._load_observations() and p._get_session("s") == {}


def test_command_keeps_blank_lines_for_tui_pager(env):
    env.plugin._load_observations = lambda: [observation(ts=i) for i in range(3)]
    out = env.plugin._cmd_entry("")
    assert "\n \n" in out and "\n\n" not in out
    assert out.replace("\n \n", "\n\n") == env.plugin._cmd_show("")


def test_header_shows_the_mode(env):
    env.settings.update(mode='on')
    assert env.plugin._cmd_show().splitlines()[0].startswith('cacheguard  ·  mode on  ·  ')
    env.settings.update(mode='log')
    assert env.plugin._cmd_show().splitlines()[0].startswith('cacheguard  ·  mode log  ·  ')


def test_header_counts_calls_recorded_and_in_table(env):
    rows = [observation(ts=i, gap=400) for i in range(4)]
    rows.append(observation(ts=9, gap=30))  # under one minute: recorded, not in the table
    env.plugin._load_observations = lambda: rows
    header = env.plugin._cmd_show().splitlines()[0]
    assert header.endswith('4 measured pauses')


def test_summary_has_no_setup_hint_and_no_old_settings_line(env):
    lines = env.plugin._cmd_show().splitlines()
    assert lines[1] == 'help: /cacheguard help'
    assert not any(word in line for line in lines for word in ('setup', 'pause_m', 'size_k', 'tiny_block', 'journal_rows'))


# ---- tokens rebilled per cause ----------------------------------------------
def _cause_lines(out):
    lines = out.splitlines()
    start = lines.index("Tokens rebilled, last 30 days")
    end = lines.index("What lost the cache and what to change: /cacheguard report")
    return [line for line in lines[start:end] if line and line != "```"]


def test_cause_section_splits_rewrite_and_sums_tokens(env):
    rows = [
        _recent(model="p/a", gap=3600, prompt=100000, read=10000, expected=100000),  # pause: 90k lost
        _recent(model="p/b", gap=600, prompt=50000, read=5000, expected=50000),  # pause (pause_m): 45k lost
        _recent(prompt=100000, read=99000, expected=100000),  # pause, cache kept: not counted
        _recent(cause="rewrite", prompt=80000, read=10000, expected=80000),  # same size: context changed
        _recent(cause="rewrite", prompt=40000, read=2000, expected=100000),  # shrank: compaction
        _recent(cause="rewrite", prompt=80000, read=79000, expected=80000),  # cache kept: not counted
        _recent(model="p/c", cause="model_switch", prompt=30000, read=0, expected=None),
        _recent(cause="usage_missing", prompt=None, read=None, expected=None),
    ]
    rows[-1]["cache_write_tokens"] = None
    env.plugin._load_observations = lambda: rows
    lines = _cause_lines(env.plugin._cmd_show("all"))
    by_cause = {line[:17].strip(): line[17:].split() for line in lines[2:]}
    assert lines[1].split() == ["cause", "count", "tokens", "largest"]
    assert by_cause == {
        "pause": ["2", "135k", "90k", "p/a"],
        "context changed": ["1", "70k", "70k", "p/m"],
        "tools changed": ["0", "0", "—"],
        "system changed": ["0", "0", "—"],
        "reasoning changed": ["0", "0", "—"],
        "messages changed": ["0", "0", "—"],
        "Hermes compacted": ["1", "38k", "38k", "p/m"],
        "model changed": ["1", "30k", "30k", "p/c"],
        "total": ["5", "273k"],
    }


def test_cause_section_keeps_the_last_30_days_and_the_model_filter(env):
    import time
    old = observation(ts=time.time() - 31 * 86400, prompt=100000, read=1000, expected=100000)
    rows = [old, _recent(model="p/a", prompt=50000, read=0, expected=50000, cause="rewrite"),
            _recent(model="q/b", prompt=20000, read=0, expected=20000, cause="rewrite")]
    env.plugin._load_observations = lambda: rows
    by_cause = {ln[:17].strip(): ln[17:].split() for ln in _cause_lines(env.plugin._cmd_show("p/"))[2:]}
    assert by_cause["pause"] == ["0", "0", "—"]
    assert by_cause["context changed"] == ["1", "50k", "50k", "p/a"]


def test_cause_section_files_a_change_after_a_long_pause_under_its_cause(env):
    rows = [_recent(cause="model_switch", gap=4 * 3600, prompt=60000, read=0, expected=None),
            _recent(cause="rewrite", gap=599, prompt=50000, read=0, expected=50000)]
    env.plugin._load_observations = lambda: rows
    by_cause = {ln[:17].strip(): ln[17:].split() for ln in _cause_lines(env.plugin._cmd_show())[2:]}
    assert by_cause["pause"] == ["0", "0", "—"]
    assert by_cause["context changed"] == ["1", "50k", "50k", "p/m"]
    assert by_cause["model changed"] == ["1", "60k", "60k", "p/m"]


def test_cause_section_small_shrink_is_context_changed_not_compaction(env):
    rows = [_recent(cause="rewrite", prompt=90000, read=0, expected=100000),  # 10% smaller
            _recent(cause="rewrite", prompt=60000, read=0, expected=100000)]  # 40% smaller
    env.plugin._load_observations = lambda: rows
    by_cause = {ln[:17].strip(): ln[17:].split() for ln in _cause_lines(env.plugin._cmd_show())[2:]}
    assert by_cause["context changed"][:2] == ["1", "90k"]
    assert by_cause["Hermes compacted"][:2] == ["1", "60k"]


def test_cause_section_files_a_row_with_a_part_under_that_part(env):
    rows = [_recent(cause="rewrite", prompt=size, read=0, expected=200000, gap=20) | {"part": part}  # a big shrink
            for size, part in [(11000, "tools"), (12000, "system"), (13000, "messages"), (14000, "compaction"),
                               (15000, "reasoning")]]
    env.plugin._load_observations = lambda: rows
    lines = _cause_lines(env.plugin._cmd_show("all"))
    assert [(line[:17].strip(), line[17:].split()[:2]) for line in lines[2:]] == [
        ("pause", ["0", "0"]), ("tools changed", ["1", "11k"]), ("system changed", ["1", "12k"]),
        ("reasoning changed", ["1", "15k"]), ("messages changed", ["1", "13k"]), ("Hermes compacted", ["1", "14k"]),
        ("model changed", ["0", "0"]), ("total", ["5", "65k"])]  # no "context changed" nor "unexplained" line


def test_cause_section_files_a_context_change_after_a_long_pause_as_context_changed(env):
    env.plugin._load_observations = lambda: [
        _recent(cause="rewrite", gap=3600, prompt=50000, read=0, expected=50000) | {"part": "tools"},
        _recent(cause="rewrite", gap=3600, prompt=60000, read=0, expected=60000)]
    by_cause = {ln[:17].strip(): ln[17:].split() for ln in _cause_lines(env.plugin._cmd_show())[2:]}
    assert by_cause["pause"][0] == "0" and by_cause["tools changed"][0] == "1" and by_cause["context changed"][0] == "1"


def test_cause_section_files_a_loss_after_a_short_pause_as_unexplained(env):
    rows = [_recent(gap=20, prompt=50000, read=1000, expected=50000),
            _recent(gap=59, prompt=60000, read=1000, expected=60000),  # under 60 s
            _recent(gap=300, prompt=40000, read=1000, expected=40000),  # 5 minutes: a pause
            _recent(gap=20, prompt=40000, read=39000, expected=40000)]  # kept: not counted
    env.plugin._load_observations = lambda: rows
    lines = _cause_lines(env.plugin._cmd_show("all"))
    names = [line[:17].strip() for line in lines[2:]]
    assert names[-3:] == ["unexplained", "model changed", "total"]
    by_cause = {line[:17].strip(): line[17:].split()[:2] for line in lines[2:]}
    assert by_cause["unexplained"] == ["2", "108k"] and by_cause["pause"] == ["1", "39k"]


def test_cause_section_is_left_out_without_a_recent_loss(env):
    env.plugin._load_observations = lambda: [_recent(), observation(prompt=100, read=0, cause="rewrite")]
    assert "Tokens rebilled" not in env.plugin._cmd_show("all")


def test_an_old_journal_gives_the_same_totals_with_causes_named(env):
    # Rows an older version wrote (with identifiers, changes after a long pause that it filed as `pause`).
    # The totals do not move; the counts move from `pause` to the named cause.
    old = {"session_id": "x", "api_request_id": "r", "task_id": "x"}
    rows = [*_warmup(),  # earlier reads, so a zero read is judged
            _recent(cause="rewrite", gap=3 * 3600, prompt=50000, read=0, expected=50000) | old,
            _recent(cause="model_switch", gap=3 * 3600, prompt=60000, read=0, expected=None) | old,
            _recent(gap=3 * 3600, prompt=40000, read=0, expected=40000) | {"cause": None}]
    env.plugin._load_observations = lambda: rows
    by_cause = {ln[:17].strip(): ln[17:].split() for ln in _cause_lines(env.plugin._cmd_show("all"))[2:]}
    assert by_cause["total"][:2] == ["3", "150k"]
    assert by_cause["pause"][:2] == ["1", "40k"]
    assert by_cause["context changed"][:2] == ["1", "50k"] and by_cause["model changed"][:2] == ["1", "60k"]
