"""The embedding server: a second llama-server, on CPU, started on first need."""

from __future__ import annotations

import atexit
import hashlib
import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from yvsai import paths, releases
from yvsai.backend import ports, server
from yvsai.core import launcher, trace

MODEL_ID = "mdbr-leaf-ir-q8_0"
MODEL_FILE = "mdbr-leaf-ir-q8_0.gguf"
MODEL_SHA = "e3014d6dca444da48a54a2ff4319a56913a31e5c062d999183ac8d14692ff5f7"
# Where a source install fetches it: the npm platform package of a release that
# carried it
MODEL_PACKAGE = (
    "https://registry.npmjs.org/yvsagent/-/yvsagent-0.4.0-linux-x64.tgz"
)
MODEL_MEMBER = f"package/vendor/models/{MODEL_FILE}"
MODEL_URL = MODEL_PACKAGE if releases.BASE else ""
MODEL_MAX = 64 * 1024 * 1024
DIMS = 384
# A death this soon after its own start, twice running, is a crashloop: a
# binary that fails against its libraries, a model file that does not load.
CRASHLOOP_S = 10.0
CTX = 512
# The model's own retrieval prompt: queries carry it, pages do not.
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
# How much of a page is embedded: the description and the head.
HEAD_CHARS = 1500
MAX_PARTS = 8
# What a query reads of a turn: the head, at the page's own budget
QUERY_CHARS = HEAD_CHARS
QUERY_TRIES = 3
PORT = 8090
BOOT_S = 30.0
QUERY_TIMEOUT_S = 2.0  # on the turn's thread
PROBE_TIMEOUT_S = 1.0
BATCH_TIMEOUT_S = 10.0  # on the indexing thread
BATCH = 8
# How long a start waits for the launcher to hand back the process: a fork and
# an exec, so seconds would already be a broken machine.
LAUNCH_WALL = 10.0
# One thread for the life of the process, so the server dies with the process
# and not with the turn that first wanted a vector.
_LAUNCHER = launcher.Launcher("embedder-launcher")


def _home_copy() -> Path:
    """Where `/server install embedder` puts the model."""
    return paths.llama_dir() / "models" / MODEL_FILE


def shipped() -> Path | None:
    """The copy a built package carries (`paths.vendor_dir()`), or None."""
    v = paths.vendor_dir()
    f = v / "models" / MODEL_FILE if v else None
    return f if f and f.is_file() else None


def model_path() -> Path:
    mine = _home_copy()
    if mine.exists():
        return mine
    return shipped() or mine


def installed() -> bool:
    return model_path().exists()


def install_embedder(fetch=None, on_hop=None) -> Path:
    """Download the pinned model, verify it, write it, return its path."""
    from yvsai.core import fetching

    if not MODEL_URL:
        raise server.InstallError(
            "this build downloads no embedding model: it ships one in its "
            "own package, and reinstalling the package puts it back"
        )
    fetch = fetch or (
        lambda url, on_hop: fetching.download(url, on_hop=on_hop)
    )
    blob = _member(fetch(MODEL_URL, on_hop))
    got = hashlib.sha256(blob).hexdigest()
    if got != MODEL_SHA:
        raise server.InstallError(
            f"{MODEL_FILE}: sha256 {got[:12]}… is not the pinned "
            f"{MODEL_SHA[:12]}…"
        )
    dest = _home_copy()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_bytes(blob)
    tmp.replace(dest)
    return dest


def _member(package: bytes) -> bytes:
    """The model's bytes out of the npm package, or InstallError."""
    import io
    import tarfile

    try:
        tar = tarfile.open(fileobj=io.BytesIO(package), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as e:
        raise server.InstallError(
            f"what was downloaded is not a package ({e})"
        ) from None
    with tar:
        try:
            info = tar.getmember(MODEL_MEMBER)
        except KeyError:
            raise server.InstallError(
                f"{MODEL_FILE} is not in the package downloaded"
            ) from None
        if not info.isreg() or info.size > MODEL_MAX:
            raise server.InstallError(
                f"{MODEL_FILE} in the package is not a plain model file"
            )
        got = tar.extractfile(info)
        if got is None:
            raise server.InstallError(f"{MODEL_FILE} could not be read")
        return got.read(MODEL_MAX + 1)


def page_text(description: str, body: str) -> str:
    """What a page embeds as: its description, then its head."""
    head = str(body or "")[:HEAD_CHARS]
    desc = str(description or "").strip()
    return f"{desc}\n{head}" if desc else head


def page_parts(description: str, body: str) -> list[str]:
    """Every text a page embeds as: its head (`page_text`, unchanged), then the
    rest of the body cut into parts of the head's size, each carrying the
    description so a part still says which page it is."""
    body = str(body or "")
    desc = str(description or "").strip()
    out = [page_text(desc, body)]
    if len(body) <= HEAD_CHARS:
        return out
    brk = body.rfind("\n\n", 0, HEAD_CHARS)
    start = brk + 2 if brk >= HEAD_CHARS // 2 else HEAD_CHARS
    for chunk in _chunks(body[start:], HEAD_CHARS):
        if len(out) >= MAX_PARTS:
            break
        out.append(f"{desc}\n{chunk}" if desc else chunk)
    return out


def _chunks(text: str, size: int):
    """`text` in pieces of at most `size`, cut at a paragraph break, else a
    line break, in the last three quarters of the window; a paragraph longer
    than that is cut where the window ends."""
    while True:
        text = text.strip()
        if not text:
            return
        if len(text) <= size:
            yield text
            return
        cut = text.rfind("\n\n", 0, size + 1)
        if cut < size // 4:
            cut = text.rfind("\n", 0, size + 1)
        if cut < size // 4:
            cut = size
        yield text[:cut].strip()
        text = text[cut:]


def _die_with_parent() -> None:
    """Ask the kernel to SIGKILL this child when its parent thread dies."""
    try:
        import ctypes

        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(1, 9, 0, 0, 0)  # PR_SET_PDEATHSIG, SIGKILL
    except Exception:  # noqa: BLE001
        pass


def _processes():
    """(pid, (ppid, cmdline)) for every process /proc shows."""
    import os

    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
            with open(f"/proc/{pid}/stat") as f:
                stat = f.read()
            ppid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        yield pid, (ppid, cmd.strip())


def reap_orphans(processes=None, kill=None) -> list[int]:
    """Kill the embedders of this model whose session is gone."""
    import os
    import signal

    table = dict(processes() if processes is not None else _processes())
    kill = kill or (lambda pid: os.kill(pid, signal.SIGKILL))
    mark = f"--alias {MODEL_ID}"
    out: list[int] = []
    for pid, (ppid, cmd) in sorted(table.items()):
        if (
            "llama-server" not in cmd
            or mark not in cmd
            or "--embeddings" not in cmd
        ):
            continue
        if ppid == 1:
            orphan = True
        else:
            parent = table.get(ppid)
            if parent is None:
                continue
            pcmd = parent[1]
            orphan = "yvsai" not in pcmd and "systemd" in pcmd
        if not orphan:
            continue
        try:
            kill(pid)
            out.append(pid)
        except OSError:
            continue
    return out


def _launch(port: int, logfile: Path) -> subprocess.Popen:
    # The chat server's binary first, as the module's docstring says; then
    # the one a built package carries for exactly this.
    exe = server.find_binary() or paths.vendor_llama()
    if exe is None:
        raise FileNotFoundError("no llama-server binary")
    argv = [
        str(exe),
        "-m",
        str(model_path()),
        "--embeddings",
        "--pooling",
        "mean",
        "-ngl",
        "0",
        "-c",
        str(CTX),
        "-b",
        str(CTX),
        "-ub",
        str(CTX),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--alias",
        MODEL_ID,
    ]
    logfile.parent.mkdir(parents=True, exist_ok=True)
    fh = open(logfile, "a")  # noqa: SIM115
    fh.write(f"\n=== {time.strftime('%H:%M:%S')} {' '.join(argv)}\n")
    fh.flush()
    return subprocess.Popen(
        argv,
        stdout=fh,
        stderr=subprocess.STDOUT,
        env=server.build_env(),
        start_new_session=True,
        preexec_fn=_die_with_parent,
    )


class Embedder:
    """Owns at most one embedding server."""

    def __init__(self, launch=None, installed=None, log=None, clock=None):
        self._launch = launch or _launch
        self._installed = installed or globals()["installed"]
        self._log = log or (lambda m: None)
        self._clock = clock or time.monotonic
        self._started_at = 0.0
        self._short_lives = 0
        self.proc = None
        self.port = 0
        self.running = False
        self.failed = False
        self.reason = ""
        # Found already answering on the port and used rather than
        # started; never stopped by us.
        self.adopted = False
        self._deaf: set[int] = set()
        self._lock = threading.Lock()
        atexit.register(self.stop)

    # -- lifecycle --------------------------------------------------------

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> bool:
        with self._lock:
            return self._start_locked()

    @trace.timed("embedder start")
    def _start_locked(self) -> bool:
        if self.running:
            return True
        if self.failed:
            return False
        if not self._installed():
            return self._fail(
                "the embedding model is not installed — /server install "
                "embedder fetches it"
            )
        # A server of this model already on a port is adopted, so two
        # terminals share one and a survivor is reused, not multiplied.
        found = self._find_running()
        if found:
            self.port = found
            self.running = True
            self.adopted = True
            self.proc = None
            return True
        try:
            reap_orphans()
        except Exception:  # noqa: BLE001
            pass
        self.port = ports.next_free(PORT)
        port, log = self.port, paths.logs_dir() / "embedder.log"
        try:
            # On the launcher's thread, never the caller's: the
            # caller is a turn, a tool's pool thread or the page
            # pass, each of which ends
            self.proc = _LAUNCHER.run(
                lambda: self._launch(port, log), LAUNCH_WALL
            )
        except Exception as e:  # noqa: BLE001
            return self._fail(f"could not start the embedder: {e}")
        if not self._await_health(BOOT_S):
            self._stop_locked()
            return self._fail("the embedder did not become healthy")
        self.running = True
        self._started_at = self._clock()
        server.KEEP_PIDS.add(int(getattr(self.proc, "pid", 0) or 0))
        return True

    def _find_running(self) -> int:
        """The port of a server of THIS model already answering in the
        embedder's port range, or 0."""
        for port in range(PORT, PORT + 10):
            if port in self._deaf or not ports.taken(port):
                continue
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/props", timeout=0.5
                ) as r:
                    body = json.loads(r.read(65536))
            except Exception:  # noqa: BLE001
                continue
            if not (
                isinstance(body, dict) and body.get("model_alias") == MODEL_ID
            ):
                continue
            if self._embeds(port):
                return port
            self._deaf.add(port)
        return 0

    def _embeds(self, port: int) -> bool:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/embeddings",
            data=json.dumps({"input": ["ping"]}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=PROBE_TIMEOUT_S) as r:
                body = json.loads(r.read())
            return bool((body.get("data") or [{}])[0].get("embedding"))
        except Exception:  # noqa: BLE001
            return False

    def _fail(self, why: str) -> bool:
        self.failed = True
        self.reason = why
        self._log(why)
        # Traced, because the `log` callback is a no-op where the
        # session builds this, so a crashloop reached one notice on
        # screen and no record
        from yvsai.core import trace

        trace.event("embedder_failed", reason=why[:300])
        return False

    def _await_health(self, timeout_s: float) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if self.proc is None or self.proc.poll() is not None:
                return False
            if self.health(timeout=1.0):
                return True
            # A tenth of a second, not the chat server's two: the
            # lazy start sits on the first turn that needs a
            # vector.
            time.sleep(0.1)
        return False

    def health(self, timeout: float = 1.0) -> bool:
        try:
            with urllib.request.urlopen(
                f"{self.base_url()}/health", timeout=timeout
            ) as r:
                return b'"ok"' in r.read(256)
        except Exception:  # noqa: BLE001
            return False

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        proc, self.proc = self.proc, None
        self.running = False
        self.adopted = False
        if proc is None:
            return
        server.KEEP_PIDS.discard(int(getattr(proc, "pid", 0) or 0))
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def _alive(self) -> bool:
        """Running, or brought back if it died under us."""
        with self._lock:
            if self.running and self.adopted:
                # Not ours to poll: ask it. Gone, and we start
                # our own.
                if self.health(timeout=0.5):
                    return True
                self.running = False
                self.adopted = False
                return self._start_locked()
            if self.running and self.proc is not None:
                if self.proc.poll() is None:
                    return True
                # Died from outside: an orphan kill, an OOM, a
                # hand. Brought back, announced; only a
                # crashloop is a fault.
                lived = self._clock() - self._started_at
                self._stop_locked()
                if lived < CRASHLOOP_S:
                    self._short_lives += 1
                else:
                    self._short_lives = 0
                if self._short_lives >= 2:
                    self._fail(
                        "the embedder is in a crashloop — died twice within "
                        f"{CRASHLOOP_S:.0f}s of starting; not restarting"
                    )
                    from yvsai.core import telemetry

                    telemetry.failure("embedder:crashloop")
                    return False
                ok = self._start_locked()
                if ok:
                    self.reason = "the embedder died and was restarted"
                return ok
            return self._start_locked()

    # -- embedding --------------------------------------------------------

    def _waited(self, what: str, timeout: float, e: BaseException) -> bool:
        import socket

        reason = getattr(e, "reason", e)
        if not isinstance(
            reason, (TimeoutError, socket.timeout)
        ) and "timed out" not in str(reason):
            return False
        from yvsai.core import trace

        trace.event(
            "embedder_timeout",
            what=what,
            port=self.port,
            adopted=self.adopted,
            waited=round(float(timeout), 2),
        )
        with self._lock:
            if self.adopted and self.running:
                self._deaf.add(self.port)
                self.running = False
                self.adopted = False
        return True

    def embed(self, texts, timeout: float | None = None) -> list:
        """One vector per text, in order, or `[]` when the server is not there."""
        texts = [str(t) for t in texts]
        if not texts or not self._alive():
            return []
        timeout = BATCH_TIMEOUT_S if timeout is None else timeout
        try:
            return self._post(texts, timeout)
        except Exception as e:  # noqa: BLE001
            self._waited("embed", timeout, e)
            self._log(f"embed failed: {e}")
            return []

    def embed_each(self, texts, timeout: float | None = None) -> list:
        """Like `embed`, but a failing batch is retried one item at a time, a
        failing item once at half its length, and what still fails is `None` in
        its slot."""
        texts = [str(t) for t in texts]
        if not texts or not self._alive():
            return [None] * len(texts)
        timeout = BATCH_TIMEOUT_S if timeout is None else timeout
        try:
            return self._post(texts, timeout)
        except Exception as e:  # noqa: BLE001
            if self._waited("embed_each", timeout, e):
                return [None] * len(texts)
        out: list = []
        for t in texts:
            vec = None
            for attempt in (t, t[: max(1, len(t) // 2)]):
                try:
                    vec = self._post([attempt], timeout)[0]
                    break
                except Exception as e:  # noqa: BLE001
                    if self._waited("embed_each", timeout, e):
                        return out + [None] * (len(texts) - len(out))
                    continue
            out.append(vec)
        return out

    def query(self, text: str) -> list[float] | None:
        """The vector for a QUERY on a short timeout, because this runs on the
        turn's thread."""
        text = str(text or "")[:QUERY_CHARS]
        if not text or not self._alive():
            return None
        for _ in range(QUERY_TRIES):
            try:
                return self._post([QUERY_PREFIX + text], QUERY_TIMEOUT_S)[0]
            except urllib.error.HTTPError as e:
                self._log(f"query refused at {len(text)} chars: {e}")
            except Exception as e:  # noqa: BLE001
                self._waited("query", QUERY_TIMEOUT_S, e)
                self._log(f"query failed: {e}")
                return None
            text = text[: len(text) // 2]
            if not text:
                break
        return None

    def _post(self, texts: list[str], timeout: float) -> list:
        req = urllib.request.Request(
            f"{self.base_url()}/v1/embeddings",
            data=json.dumps({"input": texts}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read())
        rows = sorted(body.get("data", []), key=lambda d: d.get("index", 0))
        vecs = [list(map(float, d.get("embedding", []))) for d in rows]
        if len(vecs) != len(texts):
            raise ValueError(f"{len(vecs)} vectors for {len(texts)} texts")
        return vecs
