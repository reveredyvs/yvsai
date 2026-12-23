"""Delegation, closed by mechanism rather than by name."""

from __future__ import annotations

import ctypes
import os
import platform
import struct

# BPF, from linux/bpf_common.h. Spelled out rather than composed from BPF_LD |
# BPF_W | BPF_ABS.
BPF_LD_W_ABS = 0x20  # BPF_LD | BPF_W | BPF_ABS
BPF_JEQ_K = 0x15  # BPF_JMP | BPF_JEQ | BPF_K
BPF_JGE_K = 0x35  # BPF_JMP | BPF_JGE | BPF_K
BPF_RET_K = 0x06  # BPF_RET | BPF_K

SECCOMP_RET_ALLOW = 0x7FFF0000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_RET_KILL_PROCESS = 0x80000000

OFF_NR = 0
OFF_ARCH = 4
OFF_ARG0 = 16

AF_UNIX = 1
AF_INET = 2  # named only so the tests can assert it is NOT compared against
EACCES = 13

# io_uring_setup / _enter / _register.
IO_URING_NRS = (425, 426, 427)

X32_SYSCALL_BIT = 0x40000000

AUDIT_ARCH_X86_64 = 0xC000003E
AUDIT_ARCH_AARCH64 = 0xC00000B7

PR_SET_NO_NEW_PRIVS = 38
PR_SET_SECCOMP = 22
SECCOMP_MODE_FILTER = 2
SECCOMP_SET_MODE_FILTER = 1

# (AUDIT_ARCH, __NR_socket). Syscall numbers are per-architecture which is why
# the filter checks the architecture before it looks at the number.
_ARCHES: dict[str, tuple[int, int]] = {
    "x86_64": (AUDIT_ARCH_X86_64, 41),
    "aarch64": (AUDIT_ARCH_AARCH64, 198),
}

_NR_SECCOMP = {"x86_64": 317, "aarch64": 277}


def arch_for(machine: str) -> tuple[int, int] | None:
    """`(AUDIT_ARCH, __NR_socket)`, or None where there is no encoding."""
    return _ARCHES.get(machine)


def _insn(code: int, jt: int, jf: int, k: int) -> bytes:
    """One `struct sock_filter { __u16 code; __u8 jt, jf; __u32 k; }`."""
    return struct.pack("=HBBI", code, jt, jf, k)


def build(audit_arch: int, nr_socket: int) -> bytes:
    """The filter, as an instruction stream."""
    deny = _insn(BPF_RET_K, 0, 0, SECCOMP_RET_ERRNO | EACCES)
    return b"".join(
        [
            _insn(BPF_LD_W_ABS, 0, 0, OFF_ARCH),
            _insn(BPF_JEQ_K, 1, 0, audit_arch),
            _insn(BPF_RET_K, 0, 0, SECCOMP_RET_KILL_PROCESS),
            _insn(BPF_LD_W_ABS, 0, 0, OFF_NR),
            # The x32 number-dodge, before any by-number compare.
            _insn(BPF_JGE_K, 0, 1, X32_SYSCALL_BIT),
            _insn(BPF_RET_K, 0, 0, SECCOMP_RET_KILL_PROCESS),
            _insn(BPF_JEQ_K, 0, 1, IO_URING_NRS[0]),
            deny,
            _insn(BPF_JEQ_K, 0, 1, IO_URING_NRS[1]),
            deny,
            _insn(BPF_JEQ_K, 0, 1, IO_URING_NRS[2]),
            deny,
            _insn(BPF_JEQ_K, 1, 0, nr_socket),
            _insn(BPF_RET_K, 0, 0, SECCOMP_RET_ALLOW),
            # The domain is args[0].
            _insn(BPF_LD_W_ABS, 0, 0, OFF_ARG0),
            _insn(BPF_JEQ_K, 1, 0, AF_UNIX),
            _insn(BPF_RET_K, 0, 0, SECCOMP_RET_ALLOW),
            # EACCES rather than kill: the command runs and fails
            # with an error naming the real socket path which is
            # something the model can act on.
            deny,
        ]
    )


def available() -> bool:
    """Whether this machine can be given the filter at all."""
    # The degrade lever drops this fence to absent, one-directional the
    # same way `sandbox.abi()` clamps down
    if (
        os.environ.get("YVSAI_SANDBOX_DEGRADE") == "1"
        and os.environ.get("YVSAI_SANDBOX_FORCE_NO_SECCOMP") == "1"
    ):
        return False
    if arch_for(platform.machine()) is None:
        return False
    try:
        # Present exactly when CONFIG_SECCOMP_FILTER is on.
        with open("/proc/sys/kernel/seccomp/actions_avail") as fh:
            return "errno" in fh.read()
    except OSError:
        return False


def apply() -> bool:
    """Install the filter on THIS process."""
    arch = arch_for(platform.machine())
    if arch is None or not available():
        return False
    prog = build(*arch)
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
    except OSError:  # pragma: no cover
        return False
    # The buffer has to outlive the call: sock_fprog holds a bare pointer
    # to it, and a temporary would be freed before the kernel read it.
    buf = ctypes.create_string_buffer(prog, len(prog))
    # struct sock_fprog { unsigned short len; struct sock_filter *filter; }
    fprog = ctypes.create_string_buffer(
        struct.pack("=H6xQ", len(prog) // 8, ctypes.addressof(buf)), 16
    )
    if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        return False
    nr = _NR_SECCOMP.get(platform.machine())
    if nr is not None:
        rc = libc.syscall(nr, SECCOMP_SET_MODE_FILTER, 0, ctypes.byref(fprog))
        if rc == 0:
            return True
    # Older kernels have no seccomp(2) and only the prctl door.
    return (
        libc.prctl(
            PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.byref(fprog), 0, 0
        )
        == 0
    )
