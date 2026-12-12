"""Real hermes-webui (HTTP API only), fake provider, temp home. Opt-in: python3 -m pytest -q -m e2e"""
import json
import time
import urllib.error

import pytest

pytestmark = pytest.mark.e2e


def _until(fn, what, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.3)
    pytest.fail("timed out waiting for " + what)


def _start(webui, sid, message):
    try:
        return webui.call("/api/chat/start", {"session_id": sid, "message": message}) or True
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            return None
        raise


def test_webui_cacheguard_table_is_fenced(webui):
    obs = webui.home.home / "cacheguard"
    obs.mkdir(exist_ok=True)
    now = time.time()
    rows = [{"ts": now - 100 + i, "model": "custom/fake-model", "api_mode": "chat_completions",
             "gap_s": 400, "prompt_tokens": 30000, "cache_read_tokens": 1000,
             "cache_write_tokens": 0, "prev_prompt_tokens": 30000, "cause": None} for i in range(6)]
    (obs / "observations.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = webui.call("/api/commands/exec", {"command": "/cacheguard"})["output"]
    lines = out.splitlines()
    fences = [i for i, line in enumerate(lines) if line == "```"]
    assert len(fences) == 2, out  # the per-cause table; the pause table lives in the report only
    assert lines[fences[0] + 1].startswith("cause"), out
    start, end = fences
    fenced = lines[start + 1:end]
    assert fenced[0].startswith("cause") and len(fenced) > 1, out
    assert any("fake-model" in line for line in fenced[1:]), out
    outside = [line for i, line in enumerate(lines) if not start < i < end]
    assert not any("fake-model" in line for line in outside), out


def test_webui_fallback_after_402_sends(webui, fake_provider):
    # The primary model has no credit (HTTP 402), Hermes falls back on every turn to the
    # model of `fallback_providers`. Every message is sent.
    fake_provider.fail_models["fake-model"] = 402
    fake_provider.cached_tokens = 29000
    with open(webui.home.home / "config.yaml", "a") as f:
        f.write("fallback_providers:\n  - provider: custom\n    model: fallback-model\n"
                f"    base_url: {fake_provider.url}\n    api_key: fake-key\n")
    sid = webui.call("/api/session/new", {})["session"]["session_id"]

    def replies():
        msgs = webui.call("/api/session?session_id=" + sid)["session"].get("messages") or []
        return [str(m.get("content")) for m in msgs if m["role"] == "assistant"]

    for n, text in enumerate(("one", "two", "three"), 1):
        _until(lambda text=text: _start(webui, sid, text), f"turn {n} accepted")  # 409 while the previous turn ends
        _until(lambda n=n: len(replies()) >= n, f"reply {n}")
        assert replies()[-1] == "pong", replies()
    assert {r.get("model") for r in fake_provider.requests} >= {"fake-model", "fallback-model"}
