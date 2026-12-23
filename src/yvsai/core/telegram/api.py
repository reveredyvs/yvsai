"""The Bot API over `http.client`: the phone daemon's one door to Telegram."""

from __future__ import annotations

import base64
import http.client
import json
import mimetypes
import os
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from yvsai.core import trace

ROOT = "https://api.telegram.org"

CONNECT_TIMEOUT = 10.0
CALL_TIMEOUT = 20.0
POLL_TIMEOUT = 50
# The long poll's read timeout is its own timeout plus this
POLL_READ_EXTRA = 10
UPLOAD_TIMEOUT = 120.0
KEEP_IDLE = 30.0
# Telegram serves a bot at most 20 MB through getFile.
DOWNLOAD_MAX = 20 * 1024 * 1024

# The updates the daemon handles; Telegram streams nothing else, so a member
# change or an edited message costs no poll.
ALLOWED_UPDATES = ["message", "callback_query", "stopped_message_generation"]


def default_root() -> str:
    """The API root: `YVSAI_TELEGRAM_ROOT` where a test set it (the fake Bot
    API, a real HTTP server in the test's process), Telegram otherwise."""
    return os.environ.get("YVSAI_TELEGRAM_ROOT") or ROOT


@dataclass
class Result:
    """What a call came back as."""

    ok: bool
    value: Any = None
    kind: str = ""
    retry_after: float = 0.0
    description: str = ""
    code: int = 0

    def __bool__(self) -> bool:
        return self.ok


def _failed(kind: str, description: str, code: int = 0, after=0.0):
    return Result(
        ok=False,
        kind=kind,
        description=description,
        code=code,
        retry_after=after,
    )


def resolve_v4_first(host: str, port: int) -> list:
    """`getaddrinfo` for a stream socket, IPv4 addresses first, the resolver's
    own order kept within each family; IPv6 first where `YVSAI_TELEGRAM_V6` is
    1."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    v6_first = os.environ.get("YVSAI_TELEGRAM_V6") == "1"
    first = socket.AF_INET6 if v6_first else socket.AF_INET
    return [a for a in infos if a[0] == first] + [
        a for a in infos if a[0] != first
    ]


def _create_connection(address, timeout, source_address=None):
    """Installed on each connection as its `_create_connection`, the seam
    `http.client` itself calls, so a proxy tunnel and TLS go on exactly as they
    would."""
    host, port = address
    last: OSError | None = None
    for family, kind, proto, _canon, addr in resolve_v4_first(host, port):
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(CONNECT_TIMEOUT)
            if source_address:
                sock.bind(source_address)
            sock.connect(addr)
        except OSError as e:
            sock.close()
            last = e
            continue
        sock.settimeout(timeout)
        return sock
    raise last or OSError(f"no address for {host}")


class _Kept:
    """One thread's connection and when it last answered."""

    def __init__(self, conn: http.client.HTTPConnection) -> None:
        self.conn = conn
        self.used = 0.0


class TelegramAPI:
    def __init__(self, token: str, root: str | None = None) -> None:
        self._token = token
        base = urllib.parse.urlsplit(root or default_root())
        self._https = base.scheme == "https"
        self._host = base.hostname or ""
        self._port = base.port or (443 if self._https else 80)
        self._prefix = base.path.rstrip("/")
        self._local = threading.local()
        self._all: set[_Kept] = set()
        self._lock = threading.Lock()

    # -- the connections -----------------------------------------------

    def _open(self) -> http.client.HTTPConnection:
        """A new connection to the root, through `HTTPS_PROXY` where one is set
        for it."""
        proxy = None
        if self._https:
            found = urllib.request.getproxies().get("https")
            if found and not urllib.request.proxy_bypass(self._host):
                proxy = urllib.parse.urlsplit(found)
        if not self._https:
            conn = http.client.HTTPConnection(
                self._host, self._port, timeout=CALL_TIMEOUT
            )
        else:
            host, port = self._host, self._port
            if proxy is not None:
                host, port = proxy.hostname or "", proxy.port or 8080
            conn = http.client.HTTPSConnection(
                host,
                port,
                timeout=CALL_TIMEOUT,
                context=ssl.create_default_context(),
            )
        if proxy is not None:
            headers = {}
            if proxy.username:
                cred = urllib.parse.unquote(proxy.username) + ":"
                cred += urllib.parse.unquote(proxy.password or "")
                headers["Proxy-Authorization"] = "Basic " + (
                    base64.b64encode(cred.encode()).decode()
                )
            conn.set_tunnel(self._host, self._port, headers=headers)
        conn._create_connection = _create_connection
        return conn

    def _kept(self) -> _Kept:
        kept = getattr(self._local, "kept", None)
        if kept is not None and kept.used:
            if time.monotonic() - kept.used > KEEP_IDLE:
                self._forget(kept)
                kept = None
        if kept is None:
            kept = _Kept(self._open())
            self._local.kept = kept
            with self._lock:
                self._all.add(kept)
        return kept

    def _forget(self, kept: _Kept) -> None:
        try:
            kept.conn.close()
        except OSError:
            pass
        with self._lock:
            self._all.discard(kept)
        if getattr(self._local, "kept", None) is kept:
            self._local.kept = None

    def abort(self) -> None:
        """Wake every call in flight on every thread, as a network failure."""
        with self._lock:
            kept = list(self._all)
        for k in kept:
            sock = k.conn.sock
            if sock is None:
                continue
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self) -> None:
        """Close every connection this client holds."""
        with self._lock:
            kept = list(self._all)
            self._all.clear()
        for k in kept:
            try:
                k.conn.close()
            except OSError:
                pass

    # -- one exchange ------------------------------------------------------

    def call(
        self,
        method: str,
        params: dict | None = None,
        timeout: float = CALL_TIMEOUT,
        files: dict | None = None,
    ) -> Result:
        """Send `method` once and say what came back."""
        params = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            if files:
                body, ctype = _multipart(params, files)
            else:
                body, ctype = json.dumps(params).encode(), "application/json"
        except OSError as e:
            return _failed("bad_request", f"cannot read the file: {e}")
        got = self._exchange(
            "POST",
            f"{self._prefix}/bot{self._token}/{method}",
            body,
            {"Content-Type": ctype},
            timeout,
            method,
        )
        if isinstance(got, Result):
            return got
        return self._read(method, *got)

    def _exchange(self, verb, path, body, headers, timeout, method, limit=-1):
        """One request on this thread's connection: `(response, bytes)`, or a
        `network` Result."""
        headers = {"Accept-Encoding": "identity", **headers}
        for _attempt in (1, 2):
            kept = self._kept()
            reused = kept.used > 0
            conn = kept.conn
            conn.timeout = timeout
            try:
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
                conn.request(verb, path, body=body, headers=headers)
            except (OSError, http.client.HTTPException) as e:
                self._forget(kept)
                if reused:
                    continue
                return self._network(method, e)
            try:
                resp = conn.getresponse()
                data = resp.read(limit) if limit >= 0 else resp.read()
            except (OSError, http.client.HTTPException) as e:
                self._forget(kept)
                return self._network(method, e)
            kept.used = time.monotonic()
            if resp.will_close or not resp.isclosed():
                # A response read short is left unread on the
                # wire, and the connection cannot carry the
                # next request.
                self._forget(kept)
            return resp, data
        return _failed("network", "the connection could not be opened")

    def _network(self, method: str, e: BaseException) -> Result:
        trace.event("tg_call_fail", method=method, err=type(e).__name__)
        return _failed("network", type(e).__name__)

    def _read(self, method: str, resp, data: bytes) -> Result:
        status = resp.status
        try:
            body = json.loads(data)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            trace.event("tg_call_fail", method=method, status=status)
            return _failed("network", f"HTTP {status}, not JSON", status)
        if status == 200 and body.get("ok"):
            return Result(ok=True, value=body.get("result"))
        code = int(body.get("error_code") or status or 0)
        desc = str(body.get("description") or resp.reason or "")
        trace.event("tg_call_fail", method=method, status=code)
        if code == 429:
            after = (body.get("parameters") or {}).get("retry_after")
            if after is None:
                after = resp.getheader("Retry-After") or 1
            try:
                after = max(0.0, float(after))
            except (TypeError, ValueError):
                after = 1.0
            return _failed("retry_after", desc, code, after)
        if code == 409:
            return _failed("conflict", desc, code)
        if code == 401:
            return _failed("unauthorized", desc, code)
        if code >= 500:
            return _failed("network", desc, code)
        return _failed("bad_request", desc, code)

    # -- the calls the daemon makes -----------------------------------------

    def get_updates(self, offset: int, timeout: int = POLL_TIMEOUT) -> Result:
        return self.call(
            "getUpdates",
            {
                "offset": offset,
                "timeout": timeout,
                "allowed_updates": ALLOWED_UPDATES,
            },
            timeout=timeout + POLL_READ_EXTRA,
        )

    def delete_webhook(self) -> Result:
        """A webhook set elsewhere makes every getUpdates a 409; the updates
        Telegram holds for the bot are kept."""
        return self.call("deleteWebhook", {"drop_pending_updates": False})

    def get_me(self) -> Result:
        return self.call("getMe")

    def set_my_settings(self, **opt) -> Result:
        return self.call("setMySettings", opt)

    def set_my_commands(self, commands: list, **opt) -> Result:
        return self.call("setMyCommands", {"commands": commands, **opt})

    def delete_message(self, chat_id, message_id: int) -> Result:
        return self.call(
            "deleteMessage", {"chat_id": chat_id, "message_id": message_id}
        )

    def create_forum_topic(self, chat_id, name: str, **opt) -> Result:
        return self.call(
            "createForumTopic", {"chat_id": chat_id, "name": name, **opt}
        )

    def edit_forum_topic(self, chat_id, thread: int, name: str) -> Result:
        return self.call(
            "editForumTopic",
            {"chat_id": chat_id, "message_thread_id": thread, "name": name},
        )

    def send_message(self, chat_id, text: str, **opt) -> Result:
        return self.call(
            "sendMessage", {"chat_id": chat_id, "text": text, **opt}
        )

    def send_rich_message(self, chat_id, markdown: str, **opt) -> Result:
        return self.call(
            "sendRichMessage",
            {
                "chat_id": chat_id,
                "rich_message": {"markdown": markdown},
                **opt,
            },
        )

    def send_message_draft(
        self, chat_id, draft_id: int, text: str, **opt
    ) -> Result:
        return self.call(
            "sendMessageDraft",
            {"chat_id": chat_id, "draft_id": draft_id, "text": text, **opt},
        )

    def edit_message_text(
        self, chat_id, message_id, text: str, **opt
    ) -> Result:
        return self.call(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                **opt,
            },
        )

    def edit_rich_message(
        self, chat_id, message_id, markdown: str, **opt
    ) -> Result:
        """EditMessageText with `rich_message` in place of `text`."""
        return self.call(
            "editMessageText",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "rich_message": {"markdown": markdown},
                **opt,
            },
        )

    def edit_message_reply_markup(
        self, chat_id, message_id, reply_markup=None
    ) -> Result:
        """Change a card's buttons, or take them off: with no markup the
        keyboard is removed, which is what a resolved card wants."""
        return self.call(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": reply_markup or {"inline_keyboard": []},
            },
        )

    def pin_chat_message(self, chat_id, message_id) -> Result:
        return self.call(
            "pinChatMessage",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "disable_notification": True,
            },
        )

    def send_chat_action(self, chat_id, action="typing", **opt) -> Result:
        return self.call(
            "sendChatAction", {"chat_id": chat_id, "action": action, **opt}
        )

    def set_message_reaction(self, chat_id, message_id, emoji: str) -> Result:
        return self.call(
            "setMessageReaction",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reaction": [{"type": "emoji", "emoji": emoji}],
            },
        )

    def answer_callback_query(self, callback_id: str, text: str = ""):
        """Clears a tapped button's spinner."""
        return self.call(
            "answerCallbackQuery",
            {"callback_query_id": callback_id, "text": text[:200] or None},
        )

    def get_file(self, file_id: str) -> Result:
        return self.call("getFile", {"file_id": file_id})

    def download_file(self, file_path: str, dest) -> Result:
        """Fetch `file_path` (from `get_file`) into `dest`, at most
        `DOWNLOAD_MAX` bytes."""
        got = self._exchange(
            "GET",
            f"{self._prefix}/file/bot{self._token}/{file_path}",
            None,
            {},
            UPLOAD_TIMEOUT,
            "download",
            limit=DOWNLOAD_MAX + 1,
        )
        if isinstance(got, Result):
            return got
        resp, data = got
        if resp.status != 200:
            return self._read("download", resp, data)
        if len(data) > DOWNLOAD_MAX:
            return _failed("bad_request", "the file is over 20 MB")
        dest = Path(dest)
        tmp = dest.with_name(f".{dest.name}.{os.getpid()}.part")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, dest)
        except OSError as e:
            tmp.unlink(missing_ok=True)
            return _failed("bad_request", f"cannot write the file: {e}")
        return Result(ok=True, value=str(dest))

    def send_document(self, chat_id, document, **opt) -> Result:
        return self.call(
            "sendDocument",
            {"chat_id": chat_id, **opt},
            timeout=UPLOAD_TIMEOUT,
            files={"document": document},
        )

    def send_photo(self, chat_id, photo, **opt) -> Result:
        return self.call(
            "sendPhoto",
            {"chat_id": chat_id, **opt},
            timeout=UPLOAD_TIMEOUT,
            files={"photo": photo},
        )


def _multipart(params: dict, files: dict) -> tuple[bytes, str]:
    """A multipart body: each param a field, each file an upload."""
    boundary = uuid.uuid4().hex
    out = bytearray()
    for name, value in params.items():
        text = value if isinstance(value, str) else json.dumps(value)
        out += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
        ).encode()
        out += text.encode("utf-8") + b"\r\n"
    for field, item in files.items():
        if isinstance(item, tuple):
            filename, blob = item
        else:
            p = Path(item)
            filename, blob = p.name, p.read_bytes()
        # A name is the model's or the user's text, and it goes inside
        # a quoted header: a quote or a line break would end the
        # header.
        filename = "".join(
            "_" if c in '"\r\n\\' else c for c in (filename or "file")
        )
        ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        out += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"; '
            f'filename="{filename}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode()
        out += bytes(blob) + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"
