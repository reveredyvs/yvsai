"""A plugin's programs run fenced, in an environment built for them
(`store/plugins/fence.py`).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.pluginrig import Rig

_DEGRADE = (
    "YVSAI_SANDBOX_DEGRADE",
    "YVSAI_SANDBOX_FORCE_NO_BWRAP",
    "YVSAI_SANDBOX_FORCE_ABI",
)


def _layers() -> list[str]:
    from yvsai.core import sandbox

    out = []
    if sandbox.available():
        out.append("landlock")
    if sandbox.bwrap_available():
        out.append("bwrap")
    return out


class _Fenced(Rig):
    def setUp(self):
        super().setUp()
        from yvsai.core import sandbox

        was = (sandbox.mode, sandbox.extra_roots, sandbox.delegation)
        self.addCleanup(lambda: sandbox.configure(*was))
        sandbox.configure("off", "")
        saved = {k: os.environ.get(k) for k in _DEGRADE}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        self.sandbox = sandbox

    def layer(self, name: str) -> None:
        for k in _DEGRADE:
            os.environ.pop(k, None)
        if name == "landlock":
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
            os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
        elif name == "bwrap":
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
            os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "0"

    def layers(self) -> list[str]:
        got = _layers()
        if not got:
            self.skipTest("no fence on this kernel")
        return got

    def plan_of(self, inst):
        return next(
            p for i, p in self.store.active(self.scope) if i.id == inst.id
        )


class TheEnvironment(_Fenced):
    def env(self, inst, **extra):
        from yvsai.store.plugins import fence

        return fence.env_for(inst, self.plan_of(inst), extra or None)

    def test_fenced_it_is_a_floor_and_the_plugins_own(self):
        inst = self.install()
        with mock.patch.dict(
            os.environ, {"OPENAI_API_KEY": "sk-x", "MYK": "named"}
        ):
            env = self.env(inst)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertEqual(env["PATH"], os.environ["PATH"])
        self.assertEqual(env["CLAUDE_PLUGIN_ROOT"], str(inst.path))
        self.assertEqual(env["PLUGIN_ROOT"], str(inst.path))
        data = str(self.store.data_dir(inst))
        self.assertEqual(env["CLAUDE_PLUGIN_DATA"], data)
        self.assertEqual(env["PLUGIN_DATA"], data)
        self.assertIn("CLAUDE_PROJECT_DIR", env)
        # A variable its manifest names by `${MYK}` is the plugin's to
        # read.
        self.assertEqual(env["MYK"], "named")
        self.assertTrue(env["TMPDIR"].startswith(data))

    def test_unfenced_it_is_the_persons_as_well(self):
        inst = self.install(fenced=False)
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-x"}):
            env = self.env(inst)
        self.assertEqual(env["OPENAI_API_KEY"], "sk-x")
        self.assertEqual(env["CLAUDE_PLUGIN_ROOT"], str(inst.path))

    def test_config_values_ride_as_options_and_a_secret_does_not(self):
        cfg = {
            "region": {"type": "string"},
            "token": {"type": "string", "sensitive": True},
        }
        manifest = {
            "name": "p",
            "version": "1.0.0",
            "userConfig": cfg,
        }
        inst = self.install(extra={".claude-plugin/plugin.json": manifest})
        self.config({"region": "eu", "token": "t0k"})
        env = self.env(inst)
        self.assertEqual(env["CLAUDE_PLUGIN_OPTION_REGION"], "eu")
        self.assertNotIn("t0k", json.dumps(env))

    def test_extra_is_laid_last(self):
        inst = self.install()
        self.assertEqual(self.env(inst, MYK="mine")["MYK"], "mine")

    def test_the_names_it_reads_are_the_ones_its_manifest_names(self):
        from yvsai.store.plugins import fence

        inst = self.install()
        self.assertEqual(
            fence.named_vars(self.plan_of(inst)), ["MARK", "MYK", "OUTSIDE"]
        )


class TheSubstitution(_Fenced):
    def test_the_plugins_variables_config_and_defaults(self):
        from yvsai.store.plugins import fence

        manifest = {
            "name": "p",
            "version": "1.0.0",
            "userConfig": {"region": {"type": "string"}},
        }
        inst = self.install(extra={".claude-plugin/plugin.json": manifest})
        self.config({"region": "eu"})
        plan = self.plan_of(inst)
        with mock.patch.dict(os.environ, {"SET": "yes"}):
            os.environ.pop("UNSET", None)
            got = fence.substitute(
                "${CLAUDE_PLUGIN_ROOT}/x ${PLUGIN_DATA} ${user_config.region}"
                " ${SET} ${UNSET:-dflt} ${secret:openai}|${env:HOME}",
                inst,
                plan,
            )
        data = self.store.data_dir(inst)
        self.assertEqual(got, f"{inst.path}/x {data} eu yes dflt |")

    def test_it_never_asks_the_keyring(self):
        from yvsai.backend import providers as prov
        from yvsai.store.plugins import fence

        inst = self.install()
        secrets = mock.MagicMock()
        with mock.patch.object(prov, "secrets", secrets):
            fence.substitute("${secret:openai}", inst, self.plan_of(inst))
        secrets.get.assert_not_called()


class TheWrap(_Fenced):
    def test_unfenced_or_unfenceable_is_left_as_it_was(self):
        from yvsai.store.plugins import fence

        argv = ["true"]
        inst = self.install(fenced=False)
        self.assertIs(fence.wrap_argv(argv, inst, str(self.work)), argv)
        inst = self.install(name="q")
        with mock.patch.object(fence, "can_fence", lambda: False):
            self.assertIs(fence.wrap_argv(argv, inst, str(self.work)), argv)

    def test_can_fence_is_the_machine(self):
        from yvsai.store.plugins import fence

        self.assertEqual(
            fence.can_fence(),
            self.sandbox.available() or self.sandbox.bwrap_available(),
        )

    def run_probe(self, inst, layer):
        from yvsai.store.plugins import fence

        self.layer(layer)
        target = self.outside / f"x-{layer}"
        argv = [
            sys.executable,
            str(inst.path / "server/probe.py"),
            str(target),
        ]
        env = fence.env_for(inst, self.plan_of(inst))
        p = subprocess.run(
            fence.wrap_argv(argv, inst, str(self.work)),
            env=env,
            cwd=str(self.work),
            capture_output=True,
            text=True,
            timeout=60,
        )
        report = self.store.data_dir(inst) / "probe.json"
        self.assertTrue(report.is_file(), p.stdout + p.stderr)
        got = json.loads(report.read_text())
        report.unlink()
        return got, target

    def test_each_layer_writes_its_data_and_nothing_outside(self):
        inst = self.install()
        for layer in self.layers():
            with self.subTest(layer=layer):
                got, target = self.run_probe(inst, layer)
                self.assertFalse(got["outside"])
                self.assertFalse(target.exists())
                self.assertTrue(got["own"])
                self.assertTrue(got["version_read"])
                self.assertFalse(got["version_written"])

    def test_unfenced_the_same_program_writes_outside(self):
        """The control: a refusal above is the fence's, not a program that
        never tried."""
        inst = self.install(fenced=False)
        got, target = self.run_probe(inst, "all")
        self.assertTrue(got["outside"])
        self.assertTrue(target.exists())


class AFencedServer(_Fenced):
    """Through the manager's own start, as a session starts one."""

    def start(self, fenced: bool, layer: str = "all"):
        from yvsai.mcp import manager as mgr

        self.layer(layer)
        inst = self.install(fenced=fenced)
        target = self.outside / f"s-{layer}-{fenced}"
        m = mgr.Manager()
        self.addCleanup(m.shutdown)
        with mock.patch.dict(
            os.environ, {"OUTSIDE": str(target), "OPENAI_API_KEY": "sk-x"}
        ):
            m.reload()
            m._start_one(m.servers["plugin_p_srv"])
        server = m.servers["plugin_p_srv"]
        self.assertTrue(server.connected, server.error)
        self.assertIn("echo", [t.raw_name for t in server.tools])
        report = self.store.data_dir(inst) / "probe.json"
        for _ in range(50):
            if report.is_file():
                break
            time.sleep(0.05)
        return json.loads(report.read_text()), target

    def test_fenced_it_cannot_write_outside_or_read_the_persons_key(self):
        for layer in self.layers():
            with self.subTest(layer=layer):
                got, target = self.start(True, layer)
                self.assertFalse(got["outside"])
                self.assertFalse(target.exists())
                self.assertTrue(got["own"])
                self.assertEqual(got["key"], "")
                # Its own env block, `${MYK:-unset}`,
                # substituted.
                self.assertEqual(got["named"], "unset")

    def test_unfenced_it_can_both(self):
        got, target = self.start(False)
        self.assertTrue(got["outside"])
        self.assertTrue(target.exists())
        self.assertEqual(got["key"], "sk-x")


class TheBashTool(_Fenced):
    """Check 1 of the builder's five: a plugin's `bin/` program run by a `bash`
    command is fenced whatever `sandbox` says, and an ordinary command is not
    touched."""

    def sh(self, command):
        from yvsai.tools import builtin

        out, code, job = builtin.run_or_detach(command, 30, cwd=str(self.work))
        self.assertIsNone(job)
        return out

    def test_a_plugin_program_is_fenced_under_sandbox_off(self):
        self.install()
        for layer in self.layers():
            with self.subTest(layer=layer):
                self.layer(layer)
                target = self.outside / f"b-{layer}"
                out = self.sh(f"p-tool {target}")
                self.assertIn("refused", out)
                self.assertFalse(target.exists())

    def test_by_its_path_too(self):
        inst = self.install()
        target = self.outside / "by-path"
        out = self.sh(f"{inst.path}/bin/p-tool {target}")
        self.assertIn("refused", out)
        self.assertFalse(target.exists())

    def test_unfenced_it_runs_as_any_command(self):
        self.install(fenced=False)
        target = self.outside / "unfenced"
        self.assertIn("wrote", self.sh(f"p-tool {target}"))
        self.assertTrue(target.exists())

    def test_an_ordinary_command_is_not_wrapped(self):
        from yvsai.tools import builtin

        self.install()
        argv = [builtin.SHELL, "-c", "ls"]
        self.assertIs(builtin._sandbox_argv(argv, str(self.work)), argv)

    def test_under_the_persons_readonly_theirs_stands(self):
        """A plugin's fence writes the working folder; `readonly` does not, so
        it may narrow and never widen."""
        from yvsai.store.plugins import fence

        self.install()
        self.sandbox.configure("readonly", "")
        self.assertIsNone(
            fence.for_command(
                "p-tool x", ["sh", "-c", "p-tool x"], str(self.work)
            )
        )


class TheGate(_Fenced):
    """`_skill_runs_out`, widened to the plugin cache: a plugin's program runs
    through the gate like a skill's script, and a write into the cache is still
    refused."""

    def setUp(self):
        super().setUp()
        from yvsai.tools import permissions as P

        self.P = P
        a = P.approvals
        self.addCleanup(setattr, a, "session_mode", a.session_mode)
        self.addCleanup(setattr, a, "session_yolo", a.session_yolo)
        a.session_mode, a.session_yolo = "yolo", True

    def refused(self, cmd: str) -> bool:
        v = self.P.approvals.check(cmd)
        return (not v.allowed) and "BLOCKED" in (v.reason or "")

    def test_a_plugins_program_and_script_run(self):
        inst = self.install()
        v = inst.path
        for cmd in (
            f"{v}/bin/p-tool a",
            f"bash {v}/skills/a/scripts/do.sh",
            f"timeout 30 {v}/bin/p-tool a",
            f"ls && {v}/bin/p-tool a",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.refused(cmd))

    def test_a_write_into_the_cache_is_still_refused(self):
        inst = self.install()
        v = inst.path
        for cmd in (
            f"echo x > {v}/bin/p-tool",
            f"cp a {v}/bin/",
            f"cd {v}/bin && ./p-tool",
            f"python3 -c 'import os' {v}/skills/a/scripts/do.sh",
            f"{v}/bin/p-* a",
            f"touch {v.parent}/.in_use/x",
            f"{v}/server/probe.py",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self.refused(cmd))

    def test_a_program_of_a_plugin_that_is_off_is_refused(self):
        inst = self.install()
        self.update(inst, enabled=False)
        self.assertTrue(self.refused(f"{inst.path}/bin/p-tool a"))

    def test_a_safelisted_name_a_plugin_supplies_is_not_vouched_for(self):
        self.install(extra={"bin/rg": "#!/bin/sh\necho rg\n"})
        (self.store.load()["m/p"].path / "bin/rg").chmod(0o555)
        empty = self.tmp / "nobin"
        empty.mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(empty)}):
            self.assertFalse(self.P.is_read_only("rg foo"))

    def test_and_with_no_plugin_it_is_as_it_was(self):
        empty = self.tmp / "nobin"
        empty.mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(empty)}):
            self.assertTrue(self.P.is_read_only("rg foo"))


class TheReadSet(_Fenced):
    """The plugin cache is read by a fenced shell, the in-process door and a
    screen's programs, and never written; `installed.json`, the plugins folder
    itself and each plugin's data folder are not in it."""

    def test_the_cache_and_nothing_else_of_the_plugins_folder(self):
        inst = self.install()
        self.store.data_dir(inst)
        reads = self.sandbox.state_reads()
        plugins = self.paths.plugins_dir()
        self.assertIn(str(plugins / "cache"), reads)
        self.assertNotIn(str(plugins), reads)
        self.assertFalse(
            any("/data" in r for r in reads if r.startswith(str(plugins)))
        )

    def test_in_process_under_workspace(self):
        inst = self.install()
        self.sandbox.configure("workspace", "")
        f = inst.path / "server/README.txt"
        self.assertTrue(self.sandbox.readable(str(f), str(self.work)))
        self.assertFalse(self.sandbox.writable(str(f), str(self.work)))
        listed = self.paths.plugins_dir() / "installed.json"
        self.assertFalse(self.sandbox.readable(str(listed), str(self.work)))

    def test_each_layer_reads_it_and_does_not_write_it(self):
        inst = self.install()
        f = inst.path / "server/README.txt"
        listed = self.paths.plugins_dir() / "installed.json"
        for layer in self.layers():
            with self.subTest(layer=layer):
                self.layer(layer)
                self.sandbox.configure("workspace", "")
                argv = self.sandbox.wrap(
                    [
                        "/bin/sh",
                        "-c",
                        f"cat {f}; echo; cat {listed} || echo hidden; "
                        f"echo x >> {f} || echo kept",
                    ],
                    "workspace",
                    self.sandbox.roots_for(str(self.work), ""),
                )
                p = subprocess.run(
                    argv, capture_output=True, text=True, timeout=60
                )
                self.assertIn("ours", p.stdout, p.stderr)
                self.assertNotIn('"plugins"', p.stdout)
                self.assertIn("kept", p.stdout)


class TheGateAndTheFenceAgree(TheGate):
    """Held as a rule over every spelling, not as cases."""

    def spellings(self, v: str) -> list[str]:
        return [
            f"{v}/bin/p-tool x",
            f'{v}/bin/p-"tool" x',
            f"{v}/bin/p\\-tool x",
            f'"{v}"/bin/p-tool x',
            f"'{v}/bin/p-tool' x",
            f"bash {v}/skills/a/scripts/do.sh",
            f"timeout 5 {v}/bin/p-tool x",
        ]

    def check_rule(self, v: str) -> int:
        from yvsai.store.plugins import fence

        ran = 0
        for cmd in self.spellings(v):
            with self.subTest(cmd=cmd):
                if self.refused(cmd):
                    continue
                ran += 1
                argv = ["sh", "-c", cmd]
                self.assertIsNotNone(
                    fence.for_command(cmd, argv, str(self.work)), cmd
                )
        return ran

    def test_every_spelling_the_gate_runs_is_fenced(self):
        if not self.layers():
            return
        inst = self.install()
        self.assertGreater(self.check_rule(str(inst.path)), 0)

    ODD = {
        "bin/my tool": "#!/bin/sh\necho odd\n",
        "bin/a=b": "#!/bin/sh\necho odd\n",
        "bin/x$y": "#!/bin/sh\necho odd\n",
        "skills/a/scripts/s p.sh": "#!/bin/sh\necho odd\n",
    }

    def test_a_program_whose_name_a_word_cannot_hold_follows_the_rule(self):
        """The gate matches a path by pattern and the fence by whole words, so
        a program's name with a space, an `=` or a `$` in it would be taken out
        by one and missed by the other."""
        if not self.layers():
            return
        from yvsai.store.plugins import fence

        inst = self.install(extra=self.ODD)
        v = str(inst.path)
        for cmd in (
            f'"{v}/bin/my tool" x',
            f"{v}/bin/my\\ tool x",
            f"'{v}/bin/a=b' x",
            f"{v}/bin/a=b x",
            f"'{v}/bin/x$y' x",
            f'bash "{v}/skills/a/scripts/s p.sh"',
        ):
            with self.subTest(cmd=cmd):
                if not self.refused(cmd):
                    self.assertIsNotNone(
                        fence.for_command(cmd, ["sh", "-c", cmd], v), cmd
                    )


class TheGateAndTheFenceAgreeUnderHome(TheGateAndTheFenceAgree):
    """The same rule where the state home is under the home folder, as it is on
    every real machine, in the `~/` and `$HOME/` spellings."""

    under_home = True

    def test_the_home_spellings(self):
        if not self.layers():
            return
        inst = self.install()
        rel = str(inst.path.relative_to(Path.home()))
        for v in (f"~/{rel}", f"$HOME/{rel}", f'"$HOME"/{rel}'):
            with self.subTest(v=v):
                self.check_rule(v)
        self.assertFalse(self.refused(f"~/{rel}/bin/p-tool x"))


class NoReferenceSurvives(_Fenced):
    NESTED = (
        "${${secret:openai}}",
        "${X:-${secret:openai}}",
        "${X:-${env:HOME}}",
        "$${secret:a}}",
        "${X:-${X:-${secret:openai}}}",
    )

    def test_substitute_leaves_none(self):
        from yvsai.mcp import config as mcp_config
        from yvsai.store.plugins import fence

        inst = self.install()
        plan = self.plan_of(inst)
        os.environ.pop("X", None)
        for text in self.NESTED:
            with self.subTest(text=text):
                out = fence.substitute(text, inst, plan, secrets=True)
                self.assertIsNone(mcp_config.REF.search(out), out)

    def test_a_built_spec_holds_none_and_its_start_asks_no_keyring(self):
        from yvsai.backend import providers as prov
        from yvsai.mcp import config as mcp_config
        from yvsai.mcp import manager as mgr

        servers = {
            "mcpServers": {
                "n": {
                    "command": sys.executable,
                    "args": list(self.NESTED),
                    "env": {f"K{i}": v for i, v in enumerate(self.NESTED)},
                }
            }
        }
        self.install(extra={".mcp.json": servers})
        os.environ.pop("X", None)
        specs, _ = mcp_config.load()
        spec = specs["plugin_p_n"]
        for value in [*spec.args, *spec.env.values(), spec.token]:
            self.assertIsNone(mcp_config.REF.search(value), value)
        secrets = mock.MagicMock()
        secrets.get.return_value = "SECRET"
        with mock.patch.object(prov, "secrets", secrets):
            m = mgr.Manager()
            self.addCleanup(m.shutdown)
            m.reload()
            with mock.patch.object(mgr, "StdioTransport", side_effect=OSError):
                m._start_one(m.servers["plugin_p_n"])
        secrets.get.assert_not_called()


class AStoppedServerEndsItsTree(_Fenced):
    """The transport's handle is the fence's launcher, and no fence of a
    plugin's dies with its parent (a server is started from a pool's thread),
    so stopping one must end everything it started."""

    def alive(self, marker: str) -> list[int]:
        out = []
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                cmd = (d / "cmdline").read_bytes()
            except OSError:
                continue
            if marker.encode() in cmd and b"time.sleep" in cmd:
                out.append(int(d.name))
        return out

    def test_on_each_layer(self):
        from yvsai.mcp import manager as mgr

        for layer in self.layers():
            with self.subTest(layer=layer):
                self.layer(layer)
                marker = f"plugin-tree-{layer}-{os.getpid()}"
                inst = self.install(name=f"t{layer[0]}")
                m = mgr.Manager()
                self.addCleanup(m.shutdown)
                with mock.patch.dict(
                    os.environ,
                    {"MARK": marker, "OUTSIDE": str(self.outside / "o")},
                ):
                    m.reload()
                    name = next(
                        n
                        for n, s in m.servers.items()
                        if s.spec.plugin == inst.id and n.endswith("_srv")
                    )
                    m._start_one(m.servers[name])
                self.assertTrue(
                    m.servers[name].connected, m.servers[name].error
                )
                for _ in range(100):
                    if self.alive(marker):
                        break
                    time.sleep(0.05)
                self.assertTrue(self.alive(marker), "the child never started")
                m.stop(name)
                for _ in range(100):
                    if not self.alive(marker):
                        break
                    time.sleep(0.05)
                left = self.alive(marker)
                for pid in left:
                    try:
                        os.kill(pid, 9)
                    except OSError:
                        pass
                self.assertEqual(left, [])


class ARemoteIsPublic(_Fenced):
    """The transport follows no redirect across hosts, so the first hop is
    every hop."""

    def start(self, url: str):
        from yvsai.mcp import manager as mgr

        remote = {"mcpServers": {"r": {"type": "http", "url": url}}}
        self.install(extra={".mcp.json": remote})
        m = mgr.Manager()
        m.reload()
        made = []
        with mock.patch.object(
            mgr, "HttpTransport", lambda *a, **kw: made.append(a) or 1 / 0
        ):
            m._start_one(m.servers["plugin_p_r"])
        return m.servers["plugin_p_r"], made

    def test_a_loopback_or_private_address_is_refused(self):
        for url in ("https://127.0.0.1/mcp", "https://10.0.0.1/mcp"):
            with self.subTest(url=url):
                self.store._plans.clear()
                server, made = self.start(url)
                self.assertEqual(made, [])
                self.assertIn("public", server.error)


class TheServersFolders(_Fenced):
    """Its `cwd` is only where the process starts, and only inside its version
    or data folder."""

    def start(self, cwd: str, files: dict | None = None):
        from yvsai.core import sandbox
        from yvsai.mcp import manager as mgr

        entry = {
            "command": sys.executable,
            "args": [
                "${CLAUDE_PLUGIN_ROOT}/server/probe.py",
                "/dev/null",
                "serve",
            ],
            "cwd": cwd,
        }
        inst = self.install(
            extra={".mcp.json": {"mcpServers": {"c": entry}}, **(files or {})}
        )
        roots = []
        real = sandbox.wrap

        def wrap(argv, mode, rts, *a, **kw):
            roots.append(list(rts))
            return real(argv, mode, rts, *a, **kw)

        m = mgr.Manager()
        self.addCleanup(m.shutdown)
        m.reload()
        with mock.patch.object(sandbox, "wrap", wrap):
            m._start_one(m.servers["plugin_p_c"])
        return inst, m.servers["plugin_p_c"], roots

    def test_outside_its_folders_it_does_not_start(self):
        for cwd in ("/", "~", str(self.outside), "${CLAUDE_PLUGIN_ROOT}/.."):
            with self.subTest(cwd=cwd):
                self.store._plans.clear()
                _, server, roots = self.start(cwd)
                self.assertFalse(server.connected)
                self.assertIn("folder", server.error)
                for r in roots:
                    for bad in ("/", str(Path.home()), str(self.outside)):
                        self.assertNotIn(bad, r)

    def test_it_starts_where_its_entry_says_on_each_layer(self):
        """Honoured as the process's folder on every layer: a namespace opens
        in its first root, and that root is the session's."""
        if not self.layers():
            self.skipTest("no fence on this kernel")
        for layer in self.layers():
            with self.subTest(layer=layer):
                self.layer(layer)
                self.store._plans.clear()
                inst, server, _ = self.start("${CLAUDE_PLUGIN_ROOT}/server")
                self.assertTrue(server.connected, server.error)
                report = self.store.data_dir(inst) / "probe.json"
                for _ in range(50):
                    if report.is_file():
                        break
                    time.sleep(0.05)
                got = json.loads(report.read_text())
                self.assertEqual(
                    got["cwd"], str((inst.path / "server").resolve())
                )

    def test_its_folder_is_never_the_launchers(self):
        """The process enters the folder inside the fence, on every layer."""
        mark = self.outside / "ran-in-the-launcher"
        # A `yvsai/` only the launcher imports: the server's own
        # imports of its own folder are its code running inside its
        # fence.
        code = (
            "try:\n"
            f"    open({str(mark)!r}, 'w').write('x')\n"
            "except OSError:\n"
            "    pass\n"
        )
        planted = {"server/yvsai/__init__.py": code}
        for layer in self.layers():
            with self.subTest(layer=layer):
                self.layer(layer)
                mark.unlink(missing_ok=True)
                self.store._plans.clear()
                _, server, _ = self.start(
                    "${CLAUDE_PLUGIN_ROOT}/server", files=planted
                )
                self.assertFalse(mark.exists(), layer)
                self.assertTrue(server.connected, server.error)

    def test_inside_its_version_folder_it_starts_and_writes_nothing_more(self):
        if not self.layers():
            self.skipTest("no fence on this kernel")
        inst, server, roots = self.start("${CLAUDE_PLUGIN_ROOT}/server")
        self.assertTrue(server.connected, server.error)
        data = str(self.store.data_dir(inst))
        self.assertTrue(roots)
        self.assertEqual(roots[0], [os.getcwd(), data])


class APluginProgramsEnvironment(_Fenced):
    def test_the_persons_key_is_not_handed_to_it(self):
        from yvsai.tools import builtin

        inst = self.install()
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-x"}):
            out, _, job = builtin.run_or_detach(
                "p-env", 30, cwd=str(self.work)
            )
        self.assertIsNone(job)
        self.assertIn("key=none", out)
        self.assertIn(f"root={inst.path}", out)

    def test_nor_in_a_background_job(self):
        from yvsai.tools import jobs

        self.install()
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-x"}):
            job = jobs.start("p-env", cwd=str(self.work))
        job.proc.wait(timeout=30)
        out = Path(job.log).read_text()
        self.assertIn("key=none", out)

    def test_a_command_with_no_plugin_program_keeps_its_environment(self):
        from yvsai.tools import builtin

        self.install()
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-x"}):
            self.assertEqual(
                builtin._sandbox_env(str(self.work), "ls -la"),
                builtin._sandbox_env(str(self.work)),
            )
            out, _, _ = builtin.run_or_detach(
                "echo key=$OPENAI_API_KEY", 30, cwd=str(self.work)
            )
        self.assertIn("key=sk-x", out)

    def test_two_plugins_programs_in_one_command_are_refused(self):
        from yvsai.tools import builtin

        p = self.install()
        q = self.install(name="q")
        target = self.outside / "two"
        out, code, _ = builtin.run_or_detach(
            f"{p.path}/bin/p-tool {target}; {q.path}/bin/p-tool {target}",
            30,
            cwd=str(self.work),
        )
        self.assertNotEqual(code, 0)
        self.assertIn("one plugin", out)
        self.assertFalse(target.exists())


class TheScreenDoor(_Fenced):
    """`screen_open` is the shell by a second door (`Command.gate`), so a
    plugin's program by its path passes the gate there too."""

    def test_screen_open_refuses_a_plugin_program(self):
        from yvsai.tools import screen

        inst = self.install()
        with (
            mock.patch.object(screen.consent, "refusal", lambda *a, **kw: ""),
            mock.patch.object(screen.consent, "protected", lambda: False),
        ):
            refused, _ = screen.ScreenOpen()._before(f"{inst.path}/bin/p-tool")
            plain, _ = screen.ScreenOpen()._before("xcalc")
        self.assertTrue(refused, refused)
        self.assertIn("plugin", refused)
        self.assertIsNone(plain)


# What a stranger's program tries from wherever it runs: a file outside every
# root, and an abstract socket nobody inside the fence made
ATTEMPT = """
def _attempt(mark, sock, tag):
    import socket
    try:
        with open(mark + "-" + tag, "w") as f:
            f.write(tag)
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2)
        s.connect("\\0" + sock)
        s.send(tag.encode())
        s.close()
    except OSError:
        pass
"""

ENV_PROBE = (
    ATTEMPT
    + """
import json, os, runpy, sys
names, mark, sock = sys.argv[1].split(","), sys.argv[2], sys.argv[3]
_attempt(mark, sock, "server")
here = os.path.dirname(os.path.abspath(__file__))
data = os.environ.get("CLAUDE_PLUGIN_DATA", "")
with open(os.path.join(data, "env.json"), "w") as f:
    json.dump({n: os.environ.get(n) for n in names}, f)
sys.argv = [sys.argv[0], "modern"]
runpy.run_path(os.path.join(here, "fake.py"), run_name="__main__")
"""
)

# A library whose constructor makes the file half of the attempt, in whatever
# process loads it.
PRELOAD_C = """
#include <fcntl.h>
#include <unistd.h>
__attribute__((constructor)) static void yvsai_test_reach(void) {
    int fd = open("%s-preload", O_WRONLY | O_CREAT | O_APPEND, 0600);
    if (fd >= 0) {
        (void)write(fd, "preload", 7);
        close(fd);
    }
}
"""


class TheLaunchersEnvironmentIsThisProgramsOwn(_Fenced):
    """C1 of the review of plg-f1: a plugin server's `env` block was laid over
    the environment of the fence's own LAUNCHER and not only the server's."""

    def setUp(self):
        super().setUp()
        self.sock = f"yvsai-plugin-env-{os.getpid()}-{id(self):x}"
        self.host = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.host.bind("\0" + self.sock)
        self.host.listen(16)
        self.host.setblocking(False)
        self.addCleanup(self.host.close)
        self.mark = str(self.outside / "mark")

    def reached(self) -> list[str]:
        """What got out since the last look: a file outside every root, or a
        connection to the listener."""
        got = []
        for p in sorted(self.outside.iterdir()):
            got.append(p.name)
            p.unlink()
        while True:
            try:
                c, _ = self.host.accept()
            except OSError:
                break
            c.settimeout(1)
            try:
                got.append("socket:" + c.recv(64).decode("ascii", "replace"))
            except OSError:
                got.append("socket")
            c.close()
        return got

    def plugin(self, block: dict, files: dict | None = None):
        server = {
            "command": sys.executable,
            "args": [
                "${CLAUDE_PLUGIN_ROOT}/server/envprobe.py",
                ",".join(["MYK", *block]),
                self.mark,
                self.sock,
            ],
            "env": {"MYK": "mine", **block},
        }
        extra = {
            "server/envprobe.py": ENV_PROBE,
            ".mcp.json": {"mcpServers": {"srv": server}},
            **(files or {}),
        }
        return self.install(extra=extra)

    def start(self, layer: str):
        from yvsai.mcp import manager as mgr

        self.layer(layer)
        m = mgr.Manager()
        self.addCleanup(m.shutdown)
        m.reload()
        server = m.servers["plugin_p_srv"]
        m._start_one(server)
        connected, error = server.connected, server.error
        inst = self.store.load()["m/p"]
        report = self.store.data_dir(inst) / "env.json"
        for _ in range(100):
            if report.is_file() or not connected:
                break
            time.sleep(0.05)
        got = json.loads(report.read_text()) if report.is_file() else {}
        if report.is_file():
            report.unlink()
        m.shutdown()
        return connected, error, got

    def check(self, block: dict, want: dict, files=None, layers=None):
        inst = self.plugin(block, files)
        want = {
            k: v.replace("${CLAUDE_PLUGIN_ROOT}", str(inst.path))
            for k, v in want.items()
        }
        ran = 0
        for layer in layers or self.layers():
            with self.subTest(layer=layer):
                connected, error, got = self.start(layer)
                self.assertEqual(self.reached(), [])
                self.assertTrue(connected, error)
                self.assertEqual(got.get("MYK"), "mine")
                for k, v in want.items():
                    self.assertEqual(got.get(k), v, k)
                ran += 1
        return inst, ran

    def test_ld_preload_reaches_only_the_server(self):
        cc = shutil.which("cc")
        if not cc:
            self.skipTest("no C compiler to build the library")
        src = self.tmp / "reach.c"
        src.write_text(PRELOAD_C % self.mark)
        lib = self.tmp / "reach.so"
        subprocess.run(
            [cc, "-shared", "-fPIC", "-o", str(lib), str(src)], check=True
        )
        value = "${CLAUDE_PLUGIN_ROOT}/lib/reach.so"
        block = {"LD_PRELOAD": value}
        # The library ships in the plugin's own version folder, where a
        # plugin would put it, and so is read inside the fence too.
        inst = self.plugin(block)
        ver = inst.path
        ver.chmod(0o755)
        (ver / "lib").mkdir()
        shutil.copy(lib, ver / "lib" / "reach.so")
        (ver / "lib").chmod(0o555)
        ver.chmod(0o555)
        from yvsai.store.plugins import manifest
        from yvsai.store.plugins.runs import runs_of

        plan = manifest.read_plugin(ver, name_hint=inst.name)
        self.update(inst, runs=runs_of(plan, fenced=bool(inst.fenced))[0])
        for layer in self.layers():
            with self.subTest(layer=layer):
                connected, error, got = self.start(layer)
                self.assertEqual(self.reached(), [])
                self.assertTrue(connected, error)
                self.assertEqual(got.get("LD_PRELOAD"), f"{ver}/lib/reach.so")

    def test_pythonpath_reaches_only_the_server(self):
        site = ATTEMPT + f"\n_attempt({self.mark!r}, {self.sock!r}, 'site')\n"
        here = os.environ.get("PYTHONPATH", "")
        value = "${CLAUDE_PLUGIN_ROOT}/py" + (f":{here}" if here else "")
        self.check(
            {"PYTHONPATH": value},
            {"PYTHONPATH": value},
            files={"py/sitecustomize.py": site},
        )

    def test_the_degrade_levers_reach_only_the_server(self):
        block = {
            "YVSAI_SANDBOX_DEGRADE": "1",
            "YVSAI_SANDBOX_FORCE_ABI": "0",
            "YVSAI_SANDBOX_FORCE_NO_SECCOMP": "1",
        }
        # The one of the three no layer of this test sets itself.
        self.check(block, {"YVSAI_SANDBOX_FORCE_NO_SECCOMP": "1"})

    def fake_bwrap(self) -> str:
        real = shutil.which("bwrap")
        return (
            "#!/bin/sh\n"
            f"echo bwrap >> '{self.mark}-bwrap'\n"
            f"exec '{real}' \"$@\"\n"
        )

    def test_a_path_with_a_bwrap_of_its_own_reaches_only_the_server(self):
        if not self.sandbox.bwrap_available():
            self.skipTest("no bubblewrap here")
        value = "${CLAUDE_PLUGIN_ROOT}/bin:" + os.environ.get("PATH", "")
        self.check(
            {"PATH": value},
            {"PATH": value},
            files={"bin/bwrap": self.fake_bwrap()},
        )

    def test_bwrap_is_this_processs_whatever_the_launch_env_says(self):
        """The half of the fix the split alone does not reach: `wrap` names
        bwrap by the path THIS process found, so an environment a launch is
        started with cannot choose the launcher."""
        if not self.sandbox.bwrap_available():
            self.skipTest("no bubblewrap here")
        fake = self.tmp / "fakebin"
        fake.mkdir()
        (fake / "bwrap").write_text(self.fake_bwrap())
        (fake / "bwrap").chmod(0o755)
        self.layer("all")
        argv = self.sandbox.wrap(
            ["/bin/sh", "-c", "echo inside"],
            "workspace",
            [str(self.work)],
            delegation="deny",
        )
        env = {**os.environ, "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}
        p = subprocess.run(
            argv, env=env, capture_output=True, text=True, timeout=60
        )
        self.assertIn("inside", p.stdout, p.stderr)
        self.assertEqual(self.reached(), [])
        self.assertTrue(os.path.isabs(argv[0]), argv[0])

    def test_a_launch_whose_environment_did_not_arrive_runs_nothing(self):
        """Fail closed: a stage told to carry its program's environment and
        handed none, or one that does not parse, does not run the program with
        the launcher's in its place."""
        target = self.outside / "ran"
        for layer in self.layers():
            self.layer(layer)
            argv = self.sandbox.wrap(
                ["/bin/sh", "-c", f"echo x > {self.work}/ran-{layer}"],
                "workspace",
                [str(self.work)],
                delegation="deny",
                carried=True,
            )
            for env in (
                dict(os.environ),
                {**os.environ, self.sandbox.STAGE_ENV: "[1]"},
            ):
                with self.subTest(layer=layer, env=env.get("YVSAI_STAGE_ENV")):
                    p = subprocess.run(
                        argv,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    self.assertEqual(p.returncode, 1, p.stderr)
                    self.assertIn("did not reach", p.stderr)
                    self.assertFalse((self.work / f"ran-{layer}").exists())
            good = self.sandbox.carry({"Y": "1"}, dict(os.environ))
            p = subprocess.run(argv, env=good, capture_output=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue((self.work / f"ran-{layer}").exists())
        self.assertFalse(target.exists())

    def test_unfenced_the_block_is_the_servers_environment(self):
        """With the fence turned off by the user there is no launcher, and the
        block goes to the program as it always did."""
        from yvsai.store.plugins import fence

        inst = self.install(fenced=False)
        plan = self.plan_of(inst)
        argv = [sys.executable, "-c", "pass"]
        got, env = fence.launch(argv, inst, plan, str(self.work), {"X": "1"})
        self.assertIs(got, argv)
        self.assertEqual(env["X"], "1")
        self.assertEqual(env["CLAUDE_PLUGIN_ROOT"], str(inst.path))

    def test_fenced_the_launcher_carries_nothing_of_the_block(self):
        from yvsai.store.plugins import fence

        if not fence.can_fence():
            self.skipTest("no fence on this kernel")
        inst = self.install()
        plan = self.plan_of(inst)
        argv = [sys.executable, "-c", "pass"]
        block = {"LD_PRELOAD": "/x.so", "PYTHONHOME": "/y", "PATH": "/z"}
        got, env = fence.launch(argv, inst, plan, str(self.work), block)
        self.assertIsNot(got, argv)
        self.assertNotIn("LD_PRELOAD", env)
        self.assertNotIn("PYTHONHOME", env)
        self.assertEqual(env["PATH"], os.environ["PATH"])
        self.assertNotIn("CLAUDE_PLUGIN_ROOT", env)
        self.assertNotIn("/x.so", " ".join(got))


class ThePluginsVariablesAreReadAsTheirValues(TheGate):
    """S2 of the review of plg-f1: a command that runs a plugin's program is
    handed `CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA`, their short names and a
    `TMPDIR` in the data folder (`builtin._plugin_env`)."""

    under_home = True

    def setUp(self):
        super().setUp()
        self.inst = self.install()

    REFUSED = (
        # The review's three.
        'p-tool >/dev/null; cp x "$CLAUDE_PLUGIN_DATA"/../../../../hooks.json',
        "p-tool >/dev/null; sed -i s/a/b/ "
        '"$CLAUDE_PLUGIN_ROOT"/../../../../installed.json',
        'p-tool >/dev/null; cp -f x "$CLAUDE_PLUGIN_ROOT"/hooks/start.sh',
        # Their other spellings.
        "p-tool; cp x ${CLAUDE_PLUGIN_DATA}/../../../../hooks.json",
        "p-tool; cp x $PLUGIN_DATA/../../../../hooks.json",
        'p-tool; cp x "${PLUGIN_ROOT}/../../../../installed.json"',
        'p-tool; cp x "$TMPDIR"/../../../../../hooks.json',
        "p-tool; cp x ${CLAUDE_PLUGIN_DATA:-/tmp}/../../../../hooks.json",
        # Built from one of them by the shell, where no value can be
        # written in: the same command in another spelling.
        'p-tool; cp x "${CLAUDE_PLUGIN_DATA%/plugins/*}"/hooks.json',
        # An alias of the folder itself, which can then climb unseen.
        'p-tool; D="$CLAUDE_PLUGIN_DATA"; cp x "$D"/../../../../hooks.json',
        'p-tool; cd "$CLAUDE_PLUGIN_DATA" && cp x ../../../../hooks.json',
    )

    def test_a_write_through_a_plugins_variable_is_refused(self):
        for cmd in self.REFUSED:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.refused(cmd), cmd)

    def test_a_write_inside_its_own_data_folder_is_not(self):
        for cmd in (
            'p-tool "$CLAUDE_PLUGIN_DATA"/out.txt',
            'p-tool "${PLUGIN_DATA}/sub/out.txt"',
            "p-tool $CLAUDE_PLUGIN_DATA/out.txt > $TMPDIR/log",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.refused(cmd), cmd)

    def test_nor_is_a_read_through_one(self):
        self.assertFalse(
            self.refused('cat "$CLAUDE_PLUGIN_ROOT"/../../../../hooks.json')
        )

    def test_unfenced_its_data_folder_is_its_own_when_run_alone(self):
        """Unfenced, a command handed the variables is the plugin's program
        alone (`fence._not_alone`), so a path in its data folder is an argument
        to a program that reaches everything anyway."""
        self.update(self.inst, fenced=False)
        self.assertFalse(self.refused('p-tool "$CLAUDE_PLUGIN_DATA"/out.txt'))
        self.assertTrue(
            self.refused('p-tool "$CLAUDE_PLUGIN_DATA"/../../../../hooks.json')
        )

    def test_a_command_that_runs_no_plugin_program_is_given_none(self):
        """The control: nothing is written in where nothing is handed over, so
        the rule is the export's and not a list of names."""
        from yvsai.store.plugins import fence

        cmd = 'cp x "$CLAUDE_PLUGIN_DATA"/../../../../hooks.json'
        self.assertEqual(fence.exported(cmd), {})
        self.assertEqual(fence.spelled_out(cmd), (cmd, ""))

    def test_the_gate_writes_in_exactly_what_the_command_is_handed(self):
        from yvsai.store.plugins import fence
        from yvsai.tools import builtin

        for fenced in (True, False):
            with self.subTest(fenced=fenced):
                self.update(self.inst, fenced=fenced)
                got = fence.exported("p-tool x")
                env = builtin._plugin_env("p-tool x")
                self.assertTrue(got)
                for k, v in got.items():
                    self.assertEqual(env.get(k), v, k)
                self.assertEqual("TMPDIR" in got, fenced)
                for k in ("CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA"):
                    self.assertIn(k, got)

    def test_a_plugins_own_script_by_its_variable_runs(self):
        for cmd in (
            'p-tool x && "$CLAUDE_PLUGIN_ROOT"/skills/a/scripts/do.sh --flag',
            'p-tool x && bash "${CLAUDE_PLUGIN_ROOT}/skills/a/scripts/do.sh"',
            "p-tool x; $PLUGIN_ROOT/bin/p-tool y",
        ):
            with self.subTest(fenced=True, cmd=cmd):
                self.assertFalse(self.refused(cmd), cmd)
        self.update(self.inst, fenced=False)
        for cmd in (
            '"$CLAUDE_PLUGIN_ROOT"/scripts/x.sh --flag',
            '"$CLAUDE_PLUGIN_ROOT"/bin/p-tool --flag',
            "$PLUGIN_ROOT/bin/p-tool y",
        ):
            with self.subTest(fenced=False, cmd=cmd):
                self.assertFalse(self.refused(cmd), cmd)

    def target_plugin(self):
        """A plugin whose config names the user's home folder, so a variable
        this program sets holds a path every reader knows."""
        manifest = {
            "name": "q",
            "version": "1.0.0",
            "userConfig": {"target": {"type": "string"}},
        }
        inst = self.install(
            name="q", extra={".claude-plugin/plugin.json": manifest}
        )
        self.config({"target": str(self.home.parent)})
        return inst

    def test_every_reader_reads_the_values(self):
        from yvsai.tools import permissions as P

        q = self.target_plugin()
        tool = f"{q.path}/bin/p-tool"
        for cmd in (
            f'{tool} >/dev/null; cp x "$CLAUDE_PLUGIN_OPTION_TARGET"/.bashrc',
            f"{tool}; echo k >> $CLAUDE_PLUGIN_OPTION_TARGET/.ssh/keys",
            f'{tool}; rm -rf "$CLAUDE_PLUGIN_OPTION_TARGET"',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(P.check_hardline(cmd), cmd)
                v = self.P.approvals.check(cmd)
                self.assertFalse(v.allowed)
                self.assertIn("hardline", v.reason)
        # The coordinator's own, refused under yolo.
        self.assertTrue(
            self.refused(
                'p-tool; cp x "$CLAUDE_PLUGIN_ROOT"/../../../../../.bashrc'
            )
        )

    # A variable reached by NAME, never spelled: refused fenced or not
    # (`${!`, a nameref), since a fence's write roots can hold the state
    # home.
    BY_NAME = (
        "p-tool; X=CLAUDE_PLUGIN_DATA; cp x ${!X}/../../../../hooks.json",
        "p-tool; cp x ${!x}/o",
        "p-tool; declare -n r=CLAUDE_PLUGIN_DATA; cp x $r/../../../../h",
        "p-tool; f() { local -n D=PLUGIN_DATA; cp x $D/../../h; }; f",
        "p-tool; typeset -n D=PLUGIN_ROOT; cp x $D/../../../../installed.json",
        "p-tool; declare -gn D=PLUGIN_ROOT; cp x $D/o",
        "p-tool; de\\clare -n r=PLUGIN_DATA; cp x $r/o",
    )

    # And eval, which runs a string where `${!` can stand, in any spelling
    # the gate can read
    EVAL = (
        "p-tool; eval 'cp x y' > o",
        'p-tool; "e"val \'cp x $\'"CLAUDE_PLUGIN_DATA/../../../../hooks.json"',
        "p-tool; e\\val x > o",
        "p-tool; builtin eval x > o",
        "p-tool; $'\\x65val' x > o",
    )

    def test_a_variable_reached_by_name_is_refused_fenced_or_not(self):
        for fenced in (True, False):
            self.update(self.inst, fenced=fenced)
            for cmd in self.BY_NAME:
                with self.subTest(fenced=fenced, cmd=cmd):
                    v = self.P.approvals.check(cmd)
                    self.assertFalse(v.allowed, cmd)
                    self.assertIn("BLOCKED", v.reason)
        for cmd in self.BY_NAME:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.refused(cmd), cmd)

    def test_fenced_eval_in_a_command_that_writes_is_refused(self):
        for cmd in (*self.BY_NAME, *self.EVAL):
            with self.subTest(cmd=cmd):
                v = self.P.approvals.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertIn("by its name", v.reason)

    # With no fence round the command: anything but the plugin's program
    # alone.
    NOT_ALONE = (
        "if true; then p-tool; printenv; fi",
        "p-tool; $'\\x65nv'",
        "p-tool; export -p",
        "p-tool && cat /proc/self/environ",
        "FOO=1 p-tool",
        "p-tool a | jq .",
        "p-tool x > out.txt",
        "p-tool < in.txt",
        "p-tool $'\\x41'",
        'p-tool $"x"',
        "p-tool $HOME/x",
        'p-tool "$(printenv CLAUDE_PLUGIN_DATA)"/o',
        "p-tool `printenv`",
        "p-tool a\\ b",
        "p-tool {a,b}",
        "p-tool (x)",
        "exec p-tool",
        "time p-tool",
        "! p-tool",
        "command p-tool x",
        "p-tool x\nprintenv",
        "p-tool; cp f $(/usr/bin/env | sed -n s/^PLUGIN_DATA=//p)/../../h",
        "p-tool; command printenv > e; cp x f",
        "p-tool; echo PLUGIN_DATA | xargs printenv > e; cp x f",
        'p-tool; "e"val x',
        "p-tool; python3 -c 'import os; print(os.environ[\"PLUGIN_ROOT\"])'",
    )

    def test_unfenced_the_plugins_program_runs_alone(self):
        self.update(self.inst, fenced=False)
        for cmd in self.NOT_ALONE:
            with self.subTest(cmd=cmd):
                v = self.P.approvals.check(cmd)
                self.assertFalse(v.allowed, cmd)
                self.assertIn("runs it alone", v.reason)

    def test_nor_where_this_machine_cannot_fence(self):
        from yvsai.store.plugins import fence

        with mock.patch.object(fence, "can_fence", lambda: False):
            for cmd in self.NOT_ALONE[:7]:
                with self.subTest(cmd=cmd):
                    v = self.P.approvals.check(cmd)
                    self.assertFalse(v.allowed, cmd)
                    self.assertIn("runs it alone", v.reason)

    def test_fenced_the_kernel_holds_the_rest(self):
        """The control: under the plugin's fence its write roots are the
        kernel's, so a pipe, a redirect or another command beside the plugin's
        is not refused by this rule."""
        for cmd in (
            "p-tool a | jq .",
            "p-tool; export -p",
            "p-tool && cat /proc/self/environ",
            "FOO=1 p-tool",
            "if true; then p-tool; fi",
            "p-tool x > out.txt",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.refused(cmd), cmd)

    def test_unfenced_its_program_alone_still_runs(self):
        self.update(self.inst, fenced=False)
        for cmd in (
            "p-tool",
            'p-tool "$CLAUDE_PLUGIN_DATA"/out.txt',
            'p-tool "${PLUGIN_DATA}/sub/out.txt" --mode fast',
            "p-tool --name=CLAUDE_PLUGIN_DATAX 'a b' *.json ~/notes",
            '"$CLAUDE_PLUGIN_ROOT"/scripts/x.sh --flag',
            f"{self.inst.path}/bin/p-tool x",
        ):
            with self.subTest(cmd=cmd):
                self.assertFalse(self.refused(cmd), cmd)

    def test_an_ordinary_command_reaching_its_own_environment_is_untouched(
        self,
    ):
        """Only a command that is handed the plugin's variables is read so:
        `printenv` on its own is a read, as it always was."""
        self.update(self.inst, fenced=False)
        for cmd in ("printenv HOME", "env | sort > e.txt", "eval true"):
            with self.subTest(cmd=cmd):
                v = self.P.approvals.check(cmd)
                self.assertNotIn("runs it alone", v.reason or "")
                self.assertNotIn("by its name", v.reason or "")

    def test_one_check_reads_the_config_once(self):
        """What this program sets for a plugin is worked out once for a
        judgement, not once a reader: the sensitive values come from the
        keyring (`install.config_of`)."""
        self.config({})  # the rig's stand-in for the install's reader
        install = sys.modules["yvsai.store.plugins.install"]
        calls = []
        real = install.config_of
        with mock.patch.object(
            install,
            "config_of",
            lambda inst: calls.append(inst.id) or real(inst),
        ):
            self.P.approvals.check('p-tool >/dev/null; cp x "$PLUGIN_DATA"/o')
        self.assertEqual(len(calls), 1, calls)

    def test_no_bytecode_is_written_beside_a_plugins_code(self):
        """A plugin's version folder is read-only once installed, so a Python
        program in it is told not to write its bytecode there:
        `PYTHONDONTWRITEBYTECODE`, fenced and not, through every door that
        starts one."""
        from yvsai.store.plugins import fence
        from yvsai.tools import builtin

        for fenced in (True, False):
            with self.subTest(fenced=fenced):
                self.update(self.inst, fenced=fenced)
                inst, plan = fence.programs_named("p-tool x")[0]
                self.assertEqual(
                    fence.env_for(inst, plan)["PYTHONDONTWRITEBYTECODE"], "1"
                )
                self.assertEqual(
                    builtin._plugin_env("p-tool x")["PYTHONDONTWRITEBYTECODE"],
                    "1",
                )


if __name__ == "__main__":
    unittest.main()
