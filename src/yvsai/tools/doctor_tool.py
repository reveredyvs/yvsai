"""`doctor`: the model's read of what is missing or broken in yvsai."""

from __future__ import annotations

from yvsai.tools.registry import Tool


class DoctorTool(Tool):
    display = "Doctor"
    name = "doctor"
    dangerous = False
    read_only = True
    description = (
        "Check yvsai itself: what is missing or broken in this install, its "
        "model providers and local server, MCP servers, plugins, skills and "
        "the sandbox, with the fix for each. Reach for it when a yvsai "
        "feature fails, a provider refuses, a server will not start, or the "
        "user asks why something in yvsai does not work. It only reads; a "
        "fix it names that is a slash command is the user's to type."
    )
    parameters = {
        "type": "object",
        "properties": {
            "area": {
                "type": "string",
                "enum": ["install", "providers", "extensions", "system"],
                "description": "one area to check; leave it out for all four",
            },
        },
    }

    def header(self, args: dict) -> str:
        return str(args.get("area") or "")

    def row(self, args: dict) -> str | None:
        area = str(args.get("area") or "")
        return area if area else "every area"

    def view(self, args: dict, result: str) -> dict | None:
        """The count line as the summary, a finding a line behind it."""
        lines = str(result or "").splitlines()
        last = lines[-1].strip() if lines else ""
        items = [ln.strip() for ln in lines[1:-1] if ln.startswith("  ")]
        items = [i for i in items if not i.startswith("fix:")]
        return {"kind": "text", "summary": last, "short": last, "items": items}

    def run(self, area: str = "", **kw) -> str:
        from yvsai.core import doctor

        areas = [area] if area in doctor.AREAS else None
        if area and areas is None:
            return f"error: no area {area!r}; one of {', '.join(doctor.AREAS)}"
        found = doctor.run(areas=areas, quick=False, network=True)
        return doctor.report(found, verbose=False)


DOCTOR_TOOLS = [DoctorTool()]
