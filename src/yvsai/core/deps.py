"""What this machine is missing, and the one command that fixes it."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field

from yvsai import paths

# How a need is satisfied, which is also how it is installed.
APT = "apt"
PIP = "pip"  # a Python package, into the skills venv; no privilege
NPM = "npm"  # a node package, fetched on demand; no privilege
SYS = "system"  # neither: a setting or a daemon, reported and explained


@dataclass
class Need:
    """One capability, what it costs to be without it, and what answers it."""

    key: str
    why: str  # what breaks without it, in the user's terms
    kind: str = APT
    probes: tuple[str, ...] = ()
    imports: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()
    note: str = ""
    # Skills the need exists for. Empty is the program's own; otherwise it
    # is owed only while one of them is installed in the home.
    for_skills: tuple[str, ...] = ()


_DOCS = ("docx", "pdf", "pptx", "xlsx")


NEEDS: tuple[Need, ...] = (
    # -- the program itself ------------------------------------------
    Need(
        "git",
        "project scope, and the worktree, branch and review skills",
        probes=("git",),
        packages=("git",),
    ),
    Need(
        "node",
        "the MCP servers started with npx — context7 and "
        "sequential-thinking out of the box, and any npm package you "
        "install as one",
        probes=("npx",),
        packages=("nodejs", "npm"),
    ),
    Need(
        "clipboard",
        "Ctrl+V pastes an image",
        probes=("xclip", "wl-paste", "xsel"),
        # Chosen by session type at install time; see apt_packages().
        packages=("xclip",),
    ),
    Need(
        "xdg-utils",
        "/open hands a file or a link to the desktop",
        probes=("xdg-open",),
        packages=("xdg-utils",),
    ),
    Need(
        "askpass",
        "/sudo run can ask for a password",
        probes=("zenity", "kdialog"),
        packages=("zenity",),
    ),
    Need(
        "keyring",
        "API keys and the telegram bot token kept in your login "
        "keyring rather than a plaintext file",
        # The SERVICE. `keyring` the package is pinned in pyproject and
        # compiled into the npm build, so it is never what is missing.
        probes=(),
        packages=("gnome-keyring", "libsecret-1-0"),
    ),
    # -- the tools ---------------------------------------------------
    Need(
        "ffmpeg",
        "video sent to a model that can watch one",
        probes=("ffmpeg", "ffprobe"),
        packages=("ffmpeg",),
    ),
    Need(
        "poppler",
        "PDF pages rendered to images, and pptx thumbnails",
        probes=("pdftoppm",),
        packages=("poppler-utils",),
        for_skills=_DOCS,
    ),
    Need(
        "libreoffice",
        "converting between Office formats, legacy .doc, tracked "
        "changes, recalculating formulas",
        probes=("soffice", "libreoffice"),
        packages=("libreoffice",),
        for_skills=_DOCS,
    ),
    Need(
        "pandoc",
        "the docx conversion path",
        probes=("pandoc",),
        packages=("pandoc",),
        for_skills=_DOCS,
    ),
    Need(
        "tesseract",
        "OCR of a scanned PDF",
        probes=("tesseract",),
        packages=("tesseract-ocr",),
        for_skills=_DOCS,
    ),
    Need(
        "venv",
        "the document skills run their helper scripts",
        probes=(),  # probed by asking python3 for the module
        packages=("python3-venv",),
        for_skills=_DOCS,
    ),
    # -- the document skills, where a home still has one -------------
    Need(
        "skill-python",
        "reading, editing and validating docx, pptx, xlsx and pdf",
        kind=PIP,
        imports=(
            "defusedxml",
            "lxml",
            "openpyxl",
            "pandas",
            "pdfplumber",
            "pdf2image",
            "pypdf",
            "PIL",
            "markitdown",
        ),
        packages=(
            "defusedxml",
            "lxml",
            "openpyxl",
            "pandas",
            "pdfplumber",
            "pdf2image",
            "pypdf",
            "Pillow",
            "markitdown[all]",
        ),
        for_skills=_DOCS,
    ),
    Need(
        "skill-node",
        "creating Office files through node",
        kind=NPM,
        packages=("docx", "pptxgenjs"),
        for_skills=_DOCS,
    ),
    # -- settings, not packages --------------------------------------
    Need(
        "userns",
        "the kernel sandbox — /set sandbox workspace",
        kind=SYS,
        note=(
            "unprivileged user namespaces are off; bwrap cannot build "
            "one. On Ubuntu: sysctl -w "
            "kernel.apparmor_restrict_unprivileged_userns=0"
        ),
    ),
    Need(
        "linger",
        "a timer from /cron export fires while you are logged out",
        kind=SYS,
        note="loginctl enable-linger $USER",
    ),
)


def _venv_dir():
    """Where the document skills' Python packages live."""
    return paths.skills_venv_dir()


def venv_python():
    """The interpreter the skill scripts should run under, or None."""
    p = _venv_dir() / "bin" / "python"
    return p if p.exists() else None


def _keyring_backend() -> str:
    """What the secret store actually is, as `secrets.backend()` says."""
    try:
        from yvsai.backend.providers import secrets

        return str(secrets.backend())
    except Exception:  # noqa: BLE001
        return "file (0600)"


def _has_module(name: str, python=None) -> bool:
    py = python or venv_python()
    if py is None:
        return False
    try:
        r = subprocess.run(
            [str(py), "-c", f"import {name}"],
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _venv_possible(which=None) -> bool:
    which = which or shutil.which
    py = which("python3")
    if not py:
        return False
    try:
        r = subprocess.run(
            [py, "-c", "import venv"], capture_output=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _userns_ok() -> bool:
    """Whether bwrap can build a namespace, asked of bwrap itself."""
    try:
        from yvsai.core import sandbox

        return bool(sandbox.bwrap_available())
    except Exception:  # noqa: BLE001
        return False


def _lingering(user: str = "", run=None) -> bool:
    run = run or subprocess.run
    user = user or os.environ.get("USER") or ""
    if not user or not shutil.which("loginctl"):
        return False
    try:
        r = run(
            ["loginctl", "show-user", user, "--property=Linger"],
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return b"Linger=yes" in (r.stdout or b"")


def satisfied(need: Need, which=None) -> bool:
    """Whether this machine already has what the need asks for."""
    which = which or shutil.which
    if need.key == "keyring":
        # Asked of the BACKEND rather than of the import, because the
        # import always works here.
        return _keyring_backend().startswith("keyring")
    if need.key == "venv":
        return _venv_possible(which)
    if need.key == "userns":
        return _userns_ok()
    if need.key == "linger":
        return _lingering()
    if need.kind == PIP:
        return all(_has_module(m) for m in need.imports)
    if need.kind == NPM:
        # npm fetches these on demand, so they are never a blocker
        return bool(which("npm"))
    return any(which(p) for p in need.probes)


def _owed(need: Need) -> bool:
    """Whether the home has a skill this need exists for, or the need is the
    program's own."""
    if not need.for_skills:
        return True
    d = paths.skills_dir()
    return any((d / s / "SKILL.md").is_file() for s in need.for_skills)


def missing(which=None, needs=NEEDS) -> list[Need]:
    """Every need this home is owed and this machine does not already meet, in
    table order."""
    return [n for n in needs if _owed(n) and not satisfied(n, which)]


def session_clipboard(env=None) -> str:
    env = env if env is not None else os.environ
    wayland = env.get("WAYLAND_DISPLAY") or (
        env.get("XDG_SESSION_TYPE", "").lower() == "wayland"
    )
    return "wl-clipboard" if wayland else "xclip"


def apt_packages(need_list, env=None) -> list[str]:
    """The system packages to install for these needs, deduplicated."""
    out: list[str] = []
    for n in need_list:
        if n.kind != APT:
            continue
        pkgs = (
            [session_clipboard(env)]
            if n.key == "clipboard"
            else list(n.packages)
        )
        for p in pkgs:
            if p not in out:
                out.append(p)
    return out


# The package managers worth composing a line for, and how each spells "install
# without asking me again".
MANAGERS = (
    ("apt-get", "apt-get install -y"),
    ("dnf", "dnf install -y"),
    ("pacman", "pacman -S --noconfirm"),
    ("zypper", "zypper install -y"),
    ("apk", "apk add"),
)


def package_manager(which=None) -> tuple[str, str] | None:
    which = which or shutil.which
    for name, cmd in MANAGERS:
        if which(name):
            return name, cmd
    return None


@dataclass
class Plan:
    """What to run, split by who has to approve it."""

    apt: str = ""  # one privileged line, or ""
    pip: list[str] = field(default_factory=list)
    npm: list[str] = field(default_factory=list)
    manual: list[str] = field(default_factory=list)  # SYS needs


def plan(need_list, which=None, env=None) -> Plan:
    """Compose the commands for these needs."""
    which = which or shutil.which
    p = Plan()
    pkgs = apt_packages(need_list, env)
    if pkgs:
        mgr = package_manager(which)
        if mgr is None:
            p.manual.append(
                "no known package manager — install by hand: " + " ".join(pkgs)
            )
        else:
            p.apt = f"{mgr[1]} {' '.join(pkgs)}"
    for n in need_list:
        if n.kind == PIP:
            p.pip = list(n.packages)
        elif n.kind == NPM:
            p.npm = list(n.packages)
        elif n.kind == SYS and n.note:
            p.manual.append(n.note)
    return p


def venv_commands(packages) -> list[str]:
    """Create the skills environment and fill it."""
    d = _venv_dir()
    return [
        f"python3 -m venv {d}",
        f"{d / 'bin' / 'pip'} install --upgrade pip",
        f"{d / 'bin' / 'pip'} install " + " ".join(packages),
    ]


def setup_done() -> bool:
    """Whether first-run setup has already run in this home."""
    return paths.setup_marker().exists()


def mark_setup() -> None:
    """Record that it has, whatever the answer was."""
    try:
        paths.setup_marker().write_text("1\n")
    except OSError:
        pass
