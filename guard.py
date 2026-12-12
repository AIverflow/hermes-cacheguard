"""The middleware: the result line after the reply, history cleaning."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import logging
import time
from typing import Any

from . import config, confirm, health, measure, storage

_LOG = logging.getLogger(__name__)
# Per-process memory, mostly by session_id
_PENDING: dict[str, str] = {}  # session_id -> note to post after that session's next reply
_PENDING_TURN: dict[str, str] = {}  # session_id -> turn_id the note belongs to (when known)
# Models already told they report no cache numbers: once per process, however many chats they answer in.
_NO_USAGE_TOLD: set[str] = set()
# session_id -> (api_request_id, fingerprint, what changed, drop the compaction mark?) of the call being
# sent; saved to the session file once the call is answered (see _record_response)
_PREFIX_PENDING: dict[str, tuple[str, dict[str, Any], dict[str, Any] | None, bool]] = {}


def _is_auxiliary(payload: dict[str, Any]) -> bool:
    """True for detached work: it shares the session ID but has its own task ID (a main task's ID equals it)."""
    sid, task = payload.get("session_id"), payload.get("task_id")
    if not isinstance(sid, str) or not sid:
        return False
    return isinstance(task, str) and bool(task) and task != sid


def _on_llm_execution(**kwargs: Any) -> Any:
    next_call = kwargs["next_call"]
    if config._is_unattended(kwargs):  # cron, kanban, subagents, API: pure pass-through
        return next_call()
    auxiliary = _is_auxiliary(kwargs)
    show = True
    sid = kwargs.get("session_id")
    if isinstance(sid, str) and not auxiliary and kwargs.get("api_call_count") == 1:
        _start_turn(sid)
    try:
        cfg = config._cfg()
        show = cfg["mode"] == "on"
    except Exception:
        pass  # the plugin failed: the message goes out
    return _send(kwargs, next_call, show)


def _start_turn(sid: str) -> None:
    """A new turn starts: drop what an earlier turn of this session left behind."""
    _PENDING.pop(sid, None)  # a line left by a turn that had no reply text
    _PENDING_TURN.pop(sid, None)


def _marks_file() -> Any:
    return config._state_dir() / "blocked.json"


def _marks() -> list[str]:
    """Hashes of the provider BLOCKED texts, in one file for all chats (/branch copies a history)."""
    try:
        marks = json.loads(_marks_file().read_text(encoding="utf-8"))["hashes"]
        return marks if isinstance(marks, list) else []
    except Exception:
        return []


def _send(kwargs: dict[str, Any], next_call: Any, show: bool) -> Any:
    """Make the provider call and keep its result line. The call stays outside plugin exception
    recovery: never send twice."""
    dispatch_ts = time.time()
    response = next_call()
    response_ts = time.time()
    try:
        verdict = measure._record_response(kwargs, response, dispatch_ts, response_ts, show)
        if verdict is not None:
            _queue_outcome(kwargs, verdict)
    except Exception:
        pass
    return response


_COMPACT_UNITS = {"second": "s", "minute": "min", "hour": "h", "day": "d"}


def _compact_pause(gap_s: float) -> str:
    """45 s, 1 min, 2 h, 3 d."""
    count, unit = config._pause_parts(gap_s)
    return f"{count} {_COMPACT_UNITS[unit]}"


def _queue_note(session_id: Any, text: str, turn_id: Any = None) -> None:
    if not isinstance(session_id, str) or not session_id:
        return
    dropped = config._put_capped(_PENDING, session_id, text)
    if dropped is not None:
        _PENDING_TURN.pop(dropped, None)
    if isinstance(turn_id, str) and turn_id:
        _PENDING_TURN[session_id] = turn_id
    else:
        _PENDING_TURN.pop(session_id, None)


_NO_USAGE_TEXT = "no cache numbers from this model"


def _no_usage_text(model: Any) -> str:
    """`no cache numbers from <model>` with the provider left off; the plain sentence when no model is known."""
    name = model.split("/", 1)[1] if isinstance(model, str) and "/" in model else ""
    return f"no cache numbers from {name}" if name else _NO_USAGE_TEXT


_TITLE_MAX = 40  # characters of a chat title in the line, "…" included


def _chat_name(session_id: Any) -> str:
    """Which chat a line is about: its title in quotes, cut to 40 characters, else its short ID."""
    title = storage._chat_title(session_id)
    if not title:
        return storage._short_id(session_id)
    if len(title) > _TITLE_MAX:
        title = title[:_TITLE_MAX - 1].rstrip() + "…"
    return f'"{title}"'


def _queue_outcome(kwargs: dict[str, Any], row: dict[str, Any]) -> None:
    """Keep the result line for transform_llm_output: `CGUARD 13:05 23k rebilled, <cause> — "<chat title>"`.

    Only a call that lost the cache gets one. A model that reports no cache use gets one notice,
    the first time it answers in this process.
    """
    sid = kwargs.get("session_id")
    if row.get("cause") == "usage_missing":
        model = row.get("model")
        told_key = model if isinstance(model, str) and model else "unknown"
        if told_key in _NO_USAGE_TOLD:
            return
        _NO_USAGE_TOLD.add(told_key)
        body = _no_usage_text(model)
    else:
        lost = measure._lost_tokens(row)
        if lost is None:
            return
        cause, tokens = lost
        if cause == "pause" and config._finite_number(row.get("gap_s")):
            cause = f"pause {_compact_pause(row['gap_s'])}"
        body = f"{measure._short_tokens(tokens)} rebilled, {cause}"
    if not isinstance(sid, str) or not sid:
        return
    _queue_note(sid, f"{config._POST_PREFIX} {confirm._clock()} {body} — {_chat_name(sid)}", kwargs.get("turn_id"))


def _post(text: str) -> bool:
    """Post one chat notice, outside the model context. Never raises; False if it was not posted."""
    try:
        handle = config._CTX.post_message(text)
        if getattr(handle, "ok", False):
            return True
        _LOG.debug("cacheguard: notice not posted: %s", getattr(handle, "error", None))
    except Exception as exc:
        _LOG.debug("cacheguard: notice not posted: %s: %s", type(exc).__name__, exc)
    return False


def _post_notices() -> None:
    """Post each one-off notice once, in the first chat that takes it; a failed post waits for the next chat."""
    for reason in list(health._H["pending_notices"]):
        text = reason.removeprefix("cacheguard: ")  # CGUARD already names the plugin
        if not _post(f"{config._POST_PREFIX} {text}"):
            continue
        health._H["pending_notices"].remove(reason)  # its one post is done: it stays in /cacheguard's health only
        if reason == config._OLD_SETTINGS_NOTICE:  # once per profile, not per chat
            with contextlib.suppress(Exception):
                (config._state_dir() / config._OLD_SETTINGS_FLAG).write_text("1")


def _transform_llm_output(**kwargs: Any) -> Any:
    """Post the pending note as a chat notice (Hermes transform_llm_output). Never raises.

    The reply is never changed (None): one-off notices go first, then this turn's result line.
    Without ctx.post_message, or if a post fails, nothing is shown.
    """
    try:
        if config._is_unattended(kwargs) or config._cfg()["mode"] == "log":
            return None  # log: nothing is shown; health problems stay in /cacheguard
        sid = kwargs.get("session_id")
        turn = kwargs.get("turn_id")
        if isinstance(sid, str) and sid:
            _post_notices()
        owner = _PENDING_TURN.get(sid)
        if owner and isinstance(turn, str) and turn and owner != turn:
            return None  # another turn of this session (/btw, background review): not its note
        note = _PENDING.pop(sid, None)
        _PENDING_TURN.pop(sid, None)
        if note:
            _post(note)
    except Exception:
        pass
    return None


_TEXT_PART_TYPES = ("text", "output_text")


def _is_text_part(p: Any) -> bool:
    return isinstance(p, dict) and p.get("type") in _TEXT_PART_TYPES and isinstance(p.get("text"), str)


def _message_text(msg: dict[str, Any]) -> str | None:
    """The text of a plain-text message (string, or a list of text parts only); None for anything else."""
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content and all(
            _is_text_part(p) for p in content):
        return "\n\n".join(p["text"] for p in content)
    return None


def _is_blocked_reply(msg: Any) -> bool:
    """An assistant message shaped like one of our BLOCKED texts. The shape alone is not enough:
    a model can write it too. It is ours only right after Hermes's withheld row (see _clean_history)."""
    if not isinstance(msg, dict) or msg.get("role") != "assistant" or msg.get("tool_calls"):
        return False
    text = _message_text(msg)
    return text is not None and text.startswith(config._BLOCKED_PREFIX)


def _is_plain_user(msg: Any) -> bool:
    """A user message that is typed text, not a tool result."""
    if not isinstance(msg, dict) or msg.get("role") != "user" or msg.get("tool_call_id"):
        return False
    content = msg.get("content")
    if isinstance(content, list):
        return not any(isinstance(p, dict) and ("result" in str(p.get("type")) or "output" in str(p.get("type")))
                       for p in content)
    return True


_WITHHELD_PART_TYPES = ("text", "input_text")


def _drop_withheld(text: str) -> str:
    """The text without the paragraphs that end with Hermes's withheld line (a workspace tag may sit above it)."""
    if config._WITHHELD not in text:
        return text
    return "\n\n".join(p for p in text.split("\n\n") if p.split("\n")[-1] != config._WITHHELD)


def _has_withheld(item: Any) -> bool:
    """True for a typed user row that holds Hermes's withheld line (string content or text parts)."""
    if not _is_plain_user(item):
        return False
    content = item.get("content")
    if isinstance(content, str):
        return config._WITHHELD in content
    return isinstance(content, list) and any(
        isinstance(p, dict) and p.get("type") in _WITHHELD_PART_TYPES
        and isinstance(p.get("text"), str) and config._WITHHELD in p["text"] for p in content)


def _without_withheld(item: Any) -> Any:
    """A typed user row without the withheld line Hermes merged into it; the same object when there is none.

    The web UI's /retry sends that line in place of the blocked text. A row that is only that line
    stays as it is (dropping it could break the order of roles); the BLOCKED reply after it removes it.
    """
    if not _is_plain_user(item):
        return item
    content = item.get("content")
    if isinstance(content, str):
        new = _drop_withheld(content)
        return item if new == content or not new else {**item, "content": new}
    if not isinstance(content, list):
        return item
    parts: list[Any] = []
    for part in content:
        if isinstance(part, dict) and part.get("type") in _WITHHELD_PART_TYPES and isinstance(part.get("text"), str):
            new = _drop_withheld(part["text"])
            if new != part["text"]:
                if not new:
                    continue  # nothing left in this part
                part = {**part, "text": new}
        parts.append(part)
    if len(parts) == len(content) and all(a is b for a, b in zip(parts, content, strict=True)):
        return item
    if not any(isinstance(p, dict) and p.get("type") in _WITHHELD_PART_TYPES and p.get("text") for p in parts):
        return item  # only the withheld line was there
    return {**item, "content": parts}


def _clean_history(items: list[Any], marks: list[str] | tuple = ()) -> list[Any]:
    """The history without our BLOCKED replies. A model-change reply is ours right after a row with Hermes's
    withheld line: it is dropped with that row, and with the typed row above it (the web UI saves two).
    A provider-change reply is ours when its hash is in `marks`: it is dropped with the message above it.
    Withheld lines merged into a row that stays (after a web UI /retry) are cut out of it."""
    out: list[Any] = []
    previous: Any = None  # the last row kept, as it came in
    for item in items:
        if _is_blocked_reply(item) and _has_withheld(previous):
            out.pop()  # the withheld row: the message was never sent to the model
            if out and _is_plain_user(out[-1]):
                out.pop()  # the web UI's typed row
            previous = None
            continue
        if marks and _is_blocked_reply(item) and _text_hash(_message_text(item).strip()) in marks:
            if out and _is_plain_user(out[-1]):
                out.pop()
            previous = None
            continue
        out.append(_without_withheld(item))
        previous = item
    return out


def _plain_for_hash(value: Any) -> Any:
    """A message as the provider's cache sees it: `cache_control` markers move from call to call
    (and turn a string into a one-part list), and so do Bedrock's `cachePoint` blocks, so they
    are left out."""
    if isinstance(value, dict):
        out = {k: _plain_for_hash(v) for k, v in value.items() if k != "cache_control"}
        content = out.get("content")
        if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                and content[0].get("type") in _TEXT_PART_TYPES and set(content[0]) <= {"type", "text"}
                and isinstance(content[0].get("text"), str)):
            out["content"] = content[0]["text"]
        return out
    if isinstance(value, (list, tuple)):
        return [_plain_for_hash(v) for v in value
                if not (isinstance(v, dict) and set(v) == {"cachePoint"})]
    return value


def _canonical(value: Any) -> str:
    """One part of a request as one JSON text, without cache markers. Raises on anything that is not
    plain JSON data: callers treat that as "no fingerprint"."""
    return json.dumps(_plain_for_hash(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _short_hash(text: str) -> str:
    return _text_hash(text)[:16]


# Where Hermes 0.23.3 puts the reasoning or effort setting: top-level keys (chat completions, `verbosity`
# for some Claude models on OpenRouter, Codex `reasoning`, Anthropic `thinking`, Bedrock) and, for some
# chat completions providers, keys of `extra_body`.
_REASONING_KEYS = ("reasoning", "reasoning_effort", "verbosity", "thinking", "thinking_config", "think",
                   "additionalModelRequestFields")


def _reasoning_settings(request: dict[str, Any]) -> list[Any]:
    """The reasoning settings of a request, wherever this API puts them."""
    def table(value: Any) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    extra = table(request.get("extra_body"))
    found: list[Any] = [{key: source[key] for key in _REASONING_KEYS if key in source}
                        for source in (request, extra)]
    found.append(table(request.get("output_config")).get("effort"))  # Anthropic; the rest is the reply format
    found.append(table(table(extra.get("extra_body")).get("google")).get("thinking_config"))  # Gemini
    return found


def _fingerprint(request: dict[str, Any], items: list[Any]) -> dict[str, Any]:
    """Hashes and lengths of what the provider caches, never content: the tools, the system prompt, the
    reasoning settings, and each message. `items` are the cleaned messages; a leading system message counts as the system prompt."""
    first = items[:1] if items and isinstance(items[0], dict) and items[0].get("role") == "system" else []
    system = [request.get("system"), request.get("instructions"), first]
    lines = [_canonical(item) for item in items[len(first):]]
    return {"tools": _short_hash(_canonical([request.get("tools"), request.get("tool_choice")])),
            "system": _short_hash(_canonical([{"content": part} for part in system])),  # a string = one text block
            "reasoning": _short_hash(_canonical(_reasoning_settings(request))),
            "messages": [[_short_hash(line), len(line)] for line in lines]}


_WHOLE_PARTS = ("tools", "system", "reasoning")  # one hash each, compared in this order, then the messages


def _is_fingerprint(value: Any) -> bool:
    """True for a fingerprint as _fingerprint saves it."""
    return (isinstance(value, dict) and all(isinstance(value.get(key), str) for key in _WHOLE_PARTS)
            and isinstance(value.get("messages"), list)
            and all(isinstance(m, list) and len(m) == 2 and isinstance(m[0], str) and type(m[1]) is int
                    for m in value["messages"]))


def _diff_fingerprints(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """The first part that changed, as the journal fields; {} when messages were only added at the end."""
    for part in _WHOLE_PARTS:
        if old[part] != new[part]:
            return {"part": part}
    before, after = old["messages"], new["messages"]
    if after[:len(before)] == before:
        return {}
    # Lined up by hash: messages that only moved (a chat cut from the start) are not counted as changed.
    steps = difflib.SequenceMatcher(None, [m[0] for m in before], [m[0] for m in after],
                                    autojunk=False).get_opcodes()
    gone = [step for step in steps if step[0] != "equal"]
    changed = chars_before = chars_after = 0
    for tag, i1, i2, j1, j2 in gone:
        if tag == "insert":  # a message inserted before the end: nothing before it, all new (an added one at the end is not a change)
            if i1 < len(before):
                changed += j2 - j1
                chars_after += sum(m[1] for m in after[j1:j2])
            continue
        changed += i2 - i1
        chars_before += sum(m[1] for m in before[i1:i2])
        chars_after += sum(m[1] for m in after[j1:min(j2, j1 + i2 - i1)])  # the new ones at the same places
    return {"part": "messages", "first_msg": gone[0][1] + 1, "msgs_changed": changed,
            "chars_before": chars_before, "chars_after": chars_after}


def _note_prefix(kwargs: dict[str, Any], request: dict[str, Any], clean: list[Any]) -> None:
    """Compare this call's parts (cleaned messages) with the last answered call of the same chat."""
    sid = kwargs.get("session_id")
    if not isinstance(sid, str) or not sid:
        return
    if _is_auxiliary(kwargs):
        return  # background calls neither read nor move the chat's fingerprint
    rec = storage._get_session(sid)
    new = _fingerprint(request, clean)
    changes = _diff_fingerprints(rec["prefix"], new) if _is_fingerprint(rec.get("prefix")) else None  # None: unknown
    marked = bool(rec.get("compacted"))
    if marked and changes:
        changes = {"part": "compaction"}
    # The mark is used up by a changed call, and by one with nothing to compare (it holds the compacted chat).
    config._put_capped(_PREFIX_PENDING, sid,
                       (str(kwargs.get("api_request_id") or ""), new, changes, marked and changes != {}))


def _take_prefix(sid: str, api_request_id: str) -> tuple[dict[str, Any], dict[str, Any] | None, bool] | None:
    """The (fingerprint, changes, drop the mark) noted for this call, or None. Never raises."""
    try:
        pending = _PREFIX_PENDING.pop(sid, None)
        if pending is not None and pending[0] == api_request_id:
            return pending[1], pending[2], pending[3]
    except Exception:
        pass
    return None


def _on_llm_request(**kwargs: Any) -> Any:
    """Keep cacheguard's own lines (old BLOCKED replies included) in the chat but out of what
    the model receives. Never raises."""
    try:
        if config._is_unattended(kwargs):
            return None
        request = kwargs.get("request")
        if not isinstance(request, dict):
            return None
        for key in ("messages", "input"):
            items = request.get(key)
            if isinstance(items, list):
                clean = _clean_history(items, _marks())
                try:
                    _note_prefix(kwargs, request, clean)
                except Exception:
                    pass  # no hash: the call is judged as before
                if len(clean) != len(items) or any(a is not b for a, b in zip(clean, items, strict=True)):
                    return {"request": {**request, key: clean}, "source": "cacheguard",
                            "reason": "removed cacheguard lines"}
                return None
    except Exception:
        pass
    return None


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _on_post_compaction(**kwargs: Any) -> None:
    """Hermes shrank the chat (Hermes post_compaction hook): mark it, so the next change is named. The
    mark is in the chat's file: Hermes can do this while idle, long before the next message. A new
    session id has no file yet: left alone. Never raises."""
    try:
        sid = kwargs.get("session_id")
        if not isinstance(sid, str) or not sid or kwargs.get("kind") not in ("summarize", "micro_summarize", "prune_tool_results"):
            return
        with storage._storage_lock():
            rec = storage._read_session(sid)
            if rec:
                storage._write_json_atomic(storage._session_file(sid), dict(rec, compacted=True))
    except Exception:
        pass
