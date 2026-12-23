"""A git worktree for a subagent that works apart (`isolation: worktree`)."""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from yvsai import paths

TIMEOUT_S = 60
# A release runs where a turn or a quit waits on it: git that does not answer
# about a tree in this long leaves the worktree, never the wait.
RELEASE_TIMEOUT_S = 20
_PLAIN_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def make(agent_id: str, cwd: str | Path) -> tuple[Path | None, str]:
    """(the worktree's folder, "") or (None, why none was made)."""
    from yvsai.core.security.snapshot import _CONFIG, _env

    here = Path(cwd)
    env = _env()

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "--no-pager", *_CONFIG, *args],
            cwd=str(here),
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=TIMEOUT_S,
        )

    try:
        top = git("rev-parse", "--show-toplevel")
        if top.returncode != 0 or not top.stdout.strip():
            return None, f"{here} is not a git repository"
        if git("rev-parse", "--verify", "--quiet", "HEAD").returncode != 0:
            return None, "the repository has no commit to work from"
        dest = paths.agent_worktree(agent_id)
        dest.parent.mkdir(parents=True, exist_ok=True)
        done = git(
            "worktree",
            "add",
            "--detach",
            "--end-of-options",
            str(dest),
            "HEAD",
        )
    except subprocess.TimeoutExpired:
        return None, f"git did not answer in {TIMEOUT_S}s"
    except OSError as e:
        return None, f"git could not be run ({e.strerror or e})"
    if done.returncode != 0:
        last = (done.stderr or "").strip().splitlines()
        return None, (last[-1][:200] if last else f"exit {done.returncode}")
    dest = Path(os.path.realpath(dest))
    try:
        base = git("rev-parse", "--verify", "HEAD").stdout.strip()
        ref = git("symbolic-ref", "-q", "HEAD").stdout.strip()
    except (subprocess.TimeoutExpired, OSError):
        base, ref = "", ""
    _write_record(
        agent_id,
        {
            "path": str(dest),
            "repo": os.path.realpath(top.stdout.strip()),
            "base": base,
            "ref": ref,
            "made": time.time(),
        },
    )
    return dest, ""


@dataclass
class Outcome:
    """`fresh` is whether this call decided it, so a caller says it once."""

    agent_id: str
    kind: str
    path: str
    why: str = ""
    fresh: bool = False


def _record_file(agent_id: str) -> Path:
    from yvsai.core import agents

    return agents.agent_dir(agent_id) / "worktree.json"


def record(agent_id: str) -> dict:
    """The record `make` wrote, or {} for an agent that has none."""
    from yvsai.core import agents

    if not _PLAIN_ID.fullmatch(str(agent_id or "")):
        return {}
    f = _record_file(agent_id)
    if not f.is_file():
        return {}
    rec = agents._read_json(f, {})
    return rec if isinstance(rec, dict) and rec.get("path") else {}


def _write_record(agent_id: str, rec: dict) -> None:
    from yvsai.core import agents

    agents._write_json(_record_file(agent_id), rec)


def _hard_env() -> dict[str, str]:
    from yvsai.core.security.snapshot import _env

    # No global config either: a `core.excludesFile` there would hide an
    # untracked file from the check
    return _env(GIT_CONFIG_GLOBAL=os.devnull)


def _git(cwd: str, *args: str) -> subprocess.CompletedProcess:
    from yvsai.core.security.snapshot import _CONFIG

    return subprocess.run(
        [
            "git",
            "--no-pager",
            *_CONFIG,
            "-c",
            f"core.excludesFile={os.devnull}",
            *args,
        ],
        cwd=cwd,
        env=_hard_env(),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=RELEASE_TIMEOUT_S,
    )


def _last(done: subprocess.CompletedProcess) -> str:
    lines = (done.stderr or "").strip().splitlines()
    return lines[-1][:200] if lines else f"exit {done.returncode}"


def _ours(path: str, agent_id: str) -> bool:
    """Whether `path` is a folder this program made for this agent: named for
    it, in a `worktrees` folder of a project's state, no link on the way."""
    p = Path(path)
    if not p.is_absolute() or os.path.realpath(p) != str(p):
        return False
    projects = Path(os.path.realpath(paths.projects_root()))
    return (
        p.name == agent_id
        and p.parent.name == "worktrees"
        and p.parent.parent.parent == projects
    )


def changes(path: str, base: str = "", ref: str = "") -> str:
    """What keeps the worktree at `path` ("2 changed files", "1 commit not on
    main"), or an empty string where git reports nothing."""
    st = _git(
        path,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignore-submodules=none",
    )
    if st.returncode != 0:
        raise RuntimeError(f"git status: {_last(st)}")
    n = sum(1 for e in st.stdout.split("\0") if e[:2].strip())
    why = []
    if n:
        why.append(f"{n} changed file{'' if n == 1 else 's'}")
    head = _git(path, "rev-parse", "--verify", "HEAD")
    if head.returncode != 0:
        raise RuntimeError(f"git rev-parse: {_last(head)}")
    sha = head.stdout.strip()
    if sha != base:
        tips = [t for t in (base, ref) if t]
        reached = any(
            _git(path, "merge-base", "--is-ancestor", sha, t).returncode == 0
            for t in tips
        )
        if not reached:
            count = _git(path, "rev-list", "--count", sha, "--not", *tips)
            k = int(count.stdout.strip() or 0) if count.returncode == 0 else 0
            on = ref.removeprefix("refs/heads/") if ref else "its base"
            why.append(
                f"{k} commit{'' if k == 1 else 's'} not on {on}"
                if k
                else f"commits not on {on}"
            )
    return ", ".join(why)


def _ended(agent_id: str, here: bool) -> bool:
    """Finished, killed, failed or died, with no process of its own left."""
    from yvsai.core import agents

    if here:
        return True
    st = agents.read_status(agent_id)
    if st.get("state") not in agents.DEAD_STATES:
        return False
    pid = st.get("pid")
    return not (
        isinstance(pid, int)
        and pid != os.getpid()
        and agents._pid_alive(pid)
        and agents._is_this_agent(pid, agent_id)
    )


def release(
    agent_id: str,
    *,
    here: bool = False,
    wait: float = 0.0,
    told: bool = False,
) -> Outcome | None:
    """Remove an ended agent's worktree if it is clean, keep it if not."""
    try:
        return _release(agent_id, here, wait, told)
    except Exception as e:  # noqa: BLE001
        _trace("failed", agent_id, str(e)[:200])
        return None


def _stored(agent_id: str, rec: dict) -> Outcome:
    return Outcome(
        agent_id, str(rec["outcome"]), str(rec["path"]), str(rec.get("why"))
    )


def _release(
    agent_id: str, here: bool, wait: float, told: bool
) -> Outcome | None:
    from yvsai.core import agents

    rec = record(agent_id)
    if not rec:
        return None
    if rec.get("outcome"):
        return _stored(agent_id, rec)
    deadline = time.monotonic() + max(0.0, wait)
    while not _ended(agent_id, here):
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)
    with agents._locked(_record_file(agent_id)):
        rec = record(agent_id)
        if rec.get("outcome"):
            return _stored(agent_id, rec)
        kind, why = _decide(agent_id, rec)
        rec.update(outcome=kind, why=why, decided=time.time())
        if told:
            rec["told"] = True
        _write_record(agent_id, rec)
    _trace(kind, agent_id, why)
    return Outcome(agent_id, kind, str(rec["path"]), why, fresh=True)


def _decide(agent_id: str, rec: dict) -> tuple[str, str]:
    path = str(rec["path"])
    repo = str(rec.get("repo") or "")
    if not _ours(path, agent_id):
        return "failed", "not a worktree this program made for the agent"
    try:
        if not Path(path).exists():
            if repo and Path(repo).is_dir():
                _git(repo, "worktree", "prune")
            return "removed", "already gone"
        if why := changes(
            path, str(rec.get("base") or ""), str(rec.get("ref") or "")
        ):
            return "kept", why
        if not (repo and Path(repo).is_dir()):
            return "failed", "the repository it was made from is gone"
        done = _git(repo, "worktree", "remove", "--end-of-options", path)
        if done.returncode != 0:
            return "failed", _last(done)
        _git(repo, "worktree", "prune")
    except subprocess.TimeoutExpired:
        return "failed", f"git did not answer in {RELEASE_TIMEOUT_S}s"
    except (OSError, RuntimeError, ValueError) as e:
        return "failed", str(e)[:200]
    return "removed", ""


def _trace(kind: str, agent_id: str, why: str) -> None:
    try:
        from yvsai.core import trace

        trace.event("worktree_release", agent=agent_id, outcome=kind, why=why)
    except Exception:  # noqa: BLE001
        pass


def said(out: Outcome) -> str:
    """The sentence for a kept or left worktree; "" for one removed."""
    if out.kind == "kept":
        return (
            f"Its worktree at {out.path} is kept: it holds {out.why}. Its "
            f"changes are there, and nothing removes the folder now."
        )
    if out.kind == "failed":
        return (
            f"Its worktree at {out.path} was left where it is: it could not "
            f"be removed ({out.why})."
        )
    return ""


def kept_at(agent_id: str) -> str:
    """The path of a worktree kept or left at the agent's end, or ""."""
    rec = record(agent_id)
    return str(rec["path"]) if rec.get("outcome") in ("kept", "failed") else ""


def mark_told(agent_id: str) -> None:
    """Note that the parent or the user has been told of it."""
    from yvsai.core import agents

    try:
        with agents._locked(_record_file(agent_id)):
            rec = record(agent_id)
            if rec:
                rec["told"] = True
                _write_record(agent_id, rec)
    except OSError:
        pass


def sweep(root_id: str, wait: float = 0.0) -> list[Outcome]:
    """Release every ended agent's worktree below `root_id`, one `wait` shared
    by them all for killed processes to go."""
    from yvsai.core import agents

    out: list[Outcome] = []
    deadline = time.monotonic() + max(0.0, wait)
    try:
        tree = agents.descendants(root_id)
    except Exception:  # noqa: BLE001
        return out
    for spec in tree:
        if not record(spec.id):
            continue
        got = release(spec.id, wait=max(0.0, deadline - time.monotonic()))
        if got is not None and got.fresh:
            out.append(got)
    return out


def untold(root_id: str) -> list[str]:
    """A sentence for each worktree kept or left below `root_id` that nobody
    has been told of, each marked told as it is said."""
    from yvsai.core import agents

    lines: list[str] = []
    try:
        tree = agents.descendants(root_id)
    except Exception:  # noqa: BLE001
        return lines
    for spec in tree:
        if line := tell(spec.id):
            who = f"agent '{spec.name or spec.id}' ({spec.id})"
            lines.append(f"{who}: {line}")
    return lines


def tell(agent_id: str) -> str:
    """The sentence for this agent's kept or left worktree if nobody has been
    told of it, marked told; "" otherwise."""
    rec = record(agent_id)
    if rec.get("outcome") not in ("kept", "failed") or rec.get("told"):
        return ""
    mark_told(agent_id)
    return said(_stored(agent_id, rec))
