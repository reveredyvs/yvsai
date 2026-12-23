"""Delegation, closed by mechanism rather than by name."""

from __future__ import annotations

import os
import platform
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("YVSAI_HOME", tempfile.mkdtemp())


def _available() -> bool:
    from yvsai.core import seccomp

    return seccomp.available()


needs_seccomp = unittest.skipUnless(
    _available(), "no seccomp filter on this arch/kernel"
)


def _run(code: str, fenced: bool = True) -> str:
    """Run `code` in a fresh interpreter, optionally behind the filter."""
    src = str(Path(__file__).resolve().parents[1] / "src")
    pre = f"import sys;sys.path.insert(0,{src!r});"
    if fenced:
        pre += (
            "from yvsai.core import seccomp;"
            "assert seccomp.apply(), 'filter did not install';"
        )
    r = subprocess.run(
        [sys.executable, "-c", pre + code],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return (r.stdout + r.stderr).strip()


class TheFilterIsWellFormed(unittest.TestCase):
    """`build()` is pure, so the instruction stream is checked without
    installing anything into this process."""

    def test_it_is_a_whole_number_of_instructions(self):
        from yvsai.core import seccomp

        prog = seccomp.build(seccomp.AUDIT_ARCH_X86_64, 41)
        self.assertEqual(len(prog) % 8, 0, "sock_filter is 8 bytes")
        self.assertGreater(len(prog) // 8, 4)

    def test_the_architecture_is_checked_before_the_syscall_number(self):
        """The classic seccomp bug, and it fails OPEN."""
        from yvsai.core import seccomp

        prog = seccomp.build(seccomp.AUDIT_ARCH_X86_64, 41)
        code, jt, jf, k = struct.unpack("=HBBI", prog[:8])
        self.assertEqual(code, seccomp.BPF_LD_W_ABS)
        self.assertEqual(k, 4, "offsetof(struct seccomp_data, arch)")

    def test_a_foreign_architecture_is_killed_not_allowed(self):
        """Falling through to ALLOW is the fail-open of the rule above."""
        from yvsai.core import seccomp

        prog = seccomp.build(seccomp.AUDIT_ARCH_X86_64, 41)
        rets = [
            struct.unpack("=HBBI", prog[i : i + 8])[3]
            for i in range(0, len(prog), 8)
            if struct.unpack("=HBBI", prog[i : i + 8])[0] == seccomp.BPF_RET_K
        ]
        self.assertIn(seccomp.SECCOMP_RET_KILL_PROCESS, rets)

    def test_it_compares_against_af_unix_and_nothing_else(self):
        from yvsai.core import seccomp

        prog = seccomp.build(seccomp.AUDIT_ARCH_X86_64, 41)
        ks = [
            struct.unpack("=HBBI", prog[i : i + 8])[3]
            for i in range(0, len(prog), 8)
            if struct.unpack("=HBBI", prog[i : i + 8])[0] == seccomp.BPF_JEQ_K
        ]
        self.assertIn(seccomp.AF_UNIX, ks)
        self.assertNotIn(seccomp.AF_INET, ks)

    def test_it_reads_the_domain_from_the_first_argument(self):
        """Args[0] is at offset 16, and reading the wrong offset would compare
        AF_UNIX against a syscall's second argument."""
        from yvsai.core import seccomp

        prog = seccomp.build(seccomp.AUDIT_ARCH_X86_64, 41)
        loads = [
            struct.unpack("=HBBI", prog[i : i + 8])[3]
            for i in range(0, len(prog), 8)
            if struct.unpack("=HBBI", prog[i : i + 8])[0]
            == seccomp.BPF_LD_W_ABS
        ]
        self.assertIn(16, loads, "offsetof(struct seccomp_data, args[0])")

    def test_an_architecture_it_cannot_encode_says_so(self):
        """A missing capability removes a named capability, never the fence."""
        from yvsai.core import seccomp

        self.assertIsNone(seccomp.arch_for("vax"))


@needs_seccomp
class ItActuallyDenies(unittest.TestCase):
    def test_a_unix_socket_cannot_be_opened(self):
        out = _run(
            "import socket\n"
            "try:\n"
            "    socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
            "    print('OPENED')\n"
            "except PermissionError:\n"
            "    print('DENIED')\n"
        )
        self.assertIn("DENIED", out)

    def test_the_control_it_is_open_without_the_filter(self):
        out = _run(
            "import socket\n"
            "socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
            "print('OPENED')\n",
            fenced=False,
        )
        self.assertIn("OPENED", out)

    def test_socketpair_still_works(self):
        out = _run("import socket\nsocket.socketpair()\nprint('PAIR OK')\n")
        self.assertIn("PAIR OK", out)

    def test_socketpair_reaches_nothing_it_was_not_handed(self):
        """The claim under the decision above, made concrete: a socketpair end
        cannot be pointed anywhere."""
        out = _run(
            "import socket\n"
            "a, b = socket.socketpair()\n"
            "try:\n"
            "    a.connect('/var/run/docker.sock')\n"
            "    print('CONNECTED')\n"
            "except OSError as e:\n"
            "    print('cannot redirect:', e.errno)\n"
        )
        self.assertNotIn("CONNECTED", out)

    def test_inet_is_untouched(self):
        """This closes the door to processes, not the wire."""
        out = _run(
            "import socket\n"
            "socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
            "print('INET OK')\n"
        )
        self.assertIn("INET OK", out)

    def test_the_abstract_namespace_is_covered_too(self):
        """Landlock ABI 6 scopes abstract sockets and not pathname ones, which
        is the wrong half."""
        out = _run(
            "import socket\n"
            "try:\n"
            "    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
            "    s.connect('\\0yvsai-test-abstract')\n"
            "    print('REACHED')\n"
            "except PermissionError:\n"
            "    print('DENIED')\n"
            "except OSError as e:\n"
            "    print('OSERROR', e.errno)\n"
        )
        self.assertIn("DENIED", out)

    def test_it_survives_exec(self):
        out = _run(
            "import os, sys\n"
            "os.execv(sys.executable, [sys.executable, '-c',\n"
            '  "import socket\\n"\n'
            '  "try:\\n"\n'
            '  "    socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\\n"\n'
            "  \"    print('OPENED')\\n\"\n"
            "  \"except PermissionError: print('DENIED')\"])\n"
        )
        self.assertIn("DENIED", out)

    def test_a_child_process_inherits_it(self):
        out = _run(
            "import subprocess, sys\n"
            "r = subprocess.run([sys.executable, '-c',\n"
            '  "import socket\\n"\n'
            '  "try:\\n"\n'
            '  "    socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\\n"\n'
            "  \"    print('OPENED')\\n\"\n"
            "  \"except PermissionError: print('DENIED')\"],\n"
            "  capture_output=True, text=True)\n"
            "print(r.stdout.strip())\n"
        )
        self.assertIn("DENIED", out)


@needs_seccomp
class TheRealDoorsAreShut(unittest.TestCase):
    """The three escapes, replayed."""

    def _reach(self, path: str) -> str:
        return _run(
            "import socket\n"
            "try:\n"
            "    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
            "    s.settimeout(3)\n"
            f"    s.connect({path!r})\n"
            "    print('REACHED')\n"
            "except PermissionError:\n"
            "    print('DENIED')\n"
            "except OSError:\n"
            "    print('ABSENT')\n"
        )

    def test_the_socket_the_rule_named(self):
        self.assertNotIn("REACHED", self._reach("/var/run/docker.sock"))

    def test_and_the_one_it_did_not(self):
        """A `--tmpfs /run` removed the well-known path and docker carried on
        working."""
        self.assertNotIn(
            "REACHED",
            self._reach(os.path.expanduser("~/.docker/desktop/docker.sock")),
        )

    def test_and_one_nobody_has_listed(self):
        """Podman's user socket is on no list in this repo, and it does not
        need to be."""
        self.assertNotIn(
            "REACHED",
            self._reach(f"/run/user/{os.getuid()}/podman/podman.sock"),
        )


@needs_seccomp
class ItFailsClosed(unittest.TestCase):
    def test_apply_answers_whether_it_installed(self):
        out = _run("print('applied' if seccomp.available() else 'refused')\n")
        self.assertIn("applied", out)

    def test_no_new_privs_is_set_first(self):
        """Seccomp refuses a filter from an unprivileged process that has not
        set it."""
        out = _run(
            "import ctypes\n"
            "libc = ctypes.CDLL('libc.so.6')\n"
            "print('nnp', libc.prctl(39, 0, 0, 0, 0))\n"  # PR_GET_NO_NEW_PRIVS
        )
        self.assertIn("nnp 1", out)


class TheArchTableIsHonest(unittest.TestCase):
    def test_this_machine_is_in_it_or_it_says_it_is_not(self):
        from yvsai.core import seccomp

        got = seccomp.arch_for(platform.machine())
        if got is None:
            self.assertFalse(seccomp.available())
        else:
            audit, nr_socket = got
            self.assertGreater(audit, 0)
            self.assertGreater(nr_socket, 0)

    def test_the_two_ports_it_claims_have_different_numbers(self):
        """Copying one architecture's syscall number into another's row is a
        filter that silently guards the wrong call."""
        from yvsai.core import seccomp

        x = seccomp.arch_for("x86_64")
        a = seccomp.arch_for("aarch64")
        self.assertNotEqual(x[0], a[0])
        self.assertNotEqual(x[1], a[1])


if __name__ == "__main__":
    unittest.main()


@needs_seccomp
class ItRefusesTheSyscallBypassEngine(unittest.TestCase):
    """io_uring dodges a syscall filter, so the filter has to refuse it."""

    def _io_uring_setup(self, entries=8):
        return (
            "import ctypes\n"
            "libc = ctypes.CDLL('libc.so.6', use_errno=True)\n"
            "p = ctypes.create_string_buffer(120)\n"
            "ctypes.set_errno(0)\n"
            f"fd = libc.syscall(425, ctypes.c_uint({entries}), "
            "ctypes.byref(p))\n"
            "print('fd', fd, 'errno', ctypes.get_errno())\n"
        )

    def test_a_ring_cannot_be_created(self):
        out = _run(self._io_uring_setup())
        self.assertIn("errno 13", out, "io_uring_setup was allowed")
        self.assertNotIn("fd 3", out)

    def test_the_control_it_is_creatable_without_the_filter(self):
        out = _run(self._io_uring_setup(), fenced=False)
        self.assertRegex(out, r"fd \d", out)
        self.assertNotIn("errno 13", out)

    def test_enter_and_register_are_named_too(self):
        """Setup is the choke point, but a ring fd could in principle arrive
        some other way; enter and register cost two instructions and remove the
        doubt."""
        from yvsai.core import seccomp

        prog = seccomp.build(seccomp.AUDIT_ARCH_X86_64, 41)
        ks = [
            struct.unpack("=HBBI", prog[i : i + 8])[3]
            for i in range(0, len(prog), 8)
            if struct.unpack("=HBBI", prog[i : i + 8])[0] == seccomp.BPF_JEQ_K
        ]
        for nr in seccomp.IO_URING_NRS:
            self.assertIn(nr, ks, f"io_uring nr {nr} is not compared")


@needs_seccomp
class ItRefusesTheX32NumberDodge(unittest.TestCase):
    def test_a_number_with_the_x32_bit_is_killed(self):
        from yvsai.core import seccomp

        prog = seccomp.build(seccomp.AUDIT_ARCH_X86_64, 41)
        insns = [
            struct.unpack("=HBBI", prog[i : i + 8])
            for i in range(0, len(prog), 8)
        ]
        # JGE X32_BIT with jt=0 (true → next insn), jf=1 (false → skip
        # it). The instruction it guards is therefore the one right
        # after.
        for idx, (code, jt, _jf, k) in enumerate(insns):
            if (
                code == seccomp.BPF_JGE_K
                and k == seccomp.X32_SYSCALL_BIT
                and jt == 0
            ):
                nxt = insns[idx + 1]
                self.assertEqual(nxt[0], seccomp.BPF_RET_K)
                self.assertEqual(
                    nxt[3],
                    seccomp.SECCOMP_RET_KILL_PROCESS,
                    "the x32 branch does not kill",
                )
                break
        else:
            self.fail("no JGE guard against the x32 bit")
