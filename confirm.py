"""The text of a block, and the checks that decide whether anyone can answer it."""

from __future__ import annotations

import json
import os
import time

from . import config, measure


def _single_query() -> bool:
    """Hermes' own marker for a run with no screen (`chat -q`): nobody can answer a prompt."""
    import importlib

    for module in config._SINGLE_QUERY_MODULES:
        try:
            return bool(importlib.import_module(module)._is_single_query_approval_context())
        except Exception:
            continue
    return os.environ.get("HERMES_SINGLE_QUERY_SESSION", "").strip().lower() in ("1", "true", "yes", "on")


def _clock() -> str:
    """The time shown in the BLOCKED text and the result line, on the clock of the machine running Hermes."""
    return time.strftime("%H:%M")


def _block_text(size: int, model: str, prev: str, session_id: str | None = None, what: str = "model") -> str:
    """The reply shown when a message is blocked after a model or provider change (`what`)."""
    head = f"{what} changed {prev} → {model} · ~{measure._short_tokens(size)} tokens may be rebilled"
    last = "Or start /new and paste it."
    if session_id:
        last += " Session ID: " + json.dumps(str(session_id), ensure_ascii=False)[1:-1]
    return (config._BLOCKED_PREFIX + f"{_clock()} · " + head
            + "\nTo send it anyway: /retry, or send it again.\n" + last)
