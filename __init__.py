"""cacheguard — measure why the prompt cache was lost, and say so after the reply.

Every call is recorded; with mode on, the result line after a reply says how many tokens were
rebilled and why.

Works in the Hermes CLI, the desktop app and the gateway.
Bot Chat is left alone when it runs as a one-shot (`-c NAME -Q`). In a messaging chat it is a normal gateway chat.

The llm_execution middleware reads the usage of every reply (no extra provider call) and records a
chat call after a pause of 1 minute or more, a model or request change, or a lost cache. /cacheguard
shows the tokens rebilled by cause; /cacheguard report writes a page with what lost the cache, why, how
to change it, and an estimated price: a Simple view of the last 24 hours, 3 days or 7 days, then every
chart of the last 30 days.

The llm_request middleware keeps old BLOCKED replies out of what the model receives.

Observations live in <hermes home>/cacheguard/observations.jsonl; the calls per local day and model (how much
Hermes was used) in usage.json; the Hermes and plugin versions in versions.jsonl.
Plugin failures allow the provider call to proceed.
"""

from __future__ import annotations

from typing import Any

# Each module name below is the one home of the names it defines: other modules read them as `module.name`.
from . import commands, config, confirm, guard, health, measure, report, storage  # noqa: F401


def register(ctx: Any) -> None:
    config._CTX = ctx
    storage._record_versions()
    try:
        health._run_health()
    except Exception:
        pass
    try:
        ctx.register_middleware("llm_execution", guard._on_llm_execution)
    except Exception as exc:
        health._H["checks"]["middleware"] = (False, f"llm_execution: {type(exc).__name__}: {exc}")
        health._notice(health._HEALTH_EFFECTS["middleware"])
    try:
        ctx.register_middleware("llm_request", guard._on_llm_request)
    except Exception as exc:
        health._H["checks"]["llm_request"] = (False, f"{type(exc).__name__}: {exc}")
    try:
        ctx.register_hook("transform_llm_output", guard._transform_llm_output)
    except Exception as exc:
        health._H["checks"]["transform_llm_output"] = (False, f"{type(exc).__name__}: {exc}")
    try:  # only to name a compaction: a Hermes without it loses nothing else
        ctx.register_hook("post_compaction", guard._on_post_compaction)
    except Exception:
        pass
    try:
        ctx.register_command(
            "cacheguard",
            commands._cmd_entry,
            description="Show cacheguard status. 'report' writes a page with what lost the cache and what to change; 'set' changes settings; 'reset' clears the stats.",
            args_hint="[help | all | <model> | report | set ... | reset]",
        )
    except Exception:
        pass
