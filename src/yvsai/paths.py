"""Every path yvsai touches, resolved in one place."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import threading
from collections.abc import MutableMapping
from pathlib import Path

APP = "yvsai"

# Owner only, on the root and on everything configuration lives in.
ROOT_MODE = 0o700
FILE_MODE = 0o600


# Set by tests/__init__.py, never in normal use. It exists because the suite
# found its way into the real ~/.yvsai and destroyed a providers.json.
_SANDBOX_ENV = "YVSAI_TEST_SANDBOX"


# Whether this interpreter takes `-P` (3.11 and later), and the entry it runs
# by path where it does not. See `self_argv`.
_SAFE_PATH = sys.version_info >= (3, 11)
LAUNCHER = Path(__file__).resolve().parent / "_launch" / "run.py"


def self_argv() -> list[str]:
    """How to run this program again, as an argv."""
    if is_compiled():
        return [self_executable()]
    if _SAFE_PATH:
        return [_interpreter(), "-P", "-m", "yvsai"]
    return [_interpreter(), str(LAUNCHER)]


def _interpreter() -> str:
    """`sys.executable` with its folder named as it really is."""
    exe = sys.executable
    if not exe:
        return exe
    folder, name = os.path.split(exe)
    return os.path.join(os.path.realpath(folder), name)


def self_executable(proc_exe: str = "/proc/self/exe") -> str:
    """The file this process is running from."""
    c = globals().get("__compiled__")
    if c is None:
        # Source, or a PyInstaller-style freeze, where sys.executable
        # IS the binary and is documented as such.
        return _interpreter()
    if os.path.exists(proc_exe):
        return os.path.realpath(proc_exe)
    name = os.path.basename(str(getattr(c, "original_argv0", "") or ""))
    d = str(getattr(c, "containing_dir", "") or "")
    if name and d:
        return os.path.join(d, name)
    return sys.executable


def is_compiled() -> bool:
    """Whether this process is a built binary rather than an interpreter
    running source."""
    return bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()


def self_command() -> str:
    """`self_argv()` as one shell-quoted string, for a unit file's ExecStart or
    a crontab line."""
    return " ".join(shlex.quote(a) for a in self_argv())


def vendor_bin() -> Path | None:
    """`vendor/bin` beside a built package's `yvsai.dist/`, or None."""
    v = vendor_dir()
    d = v / "bin" if v else None
    return d if d and d.is_dir() else None


def vendor_dir() -> Path | None:
    """`vendor/` beside a built package's `yvsai.dist/`, as the kernel resolves
    it, or None from source."""
    d = Path(self_executable()).resolve().parent.parent / "vendor"
    return d if d.is_dir() else None


def vendor_llama() -> Path | None:
    """The `llama-server` a built package carries for the embedder, or None."""
    v = vendor_dir()
    exe = v / "llama" / "llama-server" if v is not None else None
    return exe if exe is not None and exe.is_file() else None


def prepend_vendor_path(env: MutableMapping[str, str] | None = None) -> bool:
    """Put `vendor_bin()` at the front of PATH, once."""
    env = os.environ if env is None else env
    d = vendor_bin()
    if d is None:
        return False
    parts = env.get("PATH", "").split(os.pathsep) if env.get("PATH") else []
    if str(d) in parts:
        return False
    env["PATH"] = os.pathsep.join([str(d)] + parts)
    return True


def home_dir() -> str:
    """The user's home, surviving HOME set-but-empty."""
    env = os.environ.get("HOME", "")
    if env.strip():
        return env
    import pwd

    return pwd.getpwuid(os.getuid()).pw_dir


def expanduser_robust(path: str) -> str:
    """os.path.expanduser over home_dir()."""
    if path == "~" or path.startswith("~/"):
        return home_dir() + path[1:]
    return os.path.expanduser(path)


def home() -> Path:
    """The single root. $YVSAI_HOME wins, else ~/.yvsai."""
    env = os.environ.get("YVSAI_HOME", "").strip()
    if env:
        return Path(expanduser_robust(env))
    real = Path(home_dir()) / f".{APP}"
    if os.environ.get(_SANDBOX_ENV):
        raise RuntimeError(
            f"YVSAI_HOME is unset inside the test sandbox, so this would "
            f"resolve to {real} — the real state directory. Something "
            f"popped YVSAI_HOME instead of restoring it; restore the "
            f"previous value with addCleanup rather than deleting the key."
        )
    return real


# -- one root ---------------------------------------------------------------


# The active session's uuid rides in the environment, like YVSAI_HOME
_SESSION_ENV = "YVSAI_SESSION"


# The project scope rides in the environment beside the session, for the same
# reason. A child must never recompute it from its own cwd.
_SCOPE_ENV = "YVSAI_SCOPE"

_local = threading.local()


def set_thread_session(uuid: str) -> None:
    """Point THIS THREAD at a session directory."""
    _local.session = str(uuid or "")


def set_thread_scope(scope: str) -> None:
    """Point THIS THREAD at a project scope."""
    _local.scope = str(scope or "")


def child_env(base: dict | None = None) -> dict:
    """An environment for a child: this THREAD's session and scope in it."""
    env = dict(base if base is not None else os.environ)
    sid = current_session()
    scope = current_scope()
    if sid:
        env[_SESSION_ENV] = sid
    if scope:
        env[_SCOPE_ENV] = scope
    return env


def current_scope() -> str:
    return (
        getattr(_local, "scope", "")
        or os.environ.get(_SCOPE_ENV, "").strip()
        or "global"
    )


def scope_label() -> str:
    """The scope, short enough for the status line."""
    raw = current_scope()
    if raw == "global":
        return ""
    return raw.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")


def set_current_scope(scope: str) -> None:
    """Point the process (and any child it spawns) at a project scope."""
    if scope:
        os.environ[_SCOPE_ENV] = str(scope)
    else:
        os.environ.pop(_SCOPE_ENV, None)


def resolve_scope(start: Path | None = None) -> str:
    """Compute the scope for a directory: its git remote, else its own path."""
    d = str(start or Path.cwd())
    try:
        r = subprocess.run(
            ["git", "-C", d, "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        url = r.stdout.strip()
        if r.returncode == 0 and url:
            url = re.sub(r"^\w+://", "", url)
            url = re.sub(r"^[\w.-]+@", "", url).replace(":", "/", 1)
            if cleaned := re.sub(r"\.git$", "", url):
                return cleaned
    except Exception:  # noqa: BLE001
        pass
    try:
        return str(Path(d).resolve())
    except Exception:  # noqa: BLE001
        return d or "global"


def project_root_dir() -> Path:
    """This project's directory tree, under home, keyed by the current scope."""
    return home() / "projects" / _safe_scope(current_scope())


def agent_worktree(agent_id: str) -> Path:
    """Where a subagent whose type says `isolation: worktree` works: a git
    worktree of the project, under this project's own folder here and never in
    the working tree."""
    return project_root_dir() / "worktrees" / str(agent_id)


def orphaned_repo_store(start: Path | None = None) -> Path | None:
    """A `<repo>/.yvsai` left by the old repo-local tier, or None."""
    here = (start or Path.cwd()).resolve()
    root = home().resolve()
    for d in (here, *here.parents):
        if d == root:
            return None
        if (d / ".git").exists():
            p = d / f".{APP}"
            return p if p.is_dir() else None
    return None


def current_session() -> str:
    return (
        getattr(_local, "session", "")
        or os.environ.get(_SESSION_ENV, "").strip()
    )


def set_current_session(uuid: str) -> None:
    """Point the process (and any child it spawns) at a session directory."""
    if uuid:
        os.environ[_SESSION_ENV] = str(uuid)
    else:
        os.environ.pop(_SESSION_ENV, None)


def sessions_root() -> Path:
    """Where a NEW session's directory lives: under the current project, so a
    session's file artifacts (agents, trace, jobs, images) are grouped by the
    project that produced them."""
    return project_root_dir() / "sessions"


def _legacy_sessions_root() -> Path:
    """Where sessions lived before P2 of the state-dir consolidation, still
    read so a session created there keeps working (read-old / write-new)."""
    return home() / "sessions"


def find_session_dir(uuid: str | None = None) -> Path | None:
    """Locate an EXISTING session dir, or None."""
    sid = (uuid or current_session()).strip()
    if not sid:
        return None
    here = sessions_root() / sid
    if here.is_dir():
        return here
    projects = home() / "projects"
    if projects.is_dir():
        for cand in projects.glob(f"*/sessions/{sid}"):
            if cand.is_dir():
                return cand
    legacy = _legacy_sessions_root() / sid
    if legacy.is_dir():
        return legacy
    return None


def session_dir(uuid: str | None = None) -> Path:
    sid = (uuid or current_session()).strip()
    if not sid:
        raise ValueError("no active session")
    existing = find_session_dir(sid)
    if existing is not None:
        return existing
    d = sessions_root() / sid
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    _drop_other(d)
    return d


def _scoped(name: str, legacy: Path) -> Path:
    """A per-session subdirectory when a session is active, else the legacy
    path."""
    sid = current_session()
    return (sessions_root() / sid / name) if sid else legacy


# -- files -----------------------------------------------------------------
# Flat and few.


def settings_file() -> Path:
    return home() / "settings.json"


def project_settings_file() -> Path | None:
    """A project's settings overlay, or None for the global scope."""
    if current_scope() == "global":
        return None
    return project_root_dir() / "settings.json"


def providers_file() -> Path:
    return home() / "providers.json"


def allowlist_file() -> Path:
    return home() / "allowlist.json"


def mcp_file() -> Path:
    return home() / "mcp.json"


def project_mcp_file() -> Path | None:
    if current_scope() == "global":
        return None
    return project_root_dir() / "mcp.json"


def hooks_file() -> Path:
    """What runs when something happens."""
    return home() / "hooks.json"


def themes_dir() -> Path:
    """Themes the user wrote, one JSON file each."""
    return home() / "themes"


def output_styles_dir() -> Path:
    """Output styles the user wrote, one markdown file each."""
    return home() / "output-styles"


def user_workflows_dir() -> Path:
    """In `protected_dirs()` and the remembered yes to a repository's scripts
    (`workflow_trust_file`) lives inside it for the same reason."""
    return home() / "workflows"


def workflow_trust_file() -> Path:
    """Under `user_workflows_dir()`, so the guard that refuses a write there
    refuses a forged yes too."""
    return user_workflows_dir() / ".trusted.json"


def trusted_file() -> Path:
    """The folders the user trusts, by real path."""
    return home() / "trusted.json"


def session_workflows_dir() -> Path:
    """Under the session, never the working folder."""
    return _scoped("workflows", logs_dir() / "workflows")


def workflow_run_dir(run_id: str) -> Path:
    return session_workflows_dir() / str(run_id)


def mcp_env_file() -> Path:
    """One env file loaded into every MCP server, so mcp.json holds no secret."""
    return home() / "mcp.env"


def telegram_file() -> Path:
    return home() / "telegram.json"


def soul_file() -> Path:
    return home() / "soul.md"


def project_soul_file() -> Path | None:
    """A project's persona, or None for the global scope."""
    if current_scope() == "global":
        return None
    return project_root_dir() / "soul.md"


def db_file() -> Path:
    return home() / "yvsai.db"


def history_file() -> Path:
    return home() / "history"


# -- the pages memory ------------------------------------------------------


def _safe_scope(scope: str) -> str:
    """A filesystem-safe directory name for a project scope."""
    out = "".join(
        c if (c.isalnum() or c in "._-") else "-" for c in (scope or "")
    )
    # Strip leading/trailing dots too, so a bare "." or ".." cannot survive
    # as a traversal segment
    return out.strip("-.") or "default"


def cron_dir() -> Path:
    """Scheduled tasks, one directory each."""
    return project_root_dir() / "cron"


def cron_task_dir(name: str) -> Path:
    """One task."""
    return cron_dir() / _safe_scope(name)


def projects_root() -> Path:
    """Where every project's own state lives, one folder per scope."""
    return home() / "projects"


def cron_unheard_dir() -> Path:
    """Runs of scheduled tasks that no terminal has been told about yet, from
    every project, one file each."""
    return home() / "cron-unheard"


def cron_lock_file() -> Path:
    """The tick lock."""
    return cron_dir() / ".tick.lock"


def global_memory_dir() -> Path:
    """Cross-project memory: who the user is, rules that are not repo-bound."""
    return home() / "memory"


def project_memory_dir(scope: str) -> Path:
    """This project's pages, keyed by its scope."""
    return home() / "projects" / _safe_scope(scope) / "memory"


def agent_memory_dir(scope: str, agent_type: str) -> Path:
    """A plugin agent type's own pages, for a type whose `memory` is `local`."""
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", str(agent_type or ""))
    safe = safe.lstrip(".") or "agent"
    return project_memory_dir(scope) / "agents" / safe


def dream_file(scope: str) -> Path:
    """The memory pass's state, per project: how far each session has been
    read, the strikes and the ranges set aside, when it last ran
    (`core/dream/state.py`)."""
    return project_memory_dir(scope).parent / "dreams.json"


def dream_dir(scope: str) -> Path:
    """What a dream pass keeps between its two stages, per project."""
    return project_memory_dir(scope) / "dream"


def security_dir(scope: str) -> Path:
    """The security review's state, per project (`core/security/`)."""
    return home() / "projects" / _safe_scope(scope) / "security"


def memory_index_file(scope: str) -> Path:
    """The derived FTS5 index, beside the project store it indexes."""
    return project_memory_dir(scope).parent / "index.db"


def mcp_data_dir(name: str, scoped: bool = False) -> Path:
    """Where an MCP server may write its files, owner-only (0700)."""
    base = project_root_dir() if scoped else home()
    d = base / "mcp" / _safe_scope(name)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    _drop_other(d)
    return d


def skills_dir() -> Path:
    return home() / "skills"


def agent_types_dir() -> Path:
    """The user's own agent types, one markdown file each, beside the built-ins
    that ship (`store/agent_types.py`)."""
    return home() / "agents"


# -- install scope: Only this project ---------------


def project_skills_dir() -> Path | None:
    """This project's own skills, beside its settings overlay."""
    if current_scope() == "global":
        return None
    return project_root_dir() / "skills"


def project_agent_types_dir() -> Path | None:
    """This project's own agent types, beside its skills."""
    if current_scope() == "global":
        return None
    return project_root_dir() / "agents"


def logs_dir() -> Path:
    return home() / "logs"


def search_cooldown_file() -> Path:
    """The web search pause every process reads (core/searching.py)."""
    return home() / "search-cooldown.json"


# Per-session forms of the log-tree writers.
def session_trace_file() -> Path:
    return _scoped("trace.jsonl", logs_dir() / "trace.jsonl")


def session_empty_dir() -> Path:
    return _scoped("empty", logs_dir() / "empty")


def session_scratch_dir() -> Path:
    """The temp directory a sandboxed command gets, instead of /tmp."""
    return _scoped("scratch", logs_dir() / "scratch")


def session_jobs_dir() -> Path:
    return _scoped("jobs", logs_dir() / "jobs")


def session_results_dir() -> Path:
    return _scoped("results", logs_dir() / "results")


def session_baselines_dir() -> Path:
    """How each file the agent tree wrote was before its first write this
    session (`core/session_files.py`), for the side column's Files section."""
    return _scoped("baselines", logs_dir() / "baselines")


def cache_dir() -> Path:
    return home() / "cache"


def theme_fit_file() -> Path:
    """Skins fitted to a terminal's own background under `ground auto`, kept
    between starts because a fit is about a tenth of a second a skin and boot
    would pay it every time (`ui/termfit.py`)."""
    return cache_dir() / "theme-fit.json"


# The agent that owns this process's screen, or "": a terminal's screen is its
# session's. See `own_screen`.
_screen_owner = ""
_OWNER = re.compile(r"[A-Za-z0-9_-]{1,64}")


def own_screen(agent_id: str) -> None:
    """This process is the subagent `agent_id`, and a screen it starts is its
    own."""
    global _screen_owner
    agent_id = str(agent_id or "")
    if agent_id and not _OWNER.fullmatch(agent_id):
        raise ValueError(f"not an agent id: {agent_id!r}")
    _screen_owner = agent_id


def screen_view_file() -> Path:
    """The size the user last left the view-only window at
    (`core/screen/watch.py`)."""
    return home() / "screen-view.json"


def screen_owner() -> str:
    """The agent whose screen this process's is, or "" in a terminal."""
    return _screen_owner


def screen_dir() -> Path:
    """Everything a private screen keeps that is not a socket."""
    if _screen_owner:
        name = f"screen-{_screen_owner}"
        return _scoped(name, logs_dir() / name)
    return _scoped("screen", logs_dir() / "screen")


def screen_earlier_dir() -> Path:
    """Where `/new` and `/resume` move an earlier conversation's `shots/` and
    `logs/`, one numbered directory per move."""
    return screen_dir() / "earlier"


# A unix socket's path is capped at 108 bytes with its terminating NUL
SCREEN_RUN_MAX = 80


def screen_run_dir() -> Path:
    """Where a private screen's sockets and its cookie live."""
    # A subagent's is keyed on its own id: it shares its parent's session,
    # and one run directory is one cookie and one bus socket.
    ident = _screen_owner or current_session()[:8] or str(os.getpid())
    run = cache_dir() / "scr" / ident
    if len(os.fsencode(str(run))) > SCREEN_RUN_MAX:
        xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
        cand = Path(xdg) / f"yvsai-scr-{ident}" if xdg else None
        if (
            cand is not None
            and os.path.isdir(xdg)
            and len(os.fsencode(str(cand))) <= SCREEN_RUN_MAX
        ):
            run = cand
        else:
            run = Path("/tmp") / f"yvsai-scr-{os.getuid()}-{ident}"
    return run


def setup_marker() -> Path:
    """Records that first-run setup has run once in this home."""
    return home() / ".setup"


def skills_venv_dir() -> Path:
    """The Python environment the bundled document skills import from."""
    return home() / "skills-venv"


def bin_dir() -> Path:
    """What this program downloads and then RUNS: the llama.cpp build and the X
    server, a folder each."""
    return home() / "bin"


def voice_dir() -> Path:
    """Speech recognition's own home: the Python environment it runs in
    (`env/`) and the models it hears with (`models/`), installed by `/voice
    install`."""
    return home() / "voice"


def voice_env_dir() -> Path:
    """The voice server's own Python environment, made by uv."""
    return voice_dir() / "env"


def voice_models_dir() -> Path:
    """The speech models, one folder an engine."""
    return voice_dir() / "models"


def voice_run_dir() -> Path:
    """The running voice server's socket, key, start lock and log."""
    run = cache_dir() / "voice"
    if len(os.fsencode(str(run))) <= SCREEN_RUN_MAX:
        return run
    tag = hashlib.sha256(os.fsencode(str(home()))).hexdigest()[:12]
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg and os.path.isdir(xdg):
        cand = Path(xdg) / f"yvsai-voice-{tag}"
        if len(os.fsencode(str(cand))) <= SCREEN_RUN_MAX:
            return cand
    return Path("/tmp") / f"yvsai-voice-{os.getuid()}-{tag}"


def models_dir() -> Path:
    """Where a model fetched from a Hugging Face link lands, one folder per
    repository (`owner/repo/`)."""
    return home() / "models"


def llama_dir() -> Path:
    """Where `/server install` unpacks a llama.cpp build."""
    return bin_dir() / "llama"


def subscription_bin_dir() -> Path:
    """Where `/subscription install` unpacks the proxy that serves a
    subscription (`core/cliproxy.py`): under `bin/`, which this program
    downloads into and then runs, so it is protected with the rest."""
    return bin_dir() / "subscription"


def subscription_dir() -> Path:
    """The subscription proxy's own state: the config this program writes at
    every start, and `auth/`, the tokens of every account signed in through it.
    """
    return home() / "subscription"


def update_file() -> Path:
    """What the daily update check keeps (`core/update.py`): when it last asked
    the registry, the version it installed and whether the first start of that
    version has said so."""
    return home() / "update.json"


def banner_seen_file() -> Path:
    """The last version whose first start drew the full opening screen (`banner
    auto`): the sigil box with what is new comes once per version, the
    three-row header every other time."""
    return home() / "banner-seen"


def model_catalogue_file() -> Path:
    return cache_dir() / "model-catalogue.json"


def update_lock_file() -> Path:
    """Held while one terminal installs an update, so two do not run npm over
    each other; a dead holder's pid is taken over."""
    return home() / "update.lock"


def telemetry_dir() -> Path:
    """What telemetry, failure reports and feedback keep here (`core/report/`)."""
    return home() / "telemetry"


def doctor_dir() -> Path:
    """Every report is redacted before it is written."""
    return home() / "doctor"


def plugins_dir() -> Path:
    """Installed plugins (`store/plugins/`): `installed.json`, the list saying
    which are on and where each one's files are, and `cache/`, a pinned folder
    per plugin version, read-only once written."""
    return home() / "plugins"


def xserver_dir() -> Path:
    """Where `/screen install` unpacks the X server a private screen runs on a
    machine that has none (`core/screen/bundle.py`)."""
    return bin_dir() / "xserver"


def roster_dir(cwd: str) -> Path:
    """Live sessions working in one directory, one file each."""
    return cache_dir() / "roster" / _safe_scope(cwd)


def telegram_pairing_file() -> Path:
    """The live pairing secret, while a QR is on screen waiting to be scanned."""
    return cache_dir() / "telegram-pairing.json"


def telegram_lock_file() -> Path:
    """The poll lock."""
    return cache_dir() / "telegram.lock"


def telegram_dir() -> Path:
    """The phone daemon's own state: its socket, the socket's key, the map of
    conversations to topics, and the queue of messages it has taken off
    Telegram but not yet handled."""
    return cache_dir() / "telegram"


def telegram_keyboard_file() -> Path:
    """The reply keyboard the phone was last sent, so a daemon that ships
    another sends it once and a daemon that ships the same one says nothing at
    its start."""
    return telegram_dir() / "keyboard.json"


def telegram_old_files() -> tuple[Path, Path, Path]:
    """What the bridge before the daemon kept: its greeting's message id (the
    anchor), the terminal the phone was pointed at, and one file per terminal
    polling."""
    return (
        cache_dir() / "telegram-anchor.json",
        cache_dir() / "telegram-focus.json",
        cache_dir() / "tg-instances",
    )


def telegram_socket() -> Path:
    """Where the daemon listens."""
    return telegram_dir() / "run" / "daemon.sock"


def telegram_socket_key() -> Path:
    """The 32 random bytes a client proves it can read in its hello."""
    return telegram_dir() / "socket.key"


def telegram_topics_file() -> Path:
    return telegram_dir() / "topics.json"


def telegram_queue_dir() -> Path:
    """Updates taken off Telegram and written down before the offset that
    acknowledges them moves, so a crash between the two loses nothing."""
    return telegram_dir() / "queue"


def telegram_daemon_lock() -> Path:
    """The daemon's own flock, beside the poll lock: one daemon a home."""
    return telegram_dir() / "daemon.lock"


def telegram_daemon_log() -> Path:
    """The daemon has no screen, so what it says goes here."""
    return logs_dir() / "telegram-daemon.log"


def telegram_unit_file() -> Path:
    """The systemd user unit `/telegram boot on` writes, so the daemon starts
    at login."""
    unit = "yvsai-telegram.service"
    return Path.home() / ".config" / "systemd" / "user" / unit


def telegram_media_dir(uuid: str | None = None) -> Path:
    """Where a photo, video, or voice note sent to the bot is downloaded, so
    the model gets a real path it can act on."""
    if uuid:
        found = find_session_dir(uuid)
        if found is not None:
            return found / "telegram-media"
        return home() / "telegram-media"
    return _scoped("telegram-media", home() / "telegram-media")


def exports_dir() -> Path:
    """Where a conversation written out for a user goes."""
    return home() / "exports"


def keys_file() -> Path:
    """The plaintext key store, used when there is no working keyring."""
    return home() / "keys.json"


def goals_file() -> Path:
    return home() / "goals.json"


def model_flags_file() -> Path:
    """A local model's own launch line, by model name, as the user pasted it
    (`backend/modelflags.py`, `/model flags`)."""
    return home() / "model-flags.json"


def agents_dir() -> Path:
    """The agent tree."""
    return _scoped("agents", unscoped_agents_dir())


def unscoped_agents_dir() -> Path:
    """The agent tree where no session is set: the fallback `agents_dir` takes,
    and a folder the write guard holds whether or not this process has a
    session."""
    return cache_dir() / "agent-trees"


def agent_roots_file() -> Path:
    """Global presence of every live root, for cross-session discovery."""
    return unscoped_agents_dir() / "roots.json"


def move_agent_folders() -> list[str]:
    """Move what the old layout left where the new one reads, once each start
    finds anything."""
    moved: list[str] = []
    types, trees = agent_types_dir(), unscoped_agents_dir()
    try:
        if types.is_dir() and not types.is_symlink():
            for entry in sorted(types.iterdir()):
                if entry.suffix == ".md" and entry.is_file():
                    continue
                dst = trees / entry.name
                if dst.exists() or dst.is_symlink():
                    continue
                trees.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.replace(entry, dst)
                if "agent trees" not in moved:
                    moved.append("agent trees")
        old = home() / "agent-types"
        if old.is_dir() and not old.is_symlink():
            for entry in sorted(old.glob("*.md")):
                dst = types / entry.name
                if dst.exists() or dst.is_symlink() or not entry.is_file():
                    continue
                types.mkdir(parents=True, exist_ok=True, mode=0o700)
                os.replace(entry, dst)
                if "agent types" not in moved:
                    moved.append("agent types")
            try:
                old.rmdir()
            except OSError:
                pass
    except OSError:
        pass
    return moved


def session_marker() -> Path:
    """Global, beside the single DB."""
    return home() / "current-session"


def images_dir() -> Path:
    """Pasted and attached images, one directory per day."""
    return _scoped("images", home() / "images")


def artifacts_dir() -> Path:
    """Deliverables a session produces that are not code in the working tree."""
    return _scoped("artifacts", cache_dir() / "artifacts")


def owners_dir() -> Path:
    """Who is using each shared resource, one file per resource."""
    return cache_dir() / "owners"


def checkpoints_dir() -> Path:
    """File snapshots for /rewind, one directory per session."""
    return home() / "checkpoints"


def server_log() -> Path:
    return logs_dir() / "server.log"


def server_quirks_file() -> Path:
    return cache_dir() / "server_quirks.json"


def clean_pythonpath() -> None:
    """Drop every empty and relative component of PYTHONPATH from this
    process's environment, before anything is launched."""
    raw = os.environ.get("PYTHONPATH")
    if raw is None:
        return
    kept = [c for c in raw.split(os.pathsep) if c and os.path.isabs(c)]
    if kept:
        os.environ["PYTHONPATH"] = os.pathsep.join(kept)
    else:
        os.environ.pop("PYTHONPATH", None)


def private_umask() -> int:
    """Make owner-only the default for everything this process writes."""
    return os.umask(0o077)


# Bumped when the repair walk needs to run again
_TIGHTEN_MARK = ".modes-tightened-v1"


def tighten(root: Path) -> None:
    """Make the root private, and repair config files an older version left
    readable."""
    # The fort gate, unconditionally and cheaply: one chmod of the root,
    # the directory nobody else may traverse, behind which every file mode
    # sits.
    try:
        root.chmod(ROOT_MODE)
    except OSError:
        pass
    mark = root / _TIGHTEN_MARK
    if mark.exists():
        return
    for path, dirs, files in os.walk(root):
        for name in dirs:
            _drop_other(Path(path) / name)
        for name in files:
            _drop_other(Path(path) / name)
    try:
        mark.touch()
        mark.chmod(FILE_MODE)
    except OSError:
        pass


def _drop_other(p: Path) -> None:
    try:
        cur = stat.S_IMODE(p.lstat().st_mode)
    except OSError:
        return
    if p.is_symlink():
        return  # its target is chmodded on its own row; the link is not ours
    if not cur & 0o077:
        return  # already private
    try:
        p.chmod(cur & 0o7700)
    except OSError:
        pass


def ensure() -> Path:
    """Create the root and its directories."""
    root = home()
    for d in (root, skills_dir(), logs_dir(), cache_dir()):
        d.mkdir(parents=True, exist_ok=True)
    # A fresh home gets its default MCP servers. Here because this is the
    # one place that knows a home is new; see mcp.config.seed.
    from yvsai.mcp import config as _mcp_config

    _mcp_config.seed()
    from yvsai.store import skills as _skills

    _skills.seed()
    tighten(root)
    # The current project's tree (memory, checkpoints under home, sessions)
    # is created lazily by the getters that need it
    checkpoints_dir().mkdir(parents=True, exist_ok=True)
    # Keep the cache obviously disposable, so a stranger (or future you)
    # deleting it does not lose anything that matters.
    marker = cache_dir() / "README"
    if not marker.exists():
        marker.write_text("Regenerable. Safe to delete at any time.\n")
    return root


# -- migration -------------------------------------------------------------

_OLD_CONFIG = Path.home() / ".config" / "llmtui"
_OLD_LOG = Path.home() / ".cache" / "llmtui-server.log"


def migrate() -> list[str]:
    """Fold the old yvsai layout into the new root."""
    if not _OLD_CONFIG.exists() and not _OLD_LOG.exists():
        return []
    stamp = cache_dir() / "migrated-from-llmtui"
    if stamp.exists():
        return []

    ensure()
    moved: list[str] = []

    def copy(src: Path, dst: Path, label: str) -> None:
        if not src.exists():
            return
        # ensure() has already created the destination directories, so
        # an exists() check would skip every one of them.
        if dst.exists() and not (dst.is_dir() and not any(dst.iterdir())):
            return
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)
        moved.append(label)

    # settings.json/providers.json are read by the loaders, which
    # understand both formats during the transition
    copy(_OLD_CONFIG / "settings.json", home() / "settings.json", "settings")
    copy(
        _OLD_CONFIG / "providers.json", home() / "providers.json", "providers"
    )
    copy(
        _OLD_CONFIG / "command_allowlist.json",
        home() / "allowlist.json",
        "allowlist",
    )
    copy(_OLD_CONFIG / "history", history_file(), "input history")
    # Conversations become rows in the database, not files.
    copy(
        _OLD_CONFIG / "conversations",
        home() / "cache" / "legacy-conversations",
        "saved conversations",
    )
    copy(_OLD_LOG, server_log(), "server log")

    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(f"migrated from {_OLD_CONFIG}\n")
    return moved


def describe() -> list[tuple[str, Path]]:
    """(label, path) for /config."""
    # The project-scoped pair is None in the global scope, and a None is
    # not a row.
    scoped = [
        ("project soul", project_soul_file()),
        ("project settings", project_settings_file()),
        # The servers installed for this project alone: listed because
        # the guard is derived from here, as mcp.json's is.
        ("project mcp servers", project_mcp_file()),
        ("project skills", project_skills_dir()),
        ("project agent types", project_agent_types_dir()),
    ]
    return [
        ("soul", soul_file()),
        *[(label, p) for label, p in scoped if p is not None],
        ("settings", settings_file()),
        ("providers", providers_file()),
        ("allowlist", allowlist_file()),
        ("mcp servers", mcp_file()),
        ("hooks", hooks_file()),
        # The environment every MCP server is launched with which is a
        # shorter route to running code than mcp.json is.
        ("mcp env", mcp_env_file()),
        ("telegram", telegram_file()),
        # The phone daemon's socket, key, topic map and inbound queue.
        ("phone daemon", telegram_dir()),
        ("phone socket key", telegram_socket_key()),
        ("phone topics", telegram_topics_file()),
        # The plaintext key fallback.
        ("keys (fallback)", keys_file()),
        ("goals", goals_file()),
        ("model launch flags", model_flags_file()),
        ("agents", agents_dir()),
        ("agent types", agent_types_dir()),
        ("themes", themes_dir()),
        # The skins fitted to the terminal's background; in the listing
        # because the guard is derived from it, the theme folder's
        # reason.
        ("terminal fits", theme_fit_file()),
        ("output styles", output_styles_dir()),
        # The user's own workflows (with the remembered yes to a
        # repository's) and this session's runs, journals included.
        ("workflows", user_workflows_dir()),
        ("workflow runs", session_workflows_dir()),
        # The folders trusted to have their own files read into the
        # prompt; in the listing because the guard is derived from it.
        ("trusted folders", trusted_file()),
        # Scheduled tasks. In the listing because /config should show
        # where they live, and in the listing BECAUSE protected_paths()
        # is derived from it.
        ("scheduled tasks", cron_dir()),
        ("runs not yet told", cron_unheard_dir()),
        ("images", images_dir()),
        ("database", db_file()),
        # The pages the model is shown, and the dreamer's watermark
        # over the sessions it has read. Both are in the listing
        # BECAUSE the guard is derived from it.
        ("memory pages", global_memory_dir()),
        ("project memory", project_memory_dir(current_scope())),
        ("dreams", dream_file(current_scope())),
        # The security review's findings and its record of what it has
        # read.
        ("security findings", security_dir(current_scope())),
        ("skills", skills_dir()),
        # What `/server install` and `/screen install` unpack.
        ("installed programs", bin_dir()),
        ("downloaded models", models_dir()),
        # The speech server's environment and models: a program this
        # one starts. In the listing because the guard is derived from
        # it.
        ("speech recognition", voice_dir()),
        # The subscription proxy's config and the tokens of every
        # account signed in through it; in the listing because the
        # guard is derived from it.
        ("subscription accounts", subscription_dir()),
        ("telemetry", telemetry_dir()),
        # Feedback's tickets and their secrets, on `protected_paths()`
        # so the fence keeps them from reads; listed because that is
        # derived from here.
        ("feedback tickets", telemetry_dir() / "tickets.json"),
        ("doctor", doctor_dir()),
        # Installed plugins, and the list that turns each one on.
        ("plugins", plugins_dir()),
        ("installed plugins", plugins_dir() / "installed.json"),
        ("history", history_file()),
        ("server log", server_log()),
        ("cache", cache_dir()),
    ]
