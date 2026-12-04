"""Tests of commands.py: the /cacheguard command."""
import inspect
import re
import sys

import pytest
from conftest import (
    _cold_history,
    append_observation,
    seed_session,
)

# --------------------------------------------------------- /cacheguard -----


def test_empty_table_has_no_header_row_and_no_empty_fence(env, monkeypatch):
    _surface(monkeypatch)
    for platform in ("", "telegram"):
        out = env.plugin._cmd_show(platform=platform)
        assert out.endswith("(no measured pauses yet)")
        assert not any(line.startswith("model ") for line in out.splitlines())
        assert "```" not in out


def test_a_typo_is_not_taken_for_a_model_filter(env):
    _seed_rows(env, ["p/model-a"], per=5)
    for word in ("stup", "setup"):  # `setup` is gone
        out = env.plugin._cmd_show(word)
        assert out == f"No recorded model matches {word}. /cacheguard all lists models, /cacheguard help lists commands."


def test_cmd_empty_table(env):
    out = env.plugin._cmd_show()
    assert "0 measured pauses" in out and "calls recorded" not in out
    assert "no measured pauses yet" in out
    assert "Cache lost after a pause, by pause length (all recorded calls)" in out and "historical" not in out
    assert out.count("(no measured pauses yet)") == 1
    assert "predicted" not in out and "probability" not in out
    assert "Loss = at least 30%" not in out and "Each bucket is separate" not in out
    assert "2/5 = losses/calls" not in out
    assert out.splitlines()[0] == ("cacheguard  ·  mode on  ·  block_model_change on  ·  toast_notifications on  ·  0 measured pauses")
    assert out.splitlines()[1] == "help: /cacheguard help"
    assert "setup" not in out and "suggested" not in out and "health:" not in out


def _table_lines(out):
    return [ln for ln in out.splitlines() if ln.startswith(("model", "p/m1"))]


def _surface(monkeypatch, **env):
    monkeypatch.delenv("HERMES_PLATFORM", raising=False)
    monkeypatch.delenv("HERMES_INTERACTIVE", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("surface", ["telegram", "discord", "slack", "webui", "Telegram"])
def test_table_is_fenced_on_markdown_surfaces(env, monkeypatch, surface):
    _cold_history(env.plugin, cold=2, warm=3, gap=400)
    _surface(monkeypatch)
    lines = env.plugin._cmd_entry("", platform=surface).splitlines()
    start = lines.index("```")
    assert lines[start + 1].startswith("model") and lines[start + 2].startswith("p/m1")
    assert lines[start + 3] == "```" and lines.count("```") == 2
    assert lines.index("Cache lost after a pause, by pause length (all recorded calls)") < start


@pytest.mark.parametrize("platform, env_vars", [
    (None, {}),                                       # classic CLI process before Hermes names a surface
    ("", {"HERMES_INTERACTIVE": "1"}),                # classic CLI with the terminal flag
    ("cli", {}),
    ("tui", {}),
    ("desktop", {}),
    ("sms", {}),                                      # unknown renderer: stay plain
])
def test_table_stays_plain_on_raw_surfaces(env, monkeypatch, platform, env_vars):
    _cold_history(env.plugin, cold=2, warm=3, gap=400)
    _surface(monkeypatch, **env_vars)
    out = env.plugin._cmd_entry("", platform=platform)
    assert "```" not in out and len(_table_lines(out)) == 2


def test_summary_shows_both_settings(env, monkeypatch):
    assert "mode on  ·  block_model_change on" in env.plugin._cmd_show().splitlines()[0]
    monkeypatch.setattr(env.plugin, "_cfg", lambda: {"mode": "log", "block_model_change": False})
    assert env.plugin._cmd_show().splitlines()[0].startswith("cacheguard  ·  mode log  ·  0 measured")


@pytest.mark.parametrize("surface", ["telegram", "webui"])
def test_help_is_fenced_on_markdown_surfaces(env, monkeypatch, surface):
    _surface(monkeypatch)
    assert env.plugin._cmd_show("help", platform=surface) == f"```\n{env.plugin._HELP_TEXT}\n```"
    assert env.plugin._cmd_show("help", platform="cli") == env.plugin._HELP_TEXT


def test_webui_without_a_named_surface_is_a_markdown_surface(env, monkeypatch):
    import types
    _cold_history(env.plugin, cold=2, warm=3, gap=400)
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
    data_lines = [ln for ln in out.splitlines() if ln.startswith("p/m1")]
    assert len(data_lines) == 1
    assert "2/5" in data_lines[0] and "%" not in data_lines[0]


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
    ("block_model_change off", ("block_model_change", False)),
    ("block_model_change on", ("block_model_change", True)),
    ("toast_notifications off", ("toast_notifications", False)),
    ("toast_notifications on", ("toast_notifications", True)),
])
def test_set_writes_and_takes_effect(env, args, expected):
    ctx = _with_ctx(env)
    out = env.plugin._cmd_show("set " + args)
    assert "saved" in out and ctx.calls == [expected]
    assert env.plugin._cfg()[expected[0]] == expected[1]


@pytest.mark.parametrize("args", ["", "mode", "mode maybe", "mode off", "mode warn", "mode on extra", "block_model_change",
                                  "block_model_change true", "block_model_change block", "toast_notifications",
                                  "toast_notifications true", "toast_notifications block", "bogus 1", "tokens 30",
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


def test_summary_waits_for_enough_measurements(env):
    _cold_history(env.plugin, cold=1, warm=1)
    out = env.plugin._cmd_show()
    assert "(2 measured pauses so far, need 5)" in out
    assert "p/m1" not in out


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
    assert set(re.findall(r'== "(\w+)"', src)) == {"help", "set", "reset", "all"}
    assert '"?"' not in src and '"clear"' not in src


def test_help_covers_every_subcommand_handled_by_show(env):
    # Any new `/cacheguard <word>` branch in _cmd_show must be documented in help.
    src = inspect.getsource(env.plugin._cmd_show)
    words = set(re.findall(r'== "(\w+)"', src)) | set(re.findall(r'"(reset)"', src))
    assert {"set", "reset", "all"} <= words
    for word in words:
        assert f"/cacheguard {word}" in env.plugin._HELP_TEXT


def test_help_lists_every_set_name(env):
    samples = {"mode": "log", "block_model_change": "off", "toast_notifications": "off"}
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
    assert env.plugin._cmd_show("foo") == (
        "No recorded model matches foo. /cacheguard all lists models, /cacheguard help lists commands.")
    assert env.plugin._cmd_show("model-a foo") == unknown.format("foo")
    assert env.plugin._cmd_show("help me") == unknown.format("me")
    assert "p/model-a" in env.plugin._cmd_show("MODEL-A")  # a recorded model still filters
    assert "p/model-a" in env.plugin._cmd_show("all")


def test_bad_input_on_every_subcommand_gets_usage(env):
    assert env.plugin._cmd_show("set").startswith("usage: /cacheguard set")
    assert env.plugin._cmd_show("set mode maybe").startswith("cacheguard: mode must be one of log, on.")
    assert env.plugin._cmd_show("set block_model_change maybe").startswith(
        "cacheguard: block_model_change must be on or off.")
    assert env.plugin._cmd_show("set toast_notifications maybe").startswith(
        "cacheguard: toast_notifications must be on or off.")


def _seed_rows(env, models, per=1):
    for m in models:
        for i in range(per):
            append_observation(env.plugin, {"ts": i, "session_id": "x", "model": m, "api_mode": "anthropic",
                                            "api_request_id": f"{m}-{i}", "gap_s": 400.0,
                                            "prompt_tokens": 1000, "cache_read_tokens": 900,
                                            "cache_write_tokens": 0, "prev_prompt_tokens": 1000,
                                            "cause": None})


def test_show_docs_first_and_top_rows(env):
    _seed_rows(env, [f"p/model-{i}" for i in range(15)])
    out = env.plugin._cmd_show("")
    assert out.index("help:") < out.index("Cache lost after a pause")
    assert sum("p/model-" in line for line in out.splitlines()) == 10
    assert "5 more models: /cacheguard all" in out


def test_show_all_and_filter(env):
    _seed_rows(env, [f"p/model-{i}" for i in range(15)] + ["openrouter/deepseek/v4"], per=5)
    assert sum("p/model-" in line for line in env.plugin._cmd_show("all").splitlines()) == 15
    out = env.plugin._cmd_show("DeepSeek")
    assert "openrouter/deepseek/v4" in out and "p/model-" not in out
    assert env.plugin._cmd_show("zzz") == (
        "No recorded model matches zzz. /cacheguard all lists models, /cacheguard help lists commands.")


def test_show_observed_counts_for_its_own_range(env):
    def call(i, gap, read):
        append_observation(env.plugin, {"ts": i, "session_id": "x", "model": "p/m", "api_mode": "anthropic",
                                        "api_request_id": str(i), "gap_s": gap, "prompt_tokens": 1000,
                                        "cache_read_tokens": read, "cache_write_tokens": 0,
                                        "prev_prompt_tokens": 1000, "cause": None})
    for i in range(20):
        call(i, 100.0, 900)
    call(20, 400.0, 0)
    out = env.plugin._cmd_show("")
    rows = [line for line in out.splitlines() if line.startswith("p/m")]
    assert len(rows) == 1 and "0/20" in rows[0]
    assert "1/1" in rows[0] and "tokens unknown" not in rows[0]
    assert "predicted" not in out


def test_parse_setting_values(env):
    assert env.plugin._parse_setting("mode", "log")[0] == ("mode", "log", "log")
    assert env.plugin._parse_setting("block_model_change", "off")[0] == ("block_model_change", False, "off")
    assert env.plugin._parse_setting("toast_notifications", "off")[0] == ("toast_notifications", False, "off")
    assert env.plugin._parse_setting("toast_notifications", "maybe")[0] is None
    assert env.plugin._parse_setting("mode", "warn")[0] is None
    for gone in ("cli", "desktop", "gateway", "pause_m", "size_k", "tiny_block", "show_model"):
        assert env.plugin._parse_setting(gone, "on")[0] is None


def test_superscript_digits_in_command_args_do_not_crash(env):
    assert "usage:" in env.plugin._cmd_show("set tokens ²")


def test_help_examples_are_commands_that_exist(env):
    for example in ("/cacheguard set mode log", "/cacheguard set block_model_change off",
                    "/cacheguard set toast_notifications off"):
        assert example in env.plugin._HELP_TEXT


def test_cacheguard_command_hint_names_no_removed_command(env):
    import types
    seen = {}
    ctx = types.SimpleNamespace(register_command=lambda *a, **k: seen.update(k), register_middleware=lambda *a: None,
                                register_hook=lambda *a: None)
    env.plugin.register(ctx)
    assert "setup" not in seen["description"] + seen["args_hint"]
