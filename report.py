"""/cacheguard report: what lost the prompt cache over the last 30 days, why, and what to change. One HTML
file (inline SVG, one small inline script that remembers the reader's choices), offline, in local time. It
opens on a Simple view (the cost of the last 24 hours, 3 days or 7 days, and the costliest losses); a switch
shows the Detailed view with every chart."""

from __future__ import annotations

import html
import math
import random
import sqlite3
import time
from datetime import date, datetime, timedelta
from typing import Any

from . import commands, config, health, measure, storage

_DAY_S = 86400
_PAGE_DAYS = 30  # the whole page: the last 30 local days, nothing older
_CARD_DAYS = 7  # the cards and the fixes: the last 7 days, against the 7 before
_WEEKS = 5  # week-by-week tables: the weeks that touch the page
_TOP_MODELS = 6  # swimlanes: the costliest models, the rest in "other"
_BIGGEST = 10  # losses listed with their chat
_CURVE_MODELS = 10  # pause charts: the busiest models, at most
_CURVE_SHARE = 0.9  # pause charts: stop once these models hold 90% of the measured pauses
_PAUSE_TICKS = [(60, "1m"), (300, "5m"), (1200, "20m"), (3600, "1h"), (4 * 3600, "4h"), (12 * 3600, "12h"),
                (86400, "1d"), (3 * 86400, "3d"), (7 * 86400, "7d"), (30 * 86400, "30d")]
_LIVE_MINUTES = 180  # live view: the last 3 hours, one column per minute
_STEPS = (("1d", "1 day"), ("6h", "6 hours"))  # the daily chart's switch, the default first
_DESKTOP_SOURCES = frozenset({"local"})  # the platform Hermes Desktop names its chats with

# The Simple view's rolling windows: id, the switch's label, the window's length in seconds, and the words of
# the window before it (the comparison). The default first.
_WINDOWS = (
    ("24h", "24 h", _DAY_S, "the 24 hours before"),
    ("3d", "3 days", 3 * _DAY_S, "the 3 days before"),
    ("7d", "7 days", 7 * _DAY_S, "the 7 days before"),
)
_TOP_ROWS = 15  # the Simple view: losses in its table, then "N more losses not listed here"
_TOP_CAUSES = 3  # the Simple view: cause lines before the rest fold
# Under this amount a comparison is noise: the Simple view shows the amounts, not a percentage.
_MIN_BASE = {"api": 0.10, "paid": 0.10, "tok": 10_000}

# The three units every figure of the page is written in, in the switch's order, and its default: dollars at API
# price (a subscription counted like an API key), dollars really paid, tokens.
_UNITS = ("api", "paid", "tok")
_DEFAULT_UNIT = "api"
_UNIT_LABELS = {"api": "$ at API price, subscriptions included", "paid": "$ paid only", "tok": "Tokens"}

# A route whose tokens the user does not pay by the token. Someone with a Claude subscription uses it, not an
# API key, so an `anthropic` row counts as one; so does a route Hermes marks as included in a plan (Codex).
_SUBSCRIPTION_PROVIDERS = frozenset({"anthropic"})
# The API provider of an included route's model: Hermes prices that route at 0 and knows the same model, at the
# same API price, under its API provider. No entry: tokens only, as before.
_SUBSCRIPTION_API_PROVIDERS = {"openai-codex": "openai"}

# One colour per cause: pause and reasoning no longer share two blues, "unexplained" is not grey.
_COLORS = {
    "pause": "#0072B2", "reasoning changed": "#D55E00", "messages changed": "#CC79A7", "model changed": "#E69F00",
    "context changed": "#8C564B", "tools changed": "#56B4E9", "system changed": "#009E73",
    "Hermes compacted": "#6A3D9A", "unexplained": "var(--fg)",
}

# What to change, the same words the result line and this page use. One short, plain sentence per cause.
_ADVICE = {
    "pause": "The cache expired while you were away. See below how long each model keeps it.",
    "reasoning changed": "You changed the reasoning effort in the middle of a chat. Pick it when the chat starts.",
    "model changed": "You switched model in the middle of a chat. Switch in a new chat.",
    "messages changed": "An earlier message was edited, undone or retried: the chat is re-sent from there.",
    "tools changed": "A toolset or MCP server was turned on or off during the chat. Change tools between chats.",
    "system changed": "The system prompt changed (memory, personality, skills). Change these between chats.",
    "Hermes compacted": "Hermes summarised a long chat to make room. Start a new chat before it gets that long.",
    "context changed": "The request changed, but cacheguard could not tell which part. Check the chats listed below.",
    "unexplained": "Lost with no pause and no change: most likely the provider. Nothing to do on your side.",
}

_CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1f2328;--muted:#656d76;--grid:#d0d7de;--accent:#0072B2}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#9198a1;--grid:#30363d;--accent:#58a6ff}}
body{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;max-width:940px;margin:2em auto;padding:0 1em}
h2{font-size:1.15em;margin-top:2em}.muted{color:var(--muted)}
h3{font-size:1em;margin:1.4em 0 .2em}h3 .muted{font-weight:normal}
svg{width:100%;height:auto}svg text{fill:var(--fg);font-size:12px}svg .muted{fill:var(--muted)}
svg .grid{stroke:var(--grid)}ul.legend{list-style:none;padding:0;display:flex;flex-wrap:wrap;gap:.3em 1.2em}
.legend i{display:inline-block;width:.9em;height:.9em;margin-right:.4em;vertical-align:-1px}
table{border-collapse:collapse}td,th{padding:.2em .9em;border-bottom:1px solid var(--grid)}
th{text-align:left}td.n{text-align:right}
table.small{font-size:13px}table.small td{white-space:nowrap}
i.sw{display:inline-block;width:.8em;height:.8em;margin-right:.4em}
svg .lost{fill-opacity:.8}svg .kept{fill:var(--muted);fill-opacity:.3}
.legend i.kept{background:var(--muted);opacity:.5}
svg .curve{fill:none;stroke:var(--fg);stroke-width:2}svg .limit{stroke:#D55E00;stroke-dasharray:4 4}
svg polyline.calls{fill:none;stroke:var(--fg);stroke-width:1.6;stroke-opacity:.55}
.legend i.calls{height:2px;vertical-align:4px;background:var(--fg);opacity:.6}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:.8em;margin:1.2em 0}
.card{border:1px solid var(--grid);border-radius:8px;padding:.7em 1em}
.card b{display:block;font-size:1.7em;line-height:1.2}.card span{color:var(--muted);font-size:13px}
.card .down{color:#1a7f37}.card .up{color:#cf222e}
.fix{border-left:4px solid var(--c);padding:.3em .9em;margin:.6em 0}.fix b{font-size:1.05em}.fix p{margin:.2em 0}
details{margin:1.5em 0}summary{cursor:pointer;font-weight:600;font-size:1.1em}
table.pauses td{text-align:right}table.pauses td:first-child{text-align:left}
table.weeks th{white-space:nowrap}table.weeks td.n span{display:block;padding:0 .3em;border-radius:3px}
table.weeks th.n{text-align:right}
input.mode,input.view,input.period{display:none}
.switch{position:sticky;top:0;z-index:2;background:var(--bg);font-size:13px;padding:.75em 0 .7em;
border-bottom:1px solid var(--grid);margin-bottom:1.1em}
.switch .bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:.6em 1.2em}
.switch .brand{display:flex;align-items:center;gap:.6em}
.switch .mark{width:30px;height:30px;flex:none}
.switch .name{font-size:19px;font-weight:700;letter-spacing:-.02em;line-height:1.1}
.switch .name span{font-weight:400;color:var(--muted);margin-left:.3em}
.switch .stamp{font-size:12px;color:var(--muted);line-height:1.3}
.switch .controls{display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-end;gap:.45em 1em}
.switch .grp{display:inline-flex;align-items:center;white-space:nowrap}
.switch .grp>em{font-style:normal;font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);
margin-right:.5em}
.switch .seg{display:inline-flex;border:1px solid var(--grid);border-radius:8px;overflow:hidden}
.switch .seg label{border:0;border-radius:0;margin:0;padding:.28em .75em;color:var(--muted);cursor:pointer}
.switch .seg label+label{border-left:1px solid var(--grid)}
.switch .seg label:hover{color:var(--fg)}
#m-api:checked~.page .paid,#m-api:checked~.page .tok,#m-paid:checked~.page .api,#m-paid:checked~.page .tok,
#m-tok:checked~.page .api,#m-tok:checked~.page .paid{display:none}
#v-simple:checked~.page label[for=v-simple],#v-detailed:checked~.page label[for=v-detailed],
#p-24h:checked~.page label[for=p-24h],#p-3d:checked~.page label[for=p-3d],
#p-7d:checked~.page label[for=p-7d],
#m-api:checked~.page label[for=m-api],#m-paid:checked~.page label[for=m-paid],
#m-tok:checked~.page label[for=m-tok]{background:var(--fg);color:var(--bg)}
#m-api:checked~.page .z-api,#m-paid:checked~.page .z-paid,#m-tok:checked~.page .z-tok{display:none}
#v-simple:checked~.page .detailed,#v-detailed:checked~.page .simple{display:none}
#v-detailed:checked~.page .periods{display:none}
#p-24h:checked~.page .per-3d,#p-24h:checked~.page .per-7d,
#p-3d:checked~.page .per-24h,#p-3d:checked~.page .per-7d,
#p-7d:checked~.page .per-24h,#p-7d:checked~.page .per-3d{display:none}
.simple h2{margin:1.6em 0 .2em}
.simple .head{margin:.4em 0 1.4em}
.simple .big{font-size:2.2em;font-weight:650;line-height:1.05;margin:.1em 0}
.simple .big .muted,.simple .big span{font-weight:650}
.simple .sub{color:var(--muted);font-size:14px;margin:0}
.simple ul.causes{list-style:none;padding:0;margin:.6em 0 1.2em}
.simple ul.causes li{padding:.35em 0;border-bottom:1px solid var(--grid);font-size:14px}
.simple ul.causes li .before{color:var(--muted)}
.simple ul.causes li .advice{display:block;color:var(--muted);font-size:13px;margin:.15em 0 0 1.4em}
table.losses{width:100%;font-size:14px}
table.losses td{white-space:normal;vertical-align:top;padding:.35em .5em}
table.losses th{padding:.3em .5em;white-space:nowrap}
table.losses th.n{text-align:right}
table.losses td.t{white-space:nowrap;color:var(--muted)}
table.losses td.m,table.losses td.c,table.losses td.n{white-space:nowrap}
input.opt{display:none}#show-kept:not(:checked)~.page svg circle.kept{display:none}
label.toggle{display:inline-block;padding:.2em .7em;border:1px solid var(--grid);border-radius:6px;cursor:pointer;
font-size:13px}#show-kept:checked~.page label[for=show-kept]{background:var(--fg);color:var(--bg)}
footer{margin-top:3em;font-size:13px}
section.folded>:not(h2){display:none}button.fold{font-size:12px;margin-left:.6em;vertical-align:2px;
background:none;color:var(--muted);border:1px solid var(--grid);border-radius:5px;cursor:pointer}
.steps{font-size:13px;margin:.4em 0}.steps button{background:none;color:var(--fg);border:1px solid var(--grid);
border-radius:6px;padding:.15em .7em;margin-right:.3em;cursor:pointer}.steps button.on{background:var(--fg);color:var(--bg)}
table.small td.chat{white-space:normal;min-width:14em}td.chat small{display:block;color:var(--muted)}
"""


def _list_prices(provider: str, model: str) -> tuple[Any, Any, Any] | None:
    """Today's list price per million tokens from Hermes: (input, cache read, cache write), each a number or
    None. None when Hermes knows no price. A route a plan includes is priced as the same model through its API:
    one figure for every route. Hermes API: private."""
    from agent import usage_pricing

    route = usage_pricing.resolve_billing_route(model, provider=provider or None)
    if route.billing_mode == "subscription_included":
        api_provider = _SUBSCRIPTION_API_PROVIDERS.get(route.provider)
        if api_provider is None:
            return None  # no API price for this plan's models: tokens only
        provider, model = api_provider, route.model
    entry = usage_pricing.get_pricing_entry(model, provider=provider or None)
    if entry is None:
        return None
    return entry.input_cost_per_million, entry.cache_read_cost_per_million, entry.cache_write_cost_per_million


def _is_subscription(provider: str, model: str) -> bool:
    """True when the user does not pay these tokens by the token: an `anthropic` row (the page's assumption), or
    a route Hermes marks as included in a plan. Hermes API: private. Never raises."""
    if (provider or "").strip().lower() in _SUBSCRIPTION_PROVIDERS:
        return True
    try:
        from agent import usage_pricing

        route = usage_pricing.resolve_billing_route(model, provider=provider or None)
        return route.billing_mode == "subscription_included"
    except Exception:
        return False


def _price_finder() -> Any:
    """A function model key -> {"input": x, "write": y, "subscription": bool} (extra dollars per million tokens
    rebilled, either rate may be None), or None when the model shows tokens only. Each model is looked up once.
    Never raises."""
    known: dict[str, dict[str, Any] | None] = {}

    def find(model_key: str) -> dict[str, Any] | None:
        if model_key not in known:
            try:
                provider, _, model = model_key.partition("/")
                provider = "" if provider == "unknown" else provider
                prices = _list_prices(provider, model) if health._healthy("pricing_api") else None
                extra = None
                if prices is not None and prices[1] is not None:
                    extra = {"input": None if prices[0] is None else float(prices[0] - prices[1]),
                             "write": None if prices[2] is None else float(prices[2] - prices[1]),
                             "subscription": _is_subscription(provider, model)}
                known[model_key] = extra if extra and (extra["input"] is not None or extra["write"] is not None) \
                    else None
            except Exception:
                known[model_key] = None
        return known[model_key]

    return find


def _loss_usd(row: dict[str, Any], tokens: int, prices: dict[str, Any] | None) -> float | None:
    """Extra dollars of one loss: tokens x (rate - cache read rate), the write rate if the row wrote the cache."""
    if not prices:
        return None
    written = row.get("cache_write_tokens")
    rate = prices["write"] if config._finite_number(written) and written > 0 and prices["write"] is not None \
        else prices["input"]
    return None if rate is None else tokens * rate / 1e6


def _local_day(ts: Any) -> date:
    """The local day of a time: every day on the page is the user's day, not a UTC one."""
    return datetime.fromtimestamp(float(ts)).date()


def _midnight(day: date) -> float:
    """The time local day `day` starts at."""
    return datetime(day.year, day.month, day.day).timestamp()


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%b %d %H:%M")


def _when_short(ts: Any, today: date) -> str:
    """The local time of a call, with its day when it was not today: "18:20", "Dec 11, 00:36"."""
    moment = datetime.fromtimestamp(float(ts))
    return moment.strftime("%H:%M") if moment.date() == today else moment.strftime("%b %d, %H:%M")


def _plural(count: int, word: str, many: str | None = None) -> str:
    """'1 loss', '2 losses': `many` for the words that do not take a plain -s."""
    return f"{count} {word if count == 1 else (many or word + 's')}"


def _day_label(day: date) -> str:
    return day.strftime("%b %d")


def _span(first: date, last: date) -> str:
    """One day as "Dec 12", several as "Dec 11 to Dec 12"."""
    return _day_label(first) if first == last else f"{_day_label(first)} to {_day_label(last)}"


def _zone() -> str:
    """The local time zone's short name, so a reader knows which clock the times are on."""
    return datetime.now().astimezone().tzname() or "local"


def _period(first: date, last: date, days: int) -> str:
    """A section's period: its length, or "since <day>" when the journal is younger than that."""
    return f"last {days} days" if (last - first).days + 1 >= days else f"since {_day_label(first)}"


def _during(period: str) -> str:
    """The same period inside a sentence: "in the last 7 days", "since Dec 11"."""
    return f"in the {period}" if period.startswith("last") else period


def _model_name(row: dict[str, Any]) -> str:
    """The model without its provider prefix."""
    return str(row.get("model") or "unknown").rpartition("/")[2]


def _usd(value: float) -> str:
    return "< $0.01" if value < 0.005 else f"${value:,.2f}"


def _money(value: float | None) -> str:
    """A dollar figure, escaped: "< $0.01" is text, not a tag."""
    return html.escape("$0" if not value else _usd(value))


def _zero(priced: bool) -> dict[str, Any]:
    """An empty total in the units the page shows: tokens, and dollars when it has any price."""
    return {"tokens": 0, "api": 0.0 if priced else None, "paid": 0.0 if priced else None}


def _add(acc: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Add one loss to a total or a table cell. A loss with no price adds tokens only."""
    acc["tokens"] += int(values.get("tokens") or 0)
    for unit in ("api", "paid"):
        if values.get(unit) is not None:
            acc[unit] = (acc.get(unit) or 0.0) + values[unit]
    return acc


def _sum(items: Any, priced: bool = False) -> dict[str, Any]:
    out = _zero(priced)
    for values in items:
        _add(out, values)
    return out


def _units(priced: bool) -> tuple[str, ...]:
    """The units the page writes: all three when it can price a loss, tokens alone when it cannot."""
    return _UNITS if priced else ("tok",)


def _size(values: dict[str, Any], unit: str = "api") -> float:
    """The number a chart draws, in one unit: dollars, or tokens."""
    return float(values["tokens"]) if unit == "tok" else float(values.get(unit) or 0)


def _write(value: float, unit: str = "api") -> str:
    """One number as the page writes it in one unit: dollars, or tokens."""
    return measure._short_tokens(int(value)) if unit == "tok" else _money(value)


def _amount(values: dict[str, Any], unit: str = "api") -> str:
    """One figure of the page in one unit. In dollars, "—" for a loss Hermes knows no price of: no figure is
    invented for it."""
    if unit != "tok" and values.get("api") is None:
        return "—"
    return _write(_size(values, unit), unit)


def _each(values: dict[str, Any], priced: bool) -> str:
    """One figure in every unit at once: the switch shows one, CSS hides the others."""
    return "".join(f'<span class="{unit}">{_amount(values, unit)}</span>' for unit in _units(priced))


def _rank(values: dict[str, Any]) -> tuple[float, int]:
    """Sort key of a loss or a row: the API value first (one figure across every model and route), then the
    tokens, so a model with no price still ranks."""
    return (-float(values.get("api") or 0), -int(values["tokens"]))


def _axis_label(value: float, unit: str = "api") -> str:
    """An axis label: small dollar steps keep their digits ("$0.004", not "< $0.01")."""
    return f"${value:.3f}" if unit != "tok" and 0 < value < 0.01 else _write(value, unit)


def _delta(now_value: float | None, before_value: float | None) -> str:
    """The change against the 7 days before, in one span: "" when there is no figure to compare."""
    if not before_value or now_value is None:
        return ""
    change = 100 * (now_value - before_value) / before_value
    return f'<span class="{"up" if change > 0 else "down"}">{change:+.0f}% vs the 7 days before</span>'


def _values_delta(now_values: dict[str, Any], before_values: dict[str, Any], unit: str) -> str:
    """The change of one figure against the 7 days before, in one unit."""
    return _delta(_size(now_values, unit), _size(before_values, unit))


def _values(row: dict[str, Any], tokens: int, find: Any) -> dict[str, Any]:
    """One loss in every unit the page writes: its tokens, its dollars at API price, and the dollars really paid
    (0 on a subscription: a plan's quota used, not money)."""
    prices = find(str(row.get("model") or "unknown")) if find else None
    usd = _loss_usd(row, tokens, prices)
    subscription = bool(prices and prices["subscription"])
    return {"tokens": int(tokens), "api": usd, "paid": None if usd is None else (0.0 if subscription else usd),
            "subscription": subscription}


def _losses(evaluated: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str, int]]:
    """(row, cause, tokens rebilled) of each call that lost the cache."""
    out = []
    for row in evaluated:
        ts = row.get("ts")
        lost = measure._lost_tokens(row) if config._finite_number(ts) else None
        if lost:
            out.append((row, lost[0], lost[1]))
    return out


def _cause_name(cause: str) -> str:
    """The cause with its colour swatch, as in the chart legends."""
    return f'<i class="sw" style="background:{_COLORS.get(cause, "var(--accent)")}"></i>{html.escape(cause)}'


def _titles() -> dict[str, str]:
    """Chat titles from Hermes' own state.db, read-only: {session id: title}. A missing file, table or column
    gives no titles, never an error."""
    try:
        db = sqlite3.connect(f"{config._state_db_path().as_uri()}?mode=ro", uri=True)  # never writes the file
    except Exception:
        return {}
    try:
        titles = {}
        for session, title in db.execute("select id, title from sessions where title is not null"):
            if isinstance(title, str) and title.strip():
                titles[str(session)] = title.strip()
        return titles
    except Exception:
        return {}  # no sessions table, no title column: the page shows the chat ID alone
    finally:
        try:
            db.close()
        except Exception:
            pass


def _db_usage(lo: float, hi: float) -> tuple[dict[Any, int], dict[Any, int]]:
    """(calls per local day, tokens sent per local day) between two times, from Hermes' state.db, read-only:
    its assistant messages, and the input, cache read and cache write tokens of each chat by its start day.
    Approximate: it also counts cron, kanban and sub-agent calls, which cacheguard does not watch. A missing
    file, table or column gives nothing, never an error: the report says nothing about those days."""
    calls: dict[Any, int] = {}
    tokens: dict[Any, int] = {}
    try:
        db = sqlite3.connect(f"{config._state_db_path().as_uri()}?mode=ro", uri=True)  # never writes the file
    except Exception:
        return calls, tokens
    try:
        try:
            rows = db.execute("select timestamp from messages where role = 'assistant' "
                              "and timestamp >= ? and timestamp <= ?", (lo, hi))
            for (ts,) in rows:
                if config._finite_number(ts):
                    day = _local_day(ts)
                    calls[day] = calls.get(day, 0) + 1
        except Exception:
            pass  # no such table or column in this Hermes: no calls (the chats below may still count)
        try:
            rows = db.execute("select started_at, input_tokens, cache_read_tokens, cache_write_tokens "
                              "from sessions where started_at >= ? and started_at <= ?", (lo, hi))
            for started, input_tokens, cache_read, cache_write in rows:
                if not config._finite_number(started):
                    continue
                sent = [v for v in (input_tokens, cache_read, cache_write)
                        if config._finite_number(v) and v > 0]
                if sent:
                    day = _local_day(started)
                    tokens[day] = tokens.get(day, 0) + int(sum(sent))
        except Exception:
            pass
    finally:
        try:
            db.close()
        except Exception:
            pass
    return calls, tokens


def _usage(lo: float, hi: float) -> dict[Any, dict[str, int]]:
    """Calls and tokens sent per local day between two times, to read the losses against the usage:
    {day: {"calls": n, "tokens": n sent}}. The counter gives the days it holds (exact, the calls cacheguard
    saw); state.db gives the days before it started (approximate). A day that neither knows is absent.
    Never raises."""
    calls, tokens = storage._usage_by_day()
    out: dict[Any, dict[str, int]] = {}
    first = min(calls) if calls else None
    if first is not None:
        for day in set(calls) | set(tokens):
            if _local_day(lo) <= day <= _local_day(hi):
                out[day] = {"calls": calls.get(day, 0), "tokens": tokens.get(day, 0)}
    end = datetime(first.year, first.month, first.day).timestamp() if first is not None else hi
    if lo < end:  # the days the counter does not cover: Hermes' own numbers
        db_calls, db_tokens = _db_usage(lo, min(hi, end))
        for day in set(db_calls) | set(db_tokens):
            out.setdefault(day, {"calls": db_calls.get(day, 0), "tokens": db_tokens.get(day, 0)})
    return out


def _scale(top: float) -> tuple[float, float]:
    """(step, top of the axis): a round step that gives about 4 gridlines."""
    raw = max(top, 1e-9) / 4
    power = 10 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 5, 10) if raw <= m * power)
    return step, step * math.ceil(top / step - 1e-9)


def _pause_axis(longest: float, log: bool = False) -> tuple[Any, list[tuple[int, str]]]:
    """(seconds -> 0..1 along the axis, ticks) from 1 minute: cube root of the pause, so minutes and days both get
    room, or its log (more room for the short pauses most calls have)."""
    top = max(longest * 1.05, 600)
    shape = (lambda s: math.log(max(s, 60) / 60)) if log else (lambda s: (max(s, 60) / 60) ** (1 / 3))  # noqa: E731
    lo, hi = shape(60), shape(top)
    return (lambda s: (shape(s) - lo) / (hi - lo)), [(s, label) for s, label in _PAUSE_TICKS if s <= top]


def _time_ticks(start: float, end: float) -> list[tuple[float, str]]:
    """Time axis labels, at most about 10, on the local clock: minutes or hours for a short span, days for a
    longer one."""
    span = end - start
    if span <= 2 * _DAY_S:
        steps = (60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400)
        step = next(s for s in steps if span / s <= 10)
        first = math.ceil(start / step) * step
        out = []
        for stamp in range(int(first), int(end) + 1, int(step)):
            moment = datetime.fromtimestamp(stamp)
            label = moment.strftime("%b %d") if _local_day(stamp) != _local_day(stamp - step) else moment.strftime("%H:%M")
            out.append((stamp, label))
        return out
    step_days = max(1, math.ceil((span / _DAY_S) / 10))
    day = _local_day(start)
    while _midnight(day) < start:
        day += timedelta(days=1)
    out = []
    while _midnight(day) <= end:
        out.append((_midnight(day), _day_label(day)))
        day += timedelta(days=step_days)
    return out


def _dot(x: float, y: float, cause: str | None, tip: str, r: float = 3.2) -> str:
    """A call: grey when it kept the cache, else in the colour of the cause it lost it to."""
    paint = f'class="lost" style="fill:{_COLORS.get(cause, "var(--accent)")}"' if cause else 'class="kept"'
    return f'<circle {paint} cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}"><title>{html.escape(tip)}</title></circle>'


def _card(title: str, figures: str, note: str = "", change: str = "") -> str:
    """One card: its figures already written in their units, an optional note, the change against the 7 days
    before."""
    return (f'<div class="card"><span>{html.escape(title)}</span>{figures}'
            + (f"<span>{html.escape(note)}</span> " if note else "") + change + "</div>")


def _cards(now_losses: list[Any], before_losses: list[Any], usage: dict[Any, dict[str, int]],
           calls_now: int, period: str, today: date, priced: bool, compare: bool = True) -> str:
    """The last 7 days against the 7 before: what was lost, in every unit the switch shows, the share of the sent
    tokens it was, and how many messages lost the cache out of all the Hermes calls of those days. `compare` is
    False when the journal does not hold the 7 days before: then no change is shown."""
    start = today - timedelta(days=_CARD_DAYS - 1)
    was = start - timedelta(days=_CARD_DAYS)
    lost_now = _sum((item[3] for item in now_losses), priced)
    lost_before = _sum((item[3] for item in before_losses), priced)
    sent_now = sum(v["tokens"] for day, v in usage.items() if start <= day <= today)
    sent_before = sum(v["tokens"] for day, v in usage.items() if was <= day < start)
    share = 100 * lost_now["tokens"] / sent_now if sent_now else None
    share_before = 100 * lost_before["tokens"] / sent_before if sent_before else None
    share_card = (_card("Tokens re-sent without cache", f"<b>{share:.2f}%</b>", "of all tokens sent",
                        _delta(share, share_before) if compare else "") if share is not None
                  else _card("Tokens re-sent without cache", "<b>—</b>", "no usage counts for these days"))
    figures = "".join(f'<b class="{unit}">{_amount(lost_now, unit)}</b>' for unit in _units(priced))
    changes = "".join(f'<span class="{unit}">{_values_delta(lost_now, lost_before, unit)}</span>'
                      for unit in _units(priced)) if compare else ""
    return ('<div class="cards">'
            + _card(f"Lost, {period}", figures, "", changes)
            + share_card
            + _card("Messages that lost the cache", f"<b>{len(now_losses):,}</b>",
                    f"of {calls_now:,} Hermes calls",
                    _delta(len(now_losses), len(before_losses)) if compare else "")
            + "</div>")


def _fixes(now_losses: list[Any], before_losses: list[Any], priced: bool, period: str,
           compare: bool = True) -> str:
    """The 3 costliest causes of the last 7 days, each with what to change and, when the journal holds them, the
    7 days before."""
    title = f"<h2>What cost you most, {period}, and how to stop it</h2>"
    causes: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    before: dict[str, dict[str, Any]] = {}
    for _row, cause, _tokens, values in now_losses:
        _add(causes.setdefault(cause, _zero(priced)), values)
        counts[cause] = counts.get(cause, 0) + 1
    for _row, cause, _tokens, values in before_losses:
        _add(before.setdefault(cause, _zero(priced)), values)
    top = sorted(causes, key=lambda cause: _rank(causes[cause]))[:3]
    if not top:
        return title + f'<p class="muted">No message lost the cache {_during(period)}.</p>'
    rows = "".join(
        f'<div class="fix" style="--c:{_COLORS.get(cause, "var(--accent)")}"><b>{html.escape(cause)}</b> '
        f'<span class="muted">{counts[cause]} time{"" if counts[cause] == 1 else "s"}, '
        f'{_each(causes[cause], priced)}'
        + (f' (the 7 days before: {_each(before.get(cause, _zero(priced)), priced)})' if compare else "")
        + f'</span><p>{html.escape(_ADVICE.get(cause, ""))}</p></div>' for cause in top)
    return title + rows


def _calls_timeline(evaluated: list[dict[str, Any]], calls_day: dict[Any, int], period: str) -> str:
    """Every call of the page at its time: the pause before it upwards, its prompt size as the dot size,
    coloured by the cause when it lost the cache, grey when it kept it (hidden until asked for). The line on
    the right axis is how much Hermes was used each day."""
    points = []
    for row in evaluated:
        ts, gap, prompt = row.get("ts"), row.get("gap_s"), row.get("prompt_tokens")
        if config._finite_number(ts) and config._finite_number(gap) and gap >= 0:
            lost = measure._lost_tokens(row)
            points.append((float(ts), float(gap), prompt if config._finite_number(prompt) else 0,
                           lost, str(row.get("model") or "unknown")))
    if not points:
        return ""
    start, end = min(p[0] for p in points), max(p[0] for p in points)
    pad = max(end - start, 3600) * 0.02
    start, end = start - pad, end + pad
    width, height, left, right, top, bottom = 900, 340, 64, 64, 14, 48
    plot_w, plot_h = width - left - right, height - top - bottom
    up, ticks = _pause_axis(max(p[1] for p in points), log=True)
    biggest = max(max(p[2] for p in points), 1)
    x = lambda ts: left + plot_w * (ts - start) / (end - start)  # noqa: E731
    y = lambda s: top + plot_h * (1 - up(s))  # noqa: E731
    out = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Every call over time, cache lost or kept">']
    for seconds, label in ticks:
        out.append(f'<line class="grid" x1="{left}" x2="{width - right}" y1="{y(seconds):.1f}" y2="{y(seconds):.1f}"/>'
                   f'<text class="muted" x="{left - 6}" y="{y(seconds) + 4:.1f}" text-anchor="end">'
                   f'{"≤1m" if seconds == 60 else label}</text>')
    for moment, label in _time_ticks(start, end):
        out.append(f'<line class="grid" x1="{x(moment):.1f}" x2="{x(moment):.1f}" y1="{top}" y2="{top + plot_h}"/>'
                   f'<text class="muted" x="{x(moment):.1f}" y="{top + plot_h + 15}" text-anchor="middle">'
                   f"{label}</text>")
    days = sorted(day for day in calls_day if start <= _midnight(day) <= end)
    if days:
        step, ceiling = _scale(max(calls_day[day] for day in days))
        yc = lambda v: top + plot_h * (1 - v / ceiling)  # noqa: E731
        out.append('<polyline class="calls" points="'
                   + " ".join(f"{x(_midnight(day)):.1f},{yc(calls_day[day]):.1f}" for day in days) + '"/>')
        for i in range(int(round(ceiling / step)) + 1):
            out.append(f'<text class="muted" x="{width - right + 6}" y="{yc(i * step) + 4:.1f}">'
                       f"{i * step:,.0f}</text>")
        out.append(f'<text class="muted" x="{width - 12}" y="{top + plot_h / 2}" text-anchor="middle" '
                   f'transform="rotate(90 {width - 12} {top + plot_h / 2})">Hermes calls per day</text>')
    for ts, gap, prompt, lost, model in sorted(points, key=lambda p: (p[3] is not None, -p[2])):  # losses on top
        r = 2 + 6 * math.sqrt(prompt / biggest)
        what = f"lost {measure._short_tokens(lost[1])} ({lost[0]})" if lost else "cache kept"
        tip = (f"{_when(ts)}, {model}: {measure._short_pause(gap) if gap >= 60 else 'no'} pause, "
               f"prompt {measure._short_tokens(prompt)}, {what}")
        out.append(_dot(x(ts), y(gap), lost[0] if lost else None, tip, r))
    out.append(f'<text class="muted" x="{left + plot_w / 2}" y="{height - 4}" text-anchor="middle">'
               "Time of the call</text>"
               f'<text class="muted" x="14" y="{top + plot_h / 2}" text-anchor="middle" '
               f'transform="rotate(-90 14 {top + plot_h / 2})">Pause before the call</text></svg>')
    causes = [name for name in commands._CAUSE_ROWS if any(p[3] and p[3][0] == name for p in points)]
    legend = ('<li><i class="kept"></i>cache kept (hidden)</li>' + "".join(
        f'<li><i style="background:{_COLORS[name]}"></i>{html.escape(name)}</li>' for name in causes))
    if days:
        legend = '<li><i class="calls"></i>Hermes calls per day (right scale)</li>' + legend
    lost_n = sum(1 for p in points if p[3])
    return (f"<h2>Every call, {period}</h2>"
            '<p><label class="toggle" for="show-kept">Show the calls that kept the cache</label></p>'
            f'<p class="muted">{lost_n} call{"" if lost_n == 1 else "s"} lost the cache, out of '
            f"{len(points):,} recorded. One dot per call: "
            "the higher, the longer the pause before it; the bigger, the larger the prompt. The line is how much "
            "you used Hermes each day. Hover a dot for its numbers.</p>"
            f'<ul class="legend">{legend}</ul>{"".join(out)}')


def _swimlanes(slots: list[Any], label: Any, lanes: dict[str, dict[Any, dict[str, dict[str, Any]]]],
               order: list[str], causes: list[str], calls: dict[Any, int], priced: bool, unit: str,
               slot_name: str = "one day", every: int = 0) -> str:
    """Time x model x cause in one SVG, in one unit: a grey lane on top with the Hermes calls per slot (when
    known), then one lane per model (the costliest first), a bar per slot (a day, or 6 hours) stacked by cause on
    one shared scale. `label(slot)` names a slot. A lane that is zero in this unit is left out."""
    width, left, right, lane_h, gap, top, bottom = 900, 230, 10, 30, 5, 4, 22
    plot_w = width - left - right
    slot = plot_w / max(len(slots), 1)
    bar = max(min(slot * 0.75, 30), 1.5)
    every = every or -(-len(slots) // 12)
    calls_peak = max((calls.get(key, 0) for key in slots), default=0)
    order = [model for model in order
             if any(_size(values, unit) for stack in lanes[model].values() for values in stack.values())]
    peak = max((sum(_size(v, unit) for v in lanes[model].get(key, {}).values()) for model in order for key in slots),
               default=0)
    if not order or not peak:
        return ""
    extra = 1 if calls_peak else 0
    height = top + (len(order) + extra) * (lane_h + gap) + bottom
    svg = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Lost per day, by model and cause">']
    if calls_peak:
        base = top + lane_h
        svg.append(f'<line class="grid" x1="{left}" x2="{width - right}" y1="{base}" y2="{base}"/>'
                   f'<text class="muted" x="{left - 8}" y="{top + lane_h / 2 + 4}" text-anchor="end">'
                   "Hermes calls per day</text>")
        points = " ".join(f"{left + slot * j + slot / 2:.1f},{base - lane_h * calls.get(key, 0) / calls_peak:.1f}"
                          for j, key in enumerate(slots))
        svg.append(f'<polyline class="calls" points="{points}"/>')
        for j, key in enumerate(slots):  # hover targets along the top lane
            svg.append(f'<rect x="{left + slot * j:.1f}" y="{top}" width="{slot:.1f}" height="{lane_h}" '
                       f'fill="transparent"><title>{label(key)}: {calls.get(key, 0):,} Hermes calls</title>'
                       "</rect>")
    for i, model in enumerate(order):
        y0 = top + (i + extra) * (lane_h + gap)
        base = y0 + lane_h
        total = _sum((values for stack in lanes[model].values() for values in stack.values()), priced)
        svg.append(f'<line class="grid" x1="{left}" x2="{width - right}" y1="{base}" y2="{base}"/>'
                   f'<text x="{left - 8}" y="{y0 + lane_h / 2 + 4}" text-anchor="end">'
                   f'<tspan font-weight="600">{html.escape(model)}</tspan>'
                   f'<tspan class="muted"> {_amount(total, unit)}</tspan></text>')
        for j, key in enumerate(slots):
            stack = lanes[model].get(key, {})
            parts = [(cause, stack.get(cause, _zero(priced))) for cause in causes]
            if not any(_size(values, unit) for _, values in parts):
                continue
            pos, y = left + slot * j + (slot - bar) / 2, base
            tip = (f"{label(key)}, {model}: "
                   + ", ".join(f"{cause} {_amount(values, unit)}" for cause, values in parts if _size(values, unit)))
            svg.append(f"<g><title>{html.escape(tip)}</title>")
            for cause, values in parts:
                h = lane_h * _size(values, unit) / peak
                if h > 0:
                    y -= h
                    svg.append(f'<rect x="{pos:.1f}" y="{y:.1f}" width="{bar:.1f}" height="{max(h, .8):.1f}" '
                               f'fill="{_COLORS[cause]}"/>')
            svg.append("</g>")
    for j, key in enumerate(slots):
        if j % every == 0:
            svg.append(f'<text class="muted" x="{left + slot * j + slot / 2:.1f}" y="{height - 6}" '
                       f'text-anchor="middle">{html.escape(label(key)).removesuffix(" 00h")}</text>')
    svg.append("</svg>")
    return f'<p class="muted">Tallest bar: {_axis_label(peak, unit)} in {slot_name}.</p>' + "".join(svg)


def _live(kept: list[dict[str, Any]], losses: list[Any], now: float, priced: bool) -> str:
    """The last 3 hours, one column per minute: each loss a bar in its cause's colour (stacked when a minute
    holds several), each call that kept the cache a grey tick under the axis. One SVG per unit."""
    start = now - _LIVE_MINUTES * 60
    in_window = lambda row: start <= float(row["ts"]) <= now  # noqa: E731
    lost = [loss for loss in losses if in_window(loss[0])]
    lost_ids = {id(loss[0]) for loss in lost}
    calls = [row for row in kept if in_window(row)]
    title = f"<h2>Live, last 3 hours <span class=\"muted\">(until {datetime.fromtimestamp(now):%H:%M})</span></h2>"
    note = ('<p class="muted">The page is a snapshot: run /cacheguard report again to see newer calls. '
            "One column per minute; a bar is a call that lost the cache, coloured by cause; a grey tick under the "
            "line is a call that kept it.</p>")
    if not calls:
        return title + note + '<p class="muted">No call recorded in the last 3 hours.</p>'
    column = lambda ts: min(int((float(ts) - start) // 60), _LIVE_MINUTES - 1)  # noqa: E731
    width, left, right, top, plot_h, bottom = 900, 64, 10, 8, 110, 34
    plot_w = width - left - right
    slot = plot_w / _LIVE_MINUTES
    bar = max(slot * 0.8, 1)
    base = top + plot_h
    stacks: dict[int, list[Any]] = {}
    for loss in lost:
        stacks.setdefault(column(loss[0]["ts"]), []).append(loss)
    charts = []
    for unit in _units(priced):
        peak = max((sum(_size(loss[3], unit) for loss in stack) for stack in stacks.values()), default=0)
        svg = [f'<svg viewBox="0 0 {width} {base + bottom}" role="img" aria-label="Last 3 hours, minute by minute">',
               f'<line class="grid" x1="{left}" x2="{width - right}" y1="{base}" y2="{base}"/>']
        for moment, label in _time_ticks(start, now):
            svg.append(f'<line class="grid" x1="{left + plot_w * (moment - start) / (now - start):.1f}" '
                       f'x2="{left + plot_w * (moment - start) / (now - start):.1f}" y1="{top}" y2="{base}"/>'
                       f'<text class="muted" x="{left + plot_w * (moment - start) / (now - start):.1f}" '
                       f'y="{base + 26}" text-anchor="middle">{label}</text>')
        if peak:
            svg.append(f'<text class="muted" x="{left - 6}" y="{top + 8}" text-anchor="end">'
                       f"{_axis_label(peak, unit)}</text>")
        for col, stack in sorted(stacks.items()):
            y = base
            for row, cause, _tokens, values in stack:
                h = plot_h * _size(values, unit) / peak if peak else 0
                y -= max(h, 2)
                tip = (f"{_when(float(row['ts']))}, {_model_name(row)}: lost {_amount(values, unit)} "
                       f"({cause})")
                svg.append(f'<rect class="lost" x="{left + slot * col:.1f}" y="{y:.1f}" width="{bar:.1f}" '
                           f'height="{max(h, 2):.1f}" style="fill:{_COLORS.get(cause, "var(--accent)")}">'
                           f"<title>{html.escape(tip)}</title></rect>")
        for row in calls:
            if id(row) not in lost_ids:
                svg.append(f'<rect class="kept" x="{left + slot * column(row["ts"]):.1f}" y="{base + 3}" '
                           f'width="{bar:.1f}" height="6"><title>{_when(float(row["ts"]))}, '
                           f"{html.escape(_model_name(row))}: cache kept</title></rect>")
        svg.append("</svg>")
        charts.append(f'<div class="{unit}">{"".join(svg)}</div>')
    causes = [name for name in commands._CAUSE_ROWS if any(loss[1] == name for loss in lost)]
    legend = ('<li><i class="kept"></i>cache kept</li>' + "".join(
        f'<li><i style="background:{_COLORS[name]}"></i>{html.escape(name)}</li>' for name in causes))
    return (title + note + f'<p>{len(calls)} call{"" if len(calls) == 1 else "s"} recorded, {len(lost)} lost the '
            f'cache.</p><ul class="legend">{legend}</ul>' + "".join(charts))


def _week_table(kind: str, order: list[str], weeks: list[date], grid: dict[str, dict[str, dict[date, dict[str, Any]]]],
                sent: dict[date, int], priced: bool, tips: bool, today: date) -> str:
    """One table: a row per cause or model, a column per week (newest on the right), a total row and the share
    of the sent tokens each week. A cell is tinted by how bad that week is for that row, in every unit; the
    switch shows one, and a row that is zero in the unit shown is hidden in that unit."""
    units = _units(priced)
    rows = []
    for name in order:
        cells = grid[kind].get(name, {})
        peak = {unit: max((_size(cells.get(week, _zero(priced)), unit) for week in weeks), default=0)
                for unit in units}
        if not any(peak.values()):
            continue  # nothing in any unit the page shows
        tint = _COLORS.get(name, "var(--accent)") if kind == "cause" else "var(--accent)"
        tds = "".join(
            '<td class="n">' + "".join(
                f'<span class="{unit}" style="background:color-mix(in srgb,{tint} '
                f'{int(55 * _size(cells.get(week, _zero(priced)), unit) / peak[unit]) if peak[unit] else 0}%,'
                f'transparent)">{_amount(cells[week], unit) if week in cells and _size(cells[week], unit) else "—"}'
                "</span>" for unit in units) + "</td>" for week in weeks)
        label = _cause_name(name) if kind == "cause" else html.escape(name)
        if tips:  # the advice on hover keeps the rows one line high
            label = f'<span title="{html.escape(_ADVICE.get(name, ""))}">{label}</span>'
        zero = " ".join(f"z-{unit}" for unit in units if not peak[unit])
        attr = f' class="{zero}"' if zero else ""
        rows.append(f'<tr{attr}><td>{label}</td>{tds}</tr>')
    total = {week: _zero(priced) for week in weeks}
    for cells in grid[kind].values():
        for week, values in cells.items():
            _add(total[week], values)
    totals = "".join(f'<td class="n">{_each(total[week], priced) if total[week]["tokens"] else "—"}</td>'
                     for week in weeks)
    share = "".join(f'<td class="n">{100 * total[week]["tokens"] / sent[week]:.2f}%</td>'
                    if sent.get(week) and total[week]["tokens"] else "<td></td>" for week in weeks)
    head = "".join(f'<th class="n">{_day_label(week)}{"*" if week == _monday(today) else ""}</th>' for week in weeks)
    return (f'<table class="small weeks"><tr><th>{kind}</th>{head}</tr>{"".join(rows)}'
            f'<tr><th>total</th>{totals}</tr>'
            f'<tr><td>tokens re-sent, % of all sent</td>{share}</tr></table>')


def _weekly(losses: list[Any], days: list[date], usage: dict[Any, dict[str, int]], priced: bool,
            today: date) -> str:
    """Week by week, by cause and by model: the weeks that touch the page, the newest on the right."""
    weeks = sorted({_monday(day) for day in days})[-_WEEKS:]
    if len(weeks) < 2:
        return ""
    grid: dict[str, dict[str, dict[date, dict[str, Any]]]] = {"cause": {}, "model": {}}
    for row, cause, _tokens, values in losses:
        week = _monday(_local_day(row["ts"]))
        if week in weeks:
            for kind, name in (("cause", cause), ("model", _model_name(row))):
                _add(grid[kind].setdefault(name, {}).setdefault(week, _zero(priced)), values)
    if not grid["cause"]:
        return ""
    sent: dict[date, int] = {}
    for day, cell in usage.items():
        week = _monday(day)
        if week in weeks:
            sent[week] = sent.get(week, 0) + cell["tokens"]
    causes = [name for name in commands._CAUSE_ROWS if name in grid["cause"]]
    models = sorted(grid["model"], key=lambda name: -sum(
        float(values.get("api") or 0) for values in grid["model"][name].values()))
    span = f"{_day_label(weeks[0])} to {_day_label(days[-1])}"
    return (f"<h2>Week by week, by cause, {span}</h2>"
            '<p class="muted">Columns are weeks starting on Monday, the newest on the right (* = this week, not '
            "over). The darker the cell, the worse that week for that row. Changed a setting? Its row should fade "
            "after that week. The last row takes out how much you used Hermes: compare that row from week to "
            "week.</p>"
            + _week_table("cause", causes, weeks, grid, sent, priced, True, today)
            + f"<h2>Week by week, by model, {span}</h2>"
            + _week_table("model", models, weeks, grid, sent, priced, False, today))


def _costliest(losses: list[Any], titles: dict[str, str], priced: bool, period: str) -> str:
    """The costliest losses of the last 7 days with their chat: title from Hermes' state.db, its short ID under
    it, the model without its provider prefix. One table per unit, the switch showing one: ranked by its own
    figure (dollars by API value, one figure across routes, then tokens), a row that is zero in the unit left
    out, a subscription saying so next to its value. "—" when the row has no chat."""
    title = f"<h2>Costliest losses, {period}</h2>"
    if not losses:
        return title + f'<p class="muted">No message lost the cache {_during(period)}.</p>'
    tables = []
    for unit in _units(priced):
        big = sorted((loss for loss in losses if _size(loss[3], unit)),
                     key=lambda loss: (-_size(loss[3], unit), -loss[3]["tokens"], -float(loss[0]["ts"])))[:_BIGGEST]
        if not big:
            empty = "No money paid in these losses." if unit == "paid" else \
                "No price known for these losses: tokens only." if unit == "api" else ""
            tables.append(f'<div class="{unit}"><p class="muted">{empty}</p></div>')
            continue
        rows = []
        for row, cause, _tokens, values in big:
            session = row.get("session")
            if isinstance(session, str) and session:
                chat = html.escape(titles.get(session, "—")) + f"<small>{html.escape(storage._short_id(session))}</small>"
            else:
                chat = "—"
            mark = ' <span class="muted">subscription</span>' if values["subscription"] and values["api"] else ""
            rows.append(f'<tr><td>{_when(float(row["ts"]))}</td><td class="chat">{chat}</td>'
                        f'<td>{html.escape(_model_name(row))}</td><td>{_cause_name(cause)}</td>'
                        f'<td class="n">{_amount(values, unit)}{mark}</td></tr>')
        tables.append(f'<div class="{unit}"><table class="small"><tr><th>when</th><th>chat</th><th>model</th>'
                      f'<th>cause</th><th>lost</th></tr>{"".join(rows)}</table></div>')
    return title + "".join(tables)


def _pause_section(evaluated: list[dict[str, Any]], period: str) -> str:
    """How long each model keeps the cache, as an HTML table with a plain sentence for the keep-it-under column."""
    measured = sum(cell["calls"] for cells in measure._cold_cells(evaluated).values() for cell in cells)
    title = f"<h2>How long each model keeps the cache, {period}</h2>"
    if measured < measure._MIN_TABLE_CALLS:
        return title + '<p class="muted">Not enough pauses measured yet.</p>'
    models = measure._cold_cells(evaluated)
    shown = sorted(((model, cells) for model, cells in models.items()
                    if sum(cell["calls"] for cell in cells) >= measure._MIN_TABLE_CALLS),
                   key=lambda pair: (-sum(cell["calls"] for cell in pair[1]), pair[0]))
    if not shown:
        return title + '<p class="muted">Not enough pauses measured yet.</p>'
    try:
        suggested = measure._suggested_pauses(evaluated)
    except Exception:
        suggested = {}
    head = "".join(f"<th>{label}</th>" for label in measure._GAP_LABELS)
    rows = "".join(
        f'<tr><td>{html.escape(model)}</td>'
        + "".join(f'<td>{cell["cold"]}/{cell["calls"]}</td>' if cell["calls"] else "<td>—</td>" for cell in cells)
        + f'<td><b>{html.escape(str(suggested.get(model, "—")))}</b></td></tr>' for model, cells in shown)
    # The sentence above the table promises a time; print it only when a row shows one (not — or none).
    times = any(str(suggested.get(model, "—")) not in ("—", "none") for model, _ in shown)
    lead = "<p>Answer within this time and the cache is kept 9 times in 10.</p>" if times else ""
    return (title + lead
            + f'<table class="small pauses"><tr><th>model</th>{head}<th>keep it under</th></tr>{rows}</table>'
            '<p class="muted">Cells: messages that lost the cache / messages sent after a pause that long.</p>')


def _pause_points(evaluated: list[dict[str, Any]]) -> dict[str, list[tuple[float, float, bool]]]:
    """Per model, each measured pause (the pause table's calls): (time, pause seconds, cache lost)."""
    out: dict[str, list[tuple[float, float, bool]]] = {}
    for row in evaluated:
        gap, ts = measure._measured_gap(row), row.get("ts")
        if gap is not None and config._finite_number(ts):
            out.setdefault(str(row.get("model") or "unknown"), []).append((float(ts), gap, bool(row["cold"])))
    return out


def _other_losses(evaluated: list[dict[str, Any]]) -> dict[str, list[tuple[float, float, str, int]]]:
    """Per model, the losses the pause charts do not count (a change, or no pause): (time, pause, cause, tokens)."""
    out: dict[str, list[tuple[float, float, str, int]]] = {}
    for row, cause, tokens in _losses(evaluated):
        gap = row.get("gap_s")
        if measure._measured_gap(row) is None:
            out.setdefault(str(row.get("model") or "unknown"), []).append(
                (float(row["ts"]), float(gap) if config._finite_number(gap) else 0.0, cause, tokens))
    return out


def _pause_curve(model: str, points: list[tuple[float, float, bool]],
                 others: list[tuple[float, float, str, int]] | None = None) -> str:
    """One chart: pause length along, each call a dot (lost on top, kept below) and the share lost to the pause
    as a line. `others`: the model's losses to a change, drawn in their cause's colour, not in the line."""
    others = others or []
    width, height, left, right, top, bottom = 900, 210, 64, 40, 14, 34
    plot_w, plot_h = width - left - right, height - top - bottom
    along, ticks = _pause_axis(max([gap for _, gap, _ in points] + [gap for _, gap, _, _ in others]))
    x = lambda s: left + plot_w * along(s)  # noqa: E731
    y = lambda share: top + plot_h * (1 - share)  # noqa: E731
    out = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(model)}: cache lost by pause">']
    for share in (0, 0.5, 1):
        out.append(f'<line class="grid" x1="{left}" x2="{width - right}" y1="{y(share):.1f}" y2="{y(share):.1f}"/>'
                   f'<text class="muted" x="{left - 6}" y="{y(share) + 4:.1f}" text-anchor="end">{share:.0%}</text>')
    out.append(f'<line class="limit" x1="{left}" x2="{width - right}" y1="{y(measure._SUGGEST_LOSS):.1f}" '
               f'y2="{y(measure._SUGGEST_LOSS):.1f}"/><text class="muted" x="{width - right + 4}" '
               f'y="{y(measure._SUGGEST_LOSS) + 4:.1f}">{measure._SUGGEST_LOSS:.0%}</text>')
    for seconds, label in ticks:
        out.append(f'<line class="grid" x1="{x(seconds):.1f}" x2="{x(seconds):.1f}" y1="{top}" y2="{top + plot_h}"/>'
                   f'<text class="muted" x="{x(seconds):.1f}" y="{top + plot_h + 15}" text-anchor="middle">'
                   f'{"≤1m" if seconds == 60 else label}</text>')
    jitter = random.Random(model)
    for ts, gap, lost in sorted(points, key=lambda p: p[1]):
        share = jitter.uniform(0.84, 0.96) if lost else jitter.uniform(0.04, 0.16)
        out.append(_dot(x(gap), y(share), "pause" if lost else None,
                        f"{_when(ts)}: {measure._short_pause(gap)} pause, cache {'lost' if lost else 'kept'}"))
    for ts, gap, cause, tokens in others:
        out.append(_dot(x(gap), y(jitter.uniform(0.84, 0.96)), cause,
                        f"{_when(ts)}: {measure._short_pause(gap) if gap >= 60 else 'no'} pause, "
                        f"lost {measure._short_tokens(tokens)} ({cause}), not counted in the line"))
    blocks = measure._loss_blocks([(gap, lost) for _, gap, lost in points])
    path = f"M{x(blocks[0][0]):.1f} {y(blocks[0][2]):.1f}"
    for (_, end, _, _), (_, _, share, _) in zip(blocks, blocks[1:], strict=False):
        path += f"H{x(end):.1f}V{y(share):.1f}"
    out.append(f'<path class="curve" d="{path}H{x(blocks[-1][1]):.1f}"/>'
               f'<text class="muted" x="{left + plot_w / 2}" y="{height - 4}" text-anchor="middle">'
               "Pause before the message</text></svg>")
    lost = sum(1 for _, _, gone in points if gone)
    other = f", {len(others)} other losses (a change)" if others else ""
    return (f'<h3>{html.escape(model)} <span class="muted">{lost} of {len(points)} lost after a pause{other}</span>'
            f"</h3>{''.join(out)}")


def _pause_curves(evaluated: list[dict[str, Any]]) -> str:
    """The pause chart of the busiest models, the busiest first: as many as it takes to show 90% of the measured
    pauses, at most 10, each with enough measured pauses."""
    models = sorted(((model, points) for model, points in _pause_points(evaluated).items()
                     if len(points) >= measure._MIN_TABLE_CALLS), key=lambda pair: (-len(pair[1]), pair[0]))
    total, shown, kept = sum(len(points) for _, points in models), 0, []
    for model, points in models[:_CURVE_MODELS]:
        if shown >= _CURVE_SHARE * total:
            break
        kept.append((model, points))
        shown += len(points)
    others = _other_losses(evaluated)
    return "".join(_pause_curve(model, points, others.get(model)) for model, points in kept)


# The page's only script: it remembers the reader's choices in localStorage (view, period, unit, show kept calls,
# each chart's step, folded sections) and restores them on reload. Without it the page still works, with the
# defaults: the Simple view, the last 24 hours, the figures at API price.
_SCRIPT = """(function(){var K='cacheguard.report.';
function get(k){try{return localStorage.getItem(K+k)}catch(e){return null}}
function set(k,v){try{localStorage.setItem(K+k,v)}catch(e){}}
var u=get('unit'),r=u&&document.getElementById('m-'+u);if(r)r.checked=true;
document.querySelectorAll('input.mode').forEach(function(i){i.addEventListener('change',function(){set('unit',i.id.slice(2))})});
[['view','v-'],['period','p-']].forEach(function(pair){var name=pair[0],pre=pair[1],v=get(name);
if(v){var b=document.getElementById(pre+v);if(b)b.checked=true}
document.querySelectorAll('input.'+name).forEach(function(i){
i.addEventListener('change',function(){set(name,i.id.slice(pre.length))})})});
var k=document.getElementById('show-kept');if(k){k.checked=get('kept')==='1';
k.addEventListener('change',function(){set('kept',k.checked?'1':'0')})}
function pick(g,s){var d=document.querySelectorAll('.step[data-group="'+g+'"]'),ok=false;
d.forEach(function(e){if(e.dataset.step===s)ok=true});if(!ok)return;
d.forEach(function(e){e.hidden=e.dataset.step!==s});
document.querySelectorAll('.steps[data-group="'+g+'"] button').forEach(function(b){b.classList.toggle('on',b.dataset.step===s)});
set('step.'+g,s)}
document.querySelectorAll('.steps').forEach(function(p){var g=p.dataset.group;
p.querySelectorAll('button').forEach(function(b){b.addEventListener('click',function(){pick(g,b.dataset.step)})});
var s=get('step.'+g);if(s)pick(g,s)});
var folded;try{folded=JSON.parse(get('folded')||'[]')}catch(e){folded=[]}
document.querySelectorAll('section[data-id]').forEach(function(sec){var h=sec.querySelector('h2');if(!h)return;
var id=sec.dataset.id,b=document.createElement('button');b.className='fold';h.appendChild(b);
function show(f){sec.classList.toggle('folded',f);b.textContent=f?'show':'hide'}
show(folded.indexOf(id)>=0);
b.addEventListener('click',function(){var f=!sec.classList.contains('folded');show(f);
folded=folded.filter(function(x){return x!==id});if(f)folded.push(id);set('folded',JSON.stringify(folded))})})})();"""


def _section(name: str, content: str) -> str:
    """A part of the page the reader can fold (the script adds the button to its first title). Empty: nothing."""
    return f'<section data-id="{name}">{content}</section>' if content else ""


def _steps(group: str, variants: list[tuple[str, str, str]]) -> str:
    """A chart drawn at several steps, one shown: buttons to pick (the first one shown by default; the script
    switches and remembers). `variants`: (step id, button label, html)."""
    variants = [variant for variant in variants if variant[2]]
    if not variants:
        return ""
    on = ' class="on"'
    buttons = "".join(f'<button type="button" data-step="{step}"{on if i == 0 else ""}>'
                      f"{html.escape(label)}</button>" for i, (step, label, _) in enumerate(variants))
    return (f'<div class="steps" data-group="{group}">One bar per: {buttons}</div>' + "".join(
        f'<div class="step" data-group="{group}" data-step="{step}"{" hidden" if i else ""}>{content}</div>'
        for i, (step, _, content) in enumerate(variants)))


def _document(body: str, priced: bool = False) -> str:
    """The page around the two views: one file, the radios of the unit, view and period switches and one checkbox
    for the calls that kept the cache (CSS alone shows or hides what they pick), and the script that remembers
    the reader's choices. No price anywhere: no unit switch, and every figure is tokens."""
    radios = "".join(f'<input type="radio" class="mode" name="unit" id="m-{unit}"'
                     f'{" checked" if unit == _DEFAULT_UNIT else ""}>' for unit in _UNITS) if priced else ""
    radios += ('<input type="radio" class="view" name="view" id="v-simple" checked>'
               '<input type="radio" class="view" name="view" id="v-detailed">')
    radios += "".join(f'<input type="radio" class="period" name="period" id="p-{key}"'
                      f'{" checked" if key == _WINDOWS[0][0] else ""}>' for key, *_ in _WINDOWS)
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>cacheguard report</title>'
            f"<style>{_CSS}</style></head><body>{radios}"
            '<input type="checkbox" class="opt" id="show-kept"><div class="page">'
            f"{body}</div><script>{_SCRIPT}</script></body></html>")


# The bar's shield mark, filled with the accent colour: the page's name, then its stamp.
_MARK = ('<svg class="mark" viewBox="0 0 24 24" aria-hidden="true">'
         '<path d="M12 2.2 20 5.4v6.1c0 5-3.4 8.9-8 10.3-4.6-1.4-8-5.3-8-10.3V5.4z" fill="var(--accent)"/>'
         '<path d="M8 9.2h8M8 12.2h8M8 15.2h5" stroke="var(--bg)" stroke-width="1.7" stroke-linecap="round"/></svg>')


def _seg(name: str, items: Any) -> str:
    """One segmented switch: its name in muted small caps, then its labels joined in one frame."""
    labels = "".join(f'<label for="{key}">{html.escape(label)}</label>' for key, label in items)
    return f'<span class="grp"><em>{name}</em><span class="seg">{labels}</span></span>'


def _bar(priced: bool) -> str:
    """The one sticky bar: the page's name and stamp on the left, the switches on the right."""
    stamp = f"{time.strftime('%b')} {time.localtime().tm_mday}, {time.strftime('%H:%M')} {_zone()}"
    brand = (f'<div class="brand">{_MARK}<div><div class="name">cacheguard<span>report</span></div>'
             f'<div class="stamp">Prompt cache losses \u00b7 {html.escape(stamp)}</div></div></div>')
    controls = (_seg("View", (("v-simple", "Simple"), ("v-detailed", "Detailed")))
                + '<span class="periods">' + _seg("Last", ((f"p-{key}", label) for key, label, *_ in _WINDOWS))
                + "</span>")
    if priced:
        controls += _seg("Show", ((f"m-{unit}", _UNIT_LABELS[unit]) for unit in _UNITS))
    return f'<div class="switch"><div class="bar">{brand}<div class="controls">{controls}</div></div></div>'


def _footer() -> str:
    version = storage._plugin_version() or "?"
    return ('<footer class="muted">Made by cacheguard '
            f"{html.escape(version)}, a Hermes plugin. Nothing in this page leaves your machine. It shows your "
            "chat titles: check them before you share the page.</footer>")


def _change(now_values: dict[str, Any], before_values: dict[str, Any], unit: str) -> str:
    """The change of one figure against the window before, in one unit: "+37%", or "" when there is nothing to
    compare or the earlier amount is under the floor."""
    now_value, before_value = _size(now_values, unit), _size(before_values, unit)
    if not before_value or before_value < _MIN_BASE[unit]:
        return ""
    change = 100 * (now_value - before_value) / before_value
    return f'<span class="{"up" if change > 0 else "down"}">{change:+.0f}%</span>'


def _cause_totals(losses: list[Any], priced: bool) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Per cause of these losses: its total in every unit, and its number of losses."""
    totals: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}
    for _row, cause, _tokens, values in losses:
        _add(totals.setdefault(cause, _zero(priced)), values)
        counts[cause] = counts.get(cause, 0) + 1
    return totals, counts


def _loss_rank(loss: tuple[Any, ...]) -> tuple[Any, ...]:
    """Costliest first by API price (one figure across routes), a loss with no known price last, then tokens,
    then the newest."""
    values = loss[3]
    return (values["api"] is None, -(values["api"] or 0.0), -values["tokens"], -float(loss[0]["ts"]))


def _loss_table(losses: list[Any], priced: bool, today: date) -> str:
    """The period's losses in one table: time (with its day when not today), model, cause, lost. Costliest first,
    the first _TOP_ROWS, then how many losses are not listed."""
    ordered = sorted(losses, key=_loss_rank)
    shown = ordered[:_TOP_ROWS]
    rows = "".join(
        f'<tr><td class="t">{_when_short(row["ts"], today)}</td>'
        f'<td class="m">{html.escape(_model_name(row))}</td>'
        f'<td class="c">{_cause_name(cause)}</td>'
        f'<td class="n">{_each(values, priced)}</td></tr>' for row, cause, _tokens, values in shown)
    more = len(ordered) - len(shown)
    note = (f'<p class="sub">and {_plural(more, "more loss", "more losses")} not listed here.</p>'
            if more > 0 else "")
    return ('<table class="losses"><tr><th>time</th><th>model</th><th>cause</th><th class="n">lost</th></tr>'
            + rows + "</table>" + note)


def _simple_window(losses: list[Any], now: float, seconds: int, period: str, before: str, compared: bool,
                   priced: bool, today: date) -> str:
    """One period of the Simple view: its total, the comparison when the journal holds the window before, one
    line per cause with what to change, then the one table of its losses."""
    lo = now - seconds
    here = [loss for loss in losses if lo <= float(loss[0]["ts"]) <= now]
    there = [loss for loss in losses if lo - seconds <= float(loss[0]["ts"]) < lo]
    total = _sum((loss[3] for loss in here), priced)
    was = _sum((loss[3] for loss in there), priced)

    figures = "".join(f'<span class="{unit}">{_amount(total, unit)}</span>' for unit in _units(priced))
    sub = f'{_plural(len(here), "message")} lost the cache'
    if compared:  # only when the journal holds the whole window before: no comparison otherwise
        for unit in _units(priced):
            change = _change(total, was, unit)
            sub += (f'<span class="{unit}"> · {before}: {_amount(was, unit)}'
                    + (f" ({change})" if change else "") + "</span>")
    head = ('<div class="head">'
            f'<p class="sub">Lost {_during(period)}</p><p class="big">{figures}</p>'
            f'<p class="sub">{sub}</p></div>')
    if not here:
        return head + f'<p class="sub">No message lost the cache {_during(period)}.</p>'

    totals, counts = _cause_totals(here, priced)
    was_totals, was_counts = _cause_totals(there, priced)
    lines = []
    for cause in sorted(totals, key=lambda name: _rank(totals[name])):
        line = (f'<i class="sw" style="background:{_COLORS.get(cause, "var(--accent)")}"></i>'
                f'<b>{html.escape(cause)}</b>: {_plural(counts[cause], "loss", "losses")}, '
                f'{_each(totals[cause], priced)}')
        if compared:
            line += (f' <span class="before">({before}: '
                     f'{_plural(was_counts.get(cause, 0), "loss", "losses")}, '
                     f'{_each(was_totals.get(cause, _zero(priced)), priced)})</span>')
        advice = _ADVICE.get(cause, "")
        if advice:
            line += f'<span class="advice">{html.escape(advice)}</span>'
        lines.append(f"<li>{line}</li>")
    causes = f'<ul class="causes">{"".join(lines[:_TOP_CAUSES])}</ul>'
    if len(lines) > _TOP_CAUSES:
        causes += (f'<details><summary>{_plural(len(lines) - _TOP_CAUSES, "more cause", "more causes")}'
                   f'</summary><ul class="causes">{"".join(lines[_TOP_CAUSES:])}</ul></details>')
    return head + causes + _loss_table(here, priced, today)


def _simple_view(losses: list[Any], now: float, first_ts: float, priced: bool, today: date) -> str:
    """The three windows, each written once; CSS shows the one the switch picks. A journal younger than a window
    says since when it counts, as the Detailed view does."""
    first_day = _local_day(first_ts)
    blocks = []
    for key, _label, seconds, before in _WINDOWS:
        compared = first_ts <= now - 2 * seconds  # the journal starts before the window before begins
        if seconds == _DAY_S:  # _period speaks in days: the 24-hour window has its own words
            period = "last 24 hours" if first_ts <= now - seconds else f"since {_day_label(first_day)}"
        else:
            period = _period(first_day, today, seconds // _DAY_S)
        blocks.append(f'<div class="per-{key}">'
                      + _simple_window(losses, now, seconds, period, before, compared, priced, today)
                      + "</div>")
    return ('<p class="sub">What the lost cache cost you, and what to change. Switch to Detailed for every '
            "chart.</p>" + "".join(blocks)
            + f'<p class="sub">Times in {_zone()}. Costliest first, ranked by API price in every unit; a model '
            "with no known price comes last.</p>")


def _detailed(kept: list[dict[str, Any]], losses: list[Any], priced: bool, now: float, today: date,
              first_ts: float, any_rows: bool) -> str:
    """Today's page, the Detailed view: the cards, the causes with what to change, and every chart of the last
    30 days. The cards and the causes compare with the 7 days before only when the journal holds those days."""
    if not kept:
        return ('<p class="muted">No calls recorded yet.</p>' if not any_rows
                else f'<p class="muted">No calls recorded in the last {_PAGE_DAYS} days.</p>')
    compare = first_ts <= now - 2 * _CARD_DAYS * _DAY_S
    first_kept = today - timedelta(days=_PAGE_DAYS - 1)
    first_day = _local_day(min(row["ts"] for row in kept))
    last_day = _local_day(max(row["ts"] for row in kept))
    page_period = _period(first_day, last_day, _PAGE_DAYS)
    card_period = _period(first_day, last_day, _CARD_DAYS)

    usage = _usage(_midnight(first_kept), now + 1)
    calls_day = {day: cell["calls"] for day, cell in usage.items()}

    card_start = today - timedelta(days=_CARD_DAYS - 1)
    before_start = card_start - timedelta(days=_CARD_DAYS)
    this_losses = [loss for loss in losses if card_start <= _local_day(loss[0]["ts"]) <= today]
    before_losses = [loss for loss in losses if before_start <= _local_day(loss[0]["ts"]) < card_start]
    calls_now = sum(cell["calls"] for day, cell in usage.items() if card_start <= day <= today)
    if not calls_now:  # no counter and no state.db for these days: count what cacheguard recorded itself
        calls_now = sum(1 for row in kept if card_start <= _local_day(row["ts"]) <= today)

    calls_total = sum(cell["calls"] for day, cell in usage.items()
                      if max(first_day, first_kept) <= day <= today)
    unpriced = sum(1 for _row, _cause, _tokens, values in losses if values["api"] is None)
    prices_line = ("Dollars: today's list prices, an estimate. \"Paid only\" leaves out subscriptions; they count "
                   "at what the same tokens cost through the API, which is not money you paid. This page assumes a "
                   "chat on an Anthropic account is a subscription, not an API key.")
    if unpriced:
        prices_line += (f" {unpriced} loss{'' if unpriced == 1 else 'es'} on models with no known price: "
                        "tokens only.")
    intro = ('<header>'
             "<p>Providers keep the start of your chat in a cache and bill it at a small part of the price. When "
             "the cache is lost, the whole chat is sent again at full price. This page shows when that happened, "
             "why, and whether it gets better after you change something.</p>"
             f'<p class="muted">{len(kept):,} calls recorded by cacheguard, {_span(first_day, last_day)}'
             + (f"; {calls_total:,} Hermes calls {_during(page_period)}" if calls_total else "")
             + f". Times in {_zone()}. {prices_line}</p></header>")

    start = max(first_day, first_kept)
    days = [start + timedelta(days=i) for i in range((today - start).days + 1)]
    spans = (last_day - first_day).days + 1
    daily = ""
    if spans >= 2 and losses:
        model_total: dict[str, dict[str, Any]] = {}
        seen = set()
        for row, cause, _tokens, values in losses:
            _add(model_total.setdefault(_model_name(row), _zero(priced)), values)
            seen.add(cause)
        ranked = sorted(model_total, key=lambda name: _rank(model_total[name]))
        shown = ranked[:_TOP_MODELS] + (["other"] if len(ranked) > _TOP_MODELS else [])
        causes = [cause for cause in commands._CAUSE_ROWS if cause in seen]
        six_hours = [(day, h) for day in days for h in range(0, 24, 6)]
        steps = {  # step: (slots, slot of a time, slot label, calls per slot, words for one slot, label every)
            "1d": (days, _local_day, _day_label, calls_day, "one day", 0),
            "6h": (six_hours, lambda ts: (_local_day(ts), datetime.fromtimestamp(ts).hour // 6 * 6),
                   lambda key: f"{_day_label(key[0])} {key[1]:02d}h", {}, "6 hours", 4 * -(-len(days) // 12)),
        }
        variants = []
        for step, button in _STEPS:
            slots, slot_of, label, calls, slot_name, every = steps[step]
            lanes: dict[str, dict[Any, dict[str, dict[str, Any]]]] = {}
            for row, cause, _tokens, values in losses:
                model = _model_name(row)
                lane = model if model in shown else "other"
                _add(lanes.setdefault(lane, {}).setdefault(slot_of(row["ts"]), {}).setdefault(cause, _zero(priced)),
                     values)
            for model in shown:
                lanes.setdefault(model, {})
            variants.append((step, button, "".join(
                f'<div class="{unit}">{svg}</div>' for unit in _units(priced)
                if (svg := _swimlanes(slots, label, lanes, shown, causes, calls, priced, unit, slot_name, every)))))
        legend = "".join(f'<li><i style="background:{_COLORS[cause]}"></i>{html.escape(cause)}</li>'
                         for cause in causes)
        chart = _steps("lanes", variants)
        if chart:
            daily = (f"<h2>Every day, by model and cause, {_day_label(days[0])} to {_day_label(days[-1])}</h2>"
                     '<p class="muted">The line on top: how much you used Hermes that day (one-day bars only). '
                     "Below, one lane per model, the costliest on top; each bar is one day or 6 hours, coloured by "
                     "cause, on one shared scale. Hover a bar for its numbers.</p>"
                     f'<ul class="legend">{legend}</ul>{chart}')

    weekly = _weekly(losses, days, usage, priced, today)
    curves = _pause_curves(kept)
    return (intro
            + _cards(this_losses, before_losses, usage, calls_now, card_period, today, priced, compare)
            + _section("fixes", _fixes(this_losses, before_losses, priced, card_period, compare))
            + _section("live", _live(kept, losses, now, priced))
            + _section("calls", _calls_timeline(kept, calls_day, page_period))
            + _section("daily", daily)
            + _section("weekly", weekly)
            + _section("costliest", _costliest(this_losses, _titles() if this_losses else {}, priced, card_period))
            + _section("pauses", _pause_section(kept, page_period)
                       + (f"<details><summary>Pause charts, per model</summary>{curves}</details>" if curves else "")))


def _page(rows: list[dict[str, Any]]) -> str:
    """The whole HTML page for these journal rows: the Simple view (the default) and the Detailed one, over the
    last 30 local days, nothing older."""
    evaluated = measure.evaluate_observations(rows)
    now = time.time()
    today = _local_day(now)
    first_kept = today - timedelta(days=_PAGE_DAYS - 1)
    kept = [row for row in evaluated
            if config._finite_number(row.get("ts")) and first_kept <= _local_day(row["ts"]) <= today]
    first_ts = min((float(row["ts"]) for row in rows if config._finite_number(row.get("ts"))), default=now)
    find = _price_finder()
    losses = [(row, cause, tokens, _values(row, tokens, find)) for row, cause, tokens in _losses(kept)]
    priced = any(values["api"] is not None for _, _, _, values in losses)
    body = (_bar(priced)
            + f'<div class="simple">{_simple_view(losses, now, first_ts, priced, today)}</div>'
            + f'<div class="detailed">{_detailed(kept, losses, priced, now, today, first_ts, bool(rows))}</div>'
            + _footer())
    return _document(body, priced)


def _cmd_report(platform: str = "") -> str:
    """Write report.html in the cacheguard folder and return the message with its link; on a Hermes Desktop
    chat, post the card that opens the page in the side panel instead. Never raises."""
    try:
        path = config._state_dir() / "report.html"
        page = _page(storage._load_observations())
        storage._replace_file(path, lambda fh: fh.write(page))
    except Exception as exc:
        return f"cacheguard: could not write the report ({exc})."
    message = f"cacheguard: report written to {path.as_uri()}"  # a file:// URL: clickable where links are
    if platform in _DESKTOP_SOURCES and _post_report_card(message, path):
        return "cacheguard: report written."
    return message


def _post_report_card(text: str, path) -> bool:
    """Post the card desktop/plugin.js claims to open the page in the side panel (Desktop shows a
    command's reply as plain text, so a directive there is never claimed). Unclaimed, the card shows
    `text`. True unless the card surely did not land. Never raises."""
    try:
        result = config._CTX.post_card(
            {"text": text, "directive": {"name": "cacheguard", "attrs": {"file": str(path)}}})
        return bool(result.get("ok")) or result.get("certain") is False
    except Exception:
        return False
