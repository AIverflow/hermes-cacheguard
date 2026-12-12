"""The /cacheguard commands and the text they print."""

from __future__ import annotations

import os
import sys
import time
from typing import Any

from . import config, health, measure, report, storage

_SET_USAGE = (
    "usage: /cacheguard set <name> <value>\n"
    "      mode   log | on    log: record only. on: also show the result line (default on)"
)

_HELP_TEXT = (
    "cacheguard help\n"
    "\n"
    "Commands\n"
    "  /cacheguard                          settings and tokens rebilled by cause, every model (the default)\n"
    "  /cacheguard all                      the same as plain /cacheguard\n"
    "  /cacheguard <model>                  the same, only models whose name contains this text\n"
    "  /cacheguard report                   write a page with what lost the cache, why, and what to change (Desktop: opens in the panel)\n"
    "  /cacheguard set <name> <value>\n"
    + "\n".join(_SET_USAGE.splitlines()[1:]) + "\n"
    "  /cacheguard reset                    delete cacheguard's stats and chat tracking (your chats and settings stay)\n"
    "  /cacheguard help                     this text\n"
    "\n"
    "Examples (copy and paste)\n"
    "  /cacheguard set mode log             record only: no result line\n"
    "  /cacheguard set mode on              record and show the result line"
)


def _parse_setting(name: str, raw: str) -> tuple[tuple[str, Any, str] | None, str]:
    """Validate one `name value` pair. Return ((config_key, value, shown), "") or (None, error)."""
    name, raw = name.lower(), raw.lower()
    if name == "mode":
        if raw not in config._MODES:
            return None, f"cacheguard: mode must be one of {', '.join(config._MODES)}."
        return (name, raw, raw), ""
    return None, f"cacheguard: no setting named '{name}'."


def _save_setting(key: str, value: Any) -> None:
    """Write one setting through the plugin context."""
    if config._CTX is None:
        raise RuntimeError("no plugin context")
    config._CTX.set_config(key, value)


def _cmd_set(args: list[str]) -> str:
    if len(args) != 2:
        return _SET_USAGE
    parsed, err = _parse_setting(args[0], args[1])
    if parsed is None:
        return (err + "\n" if err else "") + _SET_USAGE
    name, (key, value, shown) = args[0].lower(), parsed
    try:
        _save_setting(key, value)
    except Exception as exc:
        return f"cacheguard: could not write {name} ({exc})."
    return f"cacheguard: {name} = {shown} (saved to config)."


# Surfaces known to render a fenced code block as monospace text.
_MARKDOWN_SURFACES = frozenset({"telegram", "discord", "slack", "matrix", "mattermost", "webui"})


def _markdown_surface(platform: str = "") -> bool:
    """True when the reply goes to a Markdown renderer (fence the table), False for raw text.

    Chat apps and the web UI render Markdown; CLI, TUI and desktop are raw. With no named surface,
    the web UI is told apart by its loaded `api.commands` module and an unset HERMES_INTERACTIVE.
    """
    idents = [os.environ.get("HERMES_PLATFORM", ""), platform]
    idents = [str(ident).strip().lower() for ident in idents if str(ident).strip()]
    if idents:
        return any(ident in _MARKDOWN_SURFACES for ident in idents)
    if os.environ.get("HERMES_INTERACTIVE", "").strip().lower() in ("1", "true", "yes", "on"):
        return False  # classic CLI (and the TUI backend before it binds a session)
    webui = sys.modules.get("api.commands")
    return callable(getattr(webui, "execute_plugin_command", None))


def _unknown_argument(word: str) -> str:
    return f"cacheguard: unknown argument '{word}'. Try /cacheguard help."


def _cmd_show(raw_args: str = "", platform: str = "") -> str:
    """The /cacheguard command. platform: the surface Hermes calls it from (cli, telegram, ...)."""
    parts = (raw_args or "").split()
    if parts and parts[0].lower() == "help":
        if len(parts) > 1:
            return _unknown_argument(parts[1])
        # A Markdown renderer folds the spaces and joins the lines; a fence keeps them.
        return f"```\n{_HELP_TEXT}\n```" if _markdown_surface(platform) else _HELP_TEXT
    if parts and parts[0].lower() == "set":
        return _cmd_set(parts[1:])
    if parts and parts[0].lower() == "reset":
        return "usage: /cacheguard reset" if len(parts) > 1 else _cmd_reset()
    if parts and parts[0].lower() == "report":
        return _unknown_argument(parts[1]) if len(parts) > 1 else report._cmd_report(platform)
    show_all = bool(parts) and parts[0].lower() == "all"  # same as no word: no model filter
    return _summary(parts, show_all, platform)


def _cmd_reset() -> str:
    try:
        import shutil

        with storage._storage_lock():
            config._obs_path().unlink(missing_ok=True)
            config._versions_path().unlink(missing_ok=True)
            config._usage_path().unlink(missing_ok=True)
            shutil.rmtree(config._state_dir() / "sessions", ignore_errors=True)
            storage._obs_cache = None
        return "cacheguard: stats and chat tracking cleared. Settings kept."
    except Exception as exc:  # pragma: no cover
        return f"cacheguard: could not clear observations ({exc})."


def _summary(parts: list[str], show_all: bool, platform: str) -> str:
    # No subcommand: summary. "all" = every row. A word naming a recorded model = model filter.
    word = parts[0].lower() if parts else ""
    if len(parts) > 1:
        return _unknown_argument(parts[1])
    rows = storage._load_observations()
    if word and not show_all and not any(word in str(row.get("model") or "unknown").lower() for row in rows):
        return f"No recorded model matches {parts[0]}. /cacheguard help lists commands."
    model_filter = "" if show_all else word

    cfg = config._cfg()
    evaluated = measure.evaluate_observations(rows)

    models = measure._cold_cells(evaluated, model_filter)
    measured = sum(cell["calls"] for cells in models.values() for cell in cells)
    pauses = f"{measured:,} measured pause{'' if measured == 1 else 's'}"
    lines = [
        f"cacheguard  ·  mode {cfg['mode']}  ·  {pauses}",
        "help: /cacheguard help",
        "",
    ]
    if health._health_text():  # nothing to say when all is well
        lines += [health._health_text(), ""]
    causes = _cause_table(evaluated, model_filter)
    if causes:
        lines += [causes[0]]
        lines += ["```", *causes[1:], "```"] if _markdown_surface(platform) else causes[1:]
        lines.append("")
    lines.append("What lost the cache and what to change: /cacheguard report")
    return "\n".join(lines)


_CAUSE_ROWS = ("pause", "context changed", "tools changed", "system changed", "reasoning changed",
               "messages changed", "Hermes compacted", "unexplained", "model changed")
_ROWS_WITH_LOSSES_ONLY = ("context changed", "unexplained")  # no row when they have none


def _cause_cells(losses: dict[str, dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    """The cause rows to show, in table order, each with its cell (an empty one when it has no loss)."""
    empty = {"count": 0, "tokens": 0, "largest": 0, "model": ""}
    return [(name, losses.get(name, empty)) for name in _CAUSE_ROWS
            if name in losses or name not in _ROWS_WITH_LOSSES_ONLY]


def _cause_table(evaluated: list[dict[str, Any]], model_filter: str) -> list[str]:
    """Title and lines of the tokens rebilled per cause; nothing when no call lost the cache."""
    try:
        losses = measure._cause_losses(evaluated, model_filter, time.time())
    except Exception:
        return []
    if not losses:
        return []
    cells = _cause_cells(losses)
    rows = [(name, cell["count"], cell["tokens"],
             f"{measure._short_tokens(cell['largest']):>7}  {cell['model']}" if cell["count"] else f"{'—':>7}")
            for name, cell in cells]
    rows.append(("total", sum(c["count"] for _, c in cells), sum(c["tokens"] for _, c in cells), ""))
    return ["Tokens rebilled, last 30 days", f"{'cause':<17}  count  tokens  largest"] + [
        f"{name:<17}  {count:>5}  {measure._short_tokens(tokens):>6}  {largest}".rstrip()
        for name, count, tokens, largest in rows]


def _cmd_entry(raw_args: str = "", *, platform: str | None = "") -> str:
    """/cacheguard output with blank lines as one space: the Hermes TUI pager drops
    empty lines (NousResearch/hermes-agent#30782); the CLI shows both the same.
    Hermes passes `platform` to handlers that name it."""
    out = _cmd_show(raw_args, platform=str(platform or "").strip().lower())
    return "\n".join(line or " " for line in out.split("\n"))
