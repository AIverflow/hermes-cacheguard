"""What the journal says: one observation per call, cold-cache verdicts and the pause table."""

from __future__ import annotations

from typing import Any

from . import config, guard, storage

_TRIM_TOLERANCE = 0.05  # a prompt this much smaller (or less) than the last is a trim, not a rewrite


def detect_observation(state: dict[str, Any], attempt: dict[str, Any]) -> dict[str, Any]:
    """Build one immutable, domain-aware observation from a successful attempt."""
    session = state.get("session") or {}
    model = attempt.get("model") or "unknown/unknown"
    api_mode = attempt.get("api_mode")
    last_api_ts = session.get("last_api_ts") if isinstance(session, dict) else None
    exact_session = (isinstance(session, dict) and isinstance(session.get("api_mode"), str)
                     and bool(session.get("api_mode")) and config._finite_number(last_api_ts) and last_api_ts >= 0)
    previous = None  # the session file holds the last prompt of the model and API mode now in use
    if exact_session and session.get("model") == model and session.get("api_mode") == api_mode:
        last_prompt = session.get("prompt_tokens")
        if config._finite_number(last_prompt) and last_prompt >= 0:
            previous = last_prompt

    prompt = attempt.get("prompt_tokens")
    read = attempt.get("cache_read_tokens")
    write = attempt.get("cache_write_tokens")
    usage_missing = prompt is None and read is None and write is None
    changes = attempt.get("changes")  # guard._diff_fingerprints: {} nothing changed, None not compared
    if usage_missing:
        cause = "usage_missing"
    elif exact_session and (session.get("model") != model or session.get("api_mode") != api_mode):
        cause = "model_switch"
    elif not exact_session or previous is None:
        cause = "start"
    elif changes or (changes is None and prompt is not None and prompt < previous
                     and previous - prompt > _TRIM_TOLERANCE * previous):  # no fingerprint: guessed from the size
        cause = "rewrite"
    else:
        cause = None

    gap = None
    dispatch_ts = attempt.get("dispatch_ts")
    if exact_session and config._finite_number(dispatch_ts):  # exact_session: last_api_ts is finite
        gap = max(0.0, float(dispatch_ts) - float(last_api_ts))
    if not exact_session:
        previous = None
    return {
        "ts": attempt.get("ts"), "model": model, "api_mode": api_mode, "gap_s": gap,
        "prompt_tokens": prompt, "cache_read_tokens": read, "cache_write_tokens": write, "prev_prompt_tokens": previous, "cause": cause,
        **(changes or {}),
    }


_WARMUP_HITS = 2  # cache reads a model must have shown before a call that read 0 is judged
_COLD_SHARE = 0.30  # a call that reloads at least this share of the prompt lost the cache


def _cache_lost(reloaded: int, baseline: int) -> bool:
    """The one "cache lost" rule, for every turn."""
    return reloaded >= _COLD_SHARE * baseline


def _reloaded_on_change(row: dict[str, Any]) -> int | None:
    """Tokens a model-change turn had to reload ("up to": the new message was never cached),
    or None when the call reported no usage."""
    prompt, read = row.get("prompt_tokens"), row.get("cache_read_tokens")
    if config._finite_number(prompt) and config._finite_number(read) and prompt > 0:
        return max(0, int(prompt) - int(read))
    return None


def evaluate_observations(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return read-time verdicts, preserving source rows and append order."""
    result = []
    positive_reads = {}
    for source in rows:
        row = dict(source)
        prompt, read, expected = (source.get("prompt_tokens"), source.get("cache_read_tokens"),
                                  source.get("prev_prompt_tokens"))
        model, mode = source.get("model"), source.get("api_mode")
        known_domain = (isinstance(model, str) and "/" in model
                        and model.split("/", 1)[0] not in ("", "unknown")
                        and model.split("/", 1)[1] not in ("", "unknown")
                        and isinstance(mode, str) and mode not in ("", "unknown"))
        evaluable = bool(known_domain and source.get("cause") is None
                         and isinstance(expected, int) and not isinstance(expected, bool) and expected > 0
                         and isinstance(prompt, int) and not isinstance(prompt, bool) and prompt >= 0
                         and isinstance(read, int) and not isinstance(read, bool) and read >= 0)
        needs_hits = 0  # cache reads still missing before this call (which read 0) can be judged
        if evaluable and read == 0:
            needs_hits = max(0, _WARMUP_HITS - positive_reads.get((model, mode), 0))
            evaluable = not needs_hits
        delta = max(0, expected - read) if evaluable else None
        cold = _cache_lost(delta, expected) if evaluable else None
        if evaluable:  # never report more rebilled than was sent
            delta = max(0, min(delta, min(expected, prompt) - read))
        row.update(evaluable=evaluable, needs_hits=needs_hits, miss_delta=delta, cold=cold)
        result.append(row)
        if known_domain:
            value = source.get("cache_read_tokens")
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                domain = (source.get("model"), source.get("api_mode"))
                positive_reads[domain] = positive_reads.get(domain, 0) + 1
    return result


_CAUSE_WINDOW_S = 30 * 86400  # the per-cause table covers the last 30 days
_CAUSE_NAMES = {"rewrite": "context changed", "model_switch": "model changed"}
_PART_NAMES = {"tools": "tools changed", "system": "system changed", "reasoning": "reasoning changed",
               "messages": "messages changed", "compaction": "Hermes compacted"}
# For a rewrite row with no part: one that shrank the prompt this much is a compaction (real ones shrink 55-75%)
_COMPACT_SHRINK = 0.30


def _lost_tokens(row: dict[str, Any]) -> tuple[str, int] | None:
    """(cause, tokens rebilled) of an evaluated row that lost the cache; None when it kept it,
    cannot be judged, or reported no usage. With no change seen, a pause under a minute is unexplained."""
    cause = row.get("cause")
    if cause is None:
        if not (row.get("evaluable") and row.get("cold")):
            return None
        short = config._finite_number(row.get("gap_s")) and row["gap_s"] < config._MIN_PAUSE_S
        return "unexplained" if short else "pause", row["miss_delta"]
    reloaded = _reloaded_on_change(row)
    if cause not in _CAUSE_NAMES or reloaded is None or not _cache_lost(reloaded, row["prompt_tokens"]):
        return None
    if cause == "rewrite":
        if row.get("part") in _PART_NAMES:
            return _PART_NAMES[row["part"]], reloaded
        prev = row.get("prev_prompt_tokens")
        if config._finite_number(prev) and prev - row["prompt_tokens"] > _COMPACT_SHRINK * prev:
            return _PART_NAMES["compaction"], reloaded
    return _CAUSE_NAMES[cause], reloaded


def _cause_losses(evaluated: list[dict[str, Any]], model_filter: str, now: float,
                  window: float = _CAUSE_WINDOW_S) -> dict[str, dict[str, Any]]:
    """Per cause, the last 30 days (or `window` seconds): lost calls, tokens rebilled, the largest loss and its model."""
    out: dict[str, dict[str, Any]] = {}
    for row in evaluated:
        model, ts = str(row.get("model") or "unknown"), row.get("ts")
        if not config._finite_number(ts) or ts < now - window or model_filter not in model.lower():
            continue
        lost = _lost_tokens(row)
        if lost is None:
            continue
        cell = out.setdefault(lost[0], {"count": 0, "tokens": 0, "largest": 0, "model": ""})
        cell["count"] += 1
        cell["tokens"] += lost[1]
        if lost[1] > cell["largest"]:
            cell["largest"], cell["model"] = lost[1], model
    return out


def _maybe_lost(row: dict[str, Any]) -> bool:
    """A cheap look at a new row: could it be a loss? Only then is the journal read to judge it."""
    cause = row["cause"]
    if cause is None:
        prev, read = row["prev_prompt_tokens"], row["cache_read_tokens"]
        return prev is not None and read is not None and prev > 0 and _cache_lost(prev - read, prev)
    reloaded = _reloaded_on_change(row)
    return cause in _CAUSE_NAMES and reloaded is not None and _cache_lost(reloaded, row["prompt_tokens"])


def _journaled(row: dict[str, Any], last_read: Any) -> bool:
    """True for a row something reads: a pause of a minute or more, a changed model or context, or a loss
    of the cache the chat's last call (`last_read` tokens) had read. A quick call that kept the cache, or
    from a provider with no cache, would only use up the journal. A row with an unknown pause cannot be read back."""
    if not config._finite_number(row["gap_s"]) or storage._old_unused_row(row):
        return False
    return (row["gap_s"] >= config._MIN_PAUSE_S or row["cause"] in ("rewrite", "model_switch")
            or (config._finite_number(last_read) and last_read > 0 and _maybe_lost(row)))


def _record_response(payload: dict[str, Any], response: Any, dispatch_ts: float, response_ts: float,
                     show: bool) -> dict[str, Any] | None:
    """Keep the call's row and session update. Returns the call's verdict when `show` (a result line
    or the no-usage notice may be due); the journal is read for it only when the call may have lost the cache."""
    raw_usage = response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
    prompt = cached = written = None
    if raw_usage is not None:
        from agent.usage_pricing import normalize_usage

        usage = normalize_usage(raw_usage, provider=payload.get("provider"), api_mode=payload.get("api_mode"))
        prompt, cached, written = usage.prompt_tokens, usage.cache_read_tokens, usage.cache_write_tokens
        if any(not isinstance(x, int) or isinstance(x, bool) or x < 0 for x in (prompt, cached, written)):
            raise ValueError("invalid normalized usage")
    sid = str(payload.get("session_id") or "")
    attempt = {
        "ts": response_ts, "dispatch_ts": dispatch_ts,
        "model": config._model_key(payload.get("provider"), payload.get("model")),
        "api_mode": str(payload.get("api_mode") or "unknown"),
        "prompt_tokens": prompt, "cache_read_tokens": cached, "cache_write_tokens": written,
    }
    auxiliary = guard._is_auxiliary(payload)
    if auxiliary:
        return None  # background calls neither count nor move the chat's state
    # How much Hermes was used that day, per model: the same calls the journal counts, losses read against it.
    storage._record_usage(attempt["model"], prompt, response_ts)
    prefix = guard._take_prefix(sid, str(payload.get("api_request_id") or ""))
    if prefix is not None:
        attempt["changes"] = prefix[1]
    with storage._storage_lock():
        rec = storage._read_session(sid)
        row = detect_observation({"session": rec}, attempt)
        if sid:
            row["session"] = sid  # joins the row to Hermes' state.db; older rows have none
        rows = storage._read_observations() if show and _maybe_lost(row) else []
        if _journaled(row, rec.get("cache_read_tokens")):
            storage._write_observation(row)
            storage._maybe_trim_observations(config._JOURNAL_ROWS)
        updated = dict(rec, last_api_ts=response_ts, model=attempt["model"], api_mode=attempt["api_mode"],
                       cache_read_tokens=cached)
        if prompt is not None:
            updated["prompt_tokens"] = prompt
        if prefix is not None:
            updated["prefix"] = prefix[0]
            for key in ("prefix_n", "prefix_hash", *(("compacted",) if prefix[2] else ())):
                updated.pop(key, None)
        storage._write_json_atomic(storage._session_file(sid), updated)
    # A display failure must not lose the row or replay the provider call.
    return evaluate_observations(rows + [row])[-1] if show else None


# Edges sit 1 minute past 5 min, 20-min steps and 1 h: the measured pause runs a
# bit longer than the time the provider counts.
_GAP_EDGES = [360.0, 1260.0, 2460.0, 3660.0, 5460.0, 7260.0]
_GAP_LABELS = ["1-6m", "6-21m", "21-41m", "41-61m", "61-91m", "91-121m", ">2h01"]
_MIN_TABLE_CALLS = 5  # measurements before the summary shows the cold-cache table
_MIN_SUGGEST_CALLS = 20  # measurements of a model before the table gives a TTL 10% for it
_SUGGEST_LOSS = 0.10  # TTL 10%: the longest pause where at most this share of calls lost the cache
_SUGGEST_SUPPORT = 5  # measurements at or past a pause before it can be the TTL 10%


def _measured_gap(row: dict[str, Any]) -> float | None:
    """The pause of a call the table counts, None for a call it leaves out."""
    gap = row.get("gap_s")
    if not config._finite_number(gap) or gap < config._MIN_PAUSE_S or not row["evaluable"]:
        return None
    return float(gap)


def _cold_cells(evaluated: list[dict[str, Any]],
                model_filter: str = "") -> dict[str, list[dict[str, int]]]:
    """Calls and cold calls per model and pause bucket."""
    models: dict[str, list[dict[str, int]]] = {}
    for row in evaluated:
        model = str(row.get("model") or "unknown")
        if model_filter and model_filter not in model.lower():
            continue
        cells = models.setdefault(model, [{"calls": 0, "cold": 0} for _ in _GAP_LABELS])
        gap = _measured_gap(row)
        if gap is None:
            continue
        cell = cells[config._bucket_index(gap, _GAP_EDGES)]
        cell["calls"] += 1
        cell["cold"] += int(bool(row["cold"]))
    return models


def _loss_blocks(points: list[tuple[float, bool]]) -> list[tuple[float, float, float, int]]:
    """Isotonic fit (pool adjacent violators) of 'lost' on the pause: the loss share never falls
    as the pause grows. Blocks of (first pause, last pause, loss share, calls)."""
    by_gap: dict[float, list[int]] = {}
    for gap, lost in points:
        count = by_gap.setdefault(gap, [0, 0])
        count[0] += int(lost)
        count[1] += 1
    blocks: list[list[Any]] = []  # [first, last, lost, calls]
    for gap in sorted(by_gap):
        lost, calls = by_gap[gap]
        blocks.append([gap, gap, lost, calls])
        while len(blocks) > 1 and blocks[-2][2] * blocks[-1][3] > blocks[-1][2] * blocks[-2][3]:
            top = blocks.pop()
            blocks[-1][1], blocks[-1][2], blocks[-1][3] = top[1], blocks[-1][2] + top[2], blocks[-1][3] + top[3]
    return [(b[0], b[1], b[2] / b[3], b[3]) for b in blocks]


def _short_pause(seconds: float) -> str:
    """5m, 16m, 1h, 1h20 (whole minutes, rounded down)."""
    minutes = int(seconds // 60)
    hours, minutes = divmod(minutes, 60)
    if not hours:
        return f"{minutes}m"
    return f"{hours}h{minutes:02d}" if minutes else f"{hours}h"


def _short_tokens(count: int) -> str:
    """23k, 999, 1.2M (nearest thousand; exact under 1,000)."""
    count = max(0, int(count))
    if count < 1000:
        return str(count)
    thousands = (count + 500) // 1000
    if thousands < 1000:
        return f"{thousands}k"
    return f"{count / 1_000_000:.1f}M"


def _suggested_pause(points: list[tuple[float, bool]]) -> str:
    """The longest pause whose fitted loss share is _SUGGEST_LOSS or less (an estimate of the cache
    lifetime); none when even the shortest is above (a + after the pause: no loss seen above it);
    never past the pause that _SUGGEST_SUPPORT measurements reach; — below _MIN_SUGGEST_CALLS measurements."""
    if len(points) < _MIN_SUGGEST_CALLS:
        return "—"
    cap = sorted(gap for gap, _ in points)[-_SUGGEST_SUPPORT]  # one long lucky pause is not enough
    best = None
    for _, last, share, _ in _loss_blocks(points):
        if share > _SUGGEST_LOSS:
            return "none" if best is None else _short_pause(best)
        best = min(last, cap)
    return _short_pause(best) + "+"  # nothing lost beyond it


def _suggested_pauses(evaluated: list[dict[str, Any]], model_filter: str = "") -> dict[str, str]:
    """The `TTL 10%` column per model. A model that fails to compute gets —."""
    points: dict[str, list[tuple[float, bool]]] = {}
    for row in evaluated:
        try:
            model = str(row.get("model") or "unknown")
            gap = _measured_gap(row)
            if gap is not None and not (model_filter and model_filter not in model.lower()):
                points.setdefault(model, []).append((gap, bool(row["cold"])))
        except Exception:
            continue
    out = {}
    for model, model_points in points.items():
        try:
            out[model] = _suggested_pause(model_points)
        except Exception:
            out[model] = "—"
    return out
