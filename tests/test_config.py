"""Tests of config.py: settings, modes, defaults."""
import types

import pytest

EDGES = [60.0, 300.0, 1800.0, 7200.0, 86400.0]


def test_bucket_index(env):
    f = env.plugin._bucket_index
    assert f(0, EDGES) == 0
    assert f(59, EDGES) == 0
    assert f(60, EDGES) == 1
    assert f(299, EDGES) == 1
    assert f(86400, EDGES) == 5
    assert f(10**9, EDGES) == 5


@pytest.mark.parametrize("value", [False, "off"])
def test_mode_off_means_log(env, value):
    env.settings = {"mode": value}
    assert env.plugin._cfg()["mode"] == "log" and not env.plugin._H["config_errors"]


def test_invalid_mode_in_config_falls_back_to_on(env):
    env.settings = {"mode": "warn"}
    assert env.plugin._cfg()["mode"] == "on"
    assert "bad mode in config.yaml; using on." in env.plugin._health_text()


def test_plugin_yaml_lists_the_mode_choices(env):
    import re

    from conftest import ROOT
    assert re.search(r'^  mode:\n(?:    .*\n)*?    choices: \[log, "on"\]', (ROOT / "plugin.yaml").read_text(), re.M)


@pytest.mark.parametrize("bad", ["yes", 1, "off"])
def test_bad_block_model_change_acts_as_on_and_is_reported(env, bad):
    env.settings = {"mode": "log", "block_model_change": bad}
    cfg = env.plugin._cfg()
    assert cfg["block_model_change"] is True and cfg["mode"] == "log"
    assert "cacheguard: bad block_model_change; using true." in env.plugin._H["config_errors"]


@pytest.mark.parametrize("broken", ["no ctx", "no get_config", "get_config raises"])
def test_unreadable_config_uses_defaults_and_says_so(env, broken):
    def raises(key, default=None):
        raise OSError("config.yaml unreadable")

    env.settings = {"mode": "log"}
    env.plugin._CTX = {"no ctx": None, "no get_config": object(),
                       "get_config raises": types.SimpleNamespace(get_config=raises)}[broken]
    cfg = env.plugin._cfg()
    assert cfg == env.plugin.DEFAULTS
    assert "config.yaml unreadable, defaults used" in env.plugin._health_text()


def test_defaults_keys_are_frozen(env):
    # A new setting needs the maintainer's explicit OK (AGENTS.md): change this list only when asked.
    assert sorted(env.plugin.DEFAULTS) == ["block_model_change", "mode", "toast_notifications"]
    assert env.plugin.DEFAULTS == {"mode": "on", "block_model_change": True, "toast_notifications": True}


@pytest.mark.parametrize("bad", ["yes", 1, "off"])
def test_bad_toast_notifications_acts_as_on_and_is_reported(env, bad):
    env.settings = {"mode": "log", "toast_notifications": bad}
    cfg = env.plugin._cfg()
    assert cfg["toast_notifications"] is True and cfg["mode"] == "log"
    assert "cacheguard: bad toast_notifications; using true." in env.plugin._H["config_errors"]


def test_plugin_yaml_declares_the_toast_setting_for_the_settings_page(env):
    import re

    from conftest import ROOT
    schema = (ROOT / "plugin.yaml").read_text()
    assert re.search(r'^  toast_notifications:\n(?:    .*\n)*?    label: "Cache Toast Notifications"', schema, re.M)
    assert re.search(r'^  toast_notifications:\n(?:    .*\n)*?    type: bool\n(?:    .*\n)*?    default: true', schema, re.M)


def test_journal_and_chat_file_caps_are_constants(env):
    assert env.plugin._JOURNAL_ROWS == 10000 and env.plugin._CHAT_FILES == 200


def test_cfg_asks_hermes_for_each_setting_by_name(env):
    asked = []
    env.settings = {"mode": "log"}
    ctx = env.plugin._CTX
    env.plugin._CTX = types.SimpleNamespace(get_config=lambda key, default=None: (asked.append(key), ctx.get_config(key, default))[1])
    assert env.plugin._cfg()["mode"] == "log"
    assert set(asked) == set(env.plugin.DEFAULTS)


def test_mode_values_are_not_reshaped(env):
    env.settings = {"mode": " Log "}
    assert env.plugin._cfg()["mode"] == "on"
    assert "health: degraded" in env.plugin._health_text()


def test_unquoted_yaml_on_and_off_are_read(env):
    import yaml
    raw = yaml.safe_load("plugins:\n  entries:\n    cacheguard:\n      settings:\n"
                         "        mode: on\n        block_model_change: off\n        toast_notifications: off\n")
    env.settings.update(raw['plugins']['entries']['cacheguard']['settings'])
    assert env.settings['mode'] is True and env.settings['block_model_change'] is False
    assert env.settings['toast_notifications'] is False
    cfg = env.plugin._cfg()
    assert cfg == {"mode": "on", "block_model_change": False, "toast_notifications": False}
    assert not env.plugin._H['config_errors']


# ------------------------------------------------------------ old configs --


@pytest.mark.parametrize("old, expected", [
    ({"cli": "block"}, ("on", True)),
    ({"cli": "warn", "gateway": "block"}, ("on", True)),
    ({"cli": "warn"}, ("on", False)),
    ({"cli": "warn", "desktop": "warn", "gateway": "off"}, ("on", False)),
    ({"cli": False, "desktop": False, "gateway": False}, ("log", True)),
    ({"cli": "off"}, ("on", False)),  # desktop was never set: it was warn
    ({"gateway": "off"}, ("on", False)),
    ({"cli": "off", "desktop": "off"}, ("log", True)),
    ({"pause_m": 5, "size_k": 30}, ("on", False)),
    ({"models": [{"model": "p/m1", "mode": "off"}], "tiny_block": True}, ("on", False)),
])
def test_old_settings_map_to_the_two_new_ones(env, old, expected):
    env.settings = dict(old)
    cfg = env.plugin._cfg()
    assert (cfg["mode"], cfg["block_model_change"]) == expected


def test_old_settings_are_mapped_in_memory_never_written_and_noticed_once(env):
    env.settings = {"cli": "warn"}
    env.plugin._CTX.set_config = lambda key, value: pytest.fail("config.yaml is never written")
    for _ in range(3):
        assert env.plugin._cfg() == {"mode": "on", "block_model_change": False, "toast_notifications": True}
    assert env.notices == [env.plugin._OLD_SETTINGS_NOTICE]  # one notice, however many reads
    assert env.settings == {"cli": "warn"}


def test_old_settings_notice_text_is_short_and_has_no_doubled_name(env):
    posted = env.plugin._POST_PREFIX + " " + env.plugin._OLD_SETTINGS_NOTICE.removeprefix("cacheguard: ")
    assert posted == "CGUARD old settings read: see /cacheguard" and len(posted) <= 45


def test_old_settings_notice_is_posted_once_per_profile(env):
    env.settings = {"cli": "warn"}
    env.plugin._cfg()
    env.plugin._transform_llm_output(response_text="a", session_id="s1", platform="cli", turn_id="t1")
    env.plugin._transform_llm_output(response_text="b", session_id="s2", platform="cli", turn_id="t1")  # another chat
    assert env.posted == ["CGUARD old settings read: see /cacheguard"]
    env.plugin._H["noticed"].clear()  # a restart: the flag file says it was told
    env.plugin._cfg()
    assert env.notices == []


def test_new_settings_win_over_old_ones_and_give_no_notice(env):
    env.settings = {"cli": "off", "mode": "on"}
    assert env.plugin._cfg() == {"mode": "on", "block_model_change": True, "toast_notifications": True}
    assert env.notices == []


def test_no_old_settings_no_notice_no_write(env):
    env.plugin._CTX.set_config = lambda key, value: pytest.fail("nothing to save")
    assert env.plugin._cfg() == env.plugin.DEFAULTS
    assert env.notices == []
