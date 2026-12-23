"""Where a URL fetch is allowed to go, and how it gets there."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import threading
from dataclasses import dataclass
from pathlib import Path
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

from yvsai.core import sockets

# A response larger than this is a download, not a document. Enforced while
# reading rather than by Content-Length, which a server is free to lie about.
MAX_BYTES = 8_000_000
MAX_REDIRECTS = 5
TIMEOUT_S = 30
# The whole fetch, wall clock, hops and body together.
DEADLINE_S = 60

ALLOWED_SCHEMES = ("http", "https")

# Identify as a browser, and carry nothing that says who is running it.
_BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
)


def headers() -> dict[str, str]:
    """What a browser sends when a user opens a page in a tab."""
    import os

    return {
        "User-Agent": os.environ.get("YVSAI_USER_AGENT") or _BROWSER_UA,
        # Firefox's own two, to the letter: an inconsistent header set
        # is the cheapest bot tell there is
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/png,image/svg+xml,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
        # gzip and deflate only.
        "Accept-Encoding": "gzip, deflate",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    }


def decode_body(body: bytes, encoding: str) -> bytes:
    """Undo `Content-Encoding`. urllib does not do this for you."""
    enc = (encoding or "").strip().lower()
    if not enc or enc == "identity":
        return body
    try:
        if enc == "gzip":
            import gzip

            return gzip.decompress(body)
        if enc == "deflate":
            import zlib

            try:
                return zlib.decompress(body)
            except zlib.error:
                # A bare deflate stream with no zlib header.
                # Some servers send these; -15 is the window
                # that reads them.
                return zlib.decompress(body, -15)
    except Exception:  # noqa: BLE001
        return body
    return body


# The most a JSON door's answer may expand to.
JSON_EXPANDED = 16 * 1024 * 1024


def _inflate_capped(body: bytes, encoding: str, cap: int, what: str) -> bytes:
    """`body` with its `Content-Encoding` undone, never past `cap` bytes."""
    import zlib

    enc = (encoding or "").strip().lower()
    if enc == "gzip":
        tries = (16 + zlib.MAX_WBITS,)
    elif enc == "deflate":
        tries = (zlib.MAX_WBITS, -zlib.MAX_WBITS)
    else:
        return body
    for wbits in tries:
        try:
            return _inflate_members(body, wbits, cap, what)
        except zlib.error:
            continue
    raise OSError(f"{what}: a broken {enc} answer")


def _inflate_members(body: bytes, wbits: int, cap: int, what: str) -> bytes:
    import zlib

    out = bytearray()
    data = body
    while True:
        d = zlib.decompressobj(wbits)
        # Never 0, which zlib reads as no limit: past the cap has
        # raised.
        out += d.decompress(data, cap + 1 - len(out))
        if len(out) > cap or d.unconsumed_tail:
            raise OSError(f"{what}: the answer expands past {cap} bytes")
        if not d.eof:
            raise OSError(f"{what}: the compressed answer stops short")
        data = d.unused_data
        # Only gzip runs to a second member; bytes after a deflate
        # stream are not one.
        if not data or wbits < 16:
            return bytes(out)


def explain(exc: Exception) -> str:
    import socket
    import ssl
    import urllib.error

    inner = getattr(exc, "reason", None)
    e = inner if isinstance(inner, BaseException) else exc

    # `socket.timeout` has been an alias of `TimeoutError` since 3.10, so
    # one check covers both spellings and ruff flags naming the alias.
    if isinstance(e, TimeoutError) or isinstance(exc, TimeoutError):
        return (
            "the server did not answer in time. It may be slow rather "
            "than down — try once more, or use a different source."
        )
    if isinstance(e, socket.gaierror):
        return (
            "that host could not be looked up. Check the spelling of the "
            "domain; if it is right, the name does not resolve from here."
        )
    if isinstance(e, ssl.SSLError):
        return (
            "the TLS handshake failed. The site may require a client "
            "this program cannot imitate, or its certificate is bad."
        )
    if isinstance(e, ConnectionResetError):
        return (
            "the server closed the connection without answering. That is "
            "usually a block rather than a fault — try the site's own API "
            "or feed, or a different source."
        )
    if isinstance(e, ConnectionRefusedError):
        return "nothing is listening there."
    if isinstance(e, urllib.error.URLError):
        return str(e.reason)[:300]
    return str(e)[:300]


@dataclass
class Verdict:
    verdict: str  # "refuse" | "ask"
    reason: str = ""
    address: str = ""

    @property
    def approvable(self) -> bool:
        return self.verdict == "ask"


def _describe(ip: ipaddress._BaseAddress) -> str:
    """Why this address is worth naming in an approval prompt."""
    if ip.is_loopback:
        return "loopback address — this machine"
    if ip.is_link_local:
        return "link-local address — cloud metadata lives here"
    if ip.is_private:
        return "private address — inside your network"
    if ip.is_reserved or ip.is_multicast:
        return "reserved address"
    return ""


# How long the host lookup in `check_url` may take.
RESOLVE_S = 10.0


def _resolve_within(host, port, *args, **kwargs):
    """`socket.getaddrinfo` with a wall: on a daemon thread, joined for
    `RESOLVE_S`, and abandoned with a `gaierror` past it."""
    box: dict = {}

    def go() -> None:
        try:
            box["ok"] = socket.getaddrinfo(host, port, *args, **kwargs)
        except Exception as e:  # noqa: BLE001
            box["err"] = e

    t = threading.Thread(target=go, name="resolve", daemon=True)
    t.start()
    t.join(RESOLVE_S)
    if "ok" in box:
        return box["ok"]
    if "err" in box:
        raise box["err"]
    raise socket.gaierror(f"did not resolve within {RESOLVE_S:g}s")


def check_url(url: str, resolve=None) -> Verdict:
    """What to do about this URL."""
    resolve = resolve or _resolve_within
    try:
        parts = urlsplit((url or "").strip())
    except ValueError as e:
        return Verdict("refuse", f"unreadable URL: {e}")

    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        got = parts.scheme.lower() or "no scheme"
        return Verdict(
            "refuse",
            f"{got} is not fetchable — this tool reads http and https only",
        )
    if not parts.hostname:
        return Verdict("refuse", "no host in the URL")

    try:
        infos = resolve(parts.hostname, None)
    except (socket.gaierror, UnicodeError, OSError) as e:
        return Verdict("refuse", f"cannot resolve {parts.hostname}: {e}")
    if not infos:
        return Verdict("refuse", f"cannot resolve {parts.hostname}")

    # Every answer, not the first: a name that resolves to both a public
    # and a private address is still a way inside.
    worst = ""
    address = ""
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if note := _describe(ip):
            worst, address = note, addr
            break
        address = address or addr
    return Verdict("ask", worst, address)


_GITHUB_BLOB = re.compile(
    r"^https?://(?:www\.)?github\.com/([^/]+)/([^/]+)/blob/(.+)$"
)


def rewrite(url: str) -> str:
    """An address better fetched somewhere else, or the address unchanged."""
    m = _GITHUB_BLOB.match(str(url or ""))
    if not m:
        return url
    owner, repo, rest = m.groups()
    return f"https://raw.githubusercontent.com/{owner}/{repo}/{rest}"


def _encode_part(s: str) -> str:
    """One URL component in the ASCII a request line can carry."""
    if all(33 <= ord(c) <= 126 for c in s):
        return s
    from urllib.parse import quote

    return "".join(c if 33 <= ord(c) <= 126 else quote(c, safe="") for c in s)


def _wire_host(host: str) -> str:
    """A hostname as DNS and the `Host` header take it."""
    if host.isascii():
        return host
    try:
        return host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        return host


def wire_url(url: str) -> str:
    """The same address, in the form a request line can carry."""
    from urllib.parse import urlunsplit

    text = str(url or "")
    if text.isascii() and " " not in text:
        return text
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    netloc = parts.netloc
    if not netloc.isascii():
        userinfo, _, hostport = netloc.rpartition("@")
        host = parts.hostname or hostport
        port = f":{parts.port}" if parts.port else ""
        lead = f"{_encode_part(userinfo)}@" if userinfo else ""
        netloc = f"{lead}{_wire_host(host)}{port}"
    return urlunsplit(
        (
            parts.scheme,
            netloc,
            _encode_part(parts.path),
            _encode_part(parts.query),
            _encode_part(parts.fragment),
        )
    )


def header_text(value: str) -> str:
    """A header field as the server meant it, not as http.client read it."""
    try:
        return value.encode("latin-1").decode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return value


class TooLarge(OSError):
    """A download went past the `max_bytes` its caller set."""


class Stopped(OSError):
    """Esc landed on this fetch."""


# Everything a stop would have to reach: the connections and the responses of
# the fetches in flight.
_live_lock = threading.Lock()
_live: set = set()
_aborted = False


def live() -> tuple:
    """What a stop would reach right now."""
    with _live_lock:
        return tuple(_live)


def stopped() -> bool:
    """Has the key been pressed since the last turn started?"""
    return _aborted


@contextlib.contextmanager
def watching(obj):
    """Register `obj` for the stop key for as long as it is being read."""
    _publish(obj)
    try:
        yield obj
    finally:
        _retire(obj)


def _publish(obj) -> None:
    with _live_lock:
        _live.add(obj)


def _retire(obj) -> None:
    with _live_lock:
        _live.discard(obj)


def abort_live() -> None:
    """Stop every fetch in flight, from another thread."""
    global _aborted
    _aborted = True
    with _live_lock:
        objs = tuple(_live)
        _live.clear()
    for obj in objs:
        sockets.wake(obj)


def resume() -> None:
    """A new turn."""
    global _aborted
    _aborted = False


def fetch(
    url: str,
    on_hop=None,
    timeout: int = TIMEOUT_S,
    deadline: float | None = None,
) -> tuple[bytes, str, str, int]:
    """Follow the URL and return (body, content_type, final_url, status)."""
    import time as _time

    limit = DEADLINE_S if deadline is None else float(deadline)
    ends = _time.monotonic() + limit
    r, seen = _open(url, on_hop, timeout, ends, limit)
    _publish(r)
    try:
        with r:
            ctype = r.headers.get("Content-Type", "")
            enc = r.headers.get("Content-Encoding", "")
            body = bytearray()
            while len(body) <= MAX_BYTES:
                if _aborted:
                    raise Stopped(f"{seen}: stopped")
                if _time.monotonic() >= ends:
                    raise TimeoutError(
                        f"{seen}: not finished after {limit:g}s"
                    )
                chunk = r.read1(min(65536, MAX_BYTES + 1 - len(body)))
                if not chunk:
                    if _aborted:
                        raise Stopped(f"{seen}: stopped")
                    break
                body += chunk
            body = bytes(body)
            # The cap is on the WIRE, before decompression, and
            # that is the side it belongs on
            body = decode_body(body[:MAX_BYTES], enc)
            return body, ctype, seen, int(r.status)
    finally:
        # However this ended.
        _retire(r)


# The most a download() may be. A page over MAX_BYTES is not a page and is cut.
DOWNLOAD_MAX = 512 * 1024 * 1024


def download(
    url: str,
    on_hop=None,
    timeout: int = TIMEOUT_S,
    max_bytes: int = DOWNLOAD_MAX,
    extra_headers=None,
) -> bytes:
    """Follow the URL and return the whole body."""
    r, _seen = _open(url, on_hop, timeout, extra_headers=extra_headers)
    _publish(r)
    out = bytearray()
    try:
        with r:
            while True:
                # The stop key, on the same terms as `fetch()`
                if _aborted:
                    raise Stopped(f"{url}: stopped")
                chunk = r.read(1 << 20)
                if not chunk:
                    if _aborted:
                        raise Stopped(f"{url}: stopped")
                    break
                out += chunk
                if len(out) > max_bytes:
                    raise TooLarge(f"{url}: larger than {max_bytes} bytes")
    finally:
        _retire(r)
    return bytes(out)


def download_to_file(
    url: str,
    dest: Path,
    *,
    sha256: str,
    max_bytes: int,
    on_hop=None,
    timeout: int = TIMEOUT_S,
    extra_headers=None,
    on_progress=None,
) -> int:
    """Stream a verified download to disk, then atomically publish it."""
    part = dest.with_name(dest.name + ".part")
    part.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    digest = hashlib.sha256()
    try:
        r, _seen = _open(url, on_hop, timeout, extra_headers=extra_headers)
        _publish(r)
        try:
            with r, open(part, "wb") as out:
                while True:
                    if _aborted:
                        raise Stopped(f"{url}: stopped")
                    chunk = r.read(1 << 20)
                    if not chunk:
                        if _aborted:
                            raise Stopped(f"{url}: stopped")
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise TooLarge(f"{url}: larger than {max_bytes} bytes")
                    digest.update(chunk)
                    out.write(chunk)
                    if on_progress is not None:
                        on_progress(total)
                out.flush()
                os.fsync(out.fileno())
        finally:
            _retire(r)
        got = digest.hexdigest()
        if got != sha256:
            raise OSError(f"{url}: sha256 {got} is not {sha256}")
        part.replace(dest)
        return total
    finally:
        try:
            part.unlink()
        except FileNotFoundError:
            pass


def post_json(url: str, body: dict, timeout: float = DEADLINE_S) -> dict:
    """POST `body` as JSON and return the JSON object that comes back."""
    refused = _json_refusal(url)
    if refused:
        raise PermissionError(f"{url}: {refused}")
    return _post_json(url, body, timeout)


def get_json(url: str, timeout: float = DEADLINE_S) -> dict:
    """GET `url` and return the JSON object that comes back: `post_json` with
    no body, behind the same gate and with the same refusals."""
    refused = _json_refusal(url)
    if refused:
        raise PermissionError(f"{url}: {refused}")
    return _get_json(url, timeout)


def _json_refusal(url: str, resolve=None) -> str:
    """Why `post_json` or `get_json` will not ask `url`, or "" where they will."""
    try:
        scheme = urlsplit(str(url or "").strip()).scheme.lower()
    except ValueError as e:
        return f"unreadable URL: {e}"
    if scheme != "https":
        return f"{scheme or 'no scheme'} is not sent to: https only"
    v = check_url(url, resolve)
    if v.verdict != "ask":
        return v.reason or "refused"
    # A loopback, private, link-local or reserved answer carries the reason
    # a fetch would put to a prompt, and there is nobody to put it to
    return v.reason


def _post_json(url: str, body: dict, timeout: float) -> dict:
    """The transport behind `post_json`'s gate, which it does not ask."""
    return _json_call(url, body, timeout)


def _get_json(url: str, timeout: float) -> dict:
    """The transport behind `get_json`'s gate, which it does not ask."""
    return _json_call(url, None, timeout)


def _json_call(url: str, body: dict | None, timeout: float) -> dict:
    """A POST of `body`, or a GET where it is None."""
    try:
        return _json_raw(url, body, timeout)
    except http.client.HTTPException as e:
        raise OSError(f"{url}: a broken answer ({type(e).__name__})") from None


def _json_raw(url: str, body: dict | None, timeout: float) -> dict:
    import time as _time

    limit = float(timeout)
    ends = _time.monotonic() + limit
    late = f"{url}: not finished after {limit:g}s"
    sent = {
        "User-Agent": headers()["User-Agent"],
        "Accept": "application/json",
        "Accept-Encoding": "gzip, deflate",
    }
    if body is not None:
        sent["Content-Type"] = "application/json"
    req = urllib.request.Request(
        wire_url(url),
        data=None if body is None else json.dumps(body).encode("utf-8"),
        method="GET" if body is None else "POST",
        headers=sent,
    )
    unwatched = sockets.opener(_NoRedirect, on_conn=lambda conn: None)
    try:
        r = _open_within(
            unwatched, req, min(float(TIMEOUT_S), limit), limit, late
        )
    except urllib.error.HTTPError as e:
        e.close()
        if 300 <= e.code < 400:
            where = header_text(e.headers.get("Location") or "")
            raise OSError(
                f"{url}: HTTP {e.code} redirect to {where or 'nowhere'}, "
                "not followed"
            ) from None
        raise OSError(f"{url}: HTTP {e.code}") from None
    with r:
        if not 200 <= int(r.status) < 300:
            raise OSError(f"{url}: HTTP {r.status}")
        enc = r.headers.get("Content-Encoding", "")
        got = bytearray()
        while True:
            if _time.monotonic() >= ends:
                raise TimeoutError(late)
            chunk = r.read1(65536)
            if not chunk:
                break
            got += chunk
            if len(got) > MAX_BYTES:
                raise OSError(f"{url}: larger than {MAX_BYTES} bytes")
    text = _inflate_capped(bytes(got), enc, JSON_EXPANDED, url)
    try:
        out = json.loads(text)
    except ValueError as e:
        raise OSError(f"{url}: the answer is not JSON ({e})") from None
    if not isinstance(out, dict):
        raise OSError(f"{url}: the answer is not a JSON object")
    return out


def _open_within(opener, req, wait: float, left: float | None, what: str):
    """`opener.open`, given up on at `left` seconds."""
    if left is None:
        return opener.open(req, timeout=wait)

    box: dict = {}
    lock = threading.Lock()

    def go() -> None:
        try:
            r = opener.open(req, timeout=wait)
        except BaseException as e:  # noqa: BLE001
            box["e"] = e
            return
        with lock:
            if box.get("abandoned"):
                r.close()
            else:
                box["r"] = r

    t = threading.Thread(target=go, name="fetch-open", daemon=True)
    t.start()
    t.join(max(0.0, left))
    with lock:
        if t.is_alive():
            box["abandoned"] = True
            raise TimeoutError(what)
    if "e" in box:
        raise box["e"]
    return box["r"]


def _open(
    url: str,
    on_hop,
    timeout: int,
    ends: float | None = None,
    limit: float | None = None,
    extra_headers=None,
):
    """The response for `url` after every redirect has been asked about."""
    import time as _time

    seen = url
    for _hop in range(MAX_REDIRECTS + 1):
        if on_hop is not None and not on_hop(seen):
            raise PermissionError(seen)
        wait = float(timeout)
        left = None
        late = (
            f"{seen}: not finished after {limit:g}s"
            if limit is not None
            else f"{seen}: not finished in time"
        )
        if ends is not None:
            left = ends - _time.monotonic()
            if left <= 0:
                raise TimeoutError(late)
            wait = min(wait, left)
        hop_headers = headers()
        if extra_headers is not None:
            hop_headers.update(extra_headers(seen))
        req = urllib.request.Request(wire_url(seen), headers=hop_headers)
        opener = _opener()
        try:
            return _open_within(opener, req, wait, left, late), seen
        except urllib.error.HTTPError as e:
            # Declining to follow a redirect makes urllib raise
            # rather than return, and the exception *is* the
            # response
            if e.code not in (301, 302, 303, 307, 308):
                raise
            loc = e.headers.get("Location")
            if not loc:
                raise OSError(f"redirect with no Location from {seen}") from e
            seen = urljoin(seen, header_text(loc))
            continue
    raise OSError(f"more than {MAX_REDIRECTS} redirects, starting at {url}")


def opener(*handlers):
    """This program's http opener: every connection it makes registered for the
    stop key, and retired the moment it stops holding the socket."""

    def on_conn(conn):
        _publish(conn)
        real = conn.getresponse

        def getresponse():
            try:
                return real()
            finally:
                _retire(conn)

        conn.getresponse = getresponse

    return sockets.opener(*handlers, on_conn=on_conn)


def _opener():
    """The fetch tool's own: `opener()` plus `_NoRedirect`, because every hop
    gets checked here and the `HTTPError` it raises is what `_open` reads the
    Location off."""
    return opener(_NoRedirect)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Hand redirects back rather than following them."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
