"""The middleware: the two blocks, the result line after the reply, history cleaning."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import logging
import re
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from . import config, confirm, health, measure, storage

_LOG = logging.getLogger(__name__)
# Per-process memory, mostly by session_id
_PENDING: dict[str, str] = {}  # session_id -> note to post after that session's next reply
_PENDING_TURN: dict[str, str] = {}  # session_id -> turn_id the note belongs to (when known)
_HELD: dict[str, str] = {}  # session_id -> sha256 of the user message the pre_llm_call hook just blocked
_NOTICES_SEEN: dict[str, set] = {}  # session_id -> one-off notices already posted to that session
# session_id -> (turn_id, message has an image): a typed message whose first provider call may be stopped
_TURN: dict[str, tuple[str, bool]] = {}
# session_id -> (api_request_id, fingerprint, what changed, drop the compaction mark?) of the call being
# sent; saved to the session file once the call is answered (see _record_response)
_PREFIX_PENDING: dict[str, tuple[str, dict[str, Any], dict[str, Any] | None, bool]] = {}

# The start of a message Hermes writes itself (a background command ended, a subagent finished, a /loop,
# /goal or heartbeat turn, the restart auto-resume): the user did not type it and cannot resend it, so it is
# never blocked. Our own copy of the texts. After a restart, text the user typed reaches the hook without the note.
_HERMES_NOTICE = re.compile(
    r"\s*\[(?:IMPORTANT: (?:Background process |\d+ background processes completed|Watch[- ]pattern)"
    r"|Background process \S+ heartbeat"
    r"|ASYNC DELEGATION (?:BATCH COMPLETE|COMPLETE|TASK FAILED)"
    r"|/loop wakeup #|Continuing toward your standing goal|Heartbeat \u2014 recurring instruction"
    r"|System note: The previous turn was interrupted by )",
    re.IGNORECASE,
)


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
    blocked = None
    sid = kwargs.get("session_id")
    if isinstance(sid, str) and not auxiliary and kwargs.get("api_call_count") == 1:
        _start_turn(sid)
    try:
        cfg = config._cfg()
        show = cfg["mode"] == "on"
        if not auxiliary:
            blocked = _route_block(kwargs, show and cfg["block_model_change"])
    except Exception:
        pass  # the plugin failed: the message goes out
    if blocked is not None:
        return blocked  # not sent: the BLOCKED text stands in for the provider's reply
    return _send(kwargs, next_call, show)


def _start_turn(sid: str) -> None:
    """A new turn starts: drop what an earlier turn of this session left behind."""
    _PENDING.pop(sid, None)  # a line left by a turn that had no reply text
    _PENDING_TURN.pop(sid, None)


def _route(payload: dict[str, Any]) -> list[str]:
    """[provider, address, model] of a call. The address tells two `custom` endpoints apart."""
    address = urlsplit(str(payload.get("base_url") or "")).netloc.rpartition("@")[2].lower()
    return [str(payload.get("provider") or ""), address, str(payload.get("model") or "")]


def _model_names(model: str, provider: str) -> set[str]:
    """The spellings of a model name: as written and as Hermes rewrites it for the provider. Loose on
    purpose (no vendor prefix, no case, `.` = `-`): two names taken for one only mean a message is sent."""
    from hermes_cli.model_normalize import normalize_model_for_provider

    return {name.strip().rsplit("/", 1)[-1].lower().replace(".", "-")
            for name in (model, normalize_model_for_provider(model.strip(), provider.lower()))}


def _hermes_may_pick(*routes: list[str]) -> bool:
    """True when Hermes may move a chat to or from one of these routes by itself: its provider and model
    are those of one fallback chain entry or of the voice model. Nothing in the call tells such a move
    from a user switch. A voice entry with no model counts for the whole provider. Raises when Hermes' config cannot be read."""
    from hermes_cli.auth import resolve_provider
    from hermes_cli.config import get_compatible_custom_providers, load_config
    from hermes_cli.fallback_config import get_fallback_chain
    from hermes_cli.providers import normalize_provider
    from hermes_cli.runtime_provider_custom import expand_direct_api_alias

    hermes = load_config()
    own = {str(p.get(key) or "").lower(): p.get("base_url")
           for p in get_compatible_custom_providers(hermes) for key in ("name", "provider_key")}
    voice = (hermes.get("auxiliary") or {}).get("voice_chat") or {}
    for entry in [*get_fallback_chain(hermes), voice]:
        written = str(entry.get("provider") or "").lower()
        name = written.removeprefix("custom:")
        expanded, url = expand_direct_api_alias(name, entry.get("base_url"))
        url = url or (own.get(name) if name else None)
        address = _route({"base_url": url})[1] if url else ""
        resolved = ""  # the id the agent shows after a fallback taken before it was built (google -> gemini)
        if name not in ("", "auto"):
            with contextlib.suppress(Exception):  # a name Hermes' sign-in table does not know
                resolved = resolve_provider(name)
        names = set()
        for known in (name, expanded or "", resolved):
            known = known and normalize_provider(known)
            if known and (known != "custom" or not url):
                names.update((name, known))
        names.discard("")
        model = str(entry.get("model") or "").strip()
        any_model = not model
        for provider, host, used in routes:
            provider = provider.lower().removeprefix("custom:")
            if not ((address and host == address) or provider in names or normalize_provider(provider) in names):
                continue
            if any_model or not used or _model_names(model, written) & _model_names(used, provider):
                return True
    return False


def _same_provider(a: list[str], b: list[str]) -> bool:
    """Same address, or same provider name (`custom` names no provider: only its address counts)."""
    return a[1] == b[1] or a[0] == b[0] != "custom"


def _fake_reply(kwargs: dict[str, Any], text: str) -> Any:
    """A provider response with this text and no usage. Raises for an API mode with no known shape."""
    mode, model, ns = kwargs.get("api_mode"), kwargs.get("model"), SimpleNamespace
    if mode == "chat_completions":
        message = ns(role="assistant", content=text, tool_calls=None, refusal=None)
        return ns(id="cacheguard-blocked", model=model, usage=None,
                  choices=[ns(index=0, message=message, finish_reason="stop")])
    if mode == "anthropic_messages":
        return ns(id="cacheguard-blocked", model=model, usage=None, role="assistant", type="message",
                  content=[ns(type="text", text=text)], stop_reason="end_turn", stop_sequence=None)
    raise ValueError(f"no reply shape for {mode}")


def _marks_file() -> Any:
    return config._state_dir() / "blocked.json"


def _marks() -> list[str]:
    """Hashes of the provider BLOCKED texts, in one file for all chats (/branch copies a history)."""
    try:
        marks = json.loads(_marks_file().read_text(encoding="utf-8"))["hashes"]
        return marks if isinstance(marks, list) else []
    except Exception:
        return []


def _add_mark(text: str) -> None:
    with storage._storage_lock():
        storage._write_json_atomic(_marks_file(), {"hashes": [*_marks(), _text_hash(text)][-500:]})


def _route_block(kwargs: dict[str, Any], can_block: bool) -> Any:
    """The BLOCKED reply when this call would take a chat to another provider, else None.

    Only the first call of a typed message is checked: a later change within the turn is Hermes' own
    (retry, fallback). Once told about a provider, the next message to it passes. A message with an
    image is never blocked. In doubt: None.
    """
    if not health._healthy("llm_request"):
        return None  # the BLOCKED reply would reach the model
    sid = kwargs.get("session_id")
    turn = _TURN.pop(sid, None)
    if (turn is None or turn[0] != kwargs.get("turn_id") or kwargs.get("api_call_count") != 1
            or not can_block or confirm._single_query() or turn[1]):
        return None
    rec = storage._get_session(sid)
    old, new = rec.get("route"), _route(kwargs)
    if not old or not old[0] or not new[0]:
        return None
    if any(seen and _same_provider(seen, new) for seen in (old, rec.get("route_told"))):
        return None
    size = rec.get("prompt_tokens")
    if not config._finite_number(size) or size <= 0 or _hermes_may_pick(old, new):
        return None
    prev, now = (address if name == "custom" else name for name, address, _ in (old, new))
    text = confirm._block_text(int(size), now, prev, sid, what="provider")
    reply = _fake_reply(kwargs, text)
    # Both saved before the reply is used: if either fails, this raises and the message is sent.
    _add_mark(text)
    with storage._storage_lock():
        storage._write_json_atomic(storage._session_file(sid), dict(storage._read_session(sid), route_told=new))
    return reply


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


def _queue_outcome(kwargs: dict[str, Any], row: dict[str, Any]) -> None:
    """Keep the result line for transform_llm_output: `CGUARD 13:05 23k rebilled, <cause>`.

    Only a call that lost the cache gets one. A model that reports no cache use gets one notice per chat.
    """
    sid = kwargs.get("session_id")
    if row.get("cause") == "usage_missing":
        told = _NOTICES_SEEN.get(sid) if isinstance(sid, str) else None
        if told is None:
            told = set()
            if isinstance(sid, str):
                config._put_capped(_NOTICES_SEEN, sid, told)
        if _NO_USAGE_TEXT in told:
            return
        told.add(_NO_USAGE_TEXT)
        body = _NO_USAGE_TEXT
    else:
        lost = measure._lost_tokens(row)
        if lost is None:
            return
        cause, tokens = lost
        if cause == "pause" and config._finite_number(row.get("gap_s")):
            cause = f"pause {_compact_pause(row['gap_s'])}"
        body = f"{measure._short_tokens(tokens)} rebilled, {cause}"
    _queue_note(sid, f"{config._POST_PREFIX} {confirm._clock()} {body}", kwargs.get("turn_id"))


def _post(text: str) -> bool:
    """Post one chat notice, outside the model context. Never raises; False if it was not posted.

    With toast notifications off, the notice is dropped: no post and no retry later.
    """
    try:
        if not config._cfg()["toast_notifications"]:
            return False
        handle = config._CTX.post_message(text)
        if getattr(handle, "ok", False):
            return True
        _LOG.debug("cacheguard: notice not posted: %s", getattr(handle, "error", None))
    except Exception as exc:
        _LOG.debug("cacheguard: notice not posted: %s: %s", type(exc).__name__, exc)
    return False


def _post_notices(sid: str) -> None:
    """Post each one-off notice this session has not had yet."""
    seen = _NOTICES_SEEN.get(sid)
    if seen is None:
        seen = set()
        config._put_capped(_NOTICES_SEEN, sid, seen)
    for reason in list(health._H["pending_notices"]):
        text = reason.removeprefix("cacheguard: ")  # CGUARD already names the plugin
        if reason in seen or not _post(f"{config._POST_PREFIX} {text}"):
            continue
        seen.add(reason)
        if reason == config._OLD_SETTINGS_NOTICE:  # once per profile, not per chat
            health._H["pending_notices"].remove(reason)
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
            _post_notices(sid)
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
    """Keep cacheguard's own lines (and the blocked messages) in the chat but out of what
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


def _remember_asked(sid: str, asked: Any) -> None:
    """Keep the model Hermes was asked to use this turn (the chat's session file). Never raises."""
    try:
        with storage._storage_lock():
            rec = storage._read_session(sid)
            if isinstance(asked, str) and rec.get("asked_model") != asked:
                storage._write_json_atomic(storage._session_file(sid), dict(rec, asked_model=asked))
    except Exception:
        pass


# After /model, the CLI and messaging platforms start the next message with this Hermes note (TUI and
# Desktop do not). Hermes gives pre_llm_call the model name only: the note is the one place with the new provider.
_SWITCH_NOTE = re.compile(r"\s*\[Note: model was just switched from .+? to .+? via (.+?)\. ")


def _switched_to(msg: dict[str, Any]) -> str | None:
    """The provider named in Hermes' /model note ("via OpenRouter" -> "openrouter"), else None."""
    found = _SWITCH_NOTE.match(_message_text(msg) or "")
    return found.group(1).strip().lower().replace(" ", "-") if found else None


_ONCE_NOTE = re.compile(r"\s*\[Note: model was just switched from .+? to .+? via .+?\. This override applies to the next turn only\. ")


def _hermes_returns(sid: str, rec: dict[str, Any], asked: Any, msg: dict[str, Any]) -> bool:
    """True when Hermes itself moves the chat back after `/model X --once`: the turn after the once turn
    asks for the model before it. Saves where the chat was on the once turn, and uses it up on the next
    turn (that turn's route is then told, so the provider check passes). Never raises."""
    try:
        once = bool(_ONCE_NOTE.match(_message_text(msg) or ""))
        with storage._storage_lock():
            saved = storage._read_session(sid)
            before = saved.get("once_from")
            if once and not before and isinstance(rec.get("asked_model"), str):
                saved["once_from"] = {"model": rec["asked_model"], "route": rec.get("route")}
            elif not once:
                saved.pop("once_from", None)
            if (once and before) or (not once and not before):
                return False
            back = not once and isinstance(before, dict) and before.get("model") == asked
            if back and before.get("route"):
                saved["route_told"] = before["route"]
            storage._write_json_atomic(storage._session_file(sid), saved)
            return back
    except Exception:
        return False


def _asked_model_changed(rec: dict[str, Any], asked: Any) -> tuple[int, str] | None:
    """(size, previous_model) for a real `/model` switch in a chat that has a measured prompt, else None.

    Real: the model asked for this turn is not the one asked last turn, and not the one that
    answered last either (a fallback answering for a failing primary is not a switch).
    """
    stored, was_asked, size = rec.get("model"), rec.get("asked_model"), rec.get("prompt_tokens")
    if not (isinstance(asked, str) and isinstance(was_asked, str) and isinstance(stored, str) and "/" in stored):
        return None
    if was_asked == asked or stored.split("/", 1)[1] == asked:
        return None
    return (int(size), stored) if config._finite_number(size) and size > 0 else None


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _on_pre_llm_call(**kwargs: Any) -> Any:
    """Block a message after a real model change (Hermes pre_llm_call hook). Never raises: any error lets it go.

    A blocked message is not sent. The user sends it with /retry or by sending the same text again; that
    one resend is let through without a new check. A message with an image is never blocked. A typed
    message that passes here is noted for the provider check (_route_block).
    """
    try:
        # Without the middleware the chat's last model is never saved: no model change can be seen.
        # Without llm_request the BLOCKED reply would reach the model.
        if (config._is_unattended(kwargs) or _is_auxiliary(kwargs) or not health._healthy("middleware")
                or not health._healthy("llm_request")):
            return None
        sid = kwargs.get("session_id")
        text = kwargs.get("user_message")
        if isinstance(text, list):  # the TUI passes a message with an image as its content parts
            text = "\n\n".join(p["text"] for p in text if _is_text_part(p))
        if isinstance(text, str) and _HERMES_NOTICE.match(text):
            return None  # a Hermes notice, not typed by the user
        held = _HELD.pop(sid, None) if isinstance(sid, str) else None
        # The web UI's /retry sends Hermes's withheld line in place of the blocked text (kept in the row above).
        if held is not None and isinstance(text, str) and (held == _text_hash(text) or text == config._WITHHELD):
            return None  # the resend of the message just blocked
        if not isinstance(sid, str) or not sid or not isinstance(text, str):
            return None
        history = kwargs.get("conversation_history")
        if isinstance(history, list) and history and isinstance(history[-1], dict):
            config._put_capped(_TURN, sid, (kwargs.get("turn_id"), _message_text(history[-1]) is None))
        cfg = config._cfg()
        rec = storage._get_session(sid)
        asked = kwargs.get("model")
        _remember_asked(sid, asked)  # also when not blocking: turning the block on later misses no switch
        if cfg["mode"] != "on" or not cfg["block_model_change"] or confirm._single_query():
            return None
        if not isinstance(history, list) or not history or not isinstance(history[-1], dict):
            return None
        if _message_text(history[-1]) is None:
            return None  # an image or other media: /retry refuses it, so it is never blocked
        if _hermes_returns(sid, rec, asked, history[-1]):
            return None  # Hermes restored the model after `/model X --once`
        changed = _asked_model_changed(rec, asked)
        if not changed:
            return None
        size, prev = changed
        via = _switched_to(history[-1])  # unknown: the model alone, never the old provider
        message = confirm._block_text(size, f"{via}/{asked}" if via else asked, prev, sid)
        with storage._storage_lock():  # told: the provider check has nothing left to compare until a reply
            saved = storage._read_session(sid)
            if saved.pop("route", None) is not None:
                storage._write_json_atomic(storage._session_file(sid), saved)
        config._put_capped(_HELD, sid, _text_hash(text))
        return {"action": "block", "message": message}
    except Exception:
        return None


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
