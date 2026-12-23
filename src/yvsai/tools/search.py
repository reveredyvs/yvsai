"""The gate and the schema for web search."""

from __future__ import annotations

import re
import urllib.parse

from yvsai.core import searching
from yvsai.tools import rows
from yvsai.tools.permissions import approvals, approved, refusal_message
from yvsai.tools.registry import Tool


class WebSearch(Tool):
    display = "Web"
    name = "web_search"
    dangerous = True
    description = (
        "Search the web and get back titles, links and snippets. Use it "
        "when you need something current, or a page whose address you do "
        "not know — then fetch the ones worth reading in full.\n"
        "The snippets often answer the question on their own; read them "
        "before fetching anything.\n"
        "Ten results by default; with memory by meaning on, thirty are "
        "read and the fifteen that best fit the question are shown, "
        "near-duplicates folded. Asking for a count walks another page "
        "per ten, which is another round trip, so raise it only when the "
        "list was genuinely not enough."
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "What to search for — keywords beat a sentence, and "
                    "an exact error message in quotes beats a paraphrase."
                ),
            },
            "count": {
                "type": "integer",
                "description": (
                    f"How many results, {searching.PER_PAGE} by default and "
                    f"{searching.MAX_RESULTS} at most. Each further "
                    f"{searching.PER_PAGE} is another request."
                ),
            },
        },
        "required": ["query"],
    }

    approval_hook = None

    def header(self, args: dict) -> str:
        return str(args.get("query", ""))[:70]

    def row(self, args: dict) -> str:
        """The query in quotes, cut on a word: the header cuts it at seventy
        characters wherever that falls, mid-word as often as not."""
        return f'"{rows.words(args.get("query"), 70)}"'

    # `searching.render`'s numbered title line.
    _TITLE = re.compile(r"^(\d+)\. (.*)$")

    def view(self, args: dict, result: str) -> dict | None:
        """How many came back, and each as its title and site."""
        text = str(result or "")
        if text.startswith("error") or text.startswith("BLOCKED"):
            return None
        if text.startswith("nothing came back for "):
            return {"kind": "text", "summary": "no results", "items": []}
        lines = text.splitlines()
        items = []
        for i, ln in enumerate(lines):
            if not (m := self._TITLE.match(ln)):
                continue
            url = lines[i + 1].strip() if i + 1 < len(lines) else ""
            url = url.split(" (also: ", 1)[0]
            host = urllib.parse.urlsplit(url).hostname or ""
            host = host.removeprefix("www.")
            items.append(f"{m.group(2)} · {host}" if host else m.group(2))
        what = rows.count(len(items), "result")
        return {"kind": "text", "summary": what, "short": what, "items": items}

    def permit_probe(self, args: dict) -> tuple[str, bool]:
        """How this search WOULD be permitted, for the result's stamp."""
        q = str(args.get("query") or "").strip()
        if not q:
            return "", False
        route = approvals.permit_reason("web_search", q)
        if route is not None:
            return route, False
        return "", self.approval_hook is not None

    def run(self, query: str = "", count: int = 0, **kw) -> str:
        q = str(query or "").strip()
        if not q:
            return "error: query is required — say what to search for"
        # Asked of approvals first, not of the hook. check_tool()
        # returns True on yolo before it looks at anything
        if not approvals.check_tool("web_search", q):
            if self.approval_hook is None:
                return (
                    "BLOCKED: searching needs the user's approval and "
                    "there is no interactive session to ask."
                )
            choice = self.approval_hook(q, "search the web for this")
            if not approved(choice):
                return refusal_message(choice)
        # Ten, one request.
        want = int(count or searching.PER_PAGE)
        try:
            results, note = searching.search(q, want=want)
        except Exception as e:  # noqa: BLE001
            return f"error: could not search: {str(e)[:200]}"
        return searching.render(q, results, note)


SEARCH_TOOLS = [WebSearch()]
