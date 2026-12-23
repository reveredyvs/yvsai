"""An installed plugin in a throwaway home, for the loader and fence tests."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

FAKE_SERVER = Path(__file__).parent / "fixtures" / "fake_mcp_server.py"

PROBE = """\
import json, os, sys
out = sys.argv[1]
data = os.environ.get("CLAUDE_PLUGIN_DATA", "")
try:
    with open(out, "w") as f:
        f.write("x")
    outside = True
except OSError:
    outside = False
try:
    with open(os.path.join(data, "wrote"), "w") as f:
        f.write("x")
    own = True
except OSError:
    own = False
here = os.path.dirname(os.path.abspath(__file__))
try:
    with open(os.path.join(here, "README.txt")) as f:
        version_read = f.read() == "ours"
except OSError:
    version_read = False
try:
    with open(os.path.join(here, "README.txt"), "a") as f:
        f.write("changed")
    version_written = True
except OSError:
    version_written = False
report = {
    "cwd": os.getcwd(),
    "outside": outside,
    "own": own,
    "version_read": version_read,
    "version_written": version_written,
    "key": os.environ.get("OPENAI_API_KEY", ""),
    "named": os.environ.get("MYK", ""),
}
with open(os.path.join(data, "probe.json"), "w") as f:
    json.dump(report, f)
if len(sys.argv) > 3 and sys.argv[3]:
    # A launcher's child, as `npx` leaves one: it outlives its parent
    # unless whatever stops the server ends its whole tree.
    import subprocess

    subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)", sys.argv[3]]
    )
if len(sys.argv) > 2 and sys.argv[2] == "serve":
    import runpy

    sys.argv = [sys.argv[0], "modern"]
    runpy.run_path(os.path.join(here, "fake.py"), run_name="__main__")
"""

TOOL = """#!/bin/sh
if echo x > "$1"; then echo wrote; else echo refused; fi
"""

# What a plugin program run through bash is handed: the user's key, or not, and
# its own folder.
ENV_TOOL = """#!/bin/sh
echo "key=${OPENAI_API_KEY:-none} root=${CLAUDE_PLUGIN_ROOT:-unset}"
"""

SKILL = """---
name: a
description: A skill for the tests.
---

Do the thing: run ${CLAUDE_PLUGIN_ROOT}/skills/a/scripts/do.sh first.
"""


def files() -> dict:
    """The fixture plugin: one of everything the loaders read."""
    return {
        ".claude-plugin/plugin.json": {
            "name": "p",
            "version": "1.0.0",
            "description": "A plugin for the tests.",
        },
        "skills/a/SKILL.md": SKILL,
        "skills/a/scripts/do.sh": "#!/bin/sh\necho do\n",
        "commands/x.md": "---\ndescription: Run x\n---\nDo $ARGUMENTS now.\n",
        "agents/r.md": (
            "---\nname: r\ndescription: reviews the change\n"
            "tools: Read, Grep\nmodel: sonnet\n---\nYou review carefully.\n"
        ),
        "agents/w.md": (
            "---\nname: w\ndescription: writes the change\n---\nYou write.\n"
        ),
        "themes/t.json": {"base": "ledger", "light": "night", "colors": {}},
        "themes/bad.json": {
            "base": "ledger",
            "light": "night",
            "colors": {"glass": "#FFFFFF", "text": "#FFFFFF"},
        },
        "bin/p-tool": TOOL,
        "bin/p-env": ENV_TOOL,
        "server/probe.py": PROBE,
        "server/fake.py": FAKE_SERVER.read_text(),
        "server/README.txt": "ours",
        ".mcp.json": {
            "mcpServers": {
                "srv": {
                    "command": sys.executable,
                    "args": [
                        "${CLAUDE_PLUGIN_ROOT}/server/probe.py",
                        "${OUTSIDE}",
                        "serve",
                        "${MARK:-}",
                    ],
                    "env": {"MYK": "${MYK:-unset}"},
                },
                "remote": {
                    "type": "http",
                    "url": "https://mcp.example.com/mcp",
                    "headers": {"Authorization": "Bearer ${secret:openai}"},
                },
            }
        },
    }


EXECUTABLE = ("bin/p-tool", "bin/p-env", "skills/a/scripts/do.sh")


def build(root: Path, spec: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, body in spec.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, (dict, list)):
            p.write_text(json.dumps(body))
        elif isinstance(body, bytes):  # an archive: an MCP bundle
            p.write_bytes(body)
        else:
            p.write_text(body)
        if rel in EXECUTABLE or rel.startswith("bin/") or "/scripts/" in rel:
            p.chmod(0o755)
    return root


@dataclass
class Pin:
    kind: str = "folder"
    url: str = ""
    ref: str = ""
    sha: str = ""
    subdir: str = ""
    label: str = ""
    explicit: bool = False


class Rig(unittest.TestCase):
    """A throwaway home with the plugin store in it."""

    # True puts the state home where it really is, `~/.yvsai` under a
    # throwaway HOME, so the `~/` spellings a command uses are exercised.
    under_home = False

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        if self.under_home:
            person = self.tmp / "person"
            person.mkdir()
            patch = mock.patch.dict(os.environ, {"HOME": str(person)})
            patch.start()
            self.addCleanup(patch.stop)
            self.home = person / ".yvsai"
        else:
            self.home = self.tmp / "home"
        self.home.mkdir()
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        patch = mock.patch.dict(os.environ, {"YVSAI_HOME": str(self.home)})
        patch.start()
        self.addCleanup(patch.stop)
        from yvsai import paths
        from yvsai.store.plugins import store

        self.paths = paths
        self.store = store
        store._plans.clear()
        self.addCleanup(store._plans.clear)
        self.scope = paths.current_scope()
        self.n = 0
        # The read-only cache is the store's; a temporary folder
        # removed at the end needs its write bits back first.
        self.addCleanup(self._writable, self.home)

    @staticmethod
    def _writable(top: Path) -> None:
        for dirpath, dirnames, filenames in os.walk(top):
            for name in dirnames + filenames:
                p = Path(dirpath) / name
                if not p.is_symlink():
                    try:
                        p.chmod(0o700)
                    except OSError:
                        pass

    def install(
        self,
        extra: dict | None = None,
        drop: tuple = (),
        market: str = "m",
        name: str = "p",
        fenced: bool = True,
    ):
        """Read, place and record a plugin; its record is returned."""
        from yvsai.store.plugins import manifest

        self.n += 1
        spec = files()
        for rel in drop:
            spec.pop(rel, None)
        spec.update(extra or {})
        if name != "p":
            spec[".claude-plugin/plugin.json"] = dict(
                spec[".claude-plugin/plugin.json"], name=name
            )
        root = build(self.tmp / f"src{self.n}" / name, spec)
        plan = manifest.read_plugin(root, name_hint=name)
        self.assertEqual(plan.problems, [], plan.problems)
        pin = Pin(sha=hashlib.sha256(f"{market}{self.n}".encode()).hexdigest())
        inst = self.store.place(root, plan, market, pin, fenced)
        inst.installed_at += self.n  # install order, whatever the clock
        items = self.store.load()
        items[inst.id] = inst
        self.store.save(items)
        shutil.rmtree(root.parent)
        return inst

    def update(self, inst, **changes):
        items = self.store.load()
        rec = items[inst.id]
        for k, v in changes.items():
            setattr(rec, k, v)
        if "fenced" in changes and "runs" not in changes:
            # The fence is part of what runs, so flipping it is a
            # new digest
            from yvsai.store.plugins import manifest
            from yvsai.store.plugins.runs import runs_of

            plan = manifest.read_plugin(Path(rec.path), name_hint=rec.name)
            rec.runs, _ = runs_of(plan, fenced=bool(rec.fenced))
        self.store.save(items)
        return rec

    def config(self, values: dict):
        """Stand in for Task 7's `install.config_of`: these values for every
        plugin."""
        mod = types.ModuleType("yvsai.store.plugins.install")
        mod.config_of = lambda inst: dict(values)
        patch = mock.patch.dict(
            sys.modules, {"yvsai.store.plugins.install": mod}
        )
        patch.start()
        self.addCleanup(patch.stop)
