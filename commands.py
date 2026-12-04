"""The /cacheguard commands and the report they print."""

from __future__ import annotations

import os
import sys
import time
from typing import Any

from . import config, health, measure, storage

_SET_USAGE = (
    "usage: /cacheguard set <name> <value>\n"
    "      mode                log | on    log: record only. on: also result lines and blocks (default on)\n"
    "      block_model_change  on | off    with mode on: block a model or provider change (default on)\n"
    "      toast_notifications on | off    show result lines and notices in chat (default on)"
)

_HELP_TEXT = (
    "cacheguard help\n"
    "\n"
    "Commands\n"
    "  /cacheguard                          settings, tokens rebilled by cause, cache lost by pause\n"
    "  /cacheguard all                      every model, not only the top 10\n"
    "  /cacheguard <model>                  only models whose name contains this text\n"
    "  /cacheguard set <name> <value>\n"
    + "\n".join(_SET_USAGE.splitlines()[1:]) + "\n"
    "  /cacheguard reset                    delete cacheguard's stats and chat tracking (your chats and settings stay)\n"
    "  /cacheguard help                     this text\n"
    "\n"
    "Examples (copy and paste)\n"
    "  /cacheguard set mode log             record only: no result line, no block\n"
    "  /cacheguard set block_model_change off   keep the result lines, never stop a message\n"
    "  /cacheguard set toast_notifications off  keep the stats, show no notices"
)


def _parse_setting(name: str, raw: str) -> tuple[tuple[str, Any, str] | None, str]:
    """Validate one `name value` pair. Return ((config_key, value, shown), "") or (None, error)."""
    name, raw = name.lower(), raw.lower()
    if name == "mode":
        if raw not in config._MODES:
            return None, f"cacheguard: mode must be one of {', '.join(config._MODES)}."
        return (name, raw, raw), ""
    if name == "block_model_change":
        if raw not in ("on", "off"):
            return None, "cacheguard: block_model_change must be on or off."
        return (name, raw == "on", raw), ""
    if name == "toast_notifications":
        if raw not in ("on", "off"):
            return None, "cacheguard: toast_notifications must be on or off."
        return (name, raw == "on", raw), ""
    return None, ""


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
    show_all = bool(parts) and parts[0].lower() == "all"  # every row, not the top ones
    return _summary(parts, show_all, platform)


def _cmd_reset() -> str:
    try:
        import shutil

        with storage._storage_lock():
            config._obs_path().unlink(missing_ok=True)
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
        return f"No recorded model matches {parts[0]}. /cacheguard all lists models, /cacheguard help lists commands."
    model_filter = "" if show_all else word

    cfg = config._cfg()
    evaluated = measure.evaluate_observations(rows)

    models = measure._cold_cells(evaluated, model_filter)
    selected = sorted(
        ((model, cells) for model, cells in models.items() if any(cell["calls"] for cell in cells)),
        key=lambda pair: (-sum(cell["calls"] for cell in pair[1]), pair[0]))
    shown = selected if (show_all or model_filter) else selected[:_TOP_ROWS]
    measured = sum(cell["calls"] for _, cells in selected for cell in cells)
    # Same counts as the table cells below (cell "n" or the "/calls" denominator), for the shown rows.
    in_table = sum(cell["calls"] for _, cells in shown for cell in cells)
    pauses = f"{in_table:,} measured pause{'' if in_table == 1 else 's'}"
    lines = [
        f"cacheguard  ·  mode {cfg['mode']}"
        + (f"  ·  block_model_change {'on' if cfg['block_model_change'] else 'off'}"
           f"  ·  toast_notifications {'on' if cfg['toast_notifications'] else 'off'}" if cfg["mode"] == "on" else "")
        + f"  ·  {pauses}",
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
    lines.append("Cache lost after a pause, by pause length (all recorded calls)")
    if models and 0 < measured < measure._MIN_TABLE_CALLS:
        lines.append(f"({measured} measured pauses so far, need {measure._MIN_TABLE_CALLS})")
        return "\n".join(lines)
    table = _pause_table(shown, evaluated, model_filter)
    # A Markdown renderer folds the spaces and loses the columns; a fence keeps them.
    if table:  # no rows, no header
        lines += ["```", *table, "```"] if _markdown_surface(platform) else table
    if not models:
        lines.append(f"(no measured pauses for '{model_filter}')" if model_filter
                     else "(no measured pauses yet)")
    elif not selected:
        lines.append("(nothing counted yet: no call after a pause could be compared with the one before it)")
    if len(shown) < len(selected):
        lines.append(f"... {len(selected) - len(shown)} more models: /cacheguard all")
    return "\n".join(lines)


_CAUSE_ROWS = ("pause", "context changed", "tools changed", "system changed", "reasoning changed",
               "messages changed", "Hermes compacted", "unexplained", "model changed")
_ROWS_WITH_LOSSES_ONLY = ("context changed", "unexplained")  # no row when they have none


def _cause_table(evaluated: list[dict[str, Any]], model_filter: str) -> list[str]:
    """Title and lines of the tokens rebilled per cause; nothing when no call lost the cache."""
    try:
        losses = measure._cause_losses(evaluated, model_filter, time.time())
    except Exception:
        return []
    if not losses:
        return []
    cells = [(name, losses.get(name, {"count": 0, "tokens": 0})) for name in _CAUSE_ROWS
             if name in losses or name not in _ROWS_WITH_LOSSES_ONLY]
    rows = [(name, cell["count"], cell["tokens"],
             f"{measure._short_tokens(cell['largest']):>7}  {cell['model']}" if cell["count"] else f"{'—':>7}")
            for name, cell in cells]
    rows.append(("total", sum(c["count"] for _, c in cells), sum(c["tokens"] for _, c in cells), ""))
    return ["Tokens rebilled, last 30 days", f"{'cause':<17}  count  tokens  largest"] + [
        f"{name:<17}  {count:>5}  {measure._short_tokens(tokens):>6}  {largest}".rstrip()
        for name, count, tokens, largest in rows]


def _pause_table(shown: list[tuple[str, list[dict[str, int]]]], evaluated: list[dict[str, Any]],
                 model_filter: str) -> list[str]:
    """The table lines: one row per shown model, one column per pause bucket, then the TTL 10%."""
    try:
        suggested = measure._suggested_pauses(evaluated, model_filter)
    except Exception:
        suggested = {}
    if not shown:
        return []
    labels = [*measure._GAP_LABELS, "TTL 10%"]
    rendered_rows = []
    for model, cells in shown:
        values = []
        for cell in cells:
            if not cell["calls"]:
                values.append("—")
                continue
            values.append(f"{cell['cold']}/{cell['calls']}")
        values.append(suggested.get(model, "—"))
        rendered_rows.append((model, values))
    model_width = max([len("model")] + [len(model) for model, _ in rendered_rows])
    widths = [max([len(label)] + [len(values[i]) for _, values in rendered_rows])
              for i, label in enumerate(labels)]
    table = [f"{'model':<{model_width}}  " + "  ".join(
        label.rjust(width) for label, width in zip(labels, widths, strict=True))]
    for model, values in rendered_rows:
        table.append(f"{model:<{model_width}}  " + "  ".join(
            value.rjust(width) for value, width in zip(values, widths, strict=False)))
    return table


def _cmd_entry(raw_args: str = "", *, platform: str | None = "") -> str:
    """/cacheguard output with blank lines as one space: the Hermes TUI pager drops
    empty lines (NousResearch/hermes-agent#30782); the CLI shows both the same.
    Hermes passes `platform` to handlers that name it."""
    out = _cmd_show(raw_args, platform=str(platform or "").strip().lower())
    return "\n".join(line or " " for line in out.split("\n"))

_TOP_ROWS = 10
