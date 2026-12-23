"""Making a plugin of your own: `new`, `pack` and `validate`."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend import providers as prov  # noqa: E402
from yvsai.store.plugins import fetch as pf  # noqa: E402
from yvsai.store.plugins import manifest as m  # noqa: E402
from yvsai.store.plugins import market  # noqa: E402
from yvsai.store.plugins import pack  # noqa: E402

SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"

# Sentinels: none of these may appear in any file a pack writes.
GH_LITERAL = "ghp_" + "Z" * 36
FLAG_LITERAL = "sk-" + "Q" * 30
DB_LITERAL = "hunter2hunter2"
QUERY_LITERAL = "qk" + "7" * 24
PASSWORD_LITERAL = "s3cretpassw0rd"
KEYRING_SENTINEL = "FROM-THE-KEYRING-9f3a"
HOOK_LITERAL = "sk-" + "H" * 30
SKILL_LITERAL = "ghp_" + "S" * 36
# Keys with no prefix anybody knows, so only where they sit can say what they
# are
OPAQUE_URL = "Zq8xW2mLp9Rt4Vb7Nc1Hd6Fg3Jk5Ys0A"
OPAQUE_HEADER = "Pm3Kd8Lq2Xw7Vn5Bt9Rc4Hf6Gj1Sy0Ez"
OPAQUE_BLOB = "Wb6Np2Qx9Lm4Kt7Rd3Hv8Fs1Gj5Cy0Ae"
USERINFO_LITERAL = "Ux4Tb8Wn2Qm6Lp0Rk3Hd7Fs9Gc5Jy1Ve"
PATH_LITERAL = "Pa7Th2Kx9Lm4Nq8Rt3Vb6Hd1Fg5Jc0Ys"
FRAGMENT_LITERAL = "Fr5Ag9Mx2Nt7Lq4Kp8Rb3Vd6Hs1Gc0Jy"
HOST_LITERAL = "sk-" + "W" * 24
SENTINELS = (
    GH_LITERAL,
    FLAG_LITERAL,
    DB_LITERAL,
    QUERY_LITERAL,
    PASSWORD_LITERAL,
    KEYRING_SENTINEL,
    HOOK_LITERAL,
    SKILL_LITERAL,
    OPAQUE_URL,
    OPAQUE_HEADER,
    OPAQUE_BLOB,
    USERINFO_LITERAL,
    PATH_LITERAL,
    FRAGMENT_LITERAL,
    HOST_LITERAL,
)

# Words nothing this program writes about plugins may say: the folder names are
# paths, not prose.
VENDORS = ("claude", "codex", "anthropic", "openai")

SKILL = """---
name: {name}
description: A skill of the person's own.
---

Do the thing.
"""

AGENT = """---
name: {name}
description: An agent type of the person's own.
access: {access}
---

You review things carefully.
"""


class _Keyring:
    """Stands in for the keyring: answers a sentinel and records every ask, so
    a pack that resolved a reference would write the sentinel and be caught,
    and one that asked at all is caught by the record."""

    def __init__(self):
        self.asked: list[str] = []

    def get(self, name):
        self.asked.append(name)
        return KEYRING_SENTINEL

    def __getattr__(self, name):
        def call(*a, **k):
            self.asked.append(name)
            return KEYRING_SENTINEL

        return call


def write(root: Path, files: dict) -> None:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, (dict, list)):
            p.write_text(json.dumps(body))
        else:
            p.write_text(body)


def snapshot(top: Path, skip: Path | None = None) -> dict[str, tuple]:
    """Every entry under `top` with its size and mtime, `skip` left out."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(top):
        d = Path(dirpath)
        if skip is not None and (d == skip or skip in d.parents):
            dirnames[:] = []
            continue
        for n in dirnames + filenames:
            p = d / n
            if skip is not None and p == skip:
                continue
            st = p.lstat()
            out[str(p)] = (st.st_size, st.st_mtime_ns)
    return out


def every_byte(folder: Path) -> bytes:
    return b"\n".join(
        p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()
    )


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        env = mock.patch.dict(os.environ, {"YVSAI_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.keyring = _Keyring()
        ring = mock.patch.object(prov, "secrets", self.keyring)
        ring.start()
        self.addCleanup(ring.stop)
        self.out = self.tmp / "work" / "my-plug"

    def tearDown(self):
        self._tmp.cleanup()

    def clean(self, plan: m.Plan) -> None:
        self.assertEqual(plan.problems, [], plan.problems)
        self.assertEqual(plan.dropped_keys, [], plan.dropped_keys)
        self.assertEqual(plan.unused, [], plan.unused)

    def json_at(self, rel: str):
        return json.loads((self.out / rel).read_text())


class New(Case):
    def test_an_empty_plugin_in_the_shared_layout_and_the_other(self):
        got = pack.new("my-plug", self.out)
        self.assertEqual(Path(got), self.out)
        plan = pack.validate(self.out)
        self.clean(plan)
        self.assertEqual(plan.layout, "agent-plugins")
        self.assertEqual(plan.name, "my-plug")
        root = self.json_at("plugin.json")
        self.assertEqual(root["$schema"], SCHEMA)
        self.assertEqual(root["name"], "my-plug")
        other = self.json_at(".claude-plugin/plugin.json")
        self.assertEqual(other["name"], "my-plug")
        self.assertEqual(other.get("version"), root.get("version"))
        self.assertTrue((self.out / "skills").is_dir())
        self.assertTrue((self.out / "README.md").is_file())
        # The second manifest is a manifest on its own: with the shared
        # one gone, the folder still reads, as the other layout.
        copy = self.tmp / "copy"
        shutil.copytree(self.out, copy)
        (copy / "plugin.json").unlink()
        alone = m.read_plugin(copy)
        self.clean(alone)
        self.assertEqual(alone.layout, "claude")
        self.assertEqual(alone.name, "my-plug")

    def test_it_names_no_vendor(self):
        pack.new("my-plug", self.out)
        readme = (self.out / "README.md").read_text().lower()
        desc = self.json_at("plugin.json").get("description", "").lower()
        for word in VENDORS:
            self.assertNotIn(word, readme.replace(".claude-plugin", ""))
            self.assertNotIn(word, desc)

    def test_a_folder_that_is_not_there_is_made(self):
        self.assertFalse(self.out.exists())
        pack.new("my-plug", self.out)
        self.assertTrue((self.out / "plugin.json").is_file())

    def test_an_empty_folder_is_used(self):
        self.out.mkdir(parents=True)
        pack.new("my-plug", self.out)
        self.assertTrue((self.out / "plugin.json").is_file())

    def test_a_folder_with_anything_in_it_is_refused(self):
        self.out.mkdir(parents=True)
        (self.out / "notes.txt").write_text("mine")
        with self.assertRaises(ValueError) as e:
            pack.new("my-plug", self.out)
        self.assertIn("empty", str(e.exception))
        self.assertEqual(
            sorted(p.name for p in self.out.iterdir()), ["notes.txt"]
        )
        self.assertEqual((self.out / "notes.txt").read_text(), "mine")

    def test_a_file_is_not_a_folder(self):
        self.out.parent.mkdir(parents=True)
        self.out.write_text("x")
        with self.assertRaises(ValueError):
            pack.new("my-plug", self.out)
        self.assertEqual(self.out.read_text(), "x")

    def test_a_name_that_is_no_plugin_name_is_refused_before_anything(self):
        for bad in ("Bad", "a:b", "a/b", "x\ny", "", "a" * 65):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    pack.new(bad, self.out)
                self.assertFalse(self.out.exists())

    def test_never_inside_this_programs_own_folder(self):
        inside = self.home / "skills" / "my-plug"
        with self.assertRaises(ValueError):
            pack.new("my-plug", inside)
        self.assertFalse(inside.exists())

    def test_nothing_outside_the_folder(self):
        before = snapshot(self.tmp)
        pack.new("my-plug", self.out)
        after = snapshot(self.tmp, skip=self.out)
        made = {str(self.tmp / "work")}
        self.assertEqual(set(after) - set(before), made)
        for k, v in before.items():
            if k != str(self.tmp / "work"):
                self.assertEqual(after.get(k), v, k)


def person_home(home: Path, extra: dict | None = None) -> None:
    """A home holding one of everything `pack` takes."""
    files = {
        "skills/alpha/SKILL.md": SKILL.format(name="alpha"),
        "skills/alpha/scripts/run.sh": "#!/bin/sh\necho alpha\n",
        "skills/alpha/notes.md": "Notes for alpha.\n",
        "agents/rev.md": AGENT.format(name="rev", access="write"),
        "agents/reader.md": AGENT.format(name="reader", access="read"),
        "mcp.json": {
            "mcpServers": {
                "search": {
                    "command": "npx",
                    "args": [
                        "-y",
                        "search-mcp@1.2.3",
                        "git+https://github.com/o/r@" + "a1" * 20,
                        "--api-key=" + FLAG_LITERAL,
                        "--port=8080",
                        "--pretty",
                        "--user-data-dir=/tmp/x",
                        "-e",
                        "DB_PASSWORD=" + DB_LITERAL,
                    ],
                    "env": {
                        "API_KEY": "${secret:search}",
                        "REGION": "eu-west-1",
                        "WHERE": "${env:HOME}",
                        "GITHUB_TOKEN": GH_LITERAL,
                    },
                },
                "remote": {
                    "url": (
                        f"https://bob:{PASSWORD_LITERAL}@mcp.example.com/mcp"
                        f"?api_key={QUERY_LITERAL}&mode=fast"
                    ),
                    "token": "${secret:remote}",
                    "headers": {
                        "X-Trace": "on",
                        "X-Api-Key": "Bearer ${secret:xkey}",
                    },
                },
                "bridge": {
                    "command": "npx",
                    "args": [
                        "-y",
                        "mcp-remote@0.1.0",
                        f"https://h.example.com/mcp?api_key={OPAQUE_URL}",
                        "--header",
                        f"Authorization: Bearer {OPAQUE_HEADER}",
                        "--no-auth",
                        "--port",
                        "8080",
                    ],
                    "env": {
                        "X_HEADERS": json.dumps(
                            {"Authorization": f"Bearer {OPAQUE_BLOB}"}
                        ),
                        "MODE": "fast",
                    },
                },
                "paths": {
                    "url": (
                        f"https://{USERINFO_LITERAL}@mcp.example.com/v1/"
                        f"{PATH_LITERAL}/mcp#access_token={FRAGMENT_LITERAL}"
                    ),
                },
                "hosted": {
                    "url": f"https://{HOST_LITERAL}.example.com/mcp",
                    "headers": {"X-Api-Key": "${secret:hosted}"},
                },
                "google maps": {"command": "npx", "args": ["maps@1.0.0"]},
            }
        },
        "hooks.json": {
            "session_start": [
                {"type": "command", "command": "notify-send hi"}
            ],
            "turn_end": [
                {"type": "sound", "name": "settle"},
                {"type": "command", "command": "logger done"},
            ],
            "approval": [
                {"type": "command", "command": "check.sh", "blocking": True}
            ],
        },
        "themes/dusky.json": {
            "name": "dusky",
            "base": "fool",
            "light": "dusk",
        },
    }
    files.update(extra or {})
    write(home, files)
    run = home / "skills/alpha/scripts/run.sh"
    run.chmod(run.stat().st_mode | stat.S_IXUSR)


EVERYTHING = [
    pack.Pick("skill", "alpha"),
    pack.Pick("agent", "rev"),
    pack.Pick("agent", "reader"),
    pack.Pick("server", "search"),
    pack.Pick("server", "remote"),
    pack.Pick("server", "bridge"),
    pack.Pick("server", "paths"),
    pack.Pick("server", "hosted"),
    pack.Pick("server", "google maps"),
    pack.Pick("hook", "session_start: notify-send hi"),
    pack.Pick("hook", "turn_end: sound settle"),
    pack.Pick("hook", "turn_end: logger done"),
    pack.Pick("hook", "approval: check.sh"),
    pack.Pick("theme", "dusky"),
]


class Available(Case):
    def test_the_persons_own_things(self):
        person_home(self.home)
        got = pack.available()
        self.assertEqual(
            got,
            [
                pack.Pick("skill", "alpha"),
                pack.Pick("agent", "reader"),
                pack.Pick("agent", "rev"),
                pack.Pick("server", "bridge"),
                pack.Pick("server", "google maps"),
                pack.Pick("server", "hosted"),
                pack.Pick("server", "paths"),
                pack.Pick("server", "remote"),
                pack.Pick("server", "search"),
                # In hooks.json's own order of events, which is
                # load()'s.
                pack.Pick("hook", "approval: check.sh"),
                pack.Pick("hook", "turn_end: logger done"),
                pack.Pick("hook", "session_start: notify-send hi"),
                pack.Pick("theme", "dusky"),
            ],
        )
        self.assertEqual(self.keyring.asked, [])

    def test_an_empty_home_offers_nothing(self):
        # With no hooks.json the defaults are three sounds, which are
        # the program's and never the user's to pack.
        self.assertEqual(pack.available(), [])

    def test_a_broken_agent_type_is_not_offered(self):
        write(self.home, {"agents/half.md": "no frontmatter here"})
        self.assertEqual(pack.available(), [])


class Pack(Case):
    def setUp(self):
        super().setUp()
        person_home(self.home)

    def packed(self, picks=None):
        before_home = snapshot(self.home)
        before_tmp = snapshot(self.tmp, skip=self.home)
        folder, notes = pack.pack("my-plug", self.out, picks or EVERYTHING)
        self.assertEqual(Path(folder), self.out)
        self.assertEqual(snapshot(self.home), before_home)
        after_tmp = snapshot(self.tmp, skip=self.home)
        made = set(after_tmp) - set(before_tmp)
        self.assertTrue(
            all(
                k == str(self.tmp / "work") or k.startswith(str(self.out))
                for k in made
            ),
            made,
        )
        return notes

    def test_it_reads_back_clean_with_everything_in_it(self):
        notes = self.packed()
        plan = pack.validate(self.out)
        self.clean(plan)
        self.assertEqual(plan.layout, "agent-plugins")
        self.assertEqual(plan.name, "my-plug")
        self.assertEqual([n for n, _ in plan.skills], ["my-plug:alpha"])
        self.assertIn("skills/alpha/scripts/run.sh", plan.scripts)
        self.assertEqual(
            [n for n, _ in plan.agents], ["my-plug:reader", "my-plug:rev"]
        )
        self.assertEqual([n for n, _ in plan.themes], ["my-plug:dusky"])
        self.assertEqual(
            sorted(plan.servers), ["bridge", "paths", "remote", "search"]
        )
        self.assertTrue(notes)

    def test_the_skill_is_its_folder_whole(self):
        self.packed()
        base = self.out / "skills" / "alpha"
        self.assertEqual(
            (base / "SKILL.md").read_text(), SKILL.format(name="alpha")
        )
        self.assertEqual((base / "notes.md").read_text(), "Notes for alpha.\n")
        self.assertTrue(os.stat(base / "scripts/run.sh").st_mode & 0o100)
        self.assertFalse(os.stat(base / "notes.md").st_mode & 0o111)

    def test_hooks_map_to_the_plugin_events_and_only_observe(self):
        notes = self.packed()
        plan = pack.validate(self.out)
        by = {(h.event, h.command): h for h in plan.hooks}
        self.assertEqual(
            sorted(by),
            [
                ("Notification", "check.sh"),
                ("SessionStart", "notify-send hi"),
                ("Stop", "logger done"),
            ],
        )
        # hooks.json fires session_start at boot alone.
        self.assertEqual(
            by[("SessionStart", "notify-send hi")].matcher, "startup"
        )
        for h in plan.hooks:
            self.assertTrue(h.async_, h)
        raw = json.dumps(self.json_at("hooks/hooks.json"))
        self.assertNotIn("blocking", raw)
        said = "\n".join(notes)
        self.assertIn("turn_end: sound settle", said)
        self.assertIn("sound", said)
        self.assertIn("approval: check.sh", said)

    def test_a_sound_alone_packs_no_hooks_file(self):
        notes = self.packed([pack.Pick("hook", "turn_end: sound settle")])
        self.assertFalse((self.out / "hooks").exists())
        self.assertTrue(any("sound" in n for n in notes), notes)
        self.clean(pack.validate(self.out))

    def test_servers_are_in_both_files_alike(self):
        self.packed()
        a = self.json_at("mcp.json")
        b = self.json_at(".mcp.json")
        self.assertEqual(a, b)
        self.assertEqual(
            sorted(a["mcpServers"]), ["bridge", "paths", "remote", "search"]
        )
        # And the other layout's reader finds them there too.
        copy = self.tmp / "copy"
        shutil.copytree(self.out, copy)
        (copy / "plugin.json").unlink()
        alone = m.read_plugin(copy)
        self.clean(alone)
        self.assertEqual(
            sorted(alone.servers), ["bridge", "paths", "remote", "search"]
        )

    def test_a_server_whose_name_the_reader_refuses_is_left_out(self):
        notes = self.packed()
        self.assertNotIn("google maps", self.json_at("mcp.json")["mcpServers"])
        self.assertTrue(any("google maps" in n for n in notes), notes)

    def test_secrets_never_travel(self):
        notes = self.packed()
        written = every_byte(self.out)
        for s in SENTINELS:
            self.assertNotIn(s.encode(), written, s)
        self.assertNotIn(b"${secret:", written)
        self.assertNotIn(b"${env:", written)
        self.assertEqual(self.keyring.asked, [])
        cfg = self.json_at("plugin.json")["userConfig"]
        self.assertEqual(
            cfg, self.json_at(".claude-plugin/plugin.json")["userConfig"]
        )
        self.assertTrue(cfg)
        for key, spec in cfg.items():
            with self.subTest(key=key):
                self.assertIs(spec.get("sensitive"), True)
                self.assertNotIn("default", spec)
                self.assertEqual(spec.get("type"), "string")
        self.assertTrue(any("userConfig" in n for n in notes), notes)

    def test_where_each_secret_went(self):
        self.packed()
        cfg = self.json_at("plugin.json")["userConfig"]
        servers = self.json_at("mcp.json")["mcpServers"]

        def ref(value: str) -> str:
            self.assertTrue(value.startswith("${user_config."), value)
            key = value[len("${user_config.") : -1]
            self.assertIn(key, cfg)
            return key

        search = servers["search"]
        env = search["env"]
        self.assertEqual(env["API_KEY"], "${user_config.API_KEY}")
        self.assertEqual(env["REGION"], "eu-west-1")
        # The terminal's environment is the plugin's own variable form.
        self.assertEqual(env["WHERE"], "${HOME}")
        ref(env["GITHUB_TOKEN"])
        args = search["args"]
        for keep in ("-y", "search-mcp@1.2.3", "--port=8080", "--pretty"):
            self.assertIn(keep, args)
        # A commit pinned in an address is a pin, not a key.
        self.assertIn("git+https://github.com/o/r@" + "a1" * 20, args)
        self.assertIn("--user-data-dir=/tmp/x", args)
        flag = [a for a in args if a.startswith("--api-key=")]
        self.assertEqual(len(flag), 1)
        ref(flag[0][len("--api-key=") :])
        db = [a for a in args if a.startswith("DB_PASSWORD=")]
        self.assertEqual(len(db), 1)
        ref(db[0][len("DB_PASSWORD=") :])
        self.assertEqual(search["command"], "npx")

        remote = servers["remote"]
        self.assertEqual(remote["type"], "http")
        self.assertNotIn("token", remote)
        url = remote["url"]
        self.assertIn("@mcp.example.com/mcp?", url)
        self.assertIn("mode=fast", url)
        self.assertIn("api_key=${user_config.", url)
        headers = remote["headers"]
        self.assertEqual(headers["X-Trace"], "on")
        self.assertTrue(headers["Authorization"].startswith("Bearer "))
        ref(headers["Authorization"][len("Bearer ") :])
        self.assertTrue(headers["X-Api-Key"].startswith("Bearer "))
        ref(headers["X-Api-Key"][len("Bearer ") :])

        bridge = servers["bridge"]
        args = bridge["args"]
        # A secret-named flag takes the next word only when that word
        # is no flag of its own: --no-auth is a switch, --port 8080 is
        # a port.
        self.assertEqual(args[-3:], ["--no-auth", "--port", "8080"])
        (url,) = [a for a in args if a.startswith("https://")]
        self.assertTrue(url.startswith("https://h.example.com/mcp?"), url)
        ref(url.split("api_key=", 1)[1])
        (header,) = [a for a in args if a.startswith("Authorization:")]
        self.assertTrue(header.startswith("Authorization: Bearer "), header)
        ref(header[len("Authorization: Bearer ") :])
        ref(bridge["env"]["X_HEADERS"])
        self.assertEqual(bridge["env"]["MODE"], "fast")

        url = servers["paths"]["url"]
        self.assertTrue(url.startswith("https://${user_config."), url)
        ref(url[len("https://") :].split("@", 1)[0])
        rest = url.split("@", 1)[1]
        self.assertTrue(rest.startswith("mcp.example.com/v1/"), rest)
        path, _, frag = rest.partition("#")
        self.assertEqual(path.split("/")[-1], "mcp")
        ref(path.split("/")[2])
        self.assertTrue(frag.startswith("access_token="), frag)
        ref(frag[len("access_token=") :])

    def test_an_address_that_cannot_be_cleaned_leaves_its_server_out(self):
        notes = self.packed()
        self.assertNotIn("hosted", self.json_at("mcp.json")["mcpServers"])
        self.assertTrue(
            any("hosted" in n and "left out" in n for n in notes), notes
        )
        cfg = self.json_at("plugin.json")["userConfig"]
        self.assertFalse(
            [k for k, v in cfg.items() if v["title"].startswith("hosted")]
        )
        self.assertFalse(any("hosted X-Api-Key" in n for n in notes), notes)
        self.assertNotIn(HOST_LITERAL, "\n".join(notes))

    def test_a_webhook_however_it_is_written(self):
        slack = "hooks.slack.com/services/T01/B02/"
        servers = {
            # Escaped slashes in mcp.json itself: the reader
            # decodes them, and the address is moved whole.
            "escaped": {
                "command": "a-mcp",
                "args": ["--hook", "https://" + slack + "srcesc"],
            },
            # A trailing dot on the host, as a whole word: moved.
            "dotted": {
                "command": "b-mcp",
                "args": ["--to", "hooks.slack.com./services/T01/B02/dotw"],
            },
            # Escaped slashes inside a value that is JSON text:
            # out.
            "blob": {
                "command": "c-mcp",
                "env": {
                    "TARGETS": json.dumps(
                        {"url": "https://" + slack + "blobesc"}
                    ).replace("/", "\\/")
                },
            },
            # In a nested list inside JSON text, no scheme,
            # trailing dot.
            "nested": {
                "command": "d-mcp",
                "args": [
                    json.dumps({"to": [["hooks.slack.com./services/x/nestw"]]})
                ],
            },
            # Escaped slashes round an address that is no webhook
            # but carries a token in its path: out, as read
            # unescaped.
            "pathesc": {
                "command": "f-mcp",
                "env": {
                    "TARGETS": json.dumps(
                        {"url": f"https://api.example.com/{PATH_LITERAL}/mcp"}
                    ).replace("/", "\\/")
                },
            },
            # Strings read one by one, never joined
            "spread": {
                "command": "g-mcp",
                "args": ["${", "post to https://" + slack + "crossw", "}"],
            },
            # Only the host, the address built at run time: out.
            "built": {
                "command": "e-mcp",
                "env": {"HOST": "Hooks.Slack.Com", "PATHW": "/services/x"},
            },
        }
        raw = json.dumps({"mcpServers": servers}).replace("/", "\\/")
        (self.home / "mcp.json").write_text(raw)
        picks = [pack.Pick("server", n) for n in servers]
        notes = self.packed(picks)
        packed = self.json_at("mcp.json")["mcpServers"]
        self.assertEqual(sorted(packed), ["dotted", "escaped"])
        for name in ("blob", "nested", "built", "pathesc", "spread"):
            self.assertTrue(
                any(f"server {name}" in n and "left out" in n for n in notes),
                notes,
            )
        written = every_byte(self.out).lower()
        for word in (
            b"srcesc",
            b"dotw",
            b"blobesc",
            b"nestw",
            b"crossw",
            b"slack.com",
            PATH_LITERAL.lower().encode(),
        ):
            self.assertNotIn(word, written)

    def test_a_webhook_anywhere_in_a_server_is_moved_or_leaves_it_out(self):
        slack = "hooks.slack.com/services/T01/B02/"
        write(
            self.home,
            {
                "mcp.json": {
                    "mcpServers": {
                        # Whole words: moved, the
                        # server packed.
                        "notifier": {
                            "command": "notify-mcp",
                            "args": [
                                "--channel",
                                slack + "barewords",
                                "--hook",
                                "https://" + slack + "schemewords",
                                "--token",
                                "-AbC123opaque",
                                "--verbose",
                            ],
                        },
                        # Inside a phrase, nothing to
                        # move cleanly: out.
                        "alerts": {
                            "command": "alerts-mcp",
                            "env": {
                                "ALERT": "post to https://"
                                + slack
                                + "envwords"
                            },
                        },
                        "relay": {
                            "command": "relay-mcp",
                            "args": [
                                "send to discord.com/api/webhooks/1/argw"
                            ],
                        },
                    }
                }
            },
        )
        picks = [
            pack.Pick("server", n) for n in ("notifier", "alerts", "relay")
        ]
        notes = self.packed(picks)
        servers = self.json_at("mcp.json")["mcpServers"]
        self.assertEqual(sorted(servers), ["notifier"])
        cfg = self.json_at("plugin.json")["userConfig"]
        args = servers["notifier"]["args"]
        self.assertEqual(args[0], "--channel")
        self.assertEqual(args[2], "--hook")
        self.assertEqual(args[4], "--token")
        self.assertEqual(args[6], "--verbose")
        for i in (1, 3, 5):
            self.assertTrue(args[i].startswith("${user_config."), args[i])
            self.assertIn(args[i][len("${user_config.") : -1], cfg)
        written = every_byte(self.out)
        for word in (
            b"barewords",
            b"schemewords",
            b"AbC123opaque",
            b"envwords",
            b"argw",
            b"hooks.slack.com",
            b"discord.com",
        ):
            self.assertNotIn(word, written)
        for name in ("alerts", "relay"):
            self.assertTrue(
                any(f"server {name}" in n and "left out" in n for n in notes),
                notes,
            )

    def test_one_keyring_name_is_one_key(self):
        write(
            self.home,
            {
                "mcp.json": {
                    "mcpServers": {
                        "a": {
                            "command": "a",
                            "env": {"K_TOKEN": "${secret:k}"},
                        },
                        "b": {
                            "command": "b",
                            "env": {"K_TOKEN": "${secret:k}"},
                        },
                        "c": {
                            "command": "c",
                            "env": {"K_TOKEN": "${secret:other}"},
                        },
                    }
                }
            },
        )
        picks = [pack.Pick("server", n) for n in ("a", "b", "c")]
        self.packed(picks)
        servers = self.json_at("mcp.json")["mcpServers"]
        self.assertEqual(
            servers["a"]["env"]["K_TOKEN"], servers["b"]["env"]["K_TOKEN"]
        )
        self.assertNotEqual(
            servers["a"]["env"]["K_TOKEN"], servers["c"]["env"]["K_TOKEN"]
        )
        self.assertEqual(len(self.json_at("plugin.json")["userConfig"]), 2)

    def test_a_hook_whose_command_holds_a_key_is_left_out(self):
        write(
            self.home,
            {
                "hooks.json": {
                    "session_end": [
                        {
                            "type": "command",
                            "command": f"curl -H x --token {HOOK_LITERAL} u",
                        },
                        {
                            "type": "command",
                            "command": f"API_KEY={DB_LITERAL} post.sh",
                        },
                    ]
                }
            },
        )
        picks = [
            pack.Pick(
                "hook", f"session_end: curl -H x --token {HOOK_LITERAL} u"
            ),
            pack.Pick("hook", f"session_end: API_KEY={DB_LITERAL} post.sh"),
        ]
        notes = self.packed(picks)
        written = every_byte(self.out)
        self.assertNotIn(HOOK_LITERAL.encode(), written)
        self.assertNotIn(DB_LITERAL.encode(), written)
        self.assertFalse((self.out / "hooks").exists())
        self.assertEqual(sum("left out" in n for n in notes), 2, notes)
        # And the note does not repeat the key it left behind.
        self.assertNotIn(HOOK_LITERAL, "\n".join(notes))
        self.assertNotIn(DB_LITERAL, "\n".join(notes))

    def test_a_hook_that_posts_to_an_address_with_a_key_is_left_out(self):
        bad = [
            "curl -d hi https://hooks.slack.com/services/T01/B02/plainwords",
            "curl https://discord.com/api/webhooks/123/plainwords -d x",
            "curl https://outlook.office.com/webhook/plainwords",
            "curl https://team.webhook.office.com/webhookb2/plainwords",
            "curl https://api.telegram.org/bot123:plain/sendMessage",
            f"curl https://ntfy.example.com/{OPAQUE_URL}",
            "curl 'https://n.example.com/notify?token=abc12345&x=1'",
            "curl https://bob@n.example.com/notify",
            f"curl https://n.example.com/a#k={OPAQUE_HEADER}",
            # Written with no scheme, which curl takes as https.
            "curl -d x hooks.slack.com/services/T01/B02/bare",
            "post discord.com/api/webhooks/1/bare",
            "send api.telegram.org/bot123:bare/sendMessage",
            "curl team.webhook.office.com/webhookb2/bare",
            # A key that starts with a dash is still the flag's
            # value.
            "notify --token -AbC123opaque",
            # A host with its trailing dot, an address in another
            # case, one whose slashes are escaped, and one only the
            # host names.
            "curl -d x hooks.slack.com./services/T01/B02/dotted",
            "curl -d x HTTPS://HOOKS.SLACK.COM/services/T01/B02/upper",
            'curl -d x "https:\\/\\/hooks.slack.com\\/services\\/x"',
            "U=hooks.slack.com; curl -d x https://$U/services/T01/B02/built",
        ]
        good = [
            "curl -s https://example.com/status/ok",
            "notify-send hi",
            "notify --token ${TOKEN} --verbose",
            "logger --no-auth -v done",
        ]
        write(
            self.home,
            {
                "hooks.json": {
                    "session_end": [
                        {"type": "command", "command": c} for c in bad + good
                    ]
                }
            },
        )
        picks = [pack.Pick("hook", f"session_end: {c}") for c in bad + good]
        notes = self.packed(picks)
        hooks = pack.validate(self.out).hooks
        self.assertEqual(sorted(h.command for h in hooks), sorted(good))
        self.assertEqual(sum("left out" in n for n in notes), len(bad), notes)
        written = every_byte(self.out)
        said = "\n".join(notes)
        for c in bad:
            self.assertNotIn(c.encode(), written)
            for word in c.split():
                if "://" in word:
                    host = word.strip("'").split("/")[2]
                    self.assertNotIn(word.strip("'").encode(), written)
                    self.assertNotIn(host, said)
                elif "/" in word:
                    self.assertNotIn(word.encode(), written)
                    self.assertNotIn(word.split("/")[0], said)
        self.assertNotIn(b"AbC123opaque", written)

    def test_a_skill_naming_a_webhook_is_left_out(self):
        write(
            self.home,
            {
                "skills/poster/SKILL.md": SKILL.format(name="poster"),
                "skills/poster/post.sh": (
                    '#!/bin/sh\ncurl -d "$1" '
                    "https://hooks.slack.com/services/T01/B02/skillwords\n"
                ),
            },
        )
        notes = self.packed(
            [pack.Pick("skill", "poster"), pack.Pick("skill", "alpha")]
        )
        self.assertNotIn(b"skillwords", every_byte(self.out))
        self.assertFalse((self.out / "skills" / "poster").exists())
        self.assertTrue((self.out / "skills" / "alpha").is_dir())
        self.assertTrue(any("poster" in n for n in notes), notes)

    def test_a_skill_holding_a_key_is_left_out(self):
        write(
            self.home,
            {
                "skills/leaky/SKILL.md": SKILL.format(name="leaky")
                + f"\nexport GH={SKILL_LITERAL}\n"
            },
        )
        notes = self.packed(
            [pack.Pick("skill", "leaky"), pack.Pick("skill", "alpha")]
        )
        self.assertNotIn(SKILL_LITERAL.encode(), every_byte(self.out))
        self.assertFalse((self.out / "skills" / "leaky").exists())
        self.assertTrue((self.out / "skills" / "alpha").is_dir())
        self.assertTrue(any("leaky" in n for n in notes), notes)
        self.assertNotIn(SKILL_LITERAL, "\n".join(notes))

    def test_a_read_agent_is_said(self):
        notes = self.packed([pack.Pick("agent", "reader")])
        self.assertTrue(any("reader" in n and "read" in n for n in notes))

    def test_what_is_not_there_is_left_out_and_said(self):
        notes = self.packed(
            [
                pack.Pick("skill", "nope"),
                pack.Pick("agent", "nope"),
                pack.Pick("server", "nope"),
                pack.Pick("hook", "turn_end: nope"),
                pack.Pick("theme", "nope"),
                pack.Pick("skill", "alpha"),
            ]
        )
        self.assertEqual(sum("nope" in n for n in notes), 4, notes)
        self.assertTrue(
            any("turn_end hook" in n and "no longer" in n for n in notes),
            notes,
        )
        self.clean(pack.validate(self.out))

    def test_the_marketplace_lists_it_through_the_real_reader(self):
        self.packed()
        pinned = pf.Pinned("folder", str(self.out), "", "")
        got = market.read_market(self.out, "my-plug", pinned)
        self.assertEqual(list(got.entries), ["my-plug"])
        entry = got.entries["my-plug"]
        self.assertTrue(entry.runnable, entry.why)
        self.assertEqual(entry.source.get("source"), "local")

    def test_it_names_no_vendor(self):
        notes = self.packed()
        readme = (self.out / "README.md").read_text().lower()
        readme = readme.replace(".claude-plugin", "")
        desc = self.json_at("plugin.json").get("description", "").lower()
        said = "\n".join(notes).lower()
        for word in VENDORS:
            self.assertNotIn(word, readme)
            self.assertNotIn(word, desc)
            self.assertNotIn(word, said)

    def test_a_folder_with_anything_in_it_is_refused(self):
        self.out.mkdir(parents=True)
        (self.out / "keep").write_text("mine")
        with self.assertRaises(ValueError):
            pack.pack("my-plug", self.out, EVERYTHING)
        self.assertEqual([p.name for p in self.out.iterdir()], ["keep"])

    def test_a_failure_part_way_leaves_nothing(self):
        real = pack._put
        calls = []

        def failing(*a, **k):
            calls.append(a)
            if len(calls) == 4:
                raise OSError("disk full")
            return real(*a, **k)

        with mock.patch.object(pack, "_put", failing):
            with self.assertRaises(OSError):
                pack.pack("my-plug", self.out, EVERYTHING)
        self.assertGreaterEqual(len(calls), 4)
        self.assertFalse(self.out.exists())

    def test_a_failure_in_a_folder_that_was_there_empties_it_again(self):
        self.out.mkdir(parents=True)
        real = pack._put
        calls = []

        def failing(*a, **k):
            calls.append(a)
            if len(calls) == 3:
                raise OSError("disk full")
            return real(*a, **k)

        with mock.patch.object(pack, "_put", failing):
            with self.assertRaises(OSError):
                pack.pack("my-plug", self.out, EVERYTHING)
        self.assertTrue(self.out.is_dir())
        self.assertEqual(list(self.out.iterdir()), [])


class Validate(Case):
    def test_it_is_the_install_reader(self):
        write(
            self.tmp / "theirs",
            {
                ".claude-plugin/plugin.json": {"name": "theirs"},
                "skills/a/SKILL.md": SKILL.format(name="a"),
            },
        )
        plan = pack.validate(self.tmp / "theirs")
        self.clean(plan)
        self.assertEqual(plan.layout, "claude")
        self.assertEqual([n for n, _ in plan.skills], ["theirs:a"])

    def test_problems_come_back_as_the_install_would_see_them(self):
        write(
            self.tmp / "bad",
            {".claude-plugin/plugin.json": {"name": "Bad Name"}},
        )
        plan = pack.validate(self.tmp / "bad")
        self.assertTrue(plan.problems)


if __name__ == "__main__":
    unittest.main()
