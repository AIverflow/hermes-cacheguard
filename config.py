"""Settings, paths and the platform check: what cacheguard reads from its config and from the call."""

from __future__ import annotations

import contextlib
import math
import os
from pathlib import Path
from typing import Any

from . import health

DEFAULTS: dict[str, Any] = {
    "mode": "on",  # log: record only. on: also show the result line and block a model or provider change
    "block_model_change": True,  # with mode on: stop a message after a model or provider change
    "toast_notifications": True,  # show the result line and one-off notices as chat notifications
}
_MODES = ("log", "on")
_JOURNAL_ROWS = 10000  # most calls kept in the journal (a count, not days)
_CHAT_FILES = 200  # most chat tracking files kept, newest first
# Settings of 0.7.0 and before: mapped in memory to the two settings above while those are absent, never written.
_OLD_GROUPS = ("cli", "desktop", "gateway")
_OLD_KEYS = (*_OLD_GROUPS, "pause_m", "size_k", "models", "display_on_success", "block_images", "tiny_block",
             "journal_rows", "chat_files")
_OLD_SETTINGS_NOTICE = "cacheguard: old settings read: see /cacheguard"  # posted as `CGUARD old settings read: ...` (41 characters)
_OLD_SETTINGS_FLAG = "old_settings_told"  # in the state dir: the notice was posted once for this profile


_PREFIX = "[CACHEGUARD]"  # the ONE prefix of every line cacheguard adds to a chat
_BLOCKED_PREFIX = _PREFIX + " BLOCKED · "  # starts every "message not sent" reply; history cleaning finds them by it
_WITHHELD = "[Message withheld: a pre_llm_call policy hook blocked it.]"  # Hermes's stored text for a message a pre_llm_call hook blocked (agent.message_metadata.PRE_LLM_BLOCK_WITHHELD_PROMPT)
_SINGLE_QUERY_MODULES = ("approval.context", "tools.approval_context")  # where Hermes keeps _is_single_query_approval_context: 0.23.6+, then up to 0.23.5
_POST_PREFIX = "CGUARD"  # prefix of the short posted notices (the TUI status bar cuts them at ~45 characters)


_MIN_PAUSE_S = 60  # shorter pauses (tool calls, quick follow-ups) stay out of the pause table
_CAP = 64  # most entries any per-session or per-chat dict of this plugin keeps


def _put_capped(table: dict[Any, Any], key: Any, value: Any) -> Any:
    """table[key] = value; a new key at the cap first drops the oldest. Returns the dropped key, if any."""
    dropped = None
    if key not in table and len(table) >= _CAP:
        dropped = next(iter(table))
        del table[dropped]
    table[key] = value
    return dropped


# Platforms with no one to answer or read.
_UNATTENDED_PLATFORMS = frozenset({"cron", "kanban", "subagent", "curator", "api_server", "webhook", "msgraph_webhook"})


def _platform(payload: dict[str, Any]) -> str:
    return str(getattr(payload.get("platform"), "value", payload.get("platform")) or "cli").strip().lower()


def _in_cron_run() -> bool:
    try:
        return _CTX.current_cron_execution() is not None
    except Exception:
        return False


def _is_unattended(payload: dict[str, Any]) -> bool:
    """Nobody is there to answer or read: cacheguard stays out of the way.

    Kanban workers can carry `cli`; Hermes marks them with an env var. Cron runs carry the
    `cron` platform, and Hermes also names the running cron job through its plugin context.
    """
    if _platform(payload) in _UNATTENDED_PLATFORMS or os.environ.get("HERMES_KANBAN_TASK", "").strip():
        return True
    return _in_cron_run()


def _finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _pause_parts(gap_s: float) -> tuple[int, str]:
    """A pause as (count, unit): seconds up to 1 min, minutes up to 1 h, hours up to 2 d, then days."""
    seconds = max(0, int(gap_s))
    if seconds < 60:
        return seconds, "second"
    if seconds < 3600:
        return seconds // 60, "minute"
    if seconds < 48 * 3600:
        return seconds // 3600, "hour"
    return seconds // 86400, "day"


def _old_settings(get: Any) -> dict[str, Any] | None:
    """The 0.7.0 settings found in config.yaml mapped to {mode, block_model_change}; None when it has none.

    any group block -> on; else any warn -> on without the block; else every group off -> log.
    A group never set counts with its old default (cli and desktop warn, gateway off)."""
    found = {key: get(key, None) for key in _OLD_KEYS}
    if all(value is None for value in found.values()):
        return None
    old_defaults = {"cli": "warn", "desktop": "warn", "gateway": "off"}
    groups = ["off" if found[g] is False else (old_defaults[g] if found[g] is None else found[g])  # YAML reads off as False
              for g in _OLD_GROUPS]
    mode, block = "on", True
    if "block" not in groups:
        if "warn" in groups:
            block = False
        elif all(g == "off" for g in groups):
            mode = "log"
    return {"mode": mode, "block_model_change": block}


def _cfg() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    errors = set()
    try:
        # plugins.entries.cacheguard.settings, written by `/cacheguard set`; Hermes reads it per call
        for key, default in DEFAULTS.items():
            cfg[key] = _CTX.get_config(key, default)
        if _CTX.get_config("mode", None) is None and _CTX.get_config("block_model_change", None) is None:
            old = _old_settings(_CTX.get_config)
            if old is not None:  # mapped on every read; config.yaml is never rewritten
                cfg.update(old)
                with contextlib.suppress(Exception):
                    if not (_state_dir() / _OLD_SETTINGS_FLAG).exists():
                        health._notice(_OLD_SETTINGS_NOTICE)
    except Exception:
        cfg = dict(DEFAULTS)
        errors.add("cacheguard: config.yaml unreadable, defaults used.")
        _set_config_errors(errors)
        return cfg
    if cfg["mode"] is True:  # YAML 1.1 reads an unquoted `on` as True
        cfg["mode"] = "on"
    elif cfg["mode"] is False or cfg["mode"] == "off":  # there is no off: the least intrusive value
        cfg["mode"] = "log"
    if not isinstance(cfg["mode"], str) or cfg["mode"] not in _MODES:
        cfg["mode"] = DEFAULTS["mode"]
        errors.add("cacheguard: bad mode in config.yaml; using on.")
    if not isinstance(cfg["block_model_change"], bool):
        cfg["block_model_change"] = DEFAULTS["block_model_change"]
        errors.add("cacheguard: bad block_model_change; using true.")
    if not isinstance(cfg["toast_notifications"], bool):
        cfg["toast_notifications"] = DEFAULTS["toast_notifications"]
        errors.add("cacheguard: bad toast_notifications; using true.")
    _set_config_errors(errors)
    return cfg


def _set_config_errors(errors: set) -> None:
    # _H is initialized before config is read by registered plugin callbacks.
    health._H["config_errors"] = errors
    for reason in errors:
        health._notice(reason)


def _state_dir() -> Path:
    from hermes_constants import get_hermes_home

    d = Path(get_hermes_home()) / "cacheguard"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _obs_path() -> Path:
    return _state_dir() / "observations.jsonl"


def _bucket_index(gap_s: float, edges: list[float]) -> int:
    for i, edge in enumerate(edges):
        if gap_s < edge:
            return i
    return len(edges)


def _model_key(provider: str | None, model: str | None) -> str:
    model = (model or "").strip() or "unknown"
    provider = (provider or "").strip()
    return f"{provider or 'unknown'}/{model}"


_CTX: Any = None  # plugin context, kept for /cacheguard set (ctx.set_config)
