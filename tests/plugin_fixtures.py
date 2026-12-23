"""Shared fixtures for the plugin door tests."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = """---
name: {name}
description: A skill for the tests.
---

Do the thing.
"""


def build(root: Path, files: dict) -> Path:
    """Write `files` (relative path -> text, bytes or a JSON-able value) under
    `root`; a path ending in `/` is a folder."""
    root.mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        p = root / rel
        if rel.endswith("/"):
            p.mkdir(parents=True, exist_ok=True)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, (dict, list)):
            p.write_text(json.dumps(body))
        elif isinstance(body, bytes):
            p.write_bytes(body)
        else:
            p.write_text(body)
    return root


def executable(p: Path) -> None:
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def skills_only(name: str = "p") -> dict:
    return {
        ".claude-plugin/plugin.json": {"name": name, "version": "1.0.0"},
        "skills/a/SKILL.md": SKILL.format(name="a"),
    }


def with_hook(name: str = "p", command: str = "") -> dict:
    """A plugin that runs something: one hook, one server, one program, a
    script under a skill, a config key of each kind."""
    cmd = command or "${CLAUDE_PLUGIN_ROOT}/hooks/check.sh"
    return {
        ".claude-plugin/plugin.json": {
            "name": name,
            "version": "1.0.0",
            "description": "A plugin that runs things.",
            "userConfig": {
                "API_KEY": {"type": "string", "sensitive": True},
                "REGION": {"type": "string", "title": "Region"},
            },
        },
        "skills/a/SKILL.md": SKILL.format(name="a"),
        "skills/a/scripts/do.py": "print(1)\n",
        "hooks/hooks.json": {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": cmd}],
                    }
                ]
            }
        },
        "hooks/check.sh": "#!/bin/sh\nexit 0\n",
        ".mcp.json": {
            "mcpServers": {
                "srv": {
                    "command": "npx",
                    "args": ["-y", "some-server"],
                    "env": {"TOKEN": "${MY_TOKEN}"},
                },
                "web": {"type": "http", "url": "https://mcp.example/mcp"},
            }
        },
        "bin/p-tool": "#!/bin/sh\necho tool\n",
        "agents/rev.md": "---\nname: rev\ndescription: Reviews.\n"
        "tools: Read, Grep\n---\nReview it.\n",
    }


class Keys:
    """`prov.secrets` as a dict."""

    def __init__(self):
        self.into: dict[str, str] = {}

    def set(self, key, value):
        self.into[key] = value
        return "the test keyring"

    def get(self, key):
        return self.into.get(key)

    def delete(self, key):
        self.into.pop(key, None)


class Home(unittest.TestCase):
    """A throwaway home, a dict keyring, the fence and the loaders stood in
    for."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        p = mock.patch.dict(os.environ, {"YVSAI_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)
        from yvsai.backend import providers as prov
        from yvsai.store.plugins import install, store

        self.store = store
        self.install = install
        store._plans.clear()
        store._cached = None
        self.addCleanup(store._plans.clear)
        self.addCleanup(setattr, store, "_cached", None)
        self.keys = Keys()
        self.addCleanup(setattr, prov, "secrets", prov.secrets)
        prov.secrets = self.keys
        self.fence = True
        self.reloads: list = []
        self.real_can_fence = install._can_fence
        for name, fake in (
            ("_can_fence", lambda: self.fence),
            ("_reload", lambda app: self.reloads.append(app) or []),
        ):
            q = mock.patch.object(install, name, fake)
            q.start()
            self.addCleanup(q.stop)
        self.n = 0

    def plugin(self, files: dict, folder: str = "") -> Path:
        self.n += 1
        return build(self.tmp / "src" / (folder or f"p{self.n}"), files)

    def github(self, files: dict) -> Path:
        """A GitHub source with no network: `fetch.resolve` answers a pin and
        `fetch.fetch` copies a fixture folder, so what is tested is the door
        and not the download."""
        from yvsai.store.plugins import fetch as pf

        src = self.plugin(files, folder="gh")

        def resolve(spec):
            p = pf.parse(spec)
            if p.kind == "github":
                p.sha = p.sha or "a" * 40
            elif not p.sha:
                p.sha = pf.head_sha(p)
            p.label = pf._label(p)
            return p

        def fetch(p, staging, on_hop=None):
            if p.kind != "github":
                return real_fetch(p, staging, on_hop)
            staging = Path(staging)
            staging.mkdir(parents=True, exist_ok=True)
            for f in sorted(src.rglob("*")):
                dest = staging / f.relative_to(src)
                if f.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(f.read_bytes())
                    dest.chmod(f.stat().st_mode)
            return staging

        real_fetch = pf.fetch
        for name, fake in (("resolve", resolve), ("fetch", fetch)):
            q = mock.patch.object(pf, name, fake)
            q.start()
            self.addCleanup(q.stop)
        return src

    def staging_left(self) -> list[Path]:
        from yvsai import paths

        d = paths.plugins_dir() / "staging"
        return sorted(d.iterdir()) if d.is_dir() else []
