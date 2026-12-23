"""Whether a goal is finished, asked of the work rather than of the model."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from yvsai.store import checklist, verification

# The shell tool's ceiling. A check that runs longer is detached as a job
# rather than killed, and the goal says it is verifying.
RUN_TIMEOUT = 120

# How much of a failing check's output comes back.
TAIL_CHARS = 1200

PASS, FAIL, PENDING, RUNNING, UNRUN, SKIPPED = (
    "pass",
    "fail",
    "pending",
    "running",
    "unrun",
    "skipped",
)


@dataclass
class Result:
    item: checklist.Item
    status: str
    said: str
    tail: str = ""  # a failing command's last output
    # False when the PERSON stopped or refused the check: Esc on the
    # harness's own run, or a no on its card.
    counts: bool = True
    after: str = ""
    hooked: bool = False


@dataclass
class Outcome:
    results: list[Result]
    flags: list[str] = field(default_factory=list)
    since: float = 0.0

    @property
    def state(self) -> str:
        st = {r.status for r in self.results}
        if st & {FAIL, UNRUN}:
            return "refused"
        if RUNNING in st:
            return "verifying"
        if PENDING in st or not self.results:
            return "claimed"
        return "verified"

    def after(self) -> str:
        """What plugins' hooks said of the checks' calls, in order."""
        return "".join(
            f"\n{r.after.strip()}" for r in self.results if r.after.strip()
        )

    def checked(self) -> list[Result]:
        return [r for r in self.results if r.item.harness]

    def pending(self) -> list[Result]:
        return [r for r in self.results if r.status == PENDING]

    def lines(self) -> list[str]:
        mark = {
            PASS: "✓",
            FAIL: "✗",
            PENDING: "…",
            RUNNING: "◍",
            UNRUN: "✗",
            SKIPPED: "·",
        }
        return [
            f"{mark.get(r.status, '?')} {r.item.line()} — {r.said}"
            for r in self.results
        ]

    def summary(self) -> str:
        """A few words for the tool row's result column."""
        done = sum(r.status == PASS for r in self.checked())
        n = len(self.checked())
        bad = [r for r in self.results if r.status in (FAIL, UNRUN)]
        if self.state == "refused" and bad:
            return f"refused · {bad[0].item.text[:40]} {bad[0].said}"[:80]
        if self.state == "verifying":
            run = next(r for r in self.results if r.status == RUNNING)
            return f"verifying · {run.said}"
        if self.state == "claimed":
            need = len(self.pending())
            head = f"{done} of {n} checked ✓ · " if n else "nothing checked · "
            return (
                f"claimed · {head}{need or 'the goal'} needs you"
                if need
                else f"claimed · {head}needs you"
            )
        return f"verified · {done} of {n} ✓"


@dataclass
class Ran:
    """What running one command came to."""

    code: int | None
    how: str
    tail: str = ""
    job: int | None = None
    counts: bool = True  # False: the user refused it (see Result)
    after: str = ""
    hooked: bool = False  # a plugin's hook refused it (see Result)


def last_change(root: str | None) -> float | None:
    """The newest modification time in the working tree, or None when it cannot
    be known."""
    from yvsai.core import backend, world

    if not root or not backend.is_local():
        return None
    try:
        snap = world.snapshot(root)
    except OSError:
        return None
    if not snap:
        return None
    return max(snap.values()) / 1e9


def _path(root: str | None, raw: str) -> str:
    p = os.path.expanduser(raw)
    if not os.path.isabs(p) and root:
        p = os.path.join(root, p)
    return p


# The most of a file a check reads. A check asks one thing of a file and the
# files those are asked of are sources, logs and data, not artefacts.
READ_MAX = 16_000_000


class TooLarge(OSError):
    """A file past `READ_MAX`: the check could not be run, and says so."""


def _read(root: str | None, raw: str, text: bool = True) -> tuple[bool, str]:
    """(exists, text) through the backend, so a remote workspace reads where
    the work is; refused like a tool read where the fence says so."""
    from yvsai.core import backend, sandbox

    p = _path(root, raw)
    if not sandbox.readable(p, root):
        raise PermissionError(f"{raw} is outside what may be read here")
    fs = backend.active()
    st = fs.stat(p)
    if not st.exists:
        return False, ""
    if not st.is_file or not text:
        return True, ""
    if st.size > READ_MAX:
        raise TooLarge(
            f"it is too large to read for a check ({st.size / 1e6:,.0f} MB, "
            f"and a check reads {READ_MAX // 1_000_000} MB): ask whether "
            f"it exists, or check it with a `run:` line"
        )
    return True, fs.read(p).decode("utf-8", "replace")


def _file(item: checklist.Item, root: str | None) -> Result:
    path, has_needle, needle = checklist.split_contains(item.text)
    try:
        exists, text = _read(root, path, text=has_needle)
    except (OSError, PermissionError) as e:
        return Result(item, UNRUN, f"could not be read: {e}")
    if item.kind == "file":
        if not exists:
            return Result(item, FAIL, "does not exist")
        if has_needle and needle not in text:
            return Result(
                item, FAIL, f"exists and does not contain {needle!r}"
            )
        return Result(item, PASS, "contains it" if has_needle else "exists")
    # absent
    if not has_needle:
        return (
            Result(item, PASS, "does not exist")
            if not exists
            else Result(item, FAIL, "still exists")
        )
    if not exists:
        return Result(item, FAIL, "does not exist, so contains nothing")
    if needle in text:
        n = text.count(needle)
        return Result(item, FAIL, f"still contains {needle!r} ({n}×)")
    return Result(item, PASS, f"does not contain {needle!r}")


def _lines(item: checklist.Item, root: str | None) -> Result:
    arg = checklist.lines_arg(item.text)
    if arg is None:
        return Result(item, UNRUN, "is not `path count`")
    path, op, want = arg
    try:
        exists, text = _read(root, path)
    except (OSError, PermissionError) as e:
        return Result(item, UNRUN, f"could not be read: {e}")
    if not exists:
        return Result(item, FAIL, "does not exist")
    n = len(text.splitlines())
    ok = {
        "=": n == want,
        ">=": n >= want,
        "<=": n <= want,
        ">": n > want,
        "<": n < want,
    }[op]
    return Result(item, PASS if ok else FAIL, f"has {n} lines")


def _url(item: checklist.Item, fetch) -> Result:
    url = item.text.split()[0]
    rest = item.text[len(url) :].strip()
    needle = checklist.unquote(rest[len("contains") :]) if rest else ""
    ok, text, why, *more = fetch(url)
    after = str(more[1] or "") if len(more) > 1 else ""
    hooked = len(more) > 2 and more[2] is True
    if not ok and more and more[0] is False:
        return Result(
            item, UNRUN, why or "was not fetched", counts=False, after=after
        )
    if hooked:
        return Result(item, UNRUN, why, after=after, hooked=True)
    if not ok:
        return Result(
            item,
            UNRUN if not text else FAIL,
            why or "did not answer",
            after=after,
        )
    if needle and needle not in text:
        return Result(item, FAIL, f"answered without {needle!r}", after=after)
    return Result(
        item,
        PASS,
        f"answered with {needle!r}" if needle else "answered",
        after=after,
    )


def _running_job(cmd: str):
    """A job already running this exact command so it is waited on, not
    doubled."""
    try:
        from yvsai.tools import jobs

        for j in jobs.running():
            if j.command.strip() == cmd.strip():
                return j
    except Exception:  # noqa: BLE001
        return None
    return None


def _command(item: checklist.Item, since: float, run, blocked: bool) -> Result:
    cmd, _ = checklist.undisplay(item.text)
    if not verification.real_steps(cmd):
        return Result(item, UNRUN, "checks nothing — change it with `checks`")
    if bad := verification.unproved(cmd):
        return Result(
            item,
            UNRUN,
            f"cannot fail as written: {bad[0]} — change it with `checks`",
        )
    if (ok := verification.proven_pass(cmd, since)) is not None:
        when = time.strftime("%H:%M", time.localtime(ok.at))
        return Result(item, PASS, f"passed at {when}, after the last change")
    if (j := _running_job(cmd)) is not None:
        return Result(item, RUNNING, f"still running as job {j.id}")
    if blocked:
        return Result(
            item, SKIPPED, "not run — settle the failures above first"
        )
    got = run(cmd)
    if got.job is not None:
        res = Result(item, RUNNING, f"still running as job {got.job}")
    elif got.code is None:
        res = Result(item, UNRUN, got.how or "did not run", counts=got.counts)
    elif got.code < 0:
        res = Result(
            item, UNRUN, f"was stopped (signal {-got.code})", counts=False
        )
    elif got.code == 0:
        res = Result(item, PASS, f"the harness ran it: exit 0 ({got.how})")
    else:
        res = Result(
            item,
            FAIL,
            f"the harness ran it: exited {got.code} ({got.how})",
            tail=got.tail,
        )
    res.after = str(getattr(got, "after", "") or "")
    res.hooked = bool(getattr(got, "hooked", False))
    return res


# ---------------------------------------------------------------------------
# The default hooks


# A plugin's hooks, at the goal check's calls as at the worker's


def _hooks_first(sess, name: str, args) -> tuple[str | None, bool]:
    from yvsai.tools import permissions
    from yvsai.tools.registry import registry

    pre = getattr(sess, "_plugin_pre", None)
    tool = registry.tools.get(name)
    if pre is None or tool is None:
        return None, False
    permissions.unforce(name)
    refused, carded = pre(name, args, tool)
    return refused, bool(carded)


def _persons(refused: str) -> bool:
    """Whether a refusal was the user's act and not a hook's, which does count:
    a check a policy will never let run is a goal that cannot close without
    them."""
    from yvsai.tools import permissions

    text = str(refused or "").strip()
    return text in (
        permissions.STOP_MESSAGE.strip(),
        permissions.DENIAL_MESSAGE,
        permissions.UNANSWERED_MESSAGE,
        permissions.AWAY_MESSAGE,
    )


def _not_run(refused: str) -> tuple[str, str]:
    """(the line's phrase, the rest of the refusal for the answer to carry)."""
    head, _, rest = str(refused or "").strip().partition("\n")
    said = head.removeprefix("BLOCKED: ").split(". ")[0]
    return f"not run: {said}"[:200], rest


def _hooks_after(sess, name: str, args, out: str, did: bool) -> str:
    from yvsai.tools import permissions

    post = getattr(sess, "_plugin_post", None)
    stop = getattr(sess, "_interrupt", None)
    if (
        post is None
        or not did
        or (stop is not None and stop.is_set())
        or permissions.is_refusal(out)
    ):
        return ""
    low = out.lstrip().lower()
    return post(name, args, out, not low.startswith(("error", "blocked")))


def run_via_shell(cmd: str, sess=None) -> Ran:
    """Run a check through the `bash` tool and read the exit code off the
    ledger row it writes."""
    from yvsai.tools import jobs, permissions
    from yvsai.tools.registry import registry

    bash = registry.tools.get("bash")
    if bash is None:
        return Ran(None, "there is no shell tool here to run it")
    args, bad = registry.arguments(
        "bash", {"command": cmd, "timeout": RUN_TIMEOUT}
    )
    if args is None:
        return Ran(None, bad[:200])
    refused, carded = _hooks_first(sess, "bash", args)
    if refused is not None:
        said, rest = _not_run(refused)
        mine = _persons(refused)
        return Ran(None, said, counts=not mine, after=rest, hooked=not mine)
    try:
        route, asked = bash.permit_probe({"command": cmd})
    except Exception:  # noqa: BLE001
        route, asked = "", False
    asked = asked or carded
    t0 = time.time()
    # Nested: the check runs inside the worker's `goal` call, whose own run
    # flags the turn loop reads when it returns.
    try:
        out, did = registry.dispatch_nested("bash", args)
    finally:
        permissions.unforce("bash")
    after = _hooks_after(sess, "bash", args, out, did)
    code = None
    for r in reversed(verification.runs_since(t0 - 0.001)):
        if r.command == cmd:
            code = r.exit_code
            break
    if code is None:
        for j in reversed(jobs.all_jobs()):
            if j.command == cmd and j.started >= t0 - 1 and j.finished is None:
                return Ran(
                    None, f"still running as job {j.id}", job=j.id, after=after
                )
        first = (
            out.strip().splitlines()[0] if out.strip() else "it did not run"
        )
        return Ran(
            None,
            first[:200],
            counts=not permissions.is_refusal(out),
            after=after,
        )
    if asked and not permissions.is_refusal(out):
        how = permissions.permit_phrase(permissions.BY_USER)
    else:
        how = permissions.permit_phrase(route) or "ran"
    return Ran(code, how, tail=out[-TAIL_CHARS:], after=after)


def fetch_via_tool(url: str, sess=None) -> tuple:
    """(answered, text, why not, counts, what a plugin's hooks said, whether a
    plugin's hook refused it) through the `fetch` tool and its gate; `counts`
    False when the user refused it."""
    from yvsai.tools import permissions
    from yvsai.tools.registry import registry

    if registry.tools.get("fetch") is None:
        return False, "", "there is no fetch tool here"
    args, bad = registry.arguments("fetch", {"url": url})
    if args is None:
        return False, "", bad[:200]
    refused, _carded = _hooks_first(sess, "fetch", args)
    if refused is not None:
        said, rest = _not_run(refused)
        mine = _persons(refused)
        return False, "", said, not mine, rest, not mine
    try:
        out, did = registry.dispatch_nested("fetch", args)
    finally:
        permissions.unforce("fetch")
    after = _hooks_after(sess, "fetch", args, out, did)
    head = out.strip().splitlines()[0] if out.strip() else ""
    if permissions.is_refusal(out):
        return False, "", head[:200], False, after
    if out.startswith("BLOCKED"):
        return False, "", head[:200], True, after
    if out.startswith("error"):
        return False, head, head[:200], True, after
    return True, out, "", True, after


_OWN_RUN, _OWN_FETCH = run_via_shell, fetch_via_tool


def opened_urls() -> set[str]:
    """Every address a tool was called with in this session off the trace."""
    from yvsai import paths

    out: set[str] = set()
    try:
        text = paths.session_trace_file().read_text(errors="replace")
    except (OSError, ValueError):
        return out
    for line in text.splitlines():
        if '"url"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        args = row.get("args") if isinstance(row, dict) else None
        if isinstance(args, dict) and isinstance(args.get("url"), str):
            out.add(args["url"].rstrip("/"))
    return out


_URL = re.compile(r"https?://[^\s)>\]\"'`,]+")
_PATHISH = re.compile(
    r"(?<![\w/.~-])((?:~|\.{1,2})?/?(?:[\w.-]+/)+[\w.-]*\.[A-Za-z]\w{0,7})"
    r"(?::\d+(?:-\d+)?)?"
)
_GONE = re.compile(r"\b(?:delet|remov|drop|rm\b|renam|mov|gone)", re.I)
_TICKED = re.compile(r"`([^`\n]{2,200})`")
MAX_FLAGS = 6


def evidence_flags(
    evidence: str, root: str | None, since: float, opened: set[str]
) -> list[str]:
    from yvsai.core.harness import is_test_cmd

    text = str(evidence or "")
    flags: list[str] = []
    urls = [u.rstrip(".") for u in _URL.findall(text)]
    for u in dict.fromkeys(urls):
        if u.rstrip("/") not in opened:
            flags.append(
                f"{u} is cited and was not opened in this conversation"
            )
    bare = _URL.sub(" ", text)
    for m in _PATHISH.finditer(bare):
        raw = m.group(1).rstrip(".")
        if _GONE.search(bare[max(0, m.start() - 40) : m.start()]):
            continue
        try:
            exists, _ = _read(root, raw, text=False)
        except (OSError, PermissionError):
            continue
        if not exists:
            flags.append(f"{raw} is named and does not exist")
    for m in _TICKED.finditer(text):
        cmd = m.group(1).strip()
        if is_test_cmd(cmd) and verification.proven_pass(cmd, since) is None:
            flags.append(
                f"`{cmd}` is named, and no passing run of it since the goal "
                f"was set is on this session's record"
            )
    return list(dict.fromkeys(flags))[:MAX_FLAGS]


def evaluate(
    goal,
    evidence: str,
    *,
    cwd: str | None = None,
    run: Callable[[str], Ran] | None = None,
    fetch: Callable[[str], tuple[bool, str, str]] | None = None,
    opened: set[str] | None = None,
    sess=None,
) -> Outcome:
    """Settle every line of `goal.checks` that the harness can."""
    import functools

    from yvsai.core import backend

    root = cwd if cwd is not None else (backend.cwd() or os.getcwd())
    run = run or run_via_shell
    fetch = fetch or fetch_via_tool
    if sess is not None:
        if run is _OWN_RUN:
            run = functools.partial(_OWN_RUN, sess=sess)
        if fetch is _OWN_FETCH:
            fetch = functools.partial(_OWN_FETCH, sess=sess)
    since = max(
        float(getattr(goal, "at", 0.0) or 0.0), last_change(root) or 0.0
    )
    items = checklist.parse(getattr(goal, "checks", "") or "")
    order = {k: n for n, k in enumerate(checklist.KINDS)}
    ranked = sorted(enumerate(items), key=lambda p: (order[p[1].kind], p[0]))
    got: dict[int, Result] = {}
    failed = False
    for n, item in ranked:
        if item.kind in ("file", "absent"):
            res = _file(item, root)
        elif item.kind == "lines":
            res = _lines(item, root)
        elif item.kind == "url":
            res = _url(item, fetch)
        elif item.kind == "run":
            res = _command(item, since, run, blocked=failed)
        else:
            res = Result(item, PENDING, checklist.who(item.kind))
        failed = failed or res.status in (FAIL, UNRUN)
        got[n] = res
    results = [got[n] for n in range(len(items))]
    flags = evidence_flags(
        evidence,
        root,
        float(getattr(goal, "at", 0.0) or 0.0),
        opened if opened is not None else opened_urls(),
    )
    return Outcome(results, flags, since)
