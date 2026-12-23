"""`lsp`: the model's questions to a plugin's language server."""

from __future__ import annotations

from yvsai.tools import rows
from yvsai.tools.registry import Tool


class LspTool(Tool):
    display = "Code"
    name = "lsp"
    dangerous = False
    read_only = True
    description = (
        "Ask the language server a plugin brings about code: where the "
        "symbol at a position is defined, every place it is used, or its "
        "type and documentation. Exact where grep matches text, and it "
        "sees the file as your edits left it. Only for files a plugin's "
        "language server takes; the answer says when none does. root "
        "points the server at a project folder and its environment when "
        "it reports imports it cannot find."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["definition", "references", "hover", "root"],
                "description": (
                    "definition: where it is defined; references: every "
                    "use; hover: its type and documentation; root: start "
                    "the server for files under path at that folder"
                ),
            },
            "path": {
                "type": "string",
                "description": (
                    "the file the symbol is in; for root, the project folder"
                ),
            },
            "line": {
                "type": "integer",
                "description": (
                    "1-based line, as read_file numbers them; not for root"
                ),
            },
            "column": {
                "type": "integer",
                "description": "1-based character on that line; not for root",
            },
            "env": {
                "type": "string",
                "description": (
                    "for root only: the project's virtual environment "
                    "folder, when it is not a .venv or venv inside it"
                ),
            },
        },
        "required": ["action", "path"],
    }

    def row(self, args: dict) -> str:
        where = rows.home(args.get("path") or "")
        if args.get("action") == "root":
            env = rows.home(args.get("env") or "")
            return f"root {where}" + (f" · {env}" if env else "")
        return (
            f"{args.get('action') or ''} "
            f"{where}:{args.get('line', '')}:{args.get('column', '')}"
        ).strip()

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result or "")
        if text.startswith("error:"):
            return None
        lines = text.splitlines()
        head = lines[0].rstrip(":") if lines else ""
        if args.get("action") == "root":
            return {"kind": "text", "summary": "pointed", "short": "pointed"}
        if args.get("action") == "hover":
            return {
                "kind": "text",
                "summary": "hover",
                "short": "hover",
                "items": [ln[:200] for ln in lines[:6]],
            }
        return {
            "kind": "text",
            "summary": head,
            "short": head,
            "items": [ln[:200] for ln in lines[1:]],
        }

    def run(
        self,
        action: str = "",
        path: str = "",
        line=0,
        column=0,
        env: str = "",
        **kw,
    ) -> str:
        from yvsai.core.lsp import servers

        if action == "root":
            return servers.point(str(path), str(env or ""))
        try:
            line, column = int(line), int(column)
        except (TypeError, ValueError):
            return "error: line and column are whole numbers"
        if line < 1 or column < 1:
            return "error: line and column count from 1"
        return servers.navigate(str(action), str(path), line, column)


LSP_TOOL = LspTool()
