from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core import params, sandbox  # noqa: E402

# argv[1] is the address; a leading "@" is the abstract namespace.
CONNECT = """
import socket, sys
name = sys.argv[1]
if name.startswith("@"):
    name = "\\0" + name[1:]
try:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(name)
    print("CONNECTED")
except OSError as e:
    print("REFUSED", e.errno)
"""

# A listener made INSIDE the fence, and a socketpair: what `allow` is for.
OWN = """
import os, socket
a = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
a.bind("\\0yvsai-own-%d" % os.getpid())
a.listen(1)
b = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
b.settimeout(5)
b.connect(a.getsockname())
print("CONNECTED")
x, y = socket.socketpair()
x.send(b"k")
print("PAIR", y.recv(1).decode())
"""

_DEGRADE = (
    "YVSAI_SANDBOX_DEGRADE",
    "YVSAI_SANDBOX_FORCE_NO_BWRAP",
    "YVSAI_SANDBOX_FORCE_NO_SECCOMP",
    "YVSAI_SANDBOX_FORCE_ABI",
)


class _Fenced(unittest.TestCase):
    def setUp(self):
        was = {
            k: getattr(sandbox, k)
            for k in (
                "mode",
                "extra_roots",
                "extra_reads",
                "delegation",
                "hide",
            )
        }
        self.addCleanup(
            lambda: [setattr(sandbox, k, v) for k, v in was.items()]
        )
        saved = {k: os.environ.get(k) for k in _DEGRADE}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        self.work = tempfile.mkdtemp()
        # The stand-in for the display: an abstract listener owned by a
        # process outside the fence.
        self.name = f"yvsai-test-display-{os.getpid()}-{id(self):x}"
        self.host = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.host.bind("\0" + self.name)
        self.host.listen(8)
        self.addCleanup(self.host.close)

    def run_in(
        self,
        script,
        *args,
        layer="all",
        abi=None,
        mode="workspace",
        delegation="allow",
        seccomp=True,
        profile=None,
        roots=None,
    ):
        for k in _DEGRADE:
            os.environ.pop(k, None)
        if layer != "all" or abi is not None or not seccomp:
            os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
        if layer == "landlock":
            os.environ["YVSAI_SANDBOX_FORCE_NO_BWRAP"] = "1"
        elif layer == "bwrap":
            os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "0"
        if abi is not None:
            os.environ["YVSAI_SANDBOX_FORCE_ABI"] = str(abi)
        if not seccomp:
            os.environ["YVSAI_SANDBOX_FORCE_NO_SECCOMP"] = "1"
        sandbox.configure(mode, "", delegation)
        extra = {} if profile is None else {"profile": profile}
        argv = sandbox.wrap(
            [sys.executable, "-c", script, *args],
            mode=mode,
            roots=[self.work] if roots is None else roots,
            delegation=delegation,
            **extra,
        )
        p = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=60,
            env=dict(os.environ),
        )
        return p.stdout + p.stderr

    def scoped_layers(self):
        """The layers that can carry the scope: Landlock at ABI 6, with the
        namespace round it and alone."""
        for k in _DEGRADE:
            os.environ.pop(k, None)
        if sandbox.abi() < 6:
            self.skipTest("no Landlock abstract-socket scope on this kernel")
        out = ["landlock"]
        if sandbox.bwrap_available():
            out.insert(0, "all")
        return out


class AFencedCommandCannotReachASocketItDidNotMake(_Fenced):
    def test_the_host_socket_is_refused_under_allow(self):
        for layer in self.scoped_layers():
            with self.subTest(layer=layer):
                out = self.run_in(CONNECT, "@" + self.name, layer=layer)
                self.assertIn("REFUSED", out)
                self.assertNotIn("CONNECTED", out)

    def test_readonly_is_scoped_the_same(self):
        for layer in self.scoped_layers():
            with self.subTest(layer=layer):
                out = self.run_in(
                    CONNECT, "@" + self.name, layer=layer, mode="readonly"
                )
                self.assertIn("REFUSED", out)
                self.assertNotIn("CONNECTED", out)

    def test_below_abi_6_the_same_child_connects(self):
        # The control.
        for layer in self.scoped_layers():
            with self.subTest(layer=layer):
                out = self.run_in(CONNECT, "@" + self.name, layer=layer, abi=5)
                self.assertIn("CONNECTED", out)

    def test_a_socket_made_inside_the_fence_still_works(self):
        # What `allow` is for: a test suite that binds a socket of its
        # own.
        for layer in self.scoped_layers():
            with self.subTest(layer=layer):
                out = self.run_in(OWN, layer=layer)
                self.assertIn("CONNECTED", out)
                self.assertIn("PAIR k", out)

    def test_it_does_not_wait_on_the_delegation_setting(self):
        # `deny` on a kernel with no seccomp filter leaves every unix
        # socket open, announced.
        for layer in self.scoped_layers():
            with self.subTest(layer=layer):
                out = self.run_in(
                    CONNECT,
                    "@" + self.name,
                    layer=layer,
                    delegation="deny",
                    seccomp=False,
                )
                self.assertIn("REFUSED", out)
                self.assertNotIn("CONNECTED", out)


class TheOtherHalfOfADisplaysAddress(_Fenced):
    """A display has two addresses, and the scope shuts one."""

    def path_socket(self):
        d = tempfile.mkdtemp()  # beside the roots, never inside them
        path = os.path.join(d, "X0")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(path)
        s.listen(8)
        self.addCleanup(s.close)
        return path

    def needs_everything(self):
        for k in _DEGRADE:
            os.environ.pop(k, None)
        if sandbox.abi() < 6 or not sandbox.bwrap_available():
            self.skipTest("needs bubblewrap and Landlock ABI 6")

    def test_workspace_does_not_hold_a_path_socket_outside_its_roots(self):
        self.needs_everything()
        out = self.run_in(CONNECT, self.path_socket())
        self.assertIn("REFUSED", out)
        self.assertNotIn("CONNECTED", out)
        sandbox.configure("workspace", "", "allow")
        self.assertTrue(sandbox.desktop_closed())

    def test_readonly_binds_the_whole_disk_and_the_socket_with_it(self):
        self.needs_everything()
        out = self.run_in(CONNECT, self.path_socket(), mode="readonly")
        self.assertIn("CONNECTED", out)
        sandbox.configure("readonly", "", "allow")
        self.assertFalse(sandbox.desktop_closed())

    def test_a_root_that_holds_the_socket_binds_it_back_in(self):
        # A working directory of /tmp, or `sandbox_write /tmp`: the
        # user naming the socket's own directory as somewhere to work.
        self.needs_everything()
        path = self.path_socket()
        self.work = os.path.dirname(path)
        out = self.run_in(CONNECT, path)
        self.assertIn("CONNECTED", out)
        p = params.ALL["sandbox_delegation"]
        self.assertIn("working directory", str(p.warn))


class WhatTheScopeDoesNotClose(_Fenced):
    def test_the_namespace_alone_does_not_hide_an_abstract_name(self):
        for k in _DEGRADE:
            os.environ.pop(k, None)
        if not sandbox.bwrap_available():
            self.skipTest("no working bubblewrap")
        out = self.run_in(CONNECT, "@" + self.name, layer="bwrap")
        self.assertIn("CONNECTED", out)

    def test_landlock_alone_does_not_stop_a_path_socket(self):
        for k in _DEGRADE:
            os.environ.pop(k, None)
        if sandbox.abi() < 1:
            self.skipTest("no landlock on this kernel")
        d = tempfile.mkdtemp()
        path = os.path.join(d, "sock")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(path)
        s.listen(8)
        self.addCleanup(s.close)
        out = self.run_in(CONNECT, path, layer="landlock")
        self.assertIn("CONNECTED", out)

    def test_the_help_says_where_the_display_is_still_reachable(self):
        p = params.ALL["sandbox_delegation"]
        text = " ".join(str(t) for t in (p.help, p.warn) if t)
        self.assertIn("display", text)
        self.assertIn("6.12", text)


class TheModelIsToldBeforeItTries(unittest.TestCase):
    """A window that will not open is the fence, and the model is told."""

    def setUp(self):
        was = {
            k: getattr(sandbox, k)
            for k in (
                "mode",
                "extra_roots",
                "extra_reads",
                "delegation",
                "hide",
            )
        }
        self.addCleanup(
            lambda: [setattr(sandbox, k, v) for k, v in was.items()]
        )

    def line(self):
        from yvsai.core.session import _sandbox_line

        return _sandbox_line()

    def test_said_when_the_desktop_is_closed(self):
        sandbox.configure("workspace", "", "deny")
        if not sandbox.desktop_closed():
            self.skipTest("this kernel cannot close the desktop")
        self.assertIn("display", self.line())

    def test_not_said_when_the_sandbox_is_off(self):
        sandbox.configure("off")
        self.assertFalse(sandbox.desktop_closed())
        self.assertEqual(self.line(), "")

    def test_in_force_never_configured(self):
        # `allow` with no scope to lean on closes nothing, whatever the
        # mode says.
        saved = {k: os.environ.get(k) for k in _DEGRADE}

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore)
        os.environ["YVSAI_SANDBOX_DEGRADE"] = "1"
        os.environ["YVSAI_SANDBOX_FORCE_ABI"] = "5"
        sandbox.configure("workspace", "", "allow")
        self.assertFalse(sandbox.desktop_closed())
        self.assertNotIn("display", self.line())


if __name__ == "__main__":
    unittest.main()
