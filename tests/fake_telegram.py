"""A Bot API in the test's own process, spoken over real HTTP."""

from __future__ import annotations

import email.parser
import email.policy
import itertools
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "123456:TEST-token"
OWNER = 4242
BOT = {
    "id": 777000111,
    "is_bot": True,
    "first_name": "yvsai",
    "username": "yvsai_test_bot",
}

_ERRORS = {
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden: bot was blocked by the user",
    404: "Not Found",
    409: (
        "Conflict: terminated by other getUpdates request; make sure that"
        " only one bot instance is running"
    ),
    429: "Too Many Requests: retry after 1",
    500: "Internal Server Error",
    502: "Bad Gateway",
}


def error(code: int, description: str = "", retry_after: int = 0) -> dict:
    """Telegram's error body for `code`."""
    body = {
        "ok": False,
        "error_code": code,
        "description": description or _ERRORS.get(code, "Error"),
    }
    if code == 429:
        body["parameters"] = {"retry_after": retry_after or 1}
        if not description:
            body["description"] = (
                f"Too Many Requests: retry after {retry_after or 1}"
            )
    return body


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_a) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802
        self.server.fake._serve(self)

    def do_GET(self) -> None:  # noqa: N802
        self.server.fake._serve(self)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def process_request(self, request, client_address):
        with self.fake._lock:
            self.fake.accepts += 1
        super().process_request(request, client_address)

    def handle_error(self, request, client_address):
        import sys

        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class FakeTelegram:
    def __init__(self, token: str = TOKEN) -> None:
        self.token = token
        self.calls: list[tuple[str, dict]] = []
        self.answered: list[tuple[str, dict, dict]] = []
        self.files_in: list[tuple[str, dict, dict]] = []
        self.files: dict[str, bytes] = {}
        self.accepts = 0
        self.settings = {
            "has_topics_enabled": False,
            "allows_users_to_create_topics": False,
        }
        self._lock = threading.Condition()
        self._scripts: dict[str, list] = {}
        self._updates: list[dict] = []
        self._update_ids = itertools.count(1000)
        self._message_ids = itertools.count(1)
        self._thread_ids = itertools.count(100)
        self._stopped = threading.Event()
        self._server: _Server | None = None
        # A webhook somebody set: Telegram then answers getUpdates 409
        # until deleteWebhook clears it.
        self.webhook = ""

    # -- the server ----------------------------------------------------

    def start(self) -> tuple[str, FakeTelegram]:
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.fake = self
        threading.Thread(
            target=self._server.serve_forever,
            args=(0.05,),
            name="fake-telegram",
            daemon=True,
        ).start()
        port = self._server.server_address[1]
        return f"http://127.0.0.1:{port}", self

    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            self._lock.notify_all()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    # -- what a test drives --------------------------------------------

    def script(self, method: str, *responses) -> None:
        with self._lock:
            self._scripts.setdefault(method, []).extend(responses)

    def push_update(self, update: dict) -> dict:
        """Queue an Update for the next getUpdates."""
        with self._lock:
            if "update_id" not in update:
                update = {"update_id": next(self._update_ids), **update}
            self._updates.append(update)
            self._lock.notify_all()
        return update

    def text(
        self,
        text: str,
        thread: int | None = None,
        chat: int = OWNER,
        date: float | None = None,
    ) -> dict:
        msg = self._message(chat, thread, date)
        msg["from"] = {"id": chat, "is_bot": False, "first_name": "Owner"}
        msg["text"] = text
        return self.push_update({"message": msg})

    def tap(
        self,
        data: str,
        message_id: int,
        thread: int | None = None,
        chat: int = OWNER,
    ) -> dict:
        """Push a button tap on `message_id`."""
        msg = self._message(chat, thread, None)
        msg["message_id"] = message_id
        return self.push_update(
            {
                "callback_query": {
                    "id": str(next(self._update_ids)),
                    "from": {
                        "id": chat,
                        "is_bot": False,
                        "first_name": "Owner",
                    },
                    "message": msg,
                    "chat_instance": "1",
                    "data": data,
                }
            }
        )

    def stopped(
        self, draft_id: int, thread: int | None = None, chat: int = OWNER
    ) -> dict:
        """Push the user pressing Stop on a draft (Bot API 10.3)."""
        stop: dict = {
            "chat": {"id": chat, "type": "private"},
            "draft_id": draft_id,
        }
        if thread is not None:
            stop["message_thread_id"] = thread
        return self.push_update({"stopped_message_generation": stop})

    def sent(self, method: str) -> list[dict]:
        """The params of every call of `method`, in order."""
        with self._lock:
            return [p for m, p in self.calls if m == method]

    def wait_for(self, method: str, n: int = 1, timeout: float = 5.0) -> list:
        """Block until `method` has been called `n` times; its params."""
        end = time.monotonic() + timeout
        with self._lock:
            while True:
                got = [p for m, p in self.calls if m == method]
                if len(got) >= n:
                    return got
                left = end - time.monotonic()
                if left <= 0:
                    raise AssertionError(
                        f"{method} called {len(got)} times, wanted {n}"
                    )
                self._lock.wait(left)

    # -- serving ---------------------------------------------------------

    def _message(self, chat, thread, date) -> dict:
        msg: dict = {
            "message_id": next(self._message_ids),
            "date": int(time.time() if date is None else date),
            "chat": {"id": chat, "type": "private", "first_name": "Owner"},
        }
        if thread is not None:
            msg["message_thread_id"] = thread
            msg["is_topic_message"] = True
        return msg

    def _serve(self, h: BaseHTTPRequestHandler) -> None:
        size = int(h.headers.get("Content-Length") or 0)
        raw = h.rfile.read(size) if size else b""
        prefix = f"/file/bot{self.token}/"
        if h.command == "GET" and h.path.startswith(prefix):
            data = self.files.get(h.path[len(prefix) :])
            if data is None:
                self._reply(h, 404, error(404))
            else:
                self._send(h, 200, data, "application/octet-stream")
            return
        head = f"/bot{self.token}/"
        if not h.path.startswith(head):
            self._reply(h, 401, error(401))
            return
        method = h.path[len(head) :]
        params, files = _parse(raw, h.headers.get("Content-Type", ""))
        with self._lock:
            self.calls.append((method, params))
            if files:
                self.files_in.append((method, params, files))
            queued = self._scripts.get(method)
            response = queued.pop(0) if queued else None
            self._lock.notify_all()
        if callable(response):
            response = response(params)
        if response == "stall":
            self._stopped.wait(300)
            h.close_connection = True
            return
        if response == "drop":
            h.close_connection = True
            return
        if isinstance(response, int):
            response = error(response)
        if response is None:
            response = self._default(method, params)
        if response == "drop":
            h.close_connection = True
            return
        status = 200 if response.get("ok") else response.get("error_code", 400)
        with self._lock:
            self.answered.append((method, params, response))
        self._reply(h, status, response)

    def _reply(self, h, status: int, body: dict) -> None:
        self._send(h, status, json.dumps(body).encode(), "application/json")

    def _send(self, h, status: int, data: bytes, ctype: str) -> None:
        h.send_response(status)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def _ok(self, result) -> dict:
        return {"ok": True, "result": result}

    def _sent_message(self, params: dict) -> dict:
        msg = self._message(params.get("chat_id", OWNER), None, None)
        msg["from"] = dict(BOT)
        if params.get("message_thread_id") is not None:
            msg["message_thread_id"] = params["message_thread_id"]
            msg["is_topic_message"] = True
        if "reply_markup" in params:
            msg["reply_markup"] = params["reply_markup"]
        return msg

    def _default(self, method: str, params: dict):
        if method == "getUpdates":
            if self.webhook:
                return error(
                    409,
                    "Conflict: can't use getUpdates method while webhook is"
                    " active; use deleteWebhook to delete the webhook first",
                )
            return self._poll(params)
        if method == "deleteWebhook":
            self.webhook = ""
            return self._ok(True)
        if method == "getMe":
            return self._ok({**BOT, **self.settings})
        if method == "setMySettings":
            for k in self.settings:
                if k in params:
                    self.settings[k] = bool(params[k])
            return self._ok(True)
        if method == "createForumTopic":
            return self._ok(
                {
                    "message_thread_id": next(self._thread_ids),
                    "name": params.get("name", ""),
                    "icon_color": 7322096,
                }
            )
        if method in ("sendMessage", "editMessageText"):
            msg = self._sent_message(params)
            msg["text"] = params.get("text", "")
            if method == "editMessageText":
                msg["message_id"] = params.get("message_id")
                msg["edit_date"] = int(time.time())
            return self._ok(msg)
        if method == "editMessageReplyMarkup":
            msg = self._sent_message(params)
            msg["message_id"] = params.get("message_id")
            return self._ok(msg)
        if method == "sendRichMessage":
            msg = self._sent_message(params)
            msg["rich_message"] = {"blocks": []}
            return self._ok(msg)
        if method == "sendDocument":
            msg = self._sent_message(params)
            msg["document"] = {
                "file_id": f"doc{msg['message_id']}",
                "file_unique_id": f"u{msg['message_id']}",
            }
            return self._ok(msg)
        if method == "sendPhoto":
            msg = self._sent_message(params)
            msg["photo"] = [
                {
                    "file_id": f"ph{msg['message_id']}",
                    "file_unique_id": f"u{msg['message_id']}",
                    "width": 90,
                    "height": 90,
                }
            ]
            return self._ok(msg)
        if method == "getFile":
            fid = str(params.get("file_id", ""))
            return self._ok(
                {
                    "file_id": fid,
                    "file_unique_id": "u" + fid,
                    "file_size": len(self.files.get(f"files/{fid}", b"")),
                    "file_path": f"files/{fid}",
                }
            )
        if method in (
            "setMyCommands",
            "editForumTopic",
            "sendMessageDraft",
            "pinChatMessage",
            "sendChatAction",
            "setMessageReaction",
            "answerCallbackQuery",
            "deleteWebhook",
            "deleteMessage",
        ):
            return self._ok(True)
        return error(404, "Not Found: method not found")

    def _poll(self, params: dict) -> dict:
        offset = int(params.get("offset") or 0)
        timeout = float(params.get("timeout") or 0)
        end = time.monotonic() + timeout
        with self._lock:
            while True:
                # An offset confirms every update below it,
                # which Telegram then forgets: a later poll
                # never sees them again.
                self._updates = [
                    u for u in self._updates if u["update_id"] >= offset
                ]
                if self._updates or self._stopped.is_set():
                    return self._ok(list(self._updates[:100]))
                left = end - time.monotonic()
                if left <= 0:
                    return self._ok([])
                self._lock.wait(left)


def _parse(raw: bytes, ctype: str) -> tuple[dict, dict]:
    """A request's params and uploaded files."""
    if not raw:
        return {}, {}
    if ctype.startswith("multipart/form-data"):
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + raw
        )
        params: dict = {}
        files: dict = {}
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            data = part.get_payload(decode=True) or b""
            filename = part.get_filename()
            if filename is not None:
                files[name] = {"filename": filename, "data": data}
                params[name] = f"attach:{filename}"
                continue
            text = data.decode("utf-8", "replace")
            try:
                params[name] = json.loads(text)
            except ValueError:
                params[name] = text
        return params, files
    try:
        body = json.loads(raw)
    except ValueError:
        return {}, {}
    return (body if isinstance(body, dict) else {}), {}
