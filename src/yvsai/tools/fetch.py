"""Read a web page, as markdown."""

from __future__ import annotations

import urllib.error
from urllib.parse import urlsplit

from yvsai.core import fetching, readable
from yvsai.tools.permissions import (
    BY_PLAN_READ,
    DENIAL_MESSAGE,
    approvals,
    approved,
    refusal_message,
)
from yvsai.tools.registry import Tool


def _anywhere(host, port, *a, **k):
    """A resolver that answers every name, so `check_url` judges the SHAPE of a
    URL and looks nothing up."""
    return [(2, 1, 6, "", ("192.0.2.1", 0))]


# A page head must score this against the turn's question to be named.
PAGE_FLOOR = 0.30


class Fetch(Tool):
    display = "Fetch"
    name = "fetch"
    dangerous = True

    description = (
        "Read a web page back as markdown, with navigation, cookie banners "
        "and footers removed. Use it when you need what a page says rather "
        "than what a search result claims it says.\n"
        "Handles HTML, text, JSON, XML and PDF; binary content is refused. "
        "40,000 characters a page: a longer page says how many it has, "
        "and `page` fetches the next one. Use that rather than hunting "
        "for a more specific URL — on an RFC or one long article there "
        "is no such URL, and the rest has already been read.\n"
        "A page that comes back as a script shell or a sign-in form is "
        "marked, and the result names a browser tool if one is "
        "configured — the route for anything that renders in a browser."
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "the full URL, including http:// or https://",
            },
            "page": {
                "type": "integer",
                "description": (
                    "which page of a long page, from 1. The footer of "
                    "each says how many there are and which comes next."
                ),
            },
        },
        "required": ["url"],
    }

    # Set by the REPL so the tool can ask. None in headless use, where
    # anything needing approval is refused rather than silently fetched.
    approval_hook = None
    # Set by the session when the embedder is on: `heads -> [(index,
    # score)]` best first, against the turn's question.
    rank_heads = None

    def header(self, args: dict) -> str:
        url = str(args.get("url", ""))
        try:
            n = int(args.get("page") or 1)
        except (TypeError, ValueError):
            n = 1
        return f"{url}  p{n}" if n > 1 else url

    def row(self, args: dict) -> str:
        """The header's address, with the page in words: `p2` beside an address
        read as part of it."""
        url = str(args.get("url", ""))
        try:
            n = int(args.get("page") or 1)
        except (TypeError, ValueError):
            n = 1
        return f"{url} · page {n}" if n > 1 else url

    def permit_probe(self, args: dict) -> tuple[str, bool]:
        """How this fetch WOULD be permitted, for the result's stamp."""
        url = args.get("url", "")
        if not url:
            return "", False
        url = fetching.rewrite(url)
        if fetching.check_url(url, resolve=_anywhere).verdict == "refuse":
            return "", False
        host = urlsplit(url).hostname or url
        route = approvals.permit_reason("fetch", host)
        if route is not None:
            return route, False
        v = fetching.check_url(url)
        if v.verdict == "refuse":
            return "", False
        if not v.reason and approvals.plan_reads_freely("fetch_public"):
            return BY_PLAN_READ, False
        return "", self.approval_hook is not None

    def run(self, url: str = "", page: int = 1, **kw) -> str:
        if not url:
            return "error: url is required"
        asked = url
        url = fetching.rewrite(url)
        self._last_choice = "deny"

        def allow(hop: str) -> bool:
            v = fetching.check_url(hop)
            if v.verdict == "refuse":
                raise _Refused(v.reason)
            # Keyed on the host: approving a site should not re-ask
            # for every page on it, and "always" for one article
            # URL would be a near-useless permission.
            host = urlsplit(hop).hostname or hop
            if approvals.check_tool("fetch", host):
                return True
            # Plan mode reads freely, and fetch decides that for
            # itself because only here is the resolved address
            # known.
            if not v.reason and approvals.plan_reads_freely("fetch_public"):
                return True
            if self.approval_hook is None:
                raise _Refused(
                    f"fetching {hop} needs the user's approval and there is "
                    f"no interactive session to ask."
                )
            what = f"fetch {hop}" + (f" — {v.reason}" if v.reason else "")
            choice = self.approval_hook(hop, what)
            if not approved(choice):
                self._last_choice = choice
                return False
            approvals.record_tool("fetch", host, choice)
            return True

        try:
            body, ctype, final, status = fetching.fetch(url, on_hop=allow)
        except _Refused as e:
            return f"BLOCKED: {e}"
        except PermissionError:
            return refusal_message(getattr(self, "_last_choice", "deny"))
        except urllib.error.HTTPError as e:
            # Caught before the catch-all so the code survives.
            self._note(asked, int(e.code), 0)
            return f"error fetching {url}: HTTP {e.code} {e.reason}"
        except Exception as e:  # noqa: BLE001
            # Named where the shape is known.
            return f"error fetching {url}: {fetching.explain(e)}"

        out = readable.body_to_markdown(body, ctype, final, page)
        head = f"# {out.title}\n\n" if out.title else ""
        moved = f"\n\n(redirected to {final})" if final != url else ""
        rawed = f"\n\n(read as the raw file: {url})" if url != asked else ""
        text = f"{head}{out.markdown}{moved}{rawed}{self._also(out, page)}"
        self._note(asked, status, len(text))
        return text

    def _also(self, out, page) -> str:
        """The navigation line: which OTHER pages bear on the question."""
        hook = type(self).__dict__.get("rank_heads") or self.rank_heads
        if isinstance(hook, staticmethod):
            hook = hook.__func__
        heads = getattr(out, "heads", None)
        if hook is None or not heads or out.pages <= readable.NAV_PAGES:
            return ""
        try:
            n = int(page or 1)
        except (TypeError, ValueError):
            n = 1
        try:
            ranked = list(hook(list(heads)))
        except Exception:  # noqa: BLE001
            return ""
        picks = []
        for idx, score in ranked:
            if float(score) < PAGE_FLOOR:
                continue
            pno = int(idx) + 1
            if pno == n or pno < 1 or pno > out.pages:
                continue
            picks.append(pno)
            if len(picks) == 2:
                break
        if not picks:
            return ""
        picks.sort()
        if len(picks) == 1:
            return f"\n\n(the question also matches page {picks[0]})"
        return (
            f"\n\n(the question also matches pages {picks[0]} and {picks[1]})"
        )

    _seen: dict[str, tuple[int, int]] = {}

    def _note(self, url: str, status: int, size: int) -> None:
        if len(Fetch._seen) > 16:
            Fetch._seen.clear()
        Fetch._seen[str(url)] = (status, size)

    def view(self, args: dict, result: str) -> dict | None:
        """The code, and what it cost."""
        text = str(result)
        if text.startswith(("BLOCKED", DENIAL_MESSAGE[:20])):
            # A refusal is not a status, and dressing it as one
            # would put a number on a request that never left the
            # process.
            return None
        got = Fetch._seen.get(str(args.get("url", "")))
        if not got:
            return None
        status, size = got
        from yvsai.ui.render import human_bytes

        summary = (
            f"{status}" if not size else f"{status} · {human_bytes(size)}"
        )
        return {
            "kind": "text",
            "summary": summary,
            "short": str(status),
            "items": [ln for ln in text.splitlines() if ln.strip()],
        }

    def summarize(self, result: str) -> str:
        """The transcript gets the shape, not the whole page."""
        lines = result.splitlines()
        if len(result) <= 600:
            return result
        return "\n".join(lines[:8]) + f"\n… {len(result):,} characters"


class _Refused(Exception):
    pass


FETCH_TOOLS = [Fetch()]
