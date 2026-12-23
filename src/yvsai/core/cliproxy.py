"""The proxy that serves a subscription, downloaded, run and signed in through
by this program.
"""

from __future__ import annotations

import io
import json
import os
import platform
import secrets as _rand
import shutil
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from yvsai import paths

VERSION = "8.1.8"
PORT = 8327
PROVIDER = "subscription"
MANAGE_KEY = "subscription.manage"
BINARY = "cli-proxy-api"
RELEASES = "https://github.com/router-for-me/CLIProxyAPI/releases/download"

ASSETS: dict[tuple[str, str], tuple[str, str]] = {
    ("linux", "x86_64"): (
        f"CLIProxyAPI_{VERSION}_linux_amd64_no-plugin.tar.gz",
        "4b43724a787d24f01fb09bde8e6b2374a42b167eb9a79208acd32b44977039b7",
    ),
    ("linux", "arm64"): (
        f"CLIProxyAPI_{VERSION}_linux_aarch64_no-plugin.tar.gz",
        "fc0dd172ac19de782aadfea04cae08cc3079e7127ca786990184f2f408ee88b5",
    ),
    ("darwin", "x86_64"): (
        f"CLIProxyAPI_{VERSION}_darwin_amd64.tar.gz",
        "e03306c2017953cb7b02324aa458af180da1c8c8615f6c2c762d6dcf81be2137",
    ),
    ("darwin", "arm64"): (
        f"CLIProxyAPI_{VERSION}_darwin_aarch64.tar.gz",
        "ce345e8aca90dc76620fedeffd4eb1b6114d6d407474c52df4eff038ab9c34a6",
    ),
}
_ARCH = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "aarch64": "arm64",
    "arm64": "arm64",
}

# What the install keeps of the asset: the program, and the licence MIT asks to
# travel with it. The READMEs and the example config are not read.
_KEEP = (BINARY, "LICENSE")


class InstallError(Exception):
    pass


class ManageError(Exception):
    """The proxy refused, in its own words, or did not answer."""


def asset_for(system: str | None = None, machine: str | None = None):
    """The pinned asset for this machine, or None where there is no build."""
    s = (system or platform.system()).lower()
    a = _ARCH.get((machine or platform.machine()).lower())
    return ASSETS.get((s, a)) if a else None


def asset_url(name: str) -> str:
    return f"{RELEASES}/v{VERSION}/{name}"


def installed() -> Path | None:
    exe = paths.subscription_bin_dir() / BINARY
    return exe if exe.is_file() and os.access(exe, os.X_OK) else None


def install(fetch=None, on_hop=None, system=None, machine=None) -> Path:
    """Download the pinned build, check it, keep the program and its licence,
    return the program."""
    import hashlib

    from yvsai.core import fetching

    pick = asset_for(system, machine)
    if pick is None:
        raise InstallError(
            f"no build of the subscription proxy for "
            f"{system or platform.system()} {machine or platform.machine()}"
        )
    name, want = pick
    fetch = fetch or (
        lambda url, on_hop: fetching.download(url, on_hop=on_hop)
    )
    blob = fetch(asset_url(name), on_hop)
    got = hashlib.sha256(blob).hexdigest()
    if got != want:
        raise InstallError(
            f"{name}: sha256 {got[:12]}… is not the pinned {want[:12]}…"
        )
    dest = paths.subscription_bin_dir()
    tmp = dest.with_name(dest.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
            for m in tf.getmembers():
                base = m.name.strip("/")
                if base not in _KEEP:
                    continue
                if not m.isfile():
                    raise InstallError(f"{name}: {base!r} is not a plain file")
                src = tf.extractfile(m)
                out = tmp / base
                out.write_bytes(src.read() if src else b"")
                out.chmod(0o755 if base == BINARY else 0o644)
        if not (tmp / BINARY).is_file():
            raise InstallError(f"{name}: holds no {BINARY}")
    except (tarfile.TarError, OSError) as e:
        shutil.rmtree(tmp, ignore_errors=True)
        raise InstallError(f"{name}: {e}") from e
    except InstallError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    return dest / BINARY


def base_url(port: int | None = None) -> str:
    return f"{origin(port)}/v1"


def origin(port: int | None = None) -> str:
    return f"http://127.0.0.1:{PORT if port is None else int(port)}"


def _store(store):
    if store is not None:
        return store
    from yvsai.backend import providers as prov

    return prov.secrets


def keys(store=None) -> tuple[str, str]:
    """The proxy's API key and its management password, made once and kept in
    the keyring."""
    st = _store(store)
    key = st.get(PROVIDER) or ""
    if not key:
        key = _rand.token_urlsafe(32)
        st.set(PROVIDER, key)
    pw = st.get(MANAGE_KEY) or ""
    if not pw:
        pw = _rand.token_urlsafe(32)
        st.set(MANAGE_KEY, pw)
    return key, pw


def config_path() -> Path:
    return paths.subscription_dir() / "config.yaml"


def config_text(api_key: str, port: int | None = None) -> str:
    """The whole config."""
    auth = paths.subscription_dir() / "auth"
    return (
        "# Written by yvsai at every start; edits here do not survive.\n"
        'host: "127.0.0.1"\n'
        f"port: {PORT if port is None else int(port)}\n"
        f"auth-dir: {json.dumps(str(auth))}\n"
        "api-keys:\n"
        f"  - {json.dumps(api_key)}\n"
        "remote-management:\n"
        "  allow-remote: false\n"
        '  secret-key: ""\n'
        "  disable-control-panel: true\n"
        "debug: false\n"
        "logging-to-file: false\n"
        "usage-statistics-enabled: false\n"
    )


def _private_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)
    p.chmod(0o700)


def write_config(api_key: str) -> Path:
    _private_dir(paths.subscription_dir())
    _private_dir(paths.subscription_dir() / "auth")
    dest = config_path()
    tmp = dest.with_name(dest.name + ".tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(config_text(api_key))
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)
    return dest


def launch(store=None, exe: Path | None = None) -> tuple[list[str], dict]:
    """The argument list and the environment the proxy starts with, the config
    written first."""
    key, pw = keys(store)
    write_config(key)
    prog = exe or installed()
    if prog is None:
        raise InstallError("the subscription proxy is not installed")
    env = dict(os.environ)
    env["MANAGEMENT_PASSWORD"] = pw
    return [str(prog), "-config", str(config_path())], env


def _listening(table: str, port: int) -> list[tuple[int, str]]:
    """(uid, socket inode) of every listening socket on `port` in one of the
    kernel's `/proc/net/tcp` tables, whatever address it is bound to: a
    listener on every interface answers 127.0.0.1 as well."""
    out: list[tuple[int, str]] = []
    for line in table.splitlines()[1:]:
        f = line.split()
        if len(f) < 10 or f[3] != "0A":  # 0A is LISTEN
            continue
        try:
            here = int(f[1].rsplit(":", 1)[1], 16)
            uid = int(f[7])
        except (IndexError, ValueError):
            continue
        if here == port:
            out.append((uid, f[9]))
    return out


def _listeners(port: int) -> list[tuple[int, str]] | None:
    """Who listens on `port`, off the kernel; None where it cannot be read here
    (no /proc)."""
    found: list[tuple[int, str]] = []
    read_any = False
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(name, encoding="ascii", errors="replace") as fh:
                found += _listening(fh.read(), port)
            read_any = True
        except OSError:
            continue
    return found if read_any else None


def _pid_of(inode: str) -> int | None:
    """The process of this user's that holds a socket, by its inode."""
    want = f"socket:[{inode}]"
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            for fd in os.listdir(f"/proc/{d}/fd"):
                if os.readlink(f"/proc/{d}/fd/{fd}") == want:
                    return int(d)
        except OSError:
            continue
    return None


def _lsof_holders(text: str) -> list[tuple[int, int]]:
    """(uid, pid) per process off `lsof -F pu` lines: a `p` line opens a
    process and its `u` line follows."""
    out: list[tuple[int, int]] = []
    pid: int | None = None
    for line in text.splitlines():
        try:
            if line.startswith("p"):
                pid = int(line[1:])
            elif line.startswith("u") and pid is not None:
                out.append((int(line[1:]), pid))
                pid = None
        except ValueError:
            pid = None
    return out


def _holders(port: int) -> list[tuple[int, int | None]] | None:
    """(uid, pid) of whatever listens on `port`, asked of the kernel: `/proc`
    where there is one, `lsof` where there is not (a Mac ships it); None where
    neither can answer."""
    found = _listeners(port)
    if found is not None:
        if not found and _answers(port):
            return None
        return [(uid, _pid_of(inode)) for uid, inode in found]
    lsof = shutil.which("lsof")
    if not lsof:
        return None
    import subprocess

    try:
        r = subprocess.run(
            [lsof, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-F", "pu"],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    held = list(_lsof_holders(r.stdout))
    if not held and _answers(port):
        return None
    return held


def _answers(port: int) -> bool:
    """Whether something takes a connection on 127.0.0.1:`port`."""
    import socket

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.0):
            return True
    except OSError:
        return False


def _cmdline_of(pid: int | None) -> list[str]:
    """The argument list a process was started with; [] where it cannot be
    read."""
    if not pid:
        return []
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            raw = fh.read()
        return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
    except OSError:
        pass
    import subprocess

    try:
        r = subprocess.run(
            ["ps", "-o", "args=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return r.stdout.split()


def _exe_of(pid: int | None) -> str:
    """The program a process runs, resolved; "" where it cannot be read."""
    if not pid:
        return ""
    link = f"/proc/{pid}/exe"
    if os.path.exists(f"/proc/{pid}"):
        try:
            return os.path.realpath(os.readlink(link))
        except OSError:
            return ""
    import subprocess

    try:
        r = subprocess.run(
            ["ps", "-o", "comm=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    name = r.stdout.strip()
    return os.path.realpath(name) if name.startswith("/") else ""


def check_holder(port: int | None = None) -> str:
    """Why whatever listens on the subscription's port is not to be trusted
    with its keys, or ""."""
    port = PORT if port is None else int(port)
    found = _holders(port)
    if found is None:
        return (
            f"cannot tell what holds port {port} on this system, so the "
            f"subscription will not send its keys there"
        )
    me = os.getuid()
    exe = installed()
    for uid, pid in found:
        if uid != me:
            return (
                f"port {port} is held by another user (uid {uid}) — the "
                f"subscription will not send its keys there"
            )
        ran = _exe_of(pid)
        argv = _cmdline_of(pid)
        if (
            exe is None
            or not ran
            or ran != os.path.realpath(exe)
            or argv[1:] != ["-config", str(config_path())]
        ):
            what = f"{ran} (pid {pid})" if ran else "a program"
            return (
                f"port {port} is held by {what}, not the subscription — "
                f"end it or free the port, and the subscription starts there"
            )
    return ""


def ensure(store=None):
    """A `subscription.State`."""
    from yvsai.core import subscription as S

    if installed() is None:
        return S.State(
            error="the subscription is not set up — /subscription install"
        )
    why = check_holder()
    if why:
        return S.State(error=why)
    argv, env = launch(store)
    st = S.ensure(base_url(), argv, env=env)
    if st.running:
        why = check_holder()
        if why:
            if st.ours:
                S.stop()
            return S.State(error=why)
    return st


def is_managed(p) -> bool:
    return str(getattr(p, "base_url", "") or "").rstrip("/") == base_url()


def register(registry=None, store=None):
    """Add the `subscription` provider this proxy serves, its key the proxy's
    own."""
    from yvsai.backend import providers as prov

    reg = registry if registry is not None else prov.providers
    keys(store)
    p = reg.add(PROVIDER, base_url())
    p.kind = "subscription"
    p.subscription_url = base_url()
    reg.save()
    return p


@dataclass(frozen=True)
class Account:
    word: str  # what the user types
    endpoint: str  # the proxy's `<endpoint>-auth-url`
    label: str
    kind: str  # what its accounts are filed under
    maker: str  # whose client the proxy signs in as, for the card
    aliases: tuple[str, ...] = ()


# Every account the pinned build signs in, read off its routes and its
# `NormalizeOAuthProvider` (v8.1.8). Shown to the user, never sent to a model.
ACCOUNTS: tuple[Account, ...] = (
    Account(
        "claude", "anthropic", "Claude", "claude", "Anthropic", ("anthropic",)
    ),
    Account(
        "chatgpt", "codex", "ChatGPT", "codex", "OpenAI", ("codex", "openai")
    ),
    Account(
        "google",
        "antigravity",
        "Google (Antigravity)",
        "antigravity",
        "Google",
        ("antigravity", "gemini"),
    ),
    Account("grok", "xai", "Grok", "xai", "xAI", ("xai",)),
    Account("kimi", "kimi", "Kimi", "kimi", "Moonshot AI"),
    Account("devin", "devin", "Devin", "devin", "Cognition", ("cognition",)),
    Account("meta", "meta", "Meta", "meta", "Meta", ("muse",)),
)
SIZE_MB = 21


def sign_in_words(acct: Account, download: bool) -> str:
    """The card put before a sign-in, the user's to answer: what is downloaded
    first when nothing is, and whose account is at stake."""
    first = (
        f"This first downloads the program that serves a subscription — "
        f"CLIProxyAPI {VERSION}, MIT licensed, about {SIZE_MB} MB, from "
        f"GitHub. "
        if download
        else ""
    )
    return (
        f"Sign in to {acct.label}? {first}Your {acct.label} plan is signed "
        f"in through a client {acct.maker} did not make, and {acct.maker} "
        f"may refuse it or act on the account."
    )


def account(word: str) -> Account | None:
    w = str(word or "").strip().lower()
    for a in ACCOUNTS:
        if w == a.word or w in a.aliases:
            return a
    return None


class Manager:
    """The proxy's management API, as the user's own door to it."""

    def __init__(self, origin_url: str, password: str, timeout: float = 10):
        self.origin = origin_url.rstrip("/")
        self.password = password
        self.timeout = timeout

    def _call(self, method: str, path: str, body=None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            f"{self.origin}/v0/management/{path}", data=data, method=method
        )
        req.add_header("X-Management-Key", self.password)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                out = json.load(r)
        except urllib.error.HTTPError as e:
            try:
                said = json.load(e).get("error") or ""
            except Exception:  # noqa: BLE001
                said = ""
            raise ManageError(said or f"HTTP {e.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise ManageError(
                f"the subscription proxy is not answering ({e})"
            ) from None
        return out if isinstance(out, dict) else {}

    def auth_url(self, acct: Account, webui: bool = True) -> dict:
        got = self._call(
            "GET",
            f"{acct.endpoint}-auth-url" + ("?is_webui=true" if webui else ""),
        )
        if not got.get("url") or not got.get("state"):
            raise ManageError(got.get("error") or "no sign-in link came back")
        return got

    def status(self, state: str) -> str:
        """`ok`, or `wait`; a failed sign-in raises with its reason."""
        got = self._call(
            "GET",
            "get-auth-status?" + urllib.parse.urlencode({"state": state}),
        )
        st = str(got.get("status") or "")
        if st == "error":
            raise ManageError(got.get("error") or "the sign-in failed")
        return st

    def callback(self, acct: Account, redirect_url: str) -> None:
        self._call(
            "POST",
            "oauth-callback",
            {"provider": acct.endpoint, "redirect_url": redirect_url},
        )

    def accounts(self) -> list[dict]:
        files = self._call("GET", "auth-files").get("files") or []
        return [f for f in files if isinstance(f, dict)]

    def delete(self, name: str) -> None:
        self._call(
            "DELETE", "auth-files?" + urllib.parse.urlencode({"name": name})
        )

    def api_call(
        self, index: str, method: str, url: str, header: dict
    ) -> tuple[int, dict, str]:
        """A request the proxy makes as one of its accounts, and the vendor's
        answer: its status, headers and body."""
        got = self._call(
            "POST",
            "api-call",
            {
                "auth_index": index,
                "method": method,
                "url": url,
                "header": dict(header),
            },
        )
        raw = got.get("header")
        headers = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, list) and v:
                    headers[str(k)] = str(v[-1])
                elif isinstance(v, str):
                    headers[str(k)] = v
        try:
            code = int(got.get("status_code") or 0)
        except (TypeError, ValueError):
            code = 0
        return code, headers, str(got.get("body") or "")


def manager(store=None) -> Manager:
    return Manager(origin(), keys(store)[1])


@dataclass
class Result:
    ok: bool
    message: str
    who: str = ""  # the account signed in, where the proxy names one


def _who(m: Manager, acct: Account) -> str:
    try:
        mine = [a for a in m.accounts() if a.get("provider") == acct.kind]
    except ManageError:
        return ""
    return str(
        (mine[-1].get("email") or mine[-1].get("label")) if mine else ""
    )


def login(
    m: Manager,
    acct: Account,
    open_browser,
    paste=None,
    say=None,
    poll: float = 1.0,
    wait: float = 300.0,
) -> Result:
    """Sign one account in: the link, the browser, the paste, the wait."""
    try:
        got = m.auth_url(acct)
    except ManageError as e:
        return Result(False, f"not signed in — {e}")
    state, link = str(got["state"]), str(got["url"])
    device = got.get("flow") == "device"
    if device and say is not None:
        say(f"enter the code {got.get('user_code', '')} on the page it opens")
    done = threading.Event()
    seen: dict[str, str] = {}

    def watch():
        end = time.monotonic() + wait
        while not done.is_set() and time.monotonic() < end:
            try:
                if m.status(state) == "ok":
                    seen["ok"] = "1"
                    break
            except ManageError as e:
                seen["error"] = str(e)
                break
            time.sleep(poll)
        done.set()

    th = threading.Thread(target=watch, daemon=True)
    th.start()
    open_browser(link)
    if paste is not None and not device:
        value = paste(
            f"paste the address your browser ended on, for {acct.label}> ",
            done,
        )
        if value is None and not done.is_set():
            done.set()
            th.join(poll * 4 + 1)
            if not seen.get("ok"):
                return Result(False, f"not signed in to {acct.label}")
        elif value and not seen.get("ok"):
            try:
                m.callback(acct, str(value).strip())
            except ManageError as e:
                done.set()
                return Result(False, f"not signed in to {acct.label} — {e}")
    th.join(wait + 1)
    if seen.get("ok"):
        who = _who(m, acct)
        return Result(
            True,
            f"signed in to {acct.label}" + (f" as {who}" if who else ""),
            who,
        )
    why = seen.get("error") or "nothing came back"
    return Result(False, f"not signed in to {acct.label} — {why}")
