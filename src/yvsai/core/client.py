"""OpenAI-compatible streaming client for llama-server."""

from __future__ import annotations


import base64
import http.client
import json
import mimetypes
import time
import urllib.error
import urllib.parse

from yvsai.core import provenance
from yvsai.core import sockets
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from collections.abc import Callable

from yvsai.core import apierr, imaging, reasoning
from yvsai.core.params import ALL, OPENAI_FIELDS, SAMPLING


# (model, field) pairs this process has already traced as left out of a request
# because the model refuses them.
_DROPPED: set[tuple[str, str]] = set()


# What decides the conversation sent and how the answer is read: never set by
# extra_body or a fast mode's body, whoever wrote them.
GUARDED_FIELDS = (
    "messages",
    "model",
    "stream",
    "stream_options",
    "tools",
    "tool_choice",
)


def mode_headers(settings: dict) -> dict:
    """The fast mode's headers for this request, or {}: only where the model it
    names is the model chat_settings read them for, so a side call's own model
    on the same endpoint is never sent them."""
    named, held = settings.get("_model_id"), settings.get("_facts_for")
    if held is not None and named and named != held:
        return {}
    got = settings.get("_mode_headers")
    return dict(got) if isinstance(got, dict) else {}


def _left_out(model, field_name: str) -> None:
    key = (str(model or ""), field_name)
    if key in _DROPPED:
        return
    _DROPPED.add(key)
    try:
        from yvsai.core import trace

        trace.event("wire_dropped", model=key[0], field=field_name)
    except Exception:  # noqa: BLE001
        pass


def _accumulate_tool_call(slots: dict, tc: dict, on_tool_delta=None) -> None:
    """Fold one tool-call delta into the call being assembled."""
    idx = tc.get("index", 0)
    slot = slots.setdefault(
        idx,
        {
            "id": "",
            "type": "function",
            "function": {"name": "", "arguments": ""},
        },
    )
    if tc.get("id"):
        slot["id"] = tc["id"]
    fn = tc.get("function", {}) or {}
    if piece := fn.get("name"):
        name = slot["function"]["name"]
        if not name.endswith(piece):
            slot["function"]["name"] = name + piece
    if fn.get("arguments"):
        slot["function"]["arguments"] += fn["arguments"]
    if on_tool_delta is not None and (fn.get("name") or fn.get("arguments")):
        on_tool_delta(
            index=idx,
            name=slot["function"]["name"],
            chars=len(slot["function"]["arguments"]),
        )


def consume_tool_deltas(lines, on_tool_delta=None) -> list[dict]:
    """Assemble tool calls from raw SSE lines."""
    slots: dict = {}
    for raw in lines:
        line = raw.decode() if isinstance(raw, bytes) else raw
        line = line.strip()
        if not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if body == "[DONE]":
            break
        try:
            chunk = json.loads(body)
        except ValueError:
            continue
        for ch in chunk.get("choices") or []:
            delta = ch.get("delta") or {}
            for tc in delta.get("tool_calls", []) or []:
                _accumulate_tool_call(slots, tc, on_tool_delta)
    return [slots[k] for k in sorted(slots)]


def cached_prefix(usage: dict) -> int:
    det = usage.get("prompt_tokens_details") or {}
    for value in (
        det.get("cached_tokens"),
        usage.get("prompt_cache_hit_tokens"),
        usage.get("cache_read_input_tokens"),
    ):
        if value:
            return int(value)
    return 0


def cache_written(usage: dict) -> int:
    """Prompt tokens this request wrote into the provider's cache, or 0."""
    det = usage.get("prompt_tokens_details") or {}
    for value in (
        det.get("cache_write_tokens") if isinstance(det, dict) else None,
        usage.get("cache_creation_input_tokens"),
    ):
        if isinstance(value, int) and not isinstance(value, bool) and value:
            return value
    return 0


def billed_cost(usage: dict) -> float:
    for value in (usage.get("cost"), usage.get("estimated_cost")):
        try:
            v = float(value)
        except (TypeError, ValueError):
            continue
        if v > 0:
            return v
    return 0.0


def reasoning_delta(delta: dict) -> str:
    """The reasoning text in one streaming delta, under whatever name."""
    rc = delta.get("reasoning_content")
    if isinstance(rc, str) and rc:
        return rc
    r = delta.get("reasoning")
    if isinstance(r, str) and r:
        return r
    details = delta.get("reasoning_details")
    if isinstance(details, list):
        out = []
        for d in details:
            if not isinstance(d, dict):
                continue
            piece = d.get("text") or d.get("summary")
            if isinstance(piece, str) and piece:
                out.append(piece)
        return "".join(out)
    return ""


@dataclass
class Stats:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    decode_tps: float = 0.0
    prompt_tps: float = 0.0
    elapsed_s: float = 0.0
    draft_n: int = 0
    draft_accepted: int = 0
    cached_tokens: int = 0
    # Prompt tokens written INTO the cache this request, where the endpoint
    # says (`cache_written`).
    cache_write_tokens: int = 0
    # USD, and only when the endpoint stated one
    cost: float = 0.0
    reasoning_tokens: int = 0
    # Seconds from the request going out to the first token of any kind
    # coming back
    first_token_s: float = 0.0
    # The reasoning itself, in the pieces it arrived in.
    reasoning_parts: list[str] = field(default_factory=list)
    reasoning_s: float = 0.0
    # Whether reasoning_tokens is the provider's own count
    # (completion_tokens_details.reasoning_tokens) rather than this
    # program's length-of-text estimate.
    reasoning_counted: bool = False
    think: str = ""
    think_stepped: tuple[str, str] | None = None
    rounds: int = 1
    finish: str = ""
    terminated: bool = False
    raw: list[str] = field(default_factory=list)
    _decode_s: float = 0.0

    @property
    def reasoning_text(self) -> str:
        """The thought, whole."""
        return "".join(self.reasoning_parts)

    def merge(self, other: Stats) -> Stats:
        """Accumulate one tool round into the turn total."""

        # Decode seconds must be derived BEFORE the token counts are
        # summed, or this round's tokens get divided by the previous
        # round's rate.
        def _secs(st: Stats) -> float:
            if st._decode_s > 0:
                return st._decode_s
            return (
                st.completion_tokens / st.decode_tps
                if (st.decode_tps > 0 and st.completion_tokens)
                else 0.0
            )

        decode_s = _secs(self) + _secs(other)
        self.completion_tokens += other.completion_tokens
        self.reasoning_tokens += other.reasoning_tokens
        # Once any round's count is the provider's own, the total is
        # authoritative enough to drop the estimate mark.
        self.reasoning_counted = (
            self.reasoning_counted or other.reasoning_counted
        )
        self.think_stepped = self.think_stepped or other.think_stepped
        self.reasoning_s += other.reasoning_s
        self.elapsed_s += other.elapsed_s
        self.draft_n += other.draft_n
        self.draft_accepted += other.draft_accepted
        self.cost += other.cost
        self.rounds += 1
        self._decode_s = decode_s
        if decode_s > 0:
            self.decode_tps = self.completion_tokens / decode_s
        # Prompt figures describe the LAST request: the largest, and
        # the one whose cache hit rate is worth seeing.
        self.prompt_tokens = other.prompt_tokens or self.prompt_tokens
        self.prompt_tps = other.prompt_tps or self.prompt_tps
        self.cached_tokens = other.cached_tokens or self.cached_tokens
        self.cache_write_tokens = (
            other.cache_write_tokens or self.cache_write_tokens
        )
        return self

    @property
    def accept_pct(self) -> float | None:
        if not self.draft_n:
            return None
        return 100.0 * self.draft_accepted / self.draft_n

    @property
    def total_tokens(self) -> int:
        return (
            self.prompt_tokens + self.completion_tokens + self.reasoning_tokens
        )

    def summary(self) -> str:
        bits = [f"{self.completion_tokens} tok", f"{self.decode_tps:.1f} t/s"]
        if self.rounds > 1:
            bits.append(f"{self.rounds} rounds")
        if self.reasoning_tokens:
            # A ~ marks the length-of-text estimate; the bare
            # number is the provider's own count.
            n = (
                f"{self.reasoning_tokens}"
                if self.reasoning_counted
                else f"~{self.reasoning_tokens}"
            )
            from yvsai.core.clock import took

            bits.append(f"thought {took(self.reasoning_s)}/{n} tok")
        if self.prompt_tokens:
            bits.append(
                f"prompt {self.prompt_tokens} @ {self.prompt_tps:.0f} t/s"
            )
        if self.prompt_tokens:
            bits.append(f"total {self.total_tokens:,}")
        if self.cached_tokens:
            # As a fraction, not a raw count: "cached 2745" means
            # nothing without the denominator
            if self.prompt_tokens:
                hit = 100 * self.cached_tokens / self.prompt_tokens
                bits.append(f"cache {hit:.0f}%")
            else:
                bits.append(f"cached {self.cached_tokens}")
        if self.accept_pct is not None:
            bits.append(
                f"draft {self.draft_accepted}/{self.draft_n} "
                f"{self.accept_pct:.0f}%"
            )
        return " · ".join(bits)


@dataclass
class Message:
    role: str
    content: Any  # str, or list of content parts
    tool_calls: list[dict] | None = None
    tool_call_id: str | None = None
    name: str | None = None
    # What the model thought on the turn that produced this.
    reasoning: str | None = None
    # When this program made the row for the side readers that hand a row
    # on in its envelope (`provenance.row`).
    at: float | None = field(default=None, compare=False)

    def to_api(self) -> dict:
        d: dict[str, Any] = {"role": self.role, "content": self.content}
        # Only on an assistant turn, and only when there is some.
        if self.role == "assistant" and self.reasoning:
            d["reasoning_content"] = self.reasoning
        if self.tool_calls:
            d["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            d["tool_call_id"] = self.tool_call_id
        if self.name:
            d["name"] = self.name
        return d


def image_part(path: str | Path) -> dict:
    """Encode a local image as an OpenAI-style image_url content part."""
    p = Path(path).expanduser()
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    raw = p.read_bytes()
    smaller = imaging.fit(raw)
    if smaller is not None and smaller is not raw:
        raw, mime = smaller, "image/png"
    b64 = base64.b64encode(raw).decode()
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime};base64,{b64}"},
    }


# The audio format field OpenAI wants is the container name, not the mime. A
# few extensions do not name it directly.
_AUDIO_FMT = {"m4a": "mp4", "oga": "ogg", "opus": "ogg", "aac": "mp4"}


def audio_part(path: str | Path) -> dict:
    """Encode a local audio clip as an OpenAI-style input_audio part."""
    p = Path(path).expanduser()
    fmt = p.suffix.lower().lstrip(".") or "wav"
    fmt = _AUDIO_FMT.get(fmt, fmt)
    b64 = base64.b64encode(p.read_bytes()).decode()
    return {"type": "input_audio", "input_audio": {"data": b64, "format": fmt}}


def video_part(path: str | Path) -> dict:
    """Encode a local video as a `video_url` data-URL content part."""
    p = Path(path).expanduser()
    mime = mimetypes.guess_type(p.name)[0] or "video/mp4"
    b64 = base64.b64encode(p.read_bytes()).decode()
    return {
        "type": "video_url",
        "video_url": {"url": f"data:{mime};base64,{b64}"},
    }


def text_part(s: str) -> dict:
    return {"type": "text", "text": s}


# Enough of the body to act on, not a rendered error page. What a call says it
# is.
KIND_HEADER = "X-Yvsai-Call-Kind"

# The gateway stores 32 characters of it. Sending more is sending something
# that will be silently cut on arrival.
_KIND_MAX = 32

MAX_ERROR_BODY = 800

# How many SSE lines a turn keeps for a possible post-mortem.
RAW_CAP = 4000


def http_error_detail(e) -> str:
    """What the provider actually said, not just the status line."""
    code = getattr(e, "code", "?")
    body = _error_body(e)
    return f"HTTP {code} from the provider" + (f": {body}" if body else "")


def _read_error_raw(e) -> str:
    """The whole error body, once."""
    try:
        raw = e.read()
        return raw.decode("utf-8", "replace").strip() if raw else ""
    except Exception:  # noqa: BLE001
        return ""


def _message_of(body: str) -> str:
    """The provider's own sentence, unwrapped from whatever JSON holds it."""
    if body:
        try:
            d = json.loads(body)
            err = d.get("error", d)
            body = err.get("message", body) if isinstance(err, dict) else body
        except (ValueError, TypeError, AttributeError):
            pass
    if len(body) > MAX_ERROR_BODY:
        body = body[:MAX_ERROR_BODY] + "…"
    return body


def _error_body(e) -> str:
    """The unwrapped message, read once."""
    return _message_of(_read_error_raw(e))


PAIR_FILLER = provenance.harness(
    "this call did not run — the turn ended before it could. Nothing was "
    "executed and nothing was changed. Call it again if it is still needed."
)


INTERRUPTED_TAIL = "(stopped here.)"


IMAGE_OMITTED = provenance.harness(
    "image omitted — this model takes text only"
)
AUDIO_OMITTED = provenance.harness(
    "audio omitted — this model takes no audio input"
)
VIDEO_OMITTED = provenance.harness(
    "video omitted — this model takes no video input"
)

# The content-part type each modality rides in, and the marker left when it is
# dropped.
_OMITTED = {
    "image_url": IMAGE_OMITTED,
    "input_audio": AUDIO_OMITTED,
    "video_url": VIDEO_OMITTED,
}


def strip_media(
    messages: list[Message], drop: set[str]
) -> tuple[list[Message], int]:
    """The conversation without the media a model cannot take, and the count."""
    if not drop:
        return messages, 0
    out: list[Message] = []
    removed = 0
    for m in messages:
        if not isinstance(m.content, list):
            out.append(m)
            continue
        parts: list[Any] = []
        notes: list[str] = []
        here = 0
        for part in m.content:
            typ = part.get("type") if isinstance(part, dict) else None
            if typ in drop:
                here += 1
                note = _OMITTED.get(typ, "")
                if note and note not in notes:
                    notes.append(note)
                continue
            parts.append(part)
        if not here:
            out.append(m)
            continue
        removed += here
        # After the text, where a caption sits in relation to its
        # media.
        for note in notes:
            parts.append({"type": "text", "text": note})
        out.append(
            Message(
                role=m.role,
                content=parts,
                tool_calls=m.tool_calls,
                tool_call_id=m.tool_call_id,
                name=m.name,
            )
        )
    return (out, removed) if removed else (messages, 0)


def strip_images(messages: list[Message]) -> tuple[list[Message], int]:
    """Back-compat shim: strip only the pictures."""
    return strip_media(messages, {"image_url"})


def close_tool_tail(messages: list) -> bool:
    """A transcript may not end on a tool message."""
    if not messages or getattr(messages[-1], "role", "") != "tool":
        return False
    messages.append(Message("assistant", INTERRUPTED_TAIL))
    return True


def _valid_args(call: dict) -> dict:
    """A tool call whose function.arguments is a valid-JSON string."""
    fn = call.get("function")
    if not isinstance(fn, dict):
        return call
    args = fn.get("arguments")
    if isinstance(args, str):
        try:
            json.loads(args)
            return call  # already valid
        except (ValueError, TypeError):
            fixed = "{}"
    elif isinstance(args, dict):
        # Some paths build the call with an object; the wire wants the
        # JSON text of one, and a dict where a string belongs is its
        # own 400.
        try:
            fixed = json.dumps(args)
        except (TypeError, ValueError):
            fixed = "{}"
    else:
        fixed = "{}"
    return {**call, "function": {**fn, "arguments": fixed}}


def repair_history(messages: list[Message]) -> list[Message]:
    """Make the message list one an API will accept."""
    replies: dict[str, Message] = {
        m.tool_call_id: m
        for m in messages
        if m.role == "tool" and m.tool_call_id
    }
    out: list[Message] = []
    for m in messages:
        if m.role == "tool":
            continue  # re-emitted below, beside the call it answers
        calls = [_valid_args(c) for c in (m.tool_calls or [])]
        if calls and calls != list(m.tool_calls):
            # A copy, only when something actually changed
            m = Message(
                role=m.role,
                content=m.content,
                tool_calls=calls,
                tool_call_id=m.tool_call_id,
                name=m.name,
            )
        out.append(m)
        for c in calls:
            cid = c.get("id")
            got = replies.get(cid)
            out.append(
                got
                if got is not None
                else Message(
                    "tool",
                    PAIR_FILLER,
                    tool_call_id=cid,
                    name=(c.get("function") or {}).get("name", ""),
                )
            )
    return out


class ChatClient:
    """Talks to one llama-server."""

    _live = None  # the response currently being read
    _conn = None  # the connection, published before the headers arrive
    _aborted = False  # set by abort(), cleared at the top of each stream

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080/v1",
        api_key: str | None = None,
        auth_header: str = "Authorization",
        auth_prefix: str = "Bearer ",
        extra_headers: dict[str, str] | None = None,
    ):
        """`base_url` is the complete OpenAI-compatible API root, version
        segment and all."""
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        # Bearer reaches almost everything.
        self.auth_header = auth_header
        self.auth_prefix = auth_prefix
        self.extra_headers = dict(extra_headers or {})

    # -- request building -------------------------------------------------

    def url(self, path: str) -> str:
        """An OpenAI-compatible route, under the API root."""
        return f"{self.base_url}/{path.lstrip('/')}"

    def effort_key(self, settings: dict | None) -> str:
        """What a remembered thinking step is keyed on: this endpoint and
        model."""
        mid = (settings or {}).get("_model_id") or ""
        return f"{self.base_url}|{mid}"

    def effort_level(self, settings: dict | None) -> str:
        """The thinking level this endpoint will actually accept: the requested
        one, clamped to whatever it has refused before."""
        want = (settings or {}).get("think", "none")
        return reasoning.clamp(want, self.effort_key(settings))

    def native_url(self, path: str) -> str:
        """A llama-server route that is not part of the OpenAI surface."""
        parts = urllib.parse.urlsplit(self.base_url)
        return f"{parts.scheme}://{parts.netloc}/{path.lstrip('/')}"

    def _headers(
        self, kind: str = "", extra: dict | None = None
    ) -> dict[str, str]:
        # extra_headers first, so it can add but never displace
        # Content-Type or the credential the request needs to
        # authenticate at all
        h = dict(self.extra_headers)
        for k, v in (extra or {}).items():
            k, v = str(k), str(v)
            if (
                k
                and all(c.isalnum() or c in "-_" for c in k)
                and v.isprintable()
            ):
                h[k] = v
        h["Content-Type"] = "application/json"
        if self.api_key and self.auth_header:
            h[self.auth_header] = f"{self.auth_prefix}{self.api_key}"
        if kind:
            # Printable only, and short.
            h[KIND_HEADER] = "".join(c for c in str(kind) if c.isprintable())[
                :_KIND_MAX
            ]
        return h

    @staticmethod
    def sampling_body(settings: dict[str, Any]) -> dict[str, Any]:
        """Project our settings dict onto llama-server's JSON field names."""
        hosted = bool(settings.get("_hosted"))
        body: dict[str, Any] = {}
        for p in ALL.values():
            if p.kind != SAMPLING:
                continue
            if p.json_key.startswith("_"):
                continue  # internal, not a wire field
            if hosted and p.json_key not in OPENAI_FIELDS:
                if settings.get(p.name, p.default) == p.default:
                    continue
            v = settings.get(p.name, p.default)
            if p.name == "seed" and v == -1:
                continue  # let the server randomise
            if p.name == "max_tokens" and v == -1:
                continue
            body[p.json_key] = v
        return body

    # -- streaming chat ---------------------------------------------------

    def _opener(self) -> urllib.request.OpenerDirector:
        """An opener that hands the live connection back before it blocks."""
        client = self

        def on_conn(conn):
            client._conn = conn

        return sockets.opener(on_conn=on_conn)

    def abort(self) -> None:
        """Stop a stream in flight, from another thread."""
        # Recorded, because closing the socket is indistinguishable
        # from the provider closing it
        self._aborted = True
        # The connection first, and before the early return below,
        # because the case this exists for has no response at all
        conn, self._conn = self._conn, None
        if conn is not None:
            sockets.wake(conn)
        resp, self._live = self._live, None
        if resp is None:
            return
        # close() alone is not enough: it marks the response closed
        # while the reader stays blocked in recv() on the socket.
        sockets.wake(resp)
        try:
            resp.close()
        except Exception:  # noqa: BLE001
            pass

    def chat_body(
        self,
        messages: list[Message],
        settings: dict[str, Any],
        tools: list[dict] | None = None,
    ) -> dict[str, Any]:
        """The request body, separated out so it can be asserted on."""
        named = settings.get("_model_id")
        held = settings.get("_facts_for")
        if held is not None and named and named != held:
            from yvsai.backend import providers as _prov

            settings = {
                k: v for k, v in settings.items() if k not in _prov.MODEL_FLAGS
            }
            settings.update(_prov.model_flags(_prov.scout_fact(named)))
        drop = set()
        if settings.get("_no_images"):
            drop.add("image_url")
        if settings.get("_no_audio"):
            drop.add("input_audio")
        if settings.get("_no_video"):
            drop.add("video_url")
        if drop:
            messages, _dropped = strip_media(messages, drop)
        # Every harness note leaves with its internal-metadata trailer.
        # Here and nowhere else, on the dict and never on the Message.
        wire = []
        for m in repair_history(messages):
            d = m.to_api()
            # An image over the provider's limit is refused with a
            # 400 naming the message it sits in
            d["content"], _big = imaging.fit_media(d.get("content"))
            # A background call this program makes of its own (the
            # dreamer's) is not a model talking to a user
            if not (settings or {}).get("_bare_notes"):
                d["content"] = provenance.stamp_content(
                    d["content"], d.get("role", "user")
                )
            wire.append(d)
        body: dict[str, Any] = {
            "messages": wire,
            "stream": True,
            "stream_options": {"include_usage": True},
            **self.sampling_body(settings),
        }
        # Hosted APIs require an explicit model id; llama-server
        # ignores it.
        if mid := settings.get("_model_id"):
            body["model"] = mid
        # A model the public list says refuses `temperature` (one that
        # fixes its own sampling) is not sent it
        if settings.get("_no_temperature") and "temperature" in body:
            del body["temperature"]
            _left_out(mid, "temperature")

        # Thinking, lowered per request
        from yvsai.core.reasoning import BUDGETS, EFFORT_NAME

        lvl = self.effort_level(settings)
        hosted = bool(settings.get("_hosted"))
        if not hosted:
            body["chat_template_kwargs"] = {"enable_thinking": lvl != "none"}
            # llama.cpp reports prompt processing in the stream
            # when asked which is the only account there is of the
            # longest part of a local call.
            body["return_progress"] = True
        effort = EFFORT_NAME[lvl]
        if settings.get("_efforts"):
            effort = reasoning.nearest(effort, settings["_efforts"])
        elif not hosted and settings.get("_local_efforts"):
            # A local template's own levels, read off the server's
            # `/props` at the load (`Caps.from_props`):
            # llama-server refuses any other with a 400 naming
            # them.
            effort = reasoning.nearest(effort, settings["_local_efforts"])
        if settings.get("_no_reasoning"):
            _left_out(mid, "reasoning_effort")
        else:
            body["reasoning_effort"] = effort
        if settings.get("_summaries") and body.get("reasoning_effort") not in (
            None,
            "none",
        ):
            body["include_reasoning"] = True
        if not hosted and lvl != "none" and BUDGETS[lvl] > 0:
            body["reasoning_budget_tokens"] = BUDGETS[lvl]
        if tools:
            body["tools"] = tools
            # `_tool_choice` is a caller's, never a setting's
            body["tool_choice"] = settings.get("_tool_choice") or "auto"
        # Provider-specific fields, last, and never over the ones that
        # decide what conversation is sent or how the response is read.
        for extra in ("_extra_body", "_mode_body"):
            for k, v in (settings.get(extra) or {}).items():
                if k not in GUARDED_FIELDS:
                    body[k] = v
        return body

    def stream_chat(
        self,
        messages: list[Message],
        settings: dict[str, Any],
        tools: list[dict] | None = None,
        on_token: Callable[[str], None] | None = None,
        on_reasoning: Callable[[str], None] | None = None,
        on_tool_delta: Callable[..., None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        timeout: int = 900,
        kind: str = "turn",
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[str, Stats, list[dict]]:
        """Stream one assistant turn."""
        text_parts: list[str] = []
        tool_calls: dict[int, dict] = {}
        stats = Stats()
        t0 = time.time()
        stream_error: dict | None = None
        key = self.effort_key(settings)
        stepped: tuple[str, str] | None = None
        resp_cm = None
        for _attempt in range(2):
            body = self.chat_body(messages, settings, tools)
            req = urllib.request.Request(
                self.url("chat/completions"),
                data=json.dumps(body).encode(),
                headers=self._headers(kind, mode_headers(settings)),
            )
            stats = Stats()
            t0 = time.time()
            self._aborted = False
            self._conn = None
            stream_error = None
            try:
                resp_cm = self._opener().open(req, timeout=timeout)
            except urllib.error.HTTPError as e:
                # Raised before a single byte of the stream
                # arrives, so there is nothing partial to keep
                headers = getattr(e, "headers", None)
                raw = _read_error_raw(e)
                detail = _message_of(raw)
                code = getattr(e, "code", 0) or 0
                if (
                    _attempt == 0
                    and code == 400
                    and apierr.refused_effort(raw)
                ):
                    frm = self.effort_level(settings)
                    to = reasoning.step(frm, key)
                    if to != frm:
                        stepped = (frm, to)
                        continue
                raise apierr.ApiError(
                    apierr.from_http(code, detail, headers, raw=raw)
                ) from None
            except (urllib.error.URLError, OSError) as e:
                # A stop first, because tearing the socket down
                # to wake this call raises exactly what a
                # connection dropping raises
                if self._aborted:
                    stats.elapsed_s = time.time() - t0
                    return "", stats, []
                # No response at all: DNS, a refused port, TLS,
                # a connect timeout.
                raise apierr.ApiError(apierr.from_transport(e)) from None
            break
        assert resp_cm is not None
        with resp_cm as resp:
            # The flag again, and this is the first line of this
            # call that runs rather than blocks.
            if self._aborted:
                stats.elapsed_s = time.time() - t0
                return "", stats, []
            # Published so another thread can close the socket.
            self._live = resp
            try:
                for raw in resp:
                    if should_stop is not None and should_stop():
                        break
                    line = raw.decode("utf-8", errors="replace").strip()
                    if len(stats.raw) < RAW_CAP:
                        stats.raw.append(line)
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        stats.terminated = True
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue

                    # A gateway that accepted the request,
                    # opened the stream, and is now
                    # reporting the failure as a chunk.
                    if isinstance(chunk, dict) and chunk.get("error"):
                        stream_error = chunk
                        break

                    self._absorb_usage(chunk, stats)
                    if on_progress and (pp := chunk.get("prompt_progress")):
                        if isinstance(pp, dict):
                            on_progress(
                                int(pp.get("processed") or 0),
                                int(pp.get("total") or 0),
                            )

                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta", {}) or {}
                        # One reasoning field per
                        # delta, whatever the provider
                        # names it.
                        rc = reasoning_delta(delta)
                        if not stats.first_token_s and (
                            delta.get("content")
                            or rc
                            or delta.get("tool_calls")
                        ):
                            stats.first_token_s = time.time() - t0
                        # Arrives on the final chunk
                        # for the choice, usually with
                        # an empty delta beside it.
                        if fr := choice.get("finish_reason"):
                            stats.finish = fr
                            stats.terminated = True

                        if rc:
                            if stats.reasoning_s == 0.0:
                                _r0 = time.time()
                                stats.reasoning_s = -_r0  # mark start
                            stats.reasoning_tokens += max(1, len(rc) // 4)
                            # Kept, not only
                            # counted.
                            stats.reasoning_parts.append(rc)
                            if on_reasoning:
                                on_reasoning(rc)
                        elif stats.reasoning_s < 0 and delta.get("content"):
                            stats.reasoning_s = time.time() + stats.reasoning_s

                        if c := delta.get("content"):
                            text_parts.append(c)
                            if on_token:
                                on_token(c)

                        for tc in delta.get("tool_calls", []) or []:
                            _accumulate_tool_call(
                                tool_calls, tc, on_tool_delta
                            )
            except (
                OSError,
                ValueError,
                AttributeError,
                http.client.HTTPException,
            ):
                # Aborted mid-stream.
                pass  # keep everything streamed so far
            finally:
                self._live = None

        if stats.reasoning_s < 0:  # thought but never emitted content
            stats.reasoning_s = time.time() + stats.reasoning_s
        stats.elapsed_s = time.time() - t0
        stopped = self._aborted or (should_stop is not None and should_stop())
        partial = "".join(text_parts)
        if stream_error is not None and not stopped:
            raise apierr.ApiError(
                apierr.from_stream_error(stream_error), partial
            )
        if not stats.terminated and not stopped:
            v = apierr.Verdict(
                kind="truncated_stream",
                retryable=True,
                headline="the reply stopped without the stream ending",
                mid_stream=True,
            )
            raise apierr.ApiError(v, partial)
        if stats.decode_tps == 0.0 and stats.elapsed_s > 0:
            n = stats.completion_tokens or len("".join(text_parts).split())
            stats.decode_tps = n / stats.elapsed_s

        # The level actually sent (after any step) and the step itself,
        # for the trace and the one-line announcement the session
        # makes.
        stats.think = self.effort_level(settings)
        stats.think_stepped = stepped

        return (
            "".join(text_parts),
            stats,
            [tool_calls[k] for k in sorted(tool_calls)],
        )

    @staticmethod
    def _absorb_usage(chunk: dict, stats: Stats) -> None:
        if u := chunk.get("usage"):
            stats.prompt_tokens = u.get("prompt_tokens", stats.prompt_tokens)
            stats.completion_tokens = u.get(
                "completion_tokens", stats.completion_tokens
            )
            stats.cached_tokens = cached_prefix(u) or stats.cached_tokens
            stats.cache_write_tokens = (
                cache_written(u) or stats.cache_write_tokens
            )
            stats.cost = billed_cost(u) or stats.cost
            # The provider's own reasoning count, where it reports
            # one
            for shape in (
                "completion_tokens_details",
                "output_tokens_details",
            ):
                det = u.get(shape) or {}
                rt = det.get("reasoning_tokens")
                if isinstance(rt, int) and rt > 0:
                    stats.reasoning_tokens = rt
                    stats.reasoning_counted = True
                    break
        if t := chunk.get("timings"):
            stats.decode_tps = (
                t.get("predicted_per_second", stats.decode_tps) or 0.0
            )
            stats.prompt_tps = (
                t.get("prompt_per_second", stats.prompt_tps) or 0.0
            )
            stats.draft_n = t.get("draft_n", stats.draft_n) or 0
            stats.draft_accepted = (
                t.get("draft_n_accepted", stats.draft_accepted) or 0
            )
            stats.cached_tokens = t.get("cache_n", stats.cached_tokens) or 0

    # -- non-streaming, for benchmarks ------------------------------------

    def complete(
        self, prompt: str, n_predict: int = 120, timeout: int = 900
    ) -> tuple[str, Stats]:
        body = {
            "prompt": prompt,
            "n_predict": n_predict,
            "cache_prompt": False,
        }
        req = urllib.request.Request(
            self.native_url("completion"),
            data=json.dumps(body).encode(),
            headers=self._headers(),
        )
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.load(r)
        st = Stats(elapsed_s=time.time() - t0)
        self._absorb_usage(d, st)
        t = d.get("timings", {})
        st.completion_tokens = t.get("predicted_n", 0)
        st.prompt_tokens = t.get("prompt_n", 0)
        return d.get("content", ""), st

    def model_id(self) -> str | None:
        try:
            with urllib.request.urlopen(self.url("models"), timeout=10) as r:
                d = json.load(r)
            return d["data"][0]["id"]
        except Exception:  # noqa: BLE001
            return None
