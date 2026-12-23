"""Landlock: the path rules, enforced by the kernel rather than by a regex."""

from __future__ import annotations

import ctypes
import json
import os
import shlex
import shutil
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from yvsai.core import seccomp

# x86_64/aarch64 syscall numbers.
SYS_CREATE_RULESET = 444
SYS_ADD_RULE = 445
SYS_RESTRICT_SELF = 446

PR_SET_NO_NEW_PRIVS = 38
LANDLOCK_CREATE_RULESET_VERSION = 1
LANDLOCK_RULE_PATH_BENEATH = 1

ACCESS_FS_EXECUTE = 1 << 0
ACCESS_FS_WRITE_FILE = 1 << 1
ACCESS_FS_READ_FILE = 1 << 2
ACCESS_FS_READ_DIR = 1 << 3
ACCESS_FS_REFER = 1 << 13
ACCESS_FS_TRUNCATE = 1 << 14
ACCESS_FS_IOCTL_DEV = 1 << 15

# What each ABI knows how to handle.
_HANDLED_BY_ABI = {
    1: 0x1FFF,  # bits 0..12
    2: 0x3FFF,  # + REFER
    3: 0x7FFF,  # + TRUNCATE
    4: 0x7FFF,  # + network, which is not used here
    5: 0x7FFF | ACCESS_FS_IOCTL_DEV,
}

# The one IPC scope used here, and the ABI it arrived in (Linux 6.12).
LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0
SCOPE_ABI = 6

# Read, execute, and list.
READ_SET = ACCESS_FS_EXECUTE | ACCESS_FS_READ_FILE | ACCESS_FS_READ_DIR

# Everything, for the roots. REFER is the one worth naming: without it a rename
# ACROSS two writable directories fails EXDEV.
WRITE_SET = 0xFFFF

MODES = ("off", "workspace", "readonly")

# What `workspace` may READ beyond its roots: an allowlist, chosen.
RUNTIME_READ = (
    "/usr",
    "/lib",
    "/lib32",
    "/lib64",
    "/libx32",
    "/bin",
    "/sbin",
    "/snap",
    "/nix",
    "/proc",
    "/sys",
    "/dev",
)
LOADER_READ = (
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/alternatives",
)

# What a fenced command needs to use the network as itself
NETWORK_READ = (
    "/etc/hosts",
    "/etc/nsswitch.conf",
    "/etc/gai.conf",
    "/etc/resolv.conf",
    "/run/systemd/resolve",
    "/etc/ssl/certs",
    "/etc/ca-certificates",
)

# What a program built on the X toolkit reads its whole layout from.
XRESOURCE_READ = ("/etc/X11/app-defaults",)

mode: str = "off"
extra_roots: str = ""
extra_reads: str = ""
delegation: str = "deny"
hide: str = ""


_warned_roots: set[str] = set()


@dataclass(frozen=True)
class Profile:
    """What one launch needs of the fence beyond a shell command's share."""

    binds: tuple[tuple[str, str], ...] = ()
    ro_binds: tuple[tuple[str, str], ...] = ()
    masks: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()
    proc_write: bool = False
    die_with_parent: bool = False
    # A network namespace of the launch's own, with nothing in it but a
    # loopback nobody listens on
    no_network: bool = False


class NeedsNamespace(RuntimeError):
    pass


_WORKSPACE_ONLY = (
    "a launch profile is honoured only under the workspace sandbox"
)


def _expand(p: str) -> str:
    """os.path.expanduser that survives HOME set-but-empty."""
    from yvsai import paths

    return paths.expanduser_robust(p)


def configure(
    setting: str,
    write: str = "",
    delegate: str = "deny",
    secrets: str = "",
    read: str = "",
) -> None:
    """What the session will apply."""
    global mode, extra_roots, extra_reads, delegation, hide
    mode = setting if setting in MODES else "off"
    extra_roots = write or ""
    extra_reads = read or ""
    delegation = "allow" if delegate == "allow" else "deny"
    hide = secrets or ""


def degrade() -> dict | None:
    """The active degrade override, or None when it is off."""
    if os.environ.get("YVSAI_SANDBOX_DEGRADE") != "1":
        return None
    out: dict = {}
    raw = os.environ.get("YVSAI_SANDBOX_FORCE_ABI", "").strip()
    if raw:
        try:
            out["abi"] = max(0, int(raw))
        except ValueError:
            pass  # an unreadable force is no force, never a promotion
    out["no_bwrap"] = os.environ.get("YVSAI_SANDBOX_FORCE_NO_BWRAP") == "1"
    out["no_seccomp"] = os.environ.get("YVSAI_SANDBOX_FORCE_NO_SECCOMP") == "1"
    return out


def degrade_banner() -> str:
    """One loud line naming the active override, or "" when it is off."""
    d = degrade()
    if d is None:
        return ""
    parts = []
    if "abi" in d:
        parts.append(f"Landlock forced to ABI {d['abi']}")
    if d.get("no_bwrap"):
        parts.append("bwrap forced off")
    if d.get("no_seccomp"):
        parts.append("seccomp forced off")
    detail = "; ".join(parts) if parts else "no fence forced"
    return (
        f"SANDBOX DEGRADE MODE — {detail}. The fence is weakened on purpose."
    )


_abi_cache: int | None = None


def abi() -> int:
    """The kernel's Landlock ABI, or 0 where there is none."""
    global _abi_cache
    if _abi_cache is None:
        try:
            libc = ctypes.CDLL("libc.so.6", use_errno=True)
            v = libc.syscall(
                SYS_CREATE_RULESET,
                None,
                ctypes.c_size_t(0),
                ctypes.c_uint32(LANDLOCK_CREATE_RULESET_VERSION),
            )
            _abi_cache = int(v) if v and v > 0 else 0
        except Exception:  # noqa: BLE001
            _abi_cache = 0
    d = degrade()
    forced = d.get("abi") if d else None
    return _abi_cache if forced is None else min(forced, _abi_cache)


def available() -> bool:
    return abi() > 0


def handled_fs(version: int | None = None) -> int:
    """The access mask this kernel will accept, clamped to its ABI."""
    v = abi() if version is None else version
    if v <= 0:
        return 0
    return _HANDLED_BY_ABI.get(min(v, 5), _HANDLED_BY_ABI[5])


# The rights that mean anything on a FILE.
ACCESS_FILE = (
    ACCESS_FS_EXECUTE
    | ACCESS_FS_WRITE_FILE
    | ACCESS_FS_READ_FILE
    | ACCESS_FS_TRUNCATE
    | ACCESS_FS_IOCTL_DEV
)


def scoped(version: int | None = None) -> int:
    """The scope bits this kernel will accept: abstract sockets, from ABI 6."""
    v = abi() if version is None else version
    return LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET if v >= SCOPE_ABI else 0


def _grant(libc, fd: int, path: str, access: int) -> None:
    """One path_beneath rule."""
    try:
        pfd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except OSError:
        return
    try:
        if not os.path.isdir(path):
            access &= ACCESS_FILE
        if not access:
            return
        # struct landlock_path_beneath_attr { __u64 allowed; __s32 fd;
        # }, packed
        attr = ctypes.create_string_buffer(struct.pack("=Qi", access, pfd), 12)
        libc.syscall(
            SYS_ADD_RULE,
            ctypes.c_int(fd),
            ctypes.c_int(LANDLOCK_RULE_PATH_BENEATH),
            ctypes.byref(attr),
            ctypes.c_uint32(0),
        )
    finally:
        os.close(pfd)


def apply(
    mode: str,
    roots: list[str],
    delegation: str = "deny",
    contained: bool = False,
    reads: list[str] | None = None,
    proc_write: bool = False,
) -> bool:
    """Restrict THIS process."""
    if mode not in ("workspace", "readonly"):
        return False
    doors = delegation != "allow" and seccomp.available()
    if not available():
        # No Landlock. Writes are bounded by the namespace if we are
        # inside one.
        if doors:
            return seccomp.apply()
        return contained
    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    handled = handled_fs()
    scope = scoped()
    if scope:
        raw = struct.pack("=QQQ", handled, 0, scope)
    else:
        raw = struct.pack("=QQ", handled, 0)
    attr = ctypes.create_string_buffer(raw, len(raw))
    fd = libc.syscall(
        SYS_CREATE_RULESET,
        ctypes.byref(attr),
        ctypes.c_size_t(len(raw)),
        ctypes.c_uint32(0),
    )
    if fd < 0:
        return False
    try:
        if mode == "workspace":
            # Read on the chosen set and nowhere else; the roots
            # carry their own read in WRITE_SET. See RUNTIME_READ.
            reads = read_roots() if reads is None else reads
            for p in [*reads, *self_paths()]:
                _grant(libc, fd, p, READ_SET & handled)
            for r in roots:
                _grant(libc, fd, r, WRITE_SET & handled)
        else:
            _grant(libc, fd, "/", READ_SET & handled)
            for r in roots:
                _grant(libc, fd, r, WRITE_SET & handled)
        # Without these a shell is not a shell: `> /dev/null` is in
        # half the commands anyone writes, and /dev/urandom is in most
        # test runners.
        _grant(
            libc,
            fd,
            "/dev",
            (READ_SET | ACCESS_FS_WRITE_FILE | ACCESS_FS_TRUNCATE) & handled,
        )
        # A nested user namespace maps its ids by writing
        # /proc/self/uid_map, and without this `unshare -U -r` inside
        # the fence fails on that write.
        if proc_write and contained:
            _grant(
                libc,
                fd,
                "/proc",
                (READ_SET | ACCESS_FS_WRITE_FILE | ACCESS_FS_TRUNCATE)
                & handled,
            )
        if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            return False
        if libc.syscall(SYS_RESTRICT_SELF, ctypes.c_int(fd), 0) != 0:
            return False
    finally:
        os.close(fd)
    # Last, so a failure here cannot leave the paths unfenced: by this
    # point Landlock is installed and irreversible either way.
    if delegation != "allow" and seccomp.available():
        return seccomp.apply()
    return True


# The program's own environment, on its way from the parent to the stage's
# final exec (`carry`, `wrap(carried=True)`).
STAGE_ENV = "YVSAI_STAGE_ENV"


def carry(env: dict[str, str], base: dict[str, str]) -> dict[str, str]:
    """The environment to start a `wrap(…, carried=True)` launch with: `base`,
    the launcher's own, with `env`, the program's, riding in `STAGE_ENV` for
    the stage to lay over its own at the final exec."""
    out = {k: str(v) for k, v in base.items() if k != STAGE_ENV}
    out[STAGE_ENV] = json.dumps(
        {str(k): str(v) for k, v in env.items()}, ensure_ascii=True
    )
    return out


def _carried(raw: str | None) -> dict[str, str] | None:
    try:
        got = json.loads(raw or "")
    except ValueError:
        return None
    if not isinstance(got, dict):
        return None
    if not all(
        isinstance(k, str) and isinstance(v, str) for k, v in got.items()
    ):
        return None
    return got


# The two-stage launch, inline.
def stage_main(spec_json: str) -> int:
    """The sandbox stage: apply the fences this process was told to, then
    become the command."""
    carried = os.environ.pop(STAGE_ENV, None)
    a = json.loads(spec_json)
    ok = apply(
        a["mode"],
        a["roots"],
        a.get("delegation", "deny"),
        a.get("contained", False),
        # Absent means resolve here; only a list the parent carried is
        # taken as given.
        reads=(
            None if a.get("reads") is None else [str(p) for p in a["reads"]]
        ),
        # Absent means today; `apply` still asks `contained` of it.
        proc_write=a.get("proc_write") is True,
    )
    if not ok:
        sys.stderr.write(
            "yvsai: the sandbox could not be applied, so nothing ran. "
            "/set sandbox off, or /set sandbox_delegation allow if it is "
            "the socket fence, to run unbounded on purpose.\n"
        )
        return 1
    if a.get("env") is True:
        env = _carried(carried)
        if env is None:
            sys.stderr.write(
                "yvsai: the program's environment did not reach its "
                "fence, so nothing ran.\n"
            )
            return 1
        os.execvpe(a["argv"][0], a["argv"], {**os.environ, **env})
    os.execvp(a["argv"][0], a["argv"])
    return 1  # pragma: no cover


def wrap(
    argv: list[str],
    mode: str,
    roots: list[str],
    delegation: str | None = None,
    profile: Profile | None = None,
    carried: bool = False,
) -> list[str]:
    """`argv`, or a launcher that restricts itself and then becomes it."""
    if profile is not None and mode != "workspace":
        raise NeedsNamespace(_WORKSPACE_ONLY)
    if mode not in ("workspace", "readonly"):
        return argv
    if profile is not None and not bwrap_available():
        raise NeedsNamespace(
            "this launch needs a bubblewrap namespace and none can be built"
        )
    if profile is not None:
        _check_dests(profile)
    for r in roots:
        try:
            os.makedirs(r, exist_ok=True)
        except OSError:
            pass
    want = globals()["delegation"] if delegation is None else delegation
    # Any of the three fences is reason enough to launch through the stage.
    ns = bwrap_available()
    have_floor = available() or (want != "allow" and seccomp.available())
    if not have_floor and not ns:
        return argv
    prefix = _bwrap_prefix(roots, mode, profile) if ns else []
    reads = read_roots()
    grants = list(roots) if mode == "workspace" else readonly_writes(roots)
    # The scratch at /tmp is granted where it lands, like a profile's bind
    # and for its reason
    if ns and tmp_mapped(roots, mode, profile) and "/tmp" not in grants:
        grants.append("/tmp")
    if profile is not None:
        reads += [p for p in _profile_reads(profile) if p not in reads]
        reads += [d for _, d in profile.ro_binds if d not in reads]
        grants += [d for _, d in profile.binds if d not in grants]
    spec = {
        "mode": mode,
        "roots": grants,
        "delegation": want,
        "contained": ns,
        "reads": reads,
        "argv": argv,
    }
    if carried:
        spec["env"] = True
    if (
        profile is not None
        and profile.proc_write
        and "--unshare-pid" in prefix
    ):
        spec["proc_write"] = True
    from yvsai import paths

    # This program again, through the one door that knows whether it is an
    # interpreter plus a module or a built binary. See stage_main.
    launcher = paths.self_argv() + ["--stage", json.dumps(spec)]
    return prefix + launcher if ns else launcher


_bwrap_cache: bool | None = None
_bwrap_path: str = ""


def bwrap_exe() -> str:
    """Bwrap's absolute path on this process's PATH, or "" where there is none."""
    global _bwrap_path
    if not _bwrap_path:
        _bwrap_path = shutil.which("bwrap") or ""
    return _bwrap_path


def bwrap_available() -> bool:
    """Whether a namespace can be built, probed by building a trivial one."""
    global _bwrap_cache, _bwrap_path
    d = degrade()
    if d is not None and d.get("no_bwrap"):
        return False  # weaken only: a force can drop the namespace, never
        # conjure one on a kernel that cannot build it.
    if _bwrap_cache is None:
        _bwrap_path = ""
        exe = bwrap_exe()
        if not exe:
            _bwrap_cache = False
        else:
            try:
                r = subprocess.run(
                    [exe, "--ro-bind", "/", "/", "true"],
                    capture_output=True,
                    timeout=5,
                )
                _bwrap_cache = r.returncode == 0
            except Exception:  # noqa: BLE001
                _bwrap_cache = False
    return _bwrap_cache


def hidden_paths() -> list[str]:
    """The secret directories to hide from reads, existing ones only."""
    out: list[str] = []
    for p in shlex.split(hide or ""):
        q = _expand(p)
        if q and os.path.isdir(q) and q not in out:
            out.append(q)
    return out


def config_dirs() -> list[str]:
    """This program's own secret directories, existing ones only, kept from
    every fence whatever `sandbox_hide` says: the subscription's config and its
    accounts' tokens (`paths.subscription_dir()`)."""
    from yvsai import paths

    memo = paths.plugins_dir() / "hashes"
    try:
        if memo.is_symlink():
            memo.unlink()
        if not os.path.lexists(memo):
            from yvsai.store.plugins.store import _mkdirs

            _mkdirs(memo)
    except OSError:
        pass
    dirs = (
        [str(paths.subscription_dir())]
        if os.path.isdir(paths.subscription_dir())
        else []
    )
    if memo.is_dir() and not memo.is_symlink():
        dirs.append(str(memo))
    return dirs


def hidden_files() -> list[str]:
    """The secret FILES to hide from reads."""
    dirs = hidden_paths()
    out: list[str] = []
    for p in shlex.split(hide or ""):
        q = _expand(p)
        if not q or q in out or not os.path.isfile(q):
            continue
        if any(q == d or q.startswith(d.rstrip("/") + "/") for d in dirs):
            continue
        out.append(q)
    return out


_NO_DEST = ("/proc", "/dev", "/sys")


def _check_dests(profile: Profile) -> None:
    """Refuse a bind destination whose grant would reach too far."""
    for src, dest in (*profile.binds, *profile.ro_binds):
        # normpath keeps a leading "//", which POSIX lets mean
        # something else, so "//proc" would slip past; one slash,
        # always.
        d = "/" + os.path.normpath(dest).lstrip("/")
        if d == "/" or _under(d, _NO_DEST):
            raise ValueError(f"a profile may not bind over {dest}")
        for s in ("/" + os.path.normpath(src).lstrip("/"), _real(src)):
            if _under(s, ("/proc",)):
                raise ValueError(f"a profile may not bind from {src}")


def _real(path: str) -> str:
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


def _profile_reads(profile: Profile) -> list[str]:
    """A profile's read set, existing paths only: bwrap aborts the whole launch
    on a source that is not there, and `read_roots()` skips a missing one for
    the same reason."""
    out: list[str] = []
    for p in profile.reads:
        q = _expand(p)
        if q and os.path.exists(q) and q not in out:
            out.append(q)
    return out


def _bwrap_prefix(
    roots: list[str],
    mode: str = "readonly",
    profile: Profile | None = None,
) -> list[str]:
    """The namespace: under `readonly` the whole disk read-only; under
    `workspace` an EMPTY root with the chosen set bound into it."""
    if profile is not None and mode != "workspace":
        raise NeedsNamespace(_WORKSPACE_ONLY)
    args = [bwrap_exe() or "bwrap"]
    bound: list[str] = []
    # A profile's read-write binds go in AFTER the read set and this
    # program's own tree
    binds = [["--bind", s, d] for s, d in profile.binds] if profile else []
    extra = _profile_reads(profile) if profile else []
    base: list[str] = []
    if mode == "workspace":
        base = [*read_roots(), *self_paths()]
        bound = [*base, *extra, *roots]
        # First, so everything chosen under /tmp lands on top of it.
        tmp = tmp_mapped(roots, mode, profile)
        if tmp:
            args += ["--bind", tmp, "/tmp"]
        for p in base:
            if p in ("/dev", "/proc"):
                continue  # fresh mounts below, never the host's
            if os.path.islink(p):
                args += ["--symlink", os.readlink(p), p]
            else:
                args += ["--ro-bind", p, p]
        for b in binds:
            args += b
        for p in extra:
            if p in ("/dev", "/proc"):
                continue
            if os.path.islink(p):
                args += ["--symlink", os.readlink(p), p]
            else:
                args += ["--ro-bind", p, p]
        # Its own pid namespace, so the fresh procfs lists the fenced
        # tree and not the host's 657 processes with their command
        # lines.
        args += ["--unshare-pid"]
        # Asked for by a profile only; see `Profile.die_with_parent`.
        if profile is not None and profile.die_with_parent:
            args += ["--die-with-parent"]
        if profile is not None and profile.no_network:
            args += ["--unshare-net"]
    else:
        args += ["--ro-bind", "/", "/"]
    args += ["--dev", "/dev", "--proc", "/proc"]
    args += _layers(roots, bound, base, extra, binds)
    if profile:
        for s, d in profile.ro_binds:
            args += ["--ro-bind", s, d]
        for m in profile.masks:
            args += ["--tmpfs", m]
    if roots:
        args += ["--chdir", roots[0]]
    args += ["--"]
    return args


def tmp_mapped(
    roots: list[str], mode: str, profile: Profile | None = None
) -> str:
    """The session scratch, when a command fenced with `roots` sees it at
    `/tmp`; "" when it does not."""
    if mode != "workspace" or not bwrap_available():
        return ""
    from yvsai import paths

    src = str(paths.session_scratch_dir())
    if src not in roots:
        return ""
    if profile is not None and any(
        d.rstrip("/") == "/tmp" for _, d in (*profile.binds, *profile.ro_binds)
    ):
        return ""
    chosen = [*roots, *read_roots()]
    if profile is not None:
        chosen += _profile_reads(profile)
    if any(p.rstrip("/") == "/tmp" for p in chosen):
        return ""
    return src


def tmp_twin(path: str, cwd: str | None = None) -> str:
    """Where a file a shell command wrote under `/tmp` really is: the same name
    under the session scratch, or "" when `/tmp` is not mapped for a command
    run from `cwd` or the path is not under it."""
    p = os.path.normpath(_expand(str(path)))
    if not p.startswith("/tmp/"):
        return ""
    src = tmp_mapped(roots_for(cwd, extra_roots), mode)
    return os.path.join(src, p[len("/tmp/") :]) if src else ""


def tmp_in_force() -> str:
    """`tmp_mapped` for the roots this session's shell commands get, asked
    without making a directory: the fence's line is built every turn, and
    `scratch()` and `roots_for()` both create what they name."""
    from yvsai import paths

    extra = [_expand(p) for p in shlex.split(extra_roots or "")]
    return tmp_mapped([str(paths.session_scratch_dir()), *extra], mode)


def _state_home() -> str:
    """This program's state directory, as a path string, or ""."""
    from yvsai import paths

    try:
        return str(paths.home())
    except Exception:  # noqa: BLE001
        return ""


def config_paths() -> list[str]:
    """The key store and the rest of the permission config, whether or not each
    file exists yet."""
    try:
        from yvsai.tools.permissions import protected_paths

        return list(protected_paths())
    except Exception:  # noqa: BLE001
        return []


def config_files() -> list[str]:
    """`config_paths()` that are regular files now: what a namespace can bind
    `/dev/null` over."""
    return [p for p in config_paths() if os.path.isfile(p)]


def _strictly_under(path: str, prefixes) -> bool:
    return any(
        path != p and path.startswith(p.rstrip("/") + "/") for p in prefixes
    )


def _names_in(
    path: str, mounts: list[str], strictly: bool = False
) -> list[str]:
    """Every name `path` has inside a namespace that binds `mounts`, each at
    its own path; [] when none of them holds it."""
    real = os.path.realpath(path)
    out: list[str] = []
    for m in mounts:
        rm = os.path.realpath(m)
        if real == rm:
            if strictly:
                continue
            name = m.rstrip("/") or "/"
        elif rm == "/":
            name = real
        elif real.startswith(rm + "/"):
            name = (m.rstrip("/") or "") + real[len(rm) :]
        else:
            continue
        if name not in out:
            out.append(name)
    return out


def _layers(
    roots: list[str],
    bound: list[str],
    base: list[str],
    extra: list[str],
    binds: list[list[str]],
) -> list[str]:
    """The masks and the writable roots, in ONE order: shallowest path first,
    and at the same path a mask before a bind."""
    home = _state_home()
    held = [*hidden_paths(), *config_dirs()]
    # What is bound as a directory of its own. A read-set entry that is a
    # link is recreated as one and gives nothing a second name.
    mounts = [p for p in (*base, *extra) if not os.path.islink(p)] + roots

    def names(p: str) -> list[str]:
        # Under the whole disk every mask is a real one, at its own
        # name: a link on the way resolves inside the namespace.
        return _names_in(p, mounts) if bound else [p]

    items: list[tuple[str, int, list[str]]] = []
    # A mask over a path the namespace does not hold creates the empty
    # directories down to it
    for p in held:
        for n in names(p):
            items.append((n, 0, ["--tmpfs", n]))
    for f in hidden_files():
        for n in names(f):
            items.append((n, 0, ["--ro-bind", "/dev/null", n]))
    emptied = _names_in(home, mounts, strictly=True) if home and bound else []
    back: list[str] = []
    for h in emptied:
        items.append((h, 0, ["--tmpfs", h]))
        for p in [*base, *extra]:
            if not _strictly_under(p, [h]) or p in back:
                continue
            back.append(p)
            if os.path.islink(p):
                items.append((p, 1, ["--symlink", os.readlink(p), p]))
            else:
                items.append((p, 1, ["--ro-bind", p, p]))
        for b in binds:
            if _under(b[2], [h]):
                items.append((b[2], 1, list(b)))
    for f in config_files():
        for n in names(f):
            if _under(n, emptied) and not _under(n, back):
                continue  # under an emptied directory: already gone
            items.append((n, 0, ["--ro-bind", "/dev/null", n]))
    # Every root under `workspace` only.
    if bound:
        for r in roots:
            items.append((r, 2, ["--bind", r, r]))
    else:
        for r in readonly_writes(roots):
            items.append((r, 2, ["--bind", r, r]))
    out: list[str] = []
    for _path, _rank, argv in sorted(
        items, key=lambda it: (it[0].rstrip("/").count("/"), it[1])
    ):
        out += argv
    return out


def scratch() -> str:
    """The session's own temp directory, created on demand."""
    from yvsai import paths

    d = paths.session_scratch_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:  # pragma: no cover
        pass
    return str(d)


def readonly_writes(roots: list[str]) -> list[str]:
    """What `readonly` may write: the session scratch, where it is among the
    roots, and nothing else."""
    from yvsai import paths

    mine = str(paths.session_scratch_dir())
    return [r for r in roots if r == mine]


def env_for(cwd: str | None = None) -> dict[str, str]:
    """Environment additions for a fenced spawn, or {} when it is off."""
    if mode not in ("workspace", "readonly"):
        return {}
    return {"TMPDIR": scratch()}


def writable(path: str, cwd: str | None = None) -> bool:
    """Whether the in-process tools may write here."""
    if mode == "off":
        return True
    try:
        target = Path(_expand(str(path))).resolve()
    except (OSError, ValueError):
        return False
    if mode == "readonly":
        # The scratch alone, as the kernel grants it
        # (`readonly_writes`).
        try:
            mine = Path(scratch()).resolve()
        except OSError:
            return False
        return target == mine or mine in target.parents
    if withheld(path, cwd):
        return False
    home = _resolved(_state_home())
    for root in roots_for(cwd, extra_roots):
        try:
            r = Path(_expand(root)).resolve()
        except (OSError, ValueError):
            continue
        if target == r or r in target.parents:
            # What the model is sent back to READ under the state
            # directory is not written through a folder that merely
            # contains it
            if home and r in home.parents and _within(target, home):
                continue
            return True
    return False


def walk_guard(root: str, cwd: str | None = None) -> tuple[str, ...]:
    """What a walk that starts at `root` must not enter or open: resolved paths
    strictly under it, or () when there are none."""
    if mode not in ("workspace", "readonly"):
        return ()
    top = _resolved(str(root))
    if top is None:
        return ()
    out: list[Path] = []

    def add(p: Path | None) -> None:
        if p is None or top not in p.parents:
            return
        if any(_within(p, o) for o in out):
            return
        out[:] = [o for o in out if not _within(o, p)]
        out.append(p)

    for d in [*hidden_paths(), *config_dirs()]:
        add(_resolved(d))
    for f in hidden_files():
        add(_resolved(f))
    if mode == "workspace":
        add(_resolved(_state_home()))
    for f in config_paths():
        add(_resolved(f))
    return tuple(str(p) for p in out)


def _resolved(p: str) -> Path | None:
    if not p:
        return None
    try:
        return Path(_expand(p)).resolve()
    except (OSError, ValueError):
        return None


def _within(target: Path, top: Path) -> bool:
    return target == top or top in target.parents


def withheld(path: str, cwd: str | None = None) -> str:
    """Why a path the chosen set would otherwise reach is still not this
    session's to open: "hidden", "config", "state", or "" when it is."""
    if mode not in ("workspace", "readonly"):
        return ""
    target = _resolved(str(path))
    if target is None:
        return ""
    roots = [
        r
        for r in (_resolved(x) for x in roots_for(cwd, extra_roots))
        if r is not None
    ]
    for d in (_resolved(x) for x in config_dirs()):
        if d is not None and _within(target, d):
            return "config"
    for d in (_resolved(x) for x in hidden_paths()):
        if d is None or not _within(target, d):
            continue
        # A root inside a hidden folder wins under `workspace`, where
        # the namespace binds it over the mask. `readonly` binds none.
        if mode == "readonly" or not any(
            _within(r, d) and _within(target, r) for r in roots
        ):
            return "hidden"
    if any(target == _resolved(f) for f in hidden_files()):
        return "hidden"
    if any(target == _resolved(f) for f in config_paths()):
        return "config"
    home = _resolved(_state_home())
    if mode != "workspace" or home is None or not _within(target, home):
        return ""
    if any(_within(r, home) and _within(target, r) for r in roots):
        return ""
    for p in [*state_reads(), *self_paths()]:
        q = _resolved(p)
        if q is not None and _within(q, home) and _within(target, q):
            return ""
    reached = [*roots, *(_resolved(x) for x in read_roots())]
    if any(r is not None and r in home.parents for r in reached):
        return "state"
    return ""


def delegation_closed() -> bool:
    """Whether the door to other processes is shut RIGHT NOW."""
    return (
        mode in ("workspace", "readonly")
        and delegation == "deny"
        and seccomp.available()
    )


def desktop_closed() -> bool:
    """Whether a fenced command is kept off the user's desktop NOW."""
    if mode not in ("workspace", "readonly"):
        return False
    if delegation == "deny" and seccomp.available():
        return True
    return mode == "workspace" and bool(scoped()) and bwrap_available()


def missing(setting: str, delegate: str) -> list[tuple[str, str]]:
    if setting not in ("workspace", "readonly"):
        return []
    out: list[tuple[str, str]] = []
    if not available():
        out.append(
            ("no Landlock, so writes are not fenced", "/set sandbox off")
        )
    if delegate != "allow" and not seccomp.available():
        out.append(
            (
                "no seccomp filter, so a command can still ask a daemon "
                "to act for it",
                "/set sandbox_delegation allow",
            )
        )
    return out


def read_roots() -> list[str]:
    """The read set a `workspace` command gets beyond its roots: the runtime
    floor, the loader's files, this program's own read-later state, and the
    `sandbox_read` directories."""
    out: list[str] = []
    for p in [
        *RUNTIME_READ,
        *LOADER_READ,
        *NETWORK_READ,
        *XRESOURCE_READ,
        *state_reads(),
    ]:
        if os.path.exists(p) and p not in out:
            out.append(p)
    for p in shlex.split(extra_reads or ""):
        q = _expand(p)
        if q and os.path.exists(q) and q not in out:
            out.append(q)
    return out


def state_reads() -> list[str]:
    """This program's own state the model is sent back to read, existing
    directories only, read and never write."""
    from yvsai import paths

    makers = (
        paths.session_jobs_dir,
        paths.session_results_dir,
        paths.agents_dir,
        paths.images_dir,
        paths.artifacts_dir,
        paths.logs_dir,
        paths.global_memory_dir,
        lambda: paths.project_root_dir() / "memory",
        paths.cron_dir,
        paths.skills_dir,
        lambda: paths.project_skills_dir() or "",
        paths.exports_dir,
        paths.telegram_media_dir,
    )
    try:
        from yvsai.core import agents

        child = agents.is_child()
    except Exception as e:  # noqa: BLE001
        child = True
        _tell_child_unknown(e)
    out: list[str] = []
    for make in makers:
        try:
            d = str(make())
        except Exception:  # noqa: BLE001
            continue
        if os.path.isdir(d) and d not in out:
            out.append(d)
    try:
        top = paths.plugins_dir()
        cache = top / "cache"
        if (
            not top.is_symlink()
            and not cache.is_symlink()
            and cache.is_dir()
            and str(cache) not in out
        ):
            out.append(str(cache))
    except Exception:  # noqa: BLE001
        pass
    from yvsai import paths as _paths

    if not child or _paths.screen_owner():
        out += [d for d in _screen_reads() if d not in out]
    return out


# Whether the one trace row for an unanswerable `is_child()` has been written.
_child_unknown_told = False


def _tell_child_unknown(e: Exception) -> None:
    global _child_unknown_told
    if _child_unknown_told:
        return
    _child_unknown_told = True
    try:
        from yvsai.core import trace

        trace.event("sandbox_reads", child="unknown", exc=type(e).__name__)
    except Exception:  # noqa: BLE001
        pass


def _screen_reads() -> list[str]:
    """The private screen's `logs/` and `shots/`, real directories only."""
    from yvsai import paths

    try:
        sd = paths.screen_dir()
    except Exception:  # noqa: BLE001
        return []
    if os.path.islink(sd):
        return []
    out = []
    for name in ("logs", "shots"):
        d = str(sd / name)
        if os.path.isdir(d) and not os.path.islink(d):
            out.append(d)
    return out


def self_paths() -> list[str]:
    """The directories this program runs FROM, which the fence must leave
    readable under `workspace` wherever they are."""
    from yvsai import paths

    cands = [
        os.path.dirname(paths.self_executable()),
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        *sys.path,
    ]
    out: list[str] = []
    for c in cands:
        if not c:
            continue
        try:
            r = str(Path(c).resolve())
        except (OSError, ValueError):
            continue
        if not os.path.isdir(r) or _under(r, RUNTIME_READ):
            continue
        if any(r == o or r.startswith(o + "/") for o in out):
            continue
        out = [o for o in out if not o.startswith(r + "/")]
        out.append(r)
    # Every link on the way from the interpreter's path to the real file,
    # where nothing bound already holds it.
    for exe in (sys.executable, paths.self_executable()):
        for link in link_chain(exe or ""):
            if _under(link, out) or _under(link, RUNTIME_READ):
                continue
            if link not in out:
                out.append(link)
    return out


def link_chain(path: str, limit: int = 40) -> list[str]:
    """The symbolic links met resolving `path`, each as it is reached in the
    order met."""
    out: list[str] = []
    if not path:
        return out
    pending = os.path.abspath(path).split("/")
    cur = "/"
    met = 0
    while pending:
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            cur = os.path.dirname(cur)
            continue
        nxt = os.path.join(cur, part)
        if not os.path.islink(nxt):
            cur = nxt
            continue
        met += 1
        if met > limit:
            break
        if nxt not in out:
            out.append(nxt)
        try:
            target = os.readlink(nxt)
        except OSError:
            break
        if os.path.isabs(target):
            cur = "/"
        pending = target.split("/") + pending
    return out


def _under(path: str, prefixes) -> bool:
    return any(
        path == p or path.startswith(p.rstrip("/") + "/") for p in prefixes
    )


def readable(path: str, cwd: str | None = None) -> bool:
    """Whether the in-process tools may read here."""
    if mode == "readonly":
        # Reads the disk, minus what its namespace empties.
        return not withheld(path, cwd)
    if mode != "workspace":
        return True
    try:
        target = Path(_expand(str(path))).resolve()
    except (OSError, ValueError):
        return False
    if withheld(path, cwd):
        return False
    for root in [*roots_for(cwd, extra_roots), *self_paths(), *read_roots()]:
        try:
            r = Path(_expand(root)).resolve()
        except (OSError, ValueError):
            continue
        if target == r or r in target.parents:
            return True
    return False


def roots_for(cwd: str | None, extra: str = "") -> list[str]:
    """The writable set: where the command runs, the session's scratch
    directory, and whatever was configured."""
    out: list[str] = []
    for p in [cwd or os.getcwd(), scratch()]:
        if p and p not in out:
            out.append(p)
    for p in shlex.split(extra or ""):
        p = _expand(p)
        if p and p not in out:
            out.append(p)
    kept: list[str] = []
    for r in out:
        if os.path.dirname(r) != "/":
            kept.append(r)
        elif r == "/.cache":
            healed = _expand("~/.cache")
            if healed not in kept:
                kept.append(healed)
        elif os.path.isdir(r):
            kept.append(r)
        else:
            # The accidental case: a non-existent root-level path.
            if r not in _warned_roots:
                _warned_roots.add(r)
                print(
                    f"sandbox: write root {r!r} resolves to a direct child "
                    f"of / and does not exist — skipped, not fence-bound.",
                    file=sys.stderr,
                )
    return kept
