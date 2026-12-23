"""One language server process, and the conversation with it."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from pathlib import Path

from yvsai.core.lsp import rpc

REQUEST_TIMEOUT = 60.0
# What starting may take when the config gives no `startupTimeout`.
STARTUP_TIMEOUT = 10.0
# What a stop waits for `shutdown` to be answered when the config gives no
# `shutdownTimeout`: there it is "no timeout", here a quit must end.
SHUTDOWN_TIMEOUT = 3.0


class LspError(Exception):
    """A request the server answered with an error."""


class Timeout(LspError):
    """A request the server did not answer in time."""


class Crashed(LspError):
    """The server is gone, or what it wrote was not protocol."""


class Stopped(LspError):
    """The wait was ended by a stop (Esc), not by the server."""


class _Wait:
    __slots__ = ("event", "result", "error")

    def __init__(self):
        self.event = threading.Event()
        self.result = None
        self.error: Exception | None = None


class Client:
    def __init__(
        self,
        name: str,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        root: str | None = None,
        init_options=None,
        settings=None,
        request_timeout: float = REQUEST_TIMEOUT,
        startup_timeout: float = STARTUP_TIMEOUT,
        shutdown_timeout: float = SHUTDOWN_TIMEOUT,
        stderr=None,
    ):
        self.name = name
        self.argv = list(argv)
        self.env = env
        self.cwd = cwd
        self.root = str(root or cwd or os.getcwd())
        self.init_options = init_options
        self.settings = settings
        self.request_timeout = float(request_timeout)
        self.startup_timeout = float(startup_timeout)
        self.shutdown_timeout = float(shutdown_timeout)
        self.stderr = stderr
        self.capabilities: dict = {}
        self.crashed = False
        self.why = ""  # what ended it, in this program's words
        self._proc: subprocess.Popen | None = None
        self._next = 0
        self._waits: dict[int, _Wait] = {}
        self._lock = threading.Lock()
        self._write = threading.Lock()
        self._diag = threading.Condition()
        self._diag_seq = 0
        # uri -> (seq it arrived at, version it names, the diagnostics)
        self._diagnostics: dict[str, tuple[int, object, list]] = {}
        # uri -> (version, the text last sent), for the next change
        self._docs: dict[str, tuple[int, str]] = {}
        self._stopping = False

    # -- lifecycle ------------------------------------------------------

    @property
    def pid(self) -> int:
        return self._proc.pid if self._proc else 0

    def alive(self) -> bool:
        return (
            self._proc is not None
            and self._proc.poll() is None
            and not self.crashed
            and not self._stopping
        )

    def start(self) -> None:
        """Start the program and speak the handshake."""
        try:
            self._proc = subprocess.Popen(
                self.argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.stderr or subprocess.DEVNULL,
                env=self.env,
                cwd=self.cwd,
                # Its own group, so a stop ends whatever it
                # started too.
                start_new_session=True,
            )
        except OSError as e:
            self.crashed = True
            self.why = f"could not be started ({e.strerror or e})"
            raise Crashed(self.why) from None
        threading.Thread(
            target=self._read, name=f"lsp-{self.name}", daemon=True
        ).start()
        root = Path(self.root)
        params = {
            "processId": os.getpid(),
            "clientInfo": {"name": "yvsai"},
            "rootUri": root.as_uri(),
            "rootPath": str(root),
            "workspaceFolders": [{"uri": root.as_uri(), "name": root.name}],
            "capabilities": {
                "workspace": {"configuration": True, "workspaceFolders": True},
                "textDocument": {
                    "synchronization": {"didSave": True},
                    "publishDiagnostics": {"versionSupport": True},
                    "definition": {"linkSupport": True},
                    "references": {},
                    "hover": {"contentFormat": ["markdown", "plaintext"]},
                },
                "general": {"positionEncodings": ["utf-16"]},
            },
        }
        if self.init_options is not None:
            params["initializationOptions"] = self.init_options
        try:
            got = self.request(
                "initialize", params, timeout=self.startup_timeout
            )
        except LspError:
            self._end()
            raise
        self.capabilities = (got or {}).get("capabilities") or {}
        self.notify("initialized", {})
        if self.settings is not None:
            self.notify(
                "workspace/didChangeConfiguration", {"settings": self.settings}
            )

    def stop(self) -> None:
        """`shutdown`, `exit`, and the process ended whatever it does."""
        if self._proc is None or self._stopping:
            return
        if self.alive():
            try:
                self.request("shutdown", None, timeout=self.shutdown_timeout)
                self.notify("exit", None)
            except LspError:
                pass
        self._stopping = True
        self._end()

    def _end(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except (ProcessLookupError, PermissionError):
                    break
                try:
                    proc.wait(timeout=1.0)
                    break
                except subprocess.TimeoutExpired:
                    continue
        for pipe in (proc.stdin, proc.stdout):
            try:
                if pipe:
                    pipe.close()
            except OSError:
                pass
        self._fail_all(Crashed(self.why or "the language server ended"))

    def abort(self) -> None:
        """End every wait in flight with `Stopped`; the server runs on."""
        with self._lock:
            waits, self._waits = list(self._waits.values()), {}
        for w in waits:
            w.error = Stopped("stopped")
            w.event.set()
        with self._diag:
            self._diag.notify_all()

    # -- the wire -------------------------------------------------------

    def _send(self, msg: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise Crashed(self.why or "the language server is not running")
        try:
            with self._write:
                proc.stdin.write(rpc.encode(msg))
                proc.stdin.flush()
        except (OSError, ValueError):
            self._died("its input closed")
            raise Crashed(self.why) from None

    def notify(self, method: str, params) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def request(self, method: str, params, timeout: float | None = None):
        if self.crashed:
            raise Crashed(self.why or "the language server crashed")
        w = _Wait()
        with self._lock:
            self._next += 1
            n = self._next
            self._waits[n] = w
        msg = {"jsonrpc": "2.0", "id": n, "method": method}
        if params is not None:
            msg["params"] = params
        try:
            self._send(msg)
        except Crashed:
            with self._lock:
                self._waits.pop(n, None)
            raise
        wait = self.request_timeout if timeout is None else timeout
        if not w.event.wait(wait):
            with self._lock:
                self._waits.pop(n, None)
            try:
                # Asked to drop it, so a late answer costs it
                # nothing.
                self.notify("$/cancelRequest", {"id": n})
            except Crashed:
                pass
            raise Timeout(f"{method} was not answered in {wait:g} s")
        if w.error is not None:
            raise w.error
        return w.result

    def _read(self) -> None:
        proc = self._proc
        stream = proc.stdout if proc else None
        if stream is None:
            return
        while True:
            try:
                msg = rpc.read_message(stream)
            except rpc.NotProtocol:
                self._died(
                    "it wrote something on its output that is not the protocol"
                )
                return
            except (OSError, ValueError):
                msg = None
            if msg is None:
                if not self._stopping:
                    self._died("it ended")
                return
            try:
                self._dispatch(msg)
            except Exception:  # noqa: BLE001
                continue

    def _died(self, why: str) -> None:
        if self._stopping or self.crashed:
            return
        self.crashed = True
        self.why = why
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        self._fail_all(Crashed(why))

    def _fail_all(self, error: Exception) -> None:
        with self._lock:
            waits, self._waits = list(self._waits.values()), {}
        for w in waits:
            w.error = error
            w.event.set()
        with self._diag:
            self._diag.notify_all()

    def _dispatch(self, msg: dict) -> None:
        method = msg.get("method")
        if method is None and "id" in msg:
            with self._lock:
                w = self._waits.pop(msg["id"], None)
            if w is None:
                return
            if "error" in msg:
                err = msg["error"] or {}
                w.error = LspError(str(err.get("message", "an error"))[:300])
            else:
                w.result = msg.get("result")
            w.event.set()
            return
        if method == "textDocument/publishDiagnostics":
            p = msg.get("params") or {}
            uri, diags = p.get("uri"), p.get("diagnostics")
            if isinstance(uri, str) and isinstance(diags, list):
                with self._diag:
                    self._diag_seq += 1
                    self._diagnostics[uri] = (
                        self._diag_seq,
                        p.get("version"),
                        diags,
                    )
                    self._diag.notify_all()
            return
        if "id" in msg:
            self._answer(msg)

    def _answer(self, msg: dict) -> None:
        """Configuration is answered from `settings` by section; everything
        else with an empty success."""
        result = None
        if msg.get("method") == "workspace/configuration":
            items = (msg.get("params") or {}).get("items") or []
            result = [self._section(i.get("section")) for i in items]
        elif msg.get("method") == "workspace/workspaceFolders":
            root = Path(self.root)
            result = [{"uri": root.as_uri(), "name": root.name}]
        try:
            self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        except Crashed:
            pass

    def _section(self, section):
        value = self.settings
        if not section:
            return value
        for part in str(section).split("."):
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        return value

    # -- documents ------------------------------------------------------

    def sync(self, path: str, text: str, language: str) -> int:
        """Tell the server `path` holds `text`: opened the first time, changed
        (whole text, the next version) after, then saved."""
        uri = Path(path).as_uri()
        held = self._docs.get(uri)
        if held is None:
            version = 1
            self.notify(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": language,
                        "version": version,
                        "text": text,
                    }
                },
            )
        elif held[1] == text:
            return held[0]
        else:
            version = held[0] + 1
            self.notify(
                "textDocument/didChange",
                {
                    "textDocument": {"uri": uri, "version": version},
                    "contentChanges": [{"text": text}],
                },
            )
        self._docs[uri] = (version, text)
        self.notify("textDocument/didSave", {"textDocument": {"uri": uri}})
        return version

    def diagnostics_mark(self) -> int:
        """Where the diagnostics stand now: `wait_diagnostics` waits for one
        that arrives after it."""
        with self._diag:
            return self._diag_seq

    def wait_diagnostics(
        self, path: str, mark: int, timeout: float, version=None
    ) -> list | None:
        """The diagnostics for `path` the server published after `mark`, waited
        for up to `timeout` seconds; None when none came, the server ended or a
        stop ended the wait."""
        uri = Path(path).as_uri()
        deadline = time.monotonic() + timeout
        with self._diag:
            while True:
                got = self._diagnostics.get(uri)
                if (
                    got is not None
                    and got[0] > mark
                    and (
                        version is None
                        or not isinstance(got[1], int)
                        or got[1] >= version
                    )
                ):
                    return list(got[2])
                if self.crashed or self._stopping:
                    return None
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                if not self._diag.wait(left):
                    return None
