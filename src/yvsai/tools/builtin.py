"""The built-in tools."""

from __future__ import annotations

import ast
import fnmatch
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from yvsai.core import backend, overflow, provenance
from yvsai.core.shellkb import SHELL
from yvsai.tools.recall import RECALL_TOOLS
from yvsai.tools.search import SEARCH_TOOLS
from yvsai.tools import rows
from yvsai.tools.registry import Document, Retriever, Tool


# --------------------------------------------------------------------------


# A command may block the turn for a minute by default. A model that can set
# its own timeout would eventually set an hour.
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 120


def timeout_note(value) -> str:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return ""
    if n <= MAX_TIMEOUT:
        return ""
    return (
        f"\n[timeout {n}s was capped at {MAX_TIMEOUT}s — past that a "
        f"command becomes a background job. Pass background=true if it "
        f"needs longer.]"
    )


def clamp_timeout(value) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT
    if n <= 0:
        return DEFAULT_TIMEOUT
    return min(n, MAX_TIMEOUT)


# How often the poll loop looks at the child. Small enough that Ctrl-B feels
# immediate, large enough that a sleeping command costs nothing.
POLL_S = 0.2


def _sandbox_env(cwd=None, command: str = "") -> dict | None:
    """The environment a fenced spawn needs, or None to inherit."""
    if command and (plugged := _plugin_env(command)) is not None:
        return plugged
    add: dict[str, str] = {}
    try:
        from yvsai.core import sandbox

        add.update(sandbox.env_for(cwd) or {})
    except Exception:  # noqa: BLE001
        pass
    # The document skills say `python scripts/thumbnail.py`, and their
    # imports are in the environment /deps builds, not in the system
    # interpreter.
    try:
        from yvsai.core import deps

        py = deps.venv_python()
        if py is not None:
            path = add.get("PATH") or os.environ.get("PATH", "")
            add["PATH"] = f"{py.parent}{os.pathsep}{path}"
    except Exception:  # noqa: BLE001
        pass
    return {**os.environ, **add} if add else None


def _plugin_env(command: str) -> dict | None:
    """The environment of a command that runs an enabled plugin's program, or
    None for one that runs none: `fence.command_env`, whose every variable this
    program sets is `fence.exported(command)`."""
    try:
        from yvsai.store.plugins import fence

        return fence.command_env(command)
    except Exception:  # noqa: BLE001
        return None


def _sandbox_argv(argv: list[str], cwd, command: str = "") -> list[str]:
    """`argv`, bounded, or `argv`."""
    if command:
        try:
            from yvsai.store.plugins import fence

            fenced = fence.for_command(command, argv, cwd)
        except Exception as e:  # noqa: BLE001
            if type(e).__name__ == "Refused":
                why = str(e)
            else:
                why = (
                    f"this command runs a plugin program, and its fence "
                    f"could not be laid ({type(e).__name__}: {e})"
                )
            return [
                SHELL,
                "-c",
                'printf "%s\\n" "$1" >&2; exit 126',
                "yvsai",
                f"yvsai: {why}; it did not run.",
            ]
        if fenced is not None:
            return fenced
    try:
        from yvsai.core import sandbox

        if sandbox.mode == "off":
            return argv
        roots = sandbox.roots_for(cwd, sandbox.extra_roots)
        return sandbox.wrap(argv, sandbox.mode, roots)
    except Exception:  # noqa: BLE001
        return argv


def run_or_detach(
    command: str, timeout: int, on_progress=None, cwd=None, env_extra=None
):
    """Run a shell command; hand it to the job list if it outruns `timeout`, or
    the moment somebody asks for it."""
    from yvsai.store import verification
    from yvsai.tools import jobs as jobs_mod

    log = (
        jobs_mod.logs_dir() / f"fg-{os.getpid()}-{int(time.time() * 1000)}.log"
    )
    started = time.time()
    fs = backend.active()
    # The model's command, bounded when `sandbox` says so, and spawned
    # through the backend
    base = _sandbox_env(cwd, command)
    if env_extra:
        env = {**(os.environ if base is None else base), **env_extra}
    else:
        env = base
    proc = backend.active().spawn(
        _sandbox_argv([SHELL, "-c", command], cwd, command),
        cwd=cwd,
        env=env,
        log=str(log),
    )
    Command._running = proc
    try:
        while True:
            if proc.poll() is not None:
                break
            asked = Command._detach.is_set()
            if asked or time.time() - started > timeout:
                job = jobs_mod.adopt(proc, command, log, started)
                # job.log, not `log`: adopt() files it under
                # its job number, so the name this function
                # opened is gone by the time it returns.
                try:
                    job.read_to = fs.stat(str(job.log)).size
                    tail = fs.read(str(job.log)).decode("utf-8", "replace")[
                        -8000:
                    ]
                except OSError:
                    job.read_to, tail = 0, ""
                return tail, None, job
            if on_progress is not None:
                for line in (
                    proc.read_new().decode("utf-8", "replace").splitlines()
                ):
                    if line.strip():
                        on_progress(line)
            time.sleep(POLL_S)
    finally:
        Command._running = None
    # Finished in time, so nothing is going to be adopted and nothing will
    # ever read this again.
    out = fs.read(str(log)).decode("utf-8", "replace")
    fs.remove(str(log))
    code = proc.poll()
    verification.record(
        command, code if code is not None else 1, started=started
    )
    return out, code, None


def run_interruptible(
    argv: list[str], timeout: int, env: dict | None = None
) -> subprocess.CompletedProcess:
    """Run a program so that Esc can stop it."""
    proc = backend.active().spawn(
        argv,
        cwd=None,
        env={**os.environ, **env} if env else None,
    )
    Command._running = proc
    try:
        code = proc.wait(timeout=timeout)
        if code is None:
            # The child is still alive.
            proc.kill()
            proc.wait(timeout=5)
            raise subprocess.TimeoutExpired(argv, timeout)
        out = proc.read_new().decode("utf-8", "replace")
    finally:
        Command._running = None
        backend.active().remove(proc.log)
    return subprocess.CompletedProcess(argv, code, out, "")


# The node types `compute` will evaluate. This is a closed grammar, and the
# omissions are the security model rather than an oversight.
_COMPUTE_NODES = (
    ast.Expression,
    # A derivation is several steps, and a tool that cannot hold an
    # intermediate result makes you retype the earlier ones.
    ast.Module,
    ast.Assign,
    ast.Store,
    ast.Expr,
    ast.Constant,
    ast.Name,
    ast.Load,
    ast.BinOp,
    ast.UnaryOp,
    ast.Call,
    ast.keyword,
    ast.Tuple,
    ast.List,
    ast.Compare,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.Pow,
    ast.Mod,
    ast.FloorDiv,
    ast.USub,
    ast.UAdd,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
)


class _Symbolise(ast.NodeTransformer):
    """Turn every string literal into a bare name."""

    def visit_Constant(self, node: ast.Constant) -> ast.AST:  # noqa: N802
        if isinstance(node.value, str):
            return ast.copy_location(
                ast.Name(id=node.value, ctx=ast.Load()), node
            )
        return node


# Public sympy names that reach an evaluator, a file
_COMPUTE_BANNED = frozenset(
    {
        "sympify",
        "parse_expr",
        "parsing",
        "S",
        "var",
        "preview",
        "test",
        "doctest",
        "init_printing",
        "init_session",
        "interactive",
        "plot",
        "plot_implicit",
        "plotting",
        "pprint",
        "print_latex",
        "print_python",
        "source",
        "lambdify",
        "utilities",
        "external",
        "printing",
    }
)

# An exponent this size is not a calculation anyone is waiting for. Refuse it
# at parse time, before it runs.
_COMPUTE_MAX_EXPONENT = 10**6
_COMPUTE_MAX_LITERAL = 10**100

_COMPUTE_ALIASES = {
    "integral": "integrate",
    "antiderivative": "integrate",
    "derivative": "diff",
    "differentiate": "diff",
    "determinant": "det",
    "eigenvalues": "eigenvals",
    "eigenvectors": "eigenvects",
    "inverse": "inv",
    "matrixinverse": "inv",
    "transpose": "transpose",
    "factorial": "factorial",
    "factorise": "factor",
    "factorize": "factor",
    "primefactors": "factorint",
    "isprime": "isprime",
    "sum": "summation",
    "sigma": "summation",
    "product": "product",
    "taylor": "series",
    "expandseries": "series",
    "root": "sqrt",
    "squareroot": "sqrt",
    "cuberoot": "cbrt",
    "log10": "log",
    "ln": "log",
    "arcsin": "asin",
    "arccos": "acos",
    "arctan": "atan",
    "degrees": "deg",
    "radians": "rad",
    "solveode": "dsolve",
    "odesolve": "dsolve",
    "laplace": "laplace_transform",
    "fourier": "fourier_transform",
    "evaluate": "N",
    "numeric": "N",
    "decimal": "N",
}


class _ComputeSyntax(ast.NodeTransformer):
    """Rewrite what people write into what Python means."""

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.op, ast.BitXor):
            return ast.BinOp(left=node.left, op=ast.Pow(), right=node.right)
        if (
            isinstance(node.op, ast.Div)
            and isinstance(node.left, ast.Constant)
            and isinstance(node.right, ast.Constant)
            and isinstance(node.left.value, int)
            and isinstance(node.right.value, int)
            # Rational(1, 0) is sympy's complex infinity `zoo`
            # rather than an error. Dividing by zero should still
            # say so.
            and node.right.value != 0
        ):
            return ast.Call(
                func=ast.Name(id="Rational", ctx=ast.Load()),
                args=[node.left, node.right],
                keywords=[],
            )
        return node


_compute_names: dict | None = None


def _compute_namespace() -> dict:
    """Every safe public sympy name, plus namespaced physics constants."""
    global _compute_names
    if _compute_names is not None:
        return _compute_names

    import sympy

    ns = {
        name: getattr(sympy, name)
        for name in dir(sympy)
        if not name.startswith("_") and name not in _COMPUTE_BANNED
    }
    from .constants import CONSTANTS

    for name, value in CONSTANTS.items():
        ns[f"const_{name}"] = value

    # Sympy exposes some operations only as matrix *methods*, and a method
    # call is an ast.Attribute, which this grammar refuses.
    for module, wanted in (
        ("sympy.stats", None),
        ("sympy.ntheory.modular", ("crt", "solve_congruence", "gcdext")),
        (
            "sympy.ntheory.residue_ntheory",
            ("linear_congruence", "polynomial_congruence", "binomial_mod"),
        ),
        ("sympy.core.intfunc", ("isqrt", "integer_nthroot", "igcd", "ilcm")),
        ("sympy.ntheory.digits", ("digits", "count_digits", "is_palindromic")),
    ):
        try:
            mod = __import__(module, fromlist=["*"])
        except ImportError:
            continue
        for name in wanted or dir(mod):
            if name.startswith("_") or name in _COMPUTE_BANNED:
                continue
            value = getattr(mod, name, None)
            if value is not None and name not in ns:
                ns[name] = value

    try:
        from sympy.stats import E as _expectation

        ns["Expectation"] = _expectation
        ns["expectation"] = _expectation
    except ImportError:
        pass

    ns.update(
        {
            "eigenvals": lambda m, **kw: m.eigenvals(**kw),
            "eigenvects": lambda m, **kw: m.eigenvects(**kw),
            "inv": lambda m, **kw: m.inv(**kw),
            "rref": lambda m, **kw: m.rref(**kw),
            "nullspace": lambda m, **kw: m.nullspace(**kw),
            "columnspace": lambda m, **kw: m.columnspace(**kw),
            "rank": lambda m, **kw: m.rank(**kw),
            "norm": lambda m, **kw: m.norm(**kw),
            "charpoly": lambda m, **kw: m.charpoly(**kw),
            # The gradient of a vector-valued function
            "jacobian": lambda m, v: m.jacobian(v),
            # Are these two the same answer, written differently?
            "equals": lambda a, b: a.equals(b),
            "evalf": lambda e, *a, **kw: e.evalf(*a, **kw),
            "subs": lambda e, *a, **kw: e.subs(*a, **kw),
        }
    )

    _compute_names = ns
    return ns


class Compute(Tool):
    display = "Compute"
    name = "compute"
    read_only = True
    description = (
        "Evaluate a maths or physics expression: arithmetic, algebra, "
        "calculus, matrices, constants. Use it instead of mental "
        "arithmetic. Integer and symbolic results are exact — 2**100, "
        "sqrt(2) — but a decimal point means floating point, so 0.1 + 0.2 "
        "gives 0.30000000000000004. Bare names are symbols: diff(sin(x), "
        "x) needs no declaration; N(expr, digits) for decimals. Constants "
        "are prefixed: const_c, const_G. No methods — write "
        "det(Matrix([[1, 2], [3, 4]])), never Matrix(...).det(). Radians: "
        "sin(pi/2) is 1, degrees need sin(rad(30)). For a derivation send "
        "several lines and name the steps; the last line's value is the "
        "answer. Names last for the one call."
    )
    parameters = {
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": (
                    "One expression, or several lines ending in one — "
                    "'240 / 12 + 10', 'integrate(x**2, x)', 'N(pi, 20)', "
                    "or 'M = Matrix([[1, 2], [3, 4]])\\ndet(M)'"
                ),
            },
        },
        "required": ["expression"],
    }

    def _suggest(self, name: str, names: dict) -> str:
        """' Did you mean ...?', or nothing worth saying."""
        alias = _COMPUTE_ALIASES.get(name.lower())
        if alias:
            return f". Did you mean {alias}?"
        import difflib

        lower = {n.lower(): n for n in names}
        near = difflib.get_close_matches(name.lower(), list(lower), 3, 0.7)
        hits = [lower[n] for n in near]
        return f". Did you mean: {', '.join(hits)}?" if hits else ""

    def _check(self, tree: ast.AST) -> None:
        """Refuse anything outside the grammar, before a line of it runs."""
        for node in ast.walk(tree):
            if not isinstance(node, _COMPUTE_NODES):
                raise ValueError(
                    f"{type(node).__name__} is not allowed in an expression"
                )
            if isinstance(node, ast.Call) and not isinstance(
                node.func, ast.Name
            ):
                # Almost always a method call. Naming the
                # free-function spelling turns a dead end into
                # the next thing to type.
                if isinstance(node.func, ast.Attribute):
                    meth = node.func.attr
                    raise ValueError(
                        f"methods are not available; write "
                        f"{meth}(x) instead of x.{meth}()"
                    )
                raise ValueError("only a plain function call is allowed")
            if isinstance(node, ast.Name) and node.id.startswith("_"):
                raise ValueError(f"unknown name {node.id!r}")
            if isinstance(node, ast.Constant):
                # No string of any length.
                if isinstance(node.value, bytes) or (
                    isinstance(node.value, str)
                    and not node.value.isidentifier()
                ):
                    raise ValueError(
                        "a string literal may only be a name, like "
                        "Normal('Z', 0, 1); write expressions bare"
                    )
                if (
                    isinstance(node.value, int)
                    and abs(node.value) > _COMPUTE_MAX_LITERAL
                ):
                    raise ValueError("integer literal too large")
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
                right = node.right
                if (
                    isinstance(right, ast.Constant)
                    and isinstance(right.value, int)
                    and right.value > _COMPUTE_MAX_EXPONENT
                ):
                    raise ValueError("exponent too large")
                if isinstance(right, ast.BinOp) and isinstance(
                    right.op, ast.Pow
                ):
                    raise ValueError("stacked exponent is too large")

    def row(self, args: dict) -> str:
        """Every line of a derivation, joined."""
        steps = [
            ln.strip()
            for ln in str(args.get("expression") or "").splitlines()
            if ln.strip()
        ]
        return "; ".join(steps)

    # Past this the value no longer fits the result column at any width, so
    # the fold holds it whole.
    _FITS = 22

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result).strip()
        if text.startswith("error:"):
            return None
        steps = [
            ln.strip()
            for ln in str(args.get("expression") or "").splitlines()
            if ln.strip()
        ]
        # The column carries the value when it fits. The model is
        # handed `result` whole either way.
        items = []
        from yvsai.ui.render import visible_len

        shown = rows.decimal(text)
        if (
            len(steps) > 1
            or visible_len(shown) > self._FITS
            or shown.startswith("≈")
        ):
            items = (steps if len(steps) > 1 else []) + [f"= {text}"]
        return {
            "kind": "text",
            "summary": shown,
            "short": shown,
            "items": items,
        }

    def run(self, expression: str = "") -> str:
        try:
            names = _compute_namespace()
            tree = ast.parse(expression, mode="exec")
            tree = _ComputeSyntax().visit(tree)
            ast.fix_missing_locations(tree)
            self._check(tree)
            # A name given as a string is a name. Rewritten here,
            # before any walk reads the tree, so "Z" reaches
            # Normal() as the Symbol Z and never as a str.
            tree = _Symbolise().visit(tree)
            ast.fix_missing_locations(tree)

            if not tree.body:
                return "error: nothing to compute"
            if not isinstance(tree.body[-1], ast.Expr):
                return (
                    "error: the last line must be the expression you want "
                    "the value of, not an assignment"
                )
            *steps, final = tree.body

            # Names the script defines for itself are not typos.
            assigned = {
                t.id
                for node in ast.walk(tree)
                if isinstance(node, ast.Assign)
                for t in node.targets
                if isinstance(t, ast.Name)
            }

            # `pi = 3` would silently poison every line after it,
            # and the answer would look perfectly reasonable.
            for name in sorted(assigned & (set(names) | _COMPUTE_BANNED)):
                return (
                    f"error: {name!r} already means something here; "
                    f"choose another name for it"
                )

            # A called name must resolve to something, or
            # frobnicate(2) would quietly evaluate to a symbol
            # applied to 2.
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and node.func.id not in names:
                    if len(node.func.id) > 1 and node.func.id not in assigned:
                        name = node.func.id
                        hint = self._suggest(name, names)
                        return f"error: no function named {name!r}{hint}"

            import sympy

            # A free name that is called is an undefined Function,
            # which is how every ODE is written. One that is not
            # called is a plain Symbol.
            called = {
                node.func.id
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
            }
            env = dict(names)
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id not in env:
                    if node.id in assigned:
                        continue  # the script defines it before it is read
                    env[node.id] = (
                        sympy.Function(node.id)
                        if node.id in called
                        else sympy.Symbol(node.id)
                    )

            # compile() over the vetted tree, never the raw string:
            # what runs is exactly what _check walked.
            empty: dict = {"__builtins__": {}}
            if steps:
                body = ast.Module(body=steps, type_ignores=[])
                ast.fix_missing_locations(body)
                exec(compile(body, "<compute>", "exec"), empty, env)  # noqa: S102
            code = compile(
                ast.Expression(body=final.value), "<compute>", "eval"
            )
            return str(eval(code, empty, env))  # noqa: S307
        except Exception as e:  # noqa: BLE001
            return f"error: {e}"


def _load_watch() -> None:
    """`job_watch`, loaded as the note that names it is given."""
    try:
        from yvsai.tools.registry import registry

        registry.unpark(["job_watch"])
    except Exception:  # noqa: BLE001
        pass


class Command(Tool):
    display = "Bash"

    name = "bash"
    description = (
        "Run a shell command. Pipes, redirects, globs, && and $() "
        "all work.\n"
        "The only way to delete or move a file, create a directory, "
        "change permissions, or use git — reach for it when the file "
        "tools do not fit.\n"
        "sudo will not run: there is no terminal to type a password "
        "into. Call sudo_request(command, why), which queues it for the "
        "user to run.\n"
        "Set background=true for a build, install or test suite. "
        "Anything still running after `timeout` is not killed — it "
        "becomes a background job, and you are told when it finishes.\n"
        "For reading and searching prefer read_file, grep and glob: "
        "faster, bounded, and not gated unless the user turned that on.\n"
        f"Output over {overflow.LIMIT:,} characters is written to a file "
        "and you get an excerpt plus its path — grep or sed that file "
        "rather than reading it back whole. A command that FAILED keeps "
        "more of its output than one that succeeded, because the tail of "
        "a failing build is the reason you ran it."
    )
    dangerous = True  # the UI asks before each call
    parameters = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "the command line to run, e.g. "
                "'rm -r build' or 'git status'",
            },
            "timeout": {
                "type": "integer",
                "description": "seconds to wait before it becomes a "
                "background job. default 60, maximum 120",
            },
            "cwd": {
                "type": "string",
                "description": (
                    "Directory to run in — use this rather than a `cd &&` "
                    "prefix; each call is a fresh shell."
                ),
            },
            "background": {
                "type": "boolean",
                "description": "start it detached and return at once. Use "
                "for builds, installs, test suites and anything you "
                "expect to run long",
            },
        },
        "required": ["command"],
    }

    # Set by the REPL so the tool can ask the user. Left None in headless
    # use, where anything needing approval is denied rather than silently
    # run.
    approval_hook = None

    gate_door = ""

    # The child currently running, so an interrupt can kill it.
    _running = None

    # Ctrl-B: stop waiting for this one, without killing it. Cleared before
    # every run.
    _detach = threading.Event()

    # Set by the REPL so a long command can show something before it ends.
    progress_hook = None
    # Set by the session when the embedder is on: `error -> str | None`,
    # what a failure no rule matched resembles. See recovery.enrich.
    resemble = None

    @classmethod
    def request_background(cls) -> None:
        cls._detach.set()

    @classmethod
    def reset_detach(cls) -> None:
        cls._detach.clear()

    @classmethod
    def abort_running(cls) -> None:
        """Stop the foreground child, wherever it is running."""
        proc, cls._running = cls._running, None
        if proc is None or proc.poll() is not None:
            return
        proc.kill()

    def view(self, args: dict, result: str) -> dict | None:
        """Exit code and the tail."""
        text = str(result)
        if job := self._job_view(text, args.get("command")):
            return job
        capped = timeout_note(args.get("timeout"))
        if capped and text.endswith(capped):
            text = text[: -len(capped)]
        if text == "(no output)":
            # `run()`'s placeholder, which counted as a line of
            # output and opened a fold on it: `exit 0 · 1 lines`
            # over `git add -A`.
            text = ""
        lines = text.splitlines()
        code = 0
        if lines and lines[0].startswith("error: exit "):
            try:
                code = int(lines[0].split()[2])
            except (IndexError, ValueError):
                code = 1
            lines = lines[1:]
        elif lines and lines[0].startswith("error:"):
            code = 1
            lines = [lines[0][len("error:") :].strip(), *lines[1:]]
        body = [ln for ln in lines if ln.strip()]
        # Six lines of tail on a failure, where the answer is at the
        # end. One on success, because a command that worked raises no
        # question beyond having worked.
        command = str(args.get("command") or "")
        given = [ln for ln in command.splitlines() if ln.strip()]
        view = {
            "kind": "exit",
            "code": code,
            "lines": len(body),
            "tail": body[-6:] if code else body[-1:],
            "lines_in": max(1, len(given)),
            "command": command,
        }
        # A test run, read off its runner's own summary
        from yvsai.core import harness, testrun

        if harness.is_test_cmd(command) and (run := testrun.parse(text)):
            view["tests"] = run
        return view

    # The jobs this process's calls turned into, by the note each result
    # ends with: newest last, the oldest dropped past `_ADOPTED_KEEP`.
    _ADOPTED: dict[str, tuple] = {}
    _ADOPTED_KEEP = 64
    _adopted_lock = threading.Lock()

    @classmethod
    def _adopt(
        cls, n: int, log, started: bool, note: str, command: str
    ) -> None:
        """What `run()` turned into a job, for every view of its result."""
        with cls._adopted_lock:
            cls._ADOPTED.pop(note, None)
            cls._ADOPTED[note] = (
                n,
                str(log or ""),
                started,
                str(command),
                provenance.defang(note),
            )
            while len(cls._ADOPTED) > cls._ADOPTED_KEEP:
                cls._ADOPTED.pop(next(iter(cls._ADOPTED)))

    @classmethod
    def _job_view(cls, text: str, command=None) -> dict | None:
        """A command that became a job has not exited."""
        with cls._adopted_lock:
            held = list(cls._ADOPTED.items())
        if not held:
            return None
        command = str(command or "")
        plain = None
        for note, (n, log, started, made_by, defanged) in reversed(held):
            if made_by != command:
                continue
            body, cut = text, text.rfind(note)
            if cut < 0:
                if plain is None:
                    plain = provenance.strip(text)
                body, cut = plain, plain.rfind(defanged)
            if cut < 0:
                continue
            before = [ln for ln in body[:cut].splitlines() if ln.strip()]
            items = before[-3:]
            if log:
                items.append(f"log  {rows.home(log)}")
            what = f"job {n} started" if started else f"moved to job {n}"
            return {
                "kind": "text",
                "summary": what,
                "short": what,
                "items": items,
                "job": int(n),
            }
        return None

    def permit_probe(self, args: dict) -> tuple[str, bool]:
        """How this call would be permitted, and whether a prompt is coming."""
        from yvsai.tools.permissions import approvals

        if Command._where(args.get("cwd"))[1]:
            return "", False
        route, asked = approvals.command_route(
            str(args.get("command") or ""),
            door=getattr(self, "gate_door", ""),
        )
        if asked and self.approval_hook is None:
            return route, False
        return route, asked

    @staticmethod
    def _where(cwd) -> tuple[str | None, str]:
        """(where the command runs, the error if it cannot run there)."""
        where = backend.cwd()
        if str(cwd or "").strip():
            where = os.path.expanduser(str(cwd))
            if not os.path.isdir(where):
                return where, f"error: no such directory: {where}"
        return where, ""

    def gate(self, command: str, shown: str = "") -> str | None:
        """The permission gate on one command line: the refusal to return, or
        None when it may run."""
        from yvsai.tools.permissions import (
            approvals,
            approved,
            refusal_message,
        )

        from yvsai.core import trace

        verdict = approvals.check(command, door=getattr(self, "gate_door", ""))
        trace.event(
            "shell_verdict",
            command=command,
            allowed=verdict.allowed,
            prompts=verdict.needs_prompt,
            matched=verdict.description or "(nothing dangerous matched)",
        )
        from yvsai.tools.registry import registry

        if not verdict.allowed and not verdict.needs_prompt:
            registry.note_refused()
            return verdict.reason  # hardline / protected path
        if verdict.needs_prompt:
            if self.approval_hook is None:
                registry.note_refused()
                return (
                    f"BLOCKED: '{verdict.description}' needs the user's "
                    f"approval and there is no interactive session to ask."
                )
            choice = self.approval_hook(shown or command, verdict.description)
            if not approved(choice):
                registry.note_refused()
                return refusal_message(choice)
            approvals.record(verdict.memo(), choice)
            if hasattr(self, "prompt_answered"):
                self.prompt_answered = True
        return None

    def run(
        self,
        command: str = "",
        timeout: int = DEFAULT_TIMEOUT,
        background: bool = False,
        cwd: str = "",
        **kw,
    ) -> str:
        where, bad = Command._where(cwd)
        if bad:
            return bad
        shown = f"{command} (in {where})" if where else command
        refused = self.gate(command, shown)
        if refused is not None:
            return refused

        # The shell interpreter as an explicit argv, not subprocess'
        # shell=True.
        argv = [SHELL, "-c", command]
        # Tilde and glob expansion are the shell's job again, so the
        # manual expanduser() that compensated for shlex is gone.
        if not command.strip():
            return "error: empty command"
        from yvsai.core.recovery import enrich

        from yvsai.tools import jobs as jobs_mod

        capped = timeout_note(timeout)
        timeout = clamp_timeout(timeout)
        Command.reset_detach()
        if background:
            j = jobs_mod.start(command, cwd=where)
            # No start time: every tool result already carries its
            # own clock stamp, and a second one is a number the
            # model has to reconcile against the first.
            note = jobs_mod.running_note(
                f"job {j.id} is running in the background", j.id, j.log
            )
            Command._adopt(j.id, j.log, True, note, command)
            _load_watch()
            return note

        try:
            out, code, job = run_or_detach(
                command,
                timeout,
                on_progress=Command.progress_hook,
                cwd=where,
            )
            if job is not None:
                # Ctrl-B and a timeout are different events and
                # the lead says which.
                lead = (
                    f"the user moved this to job {job.id} to carry on in "
                    f"the background — it was not too slow and nothing "
                    f"failed"
                    if Command._detach.is_set()
                    else f"still running after {timeout}s — moved to job "
                    f"{job.id}"
                )
                note = jobs_mod.running_note(lead, job.id, job.log)
                Command._adopt(job.id, job.log, False, note, command)
                _load_watch()
                return f"{out}\n" + note
            r = subprocess.CompletedProcess(argv, code, out, "")
            if r.returncode != 0:
                # Attach the remedy, not just the symptom:
                # handed a bare error a model guesses; handed a
                # fix, it applies it.
                return enrich(
                    command,
                    f"error: exit {r.returncode}\n{out}",
                    r.returncode,
                    cwd=where,
                    resemble=type(self).resemble,
                )
        except FileNotFoundError:
            return enrich(command, f"error: no such program: {argv[0]}", 127)
        except subprocess.TimeoutExpired:
            return enrich(command, f"error: timed out after {timeout}s", 124)
        except Exception as e:  # noqa: BLE001
            return f"error: {e}"
        _record_reads(command, out)
        # `capped` rides the successful result as tail text, like every
        # other note here. It is not appended to the error paths.
        return (out or "(no output)") + capped


MAX_READ_CHARS = 40_000
MAX_LINES = 2_000
MAX_LINE = 2_000
MAX_MATCHES = 100
# How many glob shows without being asked. Six is a sample, not an answer, and
# the description says so.
GLOB_SHOWN = 6

# Longest matched line a search may show.
MAX_COLUMNS = 500

# Lines of surrounding code a search may show each side of a match.
MAX_CONTEXT = 10

# Directories that are never what you are looking for. Searching them produced
# 40 lines of node_modules paths for a one-file question.
SKIP_DIRS = {
    "node_modules",
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "site-packages",
    "dist",
    "build",
    ".next",
    ".cache",
    "target",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".gradle",
    ".m2",
    "vendor",
    ".claude",
    ".worktrees",
}


# The walk's hard stop. A constant rather than a default buried in the
# signature.
WALK_CAP = 4000


# The stop key, for the one thing it reaches that is not blocked inside
# anything.
_WALK_STOP = threading.Event()

# What a search says when the key landed on it.
WALK_STOPPED = "stopped before the search finished"

# The helper children a search waits on. Its own registry and not
# `Command._running`, which means the FOREGROUND SHELL child.
_helpers: set = set()
_helpers_lock = threading.Lock()


def abort_walks() -> None:
    """Esc."""
    _WALK_STOP.set()
    with _helpers_lock:
        procs = tuple(_helpers)
        _helpers.clear()
    for proc in procs:
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:  # noqa: BLE001
            pass


def resume_walks() -> None:
    """A new turn."""
    _WALK_STOP.clear()


def walks_stopped() -> bool:
    return _WALK_STOP.is_set()


def fence_guard(root) -> list[str]:
    try:
        if not backend.is_local():
            return []
        from yvsai.core import sandbox

        held = sandbox.walk_guard(str(root))
        if not held:
            return []
        top = os.path.realpath(str(root))
        return [os.path.join(str(root), os.path.relpath(p, top)) for p in held]
    except Exception:  # noqa: BLE001
        return []


def fence_opens(path) -> bool:
    """Whether a file a walk listed may be opened."""
    try:
        if not os.path.islink(path):
            return True
        from yvsai.core import sandbox

        return sandbox.readable(str(path))
    except Exception:  # noqa: BLE001
        return True


def _rg_excludes(root, guard: list[str]) -> list[str] | None:
    """Ripgrep `-g` globs that keep it out of `guard`, anchored at `root` (rg
    anchors a leading-slash glob at its working directory, which the caller
    sets to the root)."""
    out: list[str] = []
    for p in guard:
        rel = os.path.relpath(p, str(root))
        if rel.startswith("..") or any(c in rel for c in "\n\r"):
            return None
        esc = "".join("\\" + c if c in "\\*?[]{}!" else c for c in rel)
        out += ["-g", f"!/{esc}"]
    return out


def walk_files(
    root: Path,
    names: str | None = None,
    ignore_case: bool = False,
    budget_s: float = 6.0,
    cap: int = WALK_CAP,
):
    """Yield files under `root`, never descending into skipped directories."""
    # What the sandbox keeps a walk out of, spelled the way the walk spells
    # paths.
    more = {}
    guard = fence_guard(root)
    if guard:
        more["prune"] = frozenset(guard)
    for path in backend.active().walk(
        str(root),
        frozenset(SKIP_DIRS),
        cap,
        names=names,
        ignore_case=ignore_case,
        budget_s=budget_s,
        **more,
    ):
        # Between files, not inside one: reading a file is bounded by
        # the file, and what is unbounded is how many there are.
        if _WALK_STOP.is_set():
            return
        yield Path(path)


# Extensions we refuse outright, before even sniffing.
BINARY_EXT = {
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".ico",
    ".tiff",
    ".zip",
    ".gz",
    ".bz2",
    ".xz",
    ".7z",
    ".tar",
    ".rar",
    ".mp3",
    ".mp4",
    ".wav",
    ".flac",
    ".avi",
    ".mkv",
    ".mov",
    ".ogg",
    ".so",
    ".dll",
    ".dylib",
    ".o",
    ".a",
    ".bin",
    ".exe",
    ".class",
    ".pyc",
    ".gguf",
    ".safetensors",
    ".pt",
    ".pth",
    ".onnx",
    ".db",
    ".sqlite",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".eot",
}

# What to suggest instead, per type
EXTRACTORS = {
    ".pdf": "pdftotext '{p}' -   (poppler-utils)",
    ".docx": "pandoc -t plain '{p}'",
    ".xlsx": "in2csv '{p}'   (csvkit)",
    ".zip": "unzip -l '{p}'",
    ".tar": "tar -tf '{p}'",
    ".gz": "zcat '{p}' | head",
    ".sqlite": "sqlite3 '{p}' .tables",
    ".db": "sqlite3 '{p}' .tables",
}


@dataclass
class Stamp:
    mtime_ns: int
    size: int


class FileState:
    """What the model has seen, so we can tell when it has gone stale."""

    def __init__(self) -> None:
        self.seen: dict[str, Stamp] = {}

    @staticmethod
    def stamp(p: Path) -> Stamp | None:
        st = _stat(p)
        return Stamp(st.mtime_ns, st.size) if st.exists else None

    def record(self, p: Path) -> None:
        if s := self.stamp(p):
            self.seen[str(p)] = s

    def check(self, p: Path, *, proven: bool = False) -> str | None:
        """None if safe to edit, else why not."""
        key = str(p)
        cur = self.stamp(p)
        if cur is None:
            return f"{p} no longer exists"
        old = self.seen.get(key)
        if old is None:
            if proven:
                return None
            return (
                f"you have not read {p} in this session. Read it first — "
                f"editing a file you have not seen overwrites work blindly."
            )
        if old.mtime_ns != cur.mtime_ns or old.size != cur.size:
            return (
                f"{p} changed on disk since you read it "
                f"({old.size} -> {cur.size} bytes). Read it again before "
                f"editing, or your change will clobber that edit."
            )
        return None

    def forget(self, p: Path) -> None:
        self.seen.pop(str(p), None)


state = FileState()


def _record_reads(command: str, out: str) -> None:
    """Count `cat file` as having read the file, when it really showed it."""
    from yvsai.core.overflow import LIMIT
    from yvsai.tools.permissions import files_read

    if len(out) >= LIMIT:
        return
    try:
        for name in files_read(command):
            p = _resolve(name)
            if _stat(p).is_file:
                state.record(p)
    except (OSError, ValueError):
        pass


def _resolve(path: str) -> Path:
    """The path a backend can act on: absolute, expanded, anchored."""
    return Path(backend.resolve(str(path)))


def _not_regular(p) -> str:
    """`read_file`'s, and `grep`'s for a path given to it by name."""
    return (
        f"error: {p} is not a regular file (a pipe, socket or device) — "
        "it was not opened, because reading one can wait for ever"
    )


def _read_text(p, offset: int = 0, limit: int = -1) -> str:
    """A file's text, through the backend that owns it."""
    return (
        backend.active().read(str(p), offset, limit).decode("utf-8", "replace")
    )


def _write_text(p, text: str, append: bool = False) -> None:
    """Whole and atomic, or appended."""
    backend.active().write(str(p), text.encode("utf-8"), append)


def _stat(p):
    """One round trip in place of `exists` then `is_file` then `stat`."""
    return backend.active().stat(str(p))


def _no_path(name: str) -> str:
    return (
        f'error: {name} needs "path" — a file path, as a top-level '
        f'argument: {{"path": "notes.md"}}'
    )


def _looks_binary(p: Path, probe: int = 8192) -> bool:
    """NUL byte, or a high proportion of undecodable bytes."""
    try:
        chunk = backend.active().read(str(p), 0, probe)
    except OSError:
        return False
    if b"\x00" in chunk:
        return True
    try:
        chunk.decode("utf-8")
        return False
    except UnicodeDecodeError:
        return True


def _binary_refusal(p: Path) -> str:
    ext = p.suffix.lower()
    hint = EXTRACTORS.get(ext)
    size = _stat(p).size
    msg = (
        f"error: {p.name} is a binary file ({size:,} bytes), not text. "
        f"Reading it would fill the context with unusable bytes."
    )
    if hint:
        msg += f"\n\nhint: extract the text first — bash: {hint.format(p=p)}"
    else:
        msg += (
            "\n\nhint: if you need its contents, find a tool that converts "
            "it to text and run that with bash."
        )
    return msg


def _number(lines: list[str], start: int = 1) -> str:
    w = len(str(start + len(lines) - 1))
    return "\n".join(
        f"{start + i:>{w}}\t{ln[:MAX_LINE]}" for i, ln in enumerate(lines)
    )


class ReadFile(Tool):
    display = "Read"
    name = "read_file"
    read_only = True
    description = (
        "Read a text file with line numbers. Refuses binary files.\n"
        "400 lines by default, 2,000 at most — pass limit up front for a "
        "long file rather than paging through it, and offset to continue.\n"
        "The numbers are added for you and are not in the file: strip them "
        "before passing text to edit_file."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "the file to read. absolute, or "
                "relative to the working directory",
            },
            "offset": {
                "type": "integer",
                "description": "first line (1-based)",
            },
            "limit": {"type": "integer", "description": "how many lines"},
        },
        "required": ["path"],
    }

    def row(self, args: dict) -> str:
        path = rows.home(args.get("path") or "")
        off = rows.integer(args.get("offset"))
        lim = rows.integer(args.get("limit"))
        if off is None and lim is None:
            return path
        start = max(1, off or 1)
        end = start + max(1, min(lim or 400, MAX_LINES)) - 1
        return f"{path}:{start}-{end}"

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result)
        if text.startswith("error: no such file: "):
            return {
                "kind": "text",
                "summary": "not found",
                "items": [],
                "failure": True,
            }
        if text.startswith("error: ") and text.endswith(
            " is a directory — use list_dir"
        ):
            return {
                "kind": "text",
                "summary": "a folder",
                "items": [],
                "failure": True,
            }
        if text.startswith("error:") or text.startswith("BLOCKED"):
            return None
        head = text.splitlines()[0] if text else ""
        if re.search(r" is empty \(0 lines\)$", head):
            return {
                "kind": "count",
                "count": 0,
                "summary": "empty",
                "items": [],
            }
        if " is past the end" in head:
            return {"kind": "text", "summary": "past the end", "items": []}
        m = re.search(r"\((\d+) lines(?:, showing (\d+)-(\d+))?\)", head)
        n = m.group(1) if m else str(len(text.splitlines()))
        asked = args.get("offset") is not None or args.get("limit") is not None
        if m and m.group(2) and asked:
            # The header carries the range; the result says how
            # much of how much, never the range a second time.
            got = int(m.group(3)) - int(m.group(2)) + 1
            what, short = f"{got} of {n} lines", f"{got} of {n}"
        elif m and m.group(2):
            what = short = f"{m.group(2)}-{m.group(3)} of {n}"
        else:
            what = short = f"{n} line{'' if n == '1' else 's'}"
        # The numbered lines and nothing after them: `run()` ends a cut
        # read with a note telling the model which offset comes next.
        body = text.splitlines()[1:]
        while body and (not body[-1].strip() or body[-1].startswith("… ")):
            body.pop()
        return {
            "kind": "count",
            # The number the web client draws for this kind.
            "count": int(n),
            # No kilobytes.
            "summary": what,
            "short": short,
            # The lines read, numbered as the model saw them: what
            # opens behind the row.
            "items": body,
        }

    def run(self, path: str = "", offset: int = 1, limit: int = 400) -> str:
        if not str(path).strip():
            return _no_path(self.name)
        p = _resolve(path)
        st = _stat(p)
        if not st.exists:
            return f"error: no such file: {p}"
        if st.is_dir:
            return f"error: {p} is a directory — use list_dir"
        # The common-case answer, in a sentence of its own: a pipe,
        # socket or device named here is refused before anything opens
        # it.
        if not st.is_file:
            return _not_regular(p)
        if p.suffix.lower() in BINARY_EXT or _looks_binary(p):
            return _binary_refusal(p)
        try:
            text = _read_text(p)
        except OSError as e:
            return f"error: {e}"

        state.record(p)
        lines = text.splitlines()
        total = len(lines)
        start = max(1, int(offset or 1))
        limit = max(1, min(int(limit or 400), MAX_LINES))
        chunk = lines[start - 1 : start - 1 + limit]
        if not chunk:
            # An empty result is a fact, and a fact with no reason
            # attached is where a model invents one.
            if not total:
                return f"{p} is empty (0 lines)"
            return (
                f"{p} has {total} lines — offset {start} is past the end. "
                f"Read from 1, or from {total} for the last line."
            )
        body = _number(chunk, start)
        if len(body) > MAX_READ_CHARS:
            # Cut on a WHOLE line, and let the header and footer
            # below describe what is actually delivered.
            kept = 0
            used = 0
            for row in body.split("\n"):
                if kept and used + len(row) + 1 > MAX_READ_CHARS:
                    break
                kept += 1
                used += len(row) + 1
            chunk = chunk[:kept]
            body = _number(chunk, start)
        end = start + len(chunk) - 1
        head = f"{p}  ({total} lines"
        head += (
            f", showing {start}-{end})" if (start > 1 or end < total) else ")"
        )
        more = ""
        if end < total:
            more = (
                f"\n\n… {total - end} more lines. Continue with "
                f"offset={end + 1}."
            )
        return f"{head}\n{body}{more}"


class WriteFile(Tool):
    display = "Write"
    name = "write_file"
    description = (
        "Create or overwrite a file. To change part of an existing "
        "file use edit_file instead — this replaces the whole thing.\n"
        "Overwriting a file you have not read in this session is refused: "
        "read it first, or you are replacing work you cannot see. A file "
        "this tool wrote counts as read.\n"
        "A file too large to fit in one reply goes in slices: write the "
        "first part, then call again with append=true for each part "
        "after it, in order."
    )
    dangerous = True
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "the file to create or overwrite",
            },
            "content": {
                "type": "string",
                "description": "the complete new contents of the "
                "file — not a fragment, unless append is true",
            },
            "append": {
                "type": "boolean",
                "description": "add content to the end of the file "
                "instead of replacing it. Use to write a large file "
                "in several calls",
            },
        },
        "required": ["path", "content"],
    }

    def row(self, args: dict) -> str:
        return rows.home(args.get("path") or "")

    def view(self, args: dict, result: str) -> dict | None:
        if str(result).startswith(("error:", "BLOCKED")):
            return None
        content = str(args.get("content", ""))
        n = len(content.splitlines())
        lines = rows.count(n, "line")
        start = 1
        if args.get("append"):
            total = self._file_lines(args.get("path", ""))
            what = f"+{lines}, {total} total" if total else f"+{lines}"
            short = f"+{lines}"
            # Where the slice landed, so its rows carry the file's
            # own numbers as an edit's do.
            if total:
                start = max(1, total - n + 1)
        else:
            what = short = f"{lines} new"
        return {
            "kind": "count",
            "count": n,
            "summary": what,
            "short": short,
            "items": [ln[:200] for ln in content.splitlines()[:6]],
            "items_total": n,
            "written": True,
            "path": str(args.get("path", "")),
            "start": start,
        }

    @staticmethod
    def _file_lines(path) -> int:
        try:
            return len(_read_text(_resolve(str(path))).splitlines())
        except (OSError, ValueError):
            return 0

    def run(
        self, path: str = "", content: str = "", append: bool = False
    ) -> str:
        if not str(path).strip():
            return _no_path(self.name)
        p = _resolve(path)
        existed = _stat(p).exists
        if existed:
            if _stat(p).is_dir:
                return f"error: {p} is a directory"
            # Overwriting a file the model has not read is how work
            # disappears. Appending is checked the same way.
            if why := state.check(p):
                return f"error: {why}"
        try:
            backend.active().mkdir(str(p.parent))
            _write_text(p, content, append)
        except OSError as e:
            return f"error: {e}"
        state.record(p)
        lines = content.splitlines()
        head = "\n".join(
            f"{i:>5}  {l[:MAX_LINE]}" for i, l in enumerate(lines[:10], 1)
        )
        more = f"\n     … +{len(lines) - 10} lines" if len(lines) > 10 else ""
        verb = "Appended" if append else "Overwrote" if existed else "Wrote"
        where = " (end of file)" if append else ""
        return f"{verb} {len(lines)} lines to {p}{where}\n{head}{more}"


CONTEXT = 2
PREVIEW_MAX = 4 * 1024 * 1024
MAX_DIFF_ROWS = 14
# The card's budget, where the fold's is MAX_DIFF_ROWS.
CARD_DIFF_ROWS = 400
CARD_DIFF_CHARS = 24_000

# Below this a hunk is dropped rather than trimmed.
MIN_HUNK = 4


def _hunks(
    rows: list[tuple[str, int, str]],
    changed: list[int],
    budget: int = MAX_DIFF_ROWS,
) -> tuple[list[tuple[str, int, str]], int, int]:
    """Group changed rows into hunks and fit them into the budget."""
    if not changed:
        return [], 0, 0
    keep = set()
    for i in changed:
        for j in range(max(0, i - CONTEXT), min(len(rows), i + CONTEXT + 1)):
            keep.add(j)

    groups: list[list[tuple[str, int, str]]] = []
    prev = None
    for i in sorted(keep):
        if prev is None or i != prev + 1:
            groups.append([])
        groups[-1].append(rows[i])
        prev = i

    out: list[tuple[str, int, str]] = []
    for n, g in enumerate(groups):
        room = budget - len(out) - (1 if out else 0)
        if room < min(len(g), MIN_HUNK):
            return out, len(groups) - n, 0
        if out:
            out.append(("", 0, ""))
        if len(g) <= room:
            out.extend(g)
            continue
        kept, lost = _trim(g, room)
        out.extend(kept)
        return out, len(groups) - n - 1, lost
    return out, 0, 0


def _blocks(g: list[tuple[str, int, str]]) -> list[list[tuple[str, int, str]]]:
    """A hunk as indivisible pieces: one context row, or one whole change."""
    out: list[list[tuple[str, int, str]]] = []
    i = 0
    while i < len(g):
        if g[i][0] not in ("+", "-"):
            out.append([g[i]])
            i += 1
            continue
        j = i
        while j < len(g) and g[j][0] == "-":
            j += 1
        while j < len(g) and g[j][0] == "+":
            j += 1
        out.append(g[i:j])
        i = j
    return out


def _trim(
    g: list[tuple[str, int, str]], room: int
) -> tuple[list[tuple[str, int, str]], int]:
    """Fit one oversized hunk, and say how much it cost."""
    blocks = _blocks(g)
    if len(blocks) == 1:
        kept = _halves(blocks[0], room)
        return kept, len(g) - len(kept)
    kept: list[tuple[str, int, str]] = []
    for b in blocks:
        if len(kept) + len(b) > room:
            if b[0][0] in ("+", "-") and not any(
                r[0] in ("+", "-") for r in kept
            ):
                # The first change does not fit after the
                # context above it.
                while kept and room - len(kept) < 2:
                    kept.pop(0)
                kept.extend(_halves(b, room - len(kept)))
            break
        kept.extend(b)
    return kept, len(g) - len(kept)


def _halves(b: list[tuple[str, int, str]], room: int):
    """One change in `room` rows: its removals and its additions, half the room
    each, so both sides are on screen though neither whole."""
    minus = [r for r in b if r[0] == "-"]
    plus = [r for r in b if r[0] == "+"]
    if not minus or not plus:
        return b[:room]
    half = room // 2
    return minus[:half] + plus[: room - half]


def _lines(text: str) -> list[str]:
    r"""`text` as the file numbers its lines: broken at `\n` alone, one `\r`
    before it dropped."""
    if not text:
        return []
    parts = text.split("\n")
    if parts[-1] == "":
        parts.pop()
    return [p[:-1] if p.endswith("\r") else p for p in parts]


# What this thread's last `edit_file` run wrote, `(path, before, after)`, for
# the fold `view()` draws next
_RAN = threading.local()


def _narrowed(a: list[str], b: list[str]) -> tuple:
    """`(base, before, a, b, after)`: the span of two line lists that differs,
    numbered from `base`, with CONTEXT lines either side."""
    n = min(len(a), len(b))
    p = 0
    while p < n and a[p] == b[p]:
        p += 1
    s = 0
    while s < n - p and a[len(a) - 1 - s] == b[len(b) - 1 - s]:
        s += 1
    return (
        p + 1,
        a[max(0, p - CONTEXT) : p],
        a[p : len(a) - s],
        b[p : len(b) - s],
        b[len(b) - s : len(b) - s + CONTEXT],
    )


class EditFile(Tool):
    display = "Update"
    name = "edit_file"
    description = (
        "Replace an exact string in a file. old_string must appear "
        "exactly once — include surrounding lines to make it unique, and "
        "it must match the file byte for byte, which is why this does not "
        "also require you to have read the file. If you HAVE read it and "
        "it has changed on disk since, this refuses rather than clobber "
        "the change.\n"
        "Making several changes to one file? Send them together in "
        "`edits` rather than calling this once each — one call, applied in "
        "order, all or nothing."
    )
    dangerous = True
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "the file to edit"},
            "old_string": {
                "type": "string",
                "description": "text to replace, copied "
                "exactly from the file. must "
                "appear once. read_file numbers "
                "every line — strip the number "
                "and the tab, they are not in "
                "the file",
            },
            "new_string": {
                "type": "string",
                "description": "what replaces it. empty "
                "string deletes the text",
            },
            "edits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "old": {"type": "string"},
                        "new": {"type": "string"},
                    },
                },
                "description": (
                    "Several replacements in one call: [{old, new}, …] "
                    "applied in order, all or nothing. Prefer this to one "
                    "call per edit."
                ),
            },
            "replace_all": {
                "type": "boolean",
                "description": "replace every occurrence "
                "instead of requiring one",
            },
        },
        # `path` only. There are two calling conventions and JSON
        # Schema cannot say "one of these two", so naming either one
        # here forbids the other.
        "required": ["path"],
    }

    def row(self, args: dict) -> str:
        return rows.home(args.get("path") or "")

    def view(self, args: dict, result: str) -> dict | None:
        """The edit, described for the screen."""
        if str(result).startswith("error:"):
            # An error is not a diff, and a diffstat drawn over a
            # failure is the worst available reading of it.
            return None
        # `run()`'s own two texts, diffed as the card diffs the plan.
        ran, _RAN.edit = getattr(_RAN, "edit", None), None
        try:
            here = str(_resolve(str(args.get("path", ""))))
        except (OSError, ValueError):
            here = None
        if ran is not None and ran[0] == here:
            a, b = _lines(ran[1]), _lines(ran[2])
            if a == b:
                return None
            base, pre, a, b, post = _narrowed(a, b)
            return self._rows(str(args.get("path", "")), a, b, base, pre, post)
        if args.get("edits") or args.get("replace_all"):
            n = len(args.get("edits") or []) or 1
            what = (
                rows.count(n, "edit") if args.get("edits") else "all replaced"
            )
            return {"kind": "text", "summary": what, "items": []}
        return self._diff(args, applied=True)

    def preview(self, args: dict) -> dict | None:
        """The change a yes would make."""
        path = str(args.get("path", "") or "")
        if not path:
            return None
        try:
            from yvsai.core import sandbox

            st = _stat(_resolve(path))
            if not (st.exists and st.is_file) or st.size > PREVIEW_MAX:
                return None
            if not sandbox.readable(str(_resolve(path))):
                return None
            # The edit is gated on the write fence: a path it may
            # read and not write carded a diff for a yes the
            # dispatch then refused.
            if not sandbox.writable(str(_resolve(path))):
                return None
            _p, before, after, err = self._plan(**args)
            # `run()` reads with `replace` and writes that back, so
            # a yes turns every byte that is not UTF-8 into U+FFFD,
            # on lines the card never shows
            if before is not None and "\ufffd" in before:
                backend.active().read(str(_resolve(path)), 0, -1).decode(
                    "utf-8"
                )
        except Exception:  # noqa: BLE001
            return None
        if err or before is None or after is None or after == before:
            return None
        a, b = _lines(before), _lines(after)
        if a == b:
            # A line ending alone: there is no row that says it, so
            # no diff rather than a "+0 −0" over an empty card.
            return None
        base, pre, a, b, post = _narrowed(a, b)
        view = self._rows(path, a, b, base, pre, post, CARD_DIFF_ROWS)
        if view["hunks_cut"] or view["rows_cut"]:
            # Past the card's budget: no diff, not the first part
            # of one.
            return None
        if sum(len(r[2]) for r in view["lines"]) > CARD_DIFF_CHARS:
            return None
        return view

    def _diff(self, args: dict, applied: bool) -> dict | None:
        """The rows of an edit, as whole lines of the file."""
        old = str(args.get("old_string", ""))
        new = str(args.get("new_string", ""))
        if old == new:
            return None  # +0 −0 is noise pretending to be work

        order = (new, old) if applied else (old, new)
        where = self._where(args.get("path", ""), order)
        if where is not None:
            base, prefix, suffix, before, after = where
            a = _lines(prefix + old + suffix) or [""]
            b = _lines(prefix + new + suffix) or [""]
        else:
            base, before, after = 1, [], []
            a, b = _lines(old) or [""], _lines(new) or [""]

        return self._rows(str(args.get("path", "")), a, b, base, before, after)

    @staticmethod
    def _rows(
        path: str, a, b, base: int, before, after, budget=MAX_DIFF_ROWS
    ) -> dict:
        """The diff of lines `a` to `b`, numbered from `base`, with `before`
        and `after` as context round it."""
        import difflib

        rows: list[tuple[str, int, str]] = []
        changed: list[int] = []
        adds = dels = 0
        for i, ln in enumerate(before):
            rows.append((" ", base - len(before) + i, ln))
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, a, b
        ).get_opcodes():
            if tag == "equal":
                for k in range(i1, i2):
                    rows.append((" ", base + j1 + (k - i1), a[k]))
                continue
            for k in range(i1, i2):
                changed.append(len(rows))
                rows.append(("-", base + k, a[k]))
                dels += 1
            for k in range(j1, j2):
                changed.append(len(rows))
                rows.append(("+", base + k, b[k]))
                adds += 1
        for i, ln in enumerate(after):
            rows.append((" ", base + len(b) + i, ln))

        lines, cut, trimmed = _hunks(rows, changed, budget)
        return {
            "kind": "diff",
            "path": path,
            "adds": adds,
            "dels": dels,
            "lines": lines,
            "hunks_cut": cut,
            "rows_cut": trimmed,
        }

    @staticmethod
    def _where(path, needles) -> tuple | None:
        """Where this edit sits in the file, and what is round it."""
        try:
            text = _read_text(_resolve(str(path)))
        except (OSError, ValueError):
            return None
        for needle in needles:
            if not needle or (at := text.find(needle)) < 0:
                continue
            if text.find(needle, at + 1) >= 0:
                continue
            start = text.rfind("\n", 0, at) + 1
            end = at + len(needle)
            if needle.endswith("\n"):
                stop, rest = end, end
            else:
                stop = text.find("\n", end)
                stop = len(text) if stop < 0 else stop
                rest = stop + 1
            before = _lines(text[:start])[-CONTEXT:] if start else []
            after = _lines(text[rest:])[:CONTEXT]
            line = text.count("\n", 0, start) + 1
            return line, text[start:at], text[end:stop], before, after
        return None

    @staticmethod
    def _batched(text: str, edits, replace_all) -> tuple[str | None, str]:
        """Several replacements, or none: (the new text, "") or (None, why
        not)."""
        original = text
        for i, ed in enumerate(edits, 1):
            if not isinstance(ed, dict):
                return None, (
                    f"error: edit {i} is not an object — each entry is "
                    f'{{"old": ..., "new": ...}}'
                )
            old = str(ed.get("old", ed.get("old_string", "")))
            new = str(ed.get("new", ed.get("new_string", "")))
            if not old:
                return None, f"error: edit {i} has an empty 'old'"
            n = text.count(old)
            if n == 0:
                return None, (
                    f"error: edit {i} of {len(edits)}: old text not found. "
                    f"Nothing was written — the file is unchanged. It must "
                    f"match byte for byte, including indentation."
                )
            if n > 1 and not replace_all:
                return None, (
                    f"error: edit {i} of {len(edits)}: its old text appears "
                    f"{n} times and is ambiguous. Nothing was written. Add "
                    f"surrounding lines, or pass replace_all=true."
                )
            text = (
                text.replace(old, new)
                if replace_all
                else text.replace(old, new, 1)
            )
        if text == original:
            return None, "error: the edits changed nothing"
        return text, ""

    def _plan(
        self,
        path: str = "",
        old_string: str = "",
        new_string: str = "",
        replace_all: bool = False,
        edits: list | None = None,
        **kw,
    ) -> tuple:
        """What this call makes of its file, and nothing written: `(p, before,
        after, "")`, or `(p, None, None, error)` with the error `run()`
        returns."""
        if not str(path).strip():
            return None, None, None, _no_path(self.name)
        p = _resolve(path)
        if not _stat(p).is_file:
            return p, None, None, f"error: no such file: {p}"
        # proven=True: every path below refuses unless the text matches
        # the file byte for byte. Staleness is still checked.
        if why := state.check(p, proven=True):
            return p, None, None, f"error: {why}"
        if edits:
            try:
                text = _read_text(p)
            except OSError as e:
                return p, None, None, f"error: {e}"
            after, err = self._batched(text, edits, replace_all)
            return (p, None, None, err) if err else (p, text, after, "")
        if not old_string and not new_string:
            return (
                p,
                None,
                None,
                (
                    'error: give either "old_string" and "new_string" for one '
                    'replacement, or "edits": [{"old": …, "new": …}, …] for '
                    "several in one call."
                ),
            )
        if not old_string:
            return (
                p,
                None,
                None,
                (
                    "error: old_string is empty — use write_file to create content"
                ),
            )
        try:
            text = _read_text(p)
        except OSError as e:
            return p, None, None, f"error: {e}"

        n = text.count(old_string)
        if n == 0:
            return (
                p,
                None,
                None,
                (
                    "error: old_string not found. It must match the file byte "
                    "for byte, including indentation. Re-read the file and copy "
                    "the exact text."
                ),
            )
        if n > 1 and not replace_all:
            return (
                p,
                None,
                None,
                (
                    f"error: old_string appears {n} times — ambiguous. Add "
                    f"surrounding lines to make it unique, or pass "
                    f"replace_all=true to change all {n}."
                ),
            )
        new = (
            text.replace(old_string, new_string)
            if replace_all
            else text.replace(old_string, new_string, 1)
        )
        return p, text, new, ""

    def run(
        self,
        path: str = "",
        old_string: str = "",
        new_string: str = "",
        replace_all: bool = False,
        edits: list | None = None,
        **kw,
    ) -> str:
        _RAN.edit = None
        p, text, new, err = self._plan(
            path, old_string, new_string, replace_all, edits
        )
        if err:
            return err
        try:
            _write_text(p, new)
        except OSError as e:
            return f"error: {e}"
        state.record(p)
        _RAN.edit = (str(p), text, new)
        if edits:
            return f"Applied {len(edits)} edits to {p}"

        # A real diff with line numbers and context
        import difflib

        old_lines = text.splitlines()
        new_lines = new.splitlines()
        diff_lines: list[str] = []
        sm = difflib.SequenceMatcher(None, old_lines, new_lines)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                for k in range(i1, min(i2, i1 + 2)):  # a little context
                    diff_lines.append(
                        f"{k + 1:>5}   {old_lines[k][:MAX_LINE]}"
                    )
                if i2 - i1 > 4:
                    diff_lines.append("      ⋮")
                for k in range(max(i1 + 2, i2 - 2), i2):
                    diff_lines.append(
                        f"{k + 1:>5}   {old_lines[k][:MAX_LINE]}"
                    )
            else:
                for k in range(i1, i2):
                    diff_lines.append(
                        f"{k + 1:>5} - {old_lines[k][:MAX_LINE]}"
                    )
                for k in range(j1, j2):
                    diff_lines.append(
                        f"{k + 1:>5} + {new_lines[k][:MAX_LINE]}"
                    )
        added = sum(1 for l in diff_lines if l[6:7] == "+")
        removed = sum(1 for l in diff_lines if l[6:7] == "-")
        if len(diff_lines) > 24:
            diff_lines = diff_lines[:24] + [
                f"      … +{len(diff_lines) - 24} lines"
            ]
        parts = []
        if added:
            parts.append(f"Added {added} line{'s' * (added != 1)}")
        if removed:
            parts.append(f"Removed {removed} line{'s' * (removed != 1)}")
        return f"{' · '.join(parts) or 'Changed'} in {p}\n" + "\n".join(
            diff_lines
        )


# Bounds what ripgrep is asked to emit per file. Far above anything ever shown,
# so the spread below has something to choose from.
PER_FILE = 200


def skip_globs(root: str) -> list[str]:
    """Exclusions for ripgrep, minus any the search root is inside."""
    parts = {p for p in str(root or "").split(os.sep) if p}
    return [f"!**/{d}/**" for d in sorted(SKIP_DIRS) if d not in parts]


def spread(lines: list[str], limit: int) -> tuple[list[str], int, int]:
    """(kept, dropped, files)."""
    if not lines:
        return [], 0, 0
    order: list[str] = []
    by_file: dict[str, list[str]] = {}
    for ln in lines:
        # `path:line:text`, and a path may itself contain a colon. The
        # line number is the first field that is all digits.
        key = ln
        head, sep, rest = ln.rpartition(":")
        if sep:
            path, sep2, num = head.rpartition(":")
            key = path if (sep2 and num.isdigit()) else ln
        if key not in by_file:
            by_file[key] = []
            order.append(key)
        by_file[key].append(ln)
    total = len(lines)
    if total <= limit:
        return list(lines), 0, len(order)
    kept: list[str] = []
    # Deal one to each file in turn. Files that run out drop out, so their
    # unused share goes to the ones that still have matches left.
    while len(kept) < limit:
        moved = False
        for key in order:
            if len(kept) >= limit:
                break
            bucket = by_file[key]
            if bucket:
                kept.append(bucket.pop(0))
                moved = True
        if not moved:
            break
    return kept, total - len(kept), len(order)


def _hit_cap(out: str) -> bool:
    """Did any file reach the per-file ceiling ripgrep was given?"""
    counts: dict[str, int] = {}
    for ln in out.splitlines():
        head, sep, rest = ln.rpartition(":")
        if not sep:
            continue
        path, sep2, num = head.rpartition(":")
        if sep2 and num.isdigit():
            counts[path] = counts.get(path, 0) + 1
    return any(n >= PER_FILE for n in counts.values())


def _more_note(dropped: int, nfiles: int, capped: bool) -> str:
    """What was not shown, and why."""
    if dropped <= 0:
        return ""
    about = "at least " if capped else ""
    where = f" across {nfiles} files" if nfiles > 1 else ""
    return (
        f"\n[{about}{dropped:,} more matches{where}, a few shown from each. "
        f"Pass a glob to narrow it to the files you want.]"
    )


def _cut(line: str) -> str:
    """Truncate a matched line at MAX_COLUMNS with an explicit signal."""
    if len(line) <= MAX_COLUMNS:
        return line
    marker = "… [truncated]"
    return line[: MAX_COLUMNS - len(marker)] + marker


def _cut_line(line: str) -> str:
    """Truncate only the content after a path:line: prefix."""
    head, sep, rest = line.partition(":")
    if not sep:
        return _cut(line)
    line_no, sep2, content = rest.partition(":")
    if not sep2:
        return _cut(line)
    return f"{head}:{line_no}:{_cut(content)}"


# How much of a file is read to decide it is binary, and how much of a binary
# one is searched.
BINARY_SNIFF = 8192
BINARY_SEARCH = 2 * 1024 * 1024


def _is_binary(f: Path) -> bool:
    """A NUL byte near the front."""
    try:
        return b"\0" in backend.active().read(str(f), 0, BINARY_SNIFF)
    except OSError:
        return False


def _binary_matches(f: Path, rx) -> bool:
    """Does the pattern appear in a binary file?"""
    try:
        blob = backend.active().read(str(f), 0, BINARY_SEARCH)
    except OSError:
        return False
    return bool(rx.search(blob.decode("utf-8", errors="replace")))


def _first(value) -> str:
    """An argument as one line of text, whatever the model sent: a list is its
    items joined, never its repr."""
    if isinstance(value, (list, tuple)):
        items = [str(v) for v in value]
        more = f" +{len(items) - 3}" if len(items) > 3 else ""
        value = ", ".join(items[:3]) + more
    return " ".join(str(value if value is not None else "").split())


class Grep(Tool):
    display = "Search"
    name = "grep"
    read_only = True
    description = (
        "Search file contents by regular expression. Prefer it over "
        "bash grep: faster and bounded — at most 100 matches, long "
        "lines cut at 500 characters.\n"
        "The 100 are shared across matching files, a few from each, so "
        "an empty file list means nothing matched — not that one file "
        "used up the answer.\n"
        "Build and dependency directories are skipped and never "
        "searched: .git, .venv, node_modules, site-packages, dist, "
        "build, target, vendor. An empty result means nothing matched "
        "OUTSIDE those; use bash to search inside one."
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "regular expression"},
            "path": {"type": "string", "description": "file or directory"},
            "glob": {"type": "string", "description": "e.g. '*.py'"},
            "ignore_case": {
                "type": "boolean",
                "description": "match without regard to case",
            },
            "context": {
                "type": "integer",
                "description": (
                    f"lines shown each side of a match, up to "
                    f"{MAX_CONTEXT} — instead of a follow-up read_file"
                ),
            },
            "output_mode": {
                "type": "string",
                "enum": ["content", "files_with_matches", "count"],
                "description": (
                    "'content' (default): path:line:content. "
                    "'files_with_matches': filenames only, to locate "
                    "first. 'count': path:count."
                ),
            },
            "literal": {
                "type": "boolean",
                "description": (
                    "treat the pattern as a fixed string — for names "
                    "containing '.' or '('"
                ),
            },
        },
        "required": ["pattern"],
    }

    def row(self, args: dict) -> str:
        """The base header took `path` before `pattern`, so a search drew
        `src/` and never what it looked for."""
        out = f'"{rows.line(args.get("pattern"))}"'
        if where := args.get("path"):
            out += f" in {rows.home(_first(where))}"
        if glob := args.get("glob"):
            out += f" · {_first(glob)}"
        return out

    _MORE_FILES = re.compile(r"^\[([\d,]+) more files — ")
    _MORE_MATCHES = re.compile(r"^\[(at least )?([\d,]+) more matches")

    def view(self, args: dict, result: str) -> dict | None:
        """How many hits, in how many files."""
        text = str(result)
        if text.startswith("error:"):
            return None
        if text == WALK_STOPPED:
            return {"kind": "text", "summary": "stopped", "items": []}
        if text.startswith("no matches for "):
            return {
                "kind": "count",
                "count": 0,
                "summary": "no matches",
                "items": [],
                "total": 0,
            }
        mode = args.get("output_mode")
        if mode not in ("files_with_matches", "count"):
            mode = "content"
        more_files = unseen = 0
        capped = False
        lines = []
        for ln in text.splitlines():
            if m := self._MORE_FILES.match(ln):
                more_files = int(m.group(1).replace(",", ""))
            elif m := self._MORE_MATCHES.match(ln):
                capped, unseen = (
                    bool(m.group(1)),
                    int(m.group(2).replace(",", "")),
                )
            elif ln.strip():
                lines.append(ln)
        if mode == "files_with_matches":
            paths = [rows.home(ln.strip()) for ln in lines]
            n = len(paths) + more_files
            return {
                "kind": "count",
                "count": n,
                "summary": rows.count(n, "file"),
                "items": paths,
                "items_total": n,
            }
        # Searched in one file, ripgrep names no file: `49:text`, and
        # in count mode the bare count.
        one = _first(args.get("path"))
        if mode == "count":
            counted = []
            for ln in lines:
                if ln.strip().isdigit():
                    counted.append((one, int(ln.strip())))
                    continue
                where, sep, num = ln.rpartition(":")
                if sep and num.isdigit():
                    counted.append((where, int(num)))
            total = sum(n for _p, n in counted)
            nf = len(counted) + more_files
            plus = "+" if more_files else ""
            files = rows.count(nf, "file")
            noun = "match" if total == 1 and not plus else "matches"
            return {
                "kind": "count",
                "count": total,
                "summary": f"{total:,}{plus} {noun} in {files}",
                "short": f"{total:,}{plus} in {files}",
                "items": [
                    f"{rows.home(p)}  {rows.count(n, 'match', 'matches')}"
                    for p, n in counted
                ],
                "items_total": nf,
            }
        files: list[tuple[str, int, str]] = []
        for ln in lines:
            if ": binary file matches" in ln:
                where = ln.split(": binary file matches", 1)[0]
                files.append((rows.home(where), 0, "binary file matches"))
                continue
            # `path:N:text` is a match; a context line is
            # `path-N-text` and a group break is `--`, and neither
            # is one.
            if ln[:1].isdigit() and (m := re.match(r"(\d+):(.*)$", ln)):
                files.append(
                    (rows.home(one), int(m.group(1)), m.group(2).strip())
                )
                continue
            parts = ln.split(":", 2)
            if len(parts) == 3 and parts[1].isdigit():
                files.append(
                    (rows.home(parts[0]), int(parts[1]), parts[2].strip())
                )
        nf = len({f[0] for f in files})
        if unseen:
            total = len(files) + unseen
            what = short = f"{total:,}{'+' if capped else ''} matches"
        else:
            n = len(files)
            nfiles = rows.count(nf, "file")
            what = f"{rows.count(n, 'match', 'matches')} in {nfiles}"
            short = f"{n} in {nfiles}"
        return {
            "kind": "matches",
            "total": len(files),
            "files": files,
            "unseen": unseen,
            "summary": what,
            "short": short,
        }

    def run(
        self,
        pattern: str = "",
        path: str = ".",
        glob: str = "",
        ignore_case: bool = False,
        context: int = 0,
        output_mode: str = "content",
        literal: bool = False,
    ) -> str:
        try:
            ctx = max(0, min(MAX_CONTEXT, int(context)))
        except (TypeError, ValueError):
            ctx = 0
        mode = (
            output_mode
            if output_mode in ("content", "files_with_matches", "count")
            else "content"
        )
        root = _resolve(path or ".")
        root_st = _stat(root)
        if not root_st.exists:
            return f"error: no such path: {root}"
        if not root_st.is_dir and not root_st.is_file:
            return _not_regular(root)

        # ripgrep is a binary on THIS machine, found with shutil.which
        # and run with subprocess
        rg = shutil.which("rg") if backend.is_local() else None
        guard = fence_guard(root) if root_st.is_dir else []
        fenced_out = _rg_excludes(root, guard) if guard else []
        if fenced_out is None:
            rg = None
        if rg:
            cmd = [
                rg,
                "--line-number",
                "--no-heading",
                "--color=never",
                # ripgrep's two quiet defaults, both switched
                # off. It skips hidden files and obeys
                # .gitignore, and the pure-Python fallback
                # below does neither.
                "--hidden",
                "--no-ignore",
                # A match in a .so or a .db is a real match
                "--binary",
            ]
            # PER_FILE, not MAX_MATCHES. `-m` is per file, and
            # pairing it with a slice of the combined output meant
            # the first file emitted consumed the whole budget.
            if mode != "count":
                cmd += ["-m", str(PER_FILE)]
            for g in skip_globs(str(root)):
                cmd += ["-g", g]
            if ctx:
                cmd += ["-C", str(ctx)]
            if ignore_case:
                cmd.append("-i")
            if literal:
                cmd.append("-F")
            if glob:
                cmd += ["-g", glob]
            # Last among the globs: ripgrep lets a later one win,
            # and the caller's own `glob` must not put a hidden
            # file back.
            cmd += fenced_out or []
            if mode == "files_with_matches":
                cmd += ["-l"]  # list files only
            elif mode == "count":
                cmd += ["-c"]  # count per file
            aroot = root
            rg_cwd = str(aroot if root_st.is_dir else aroot.parent)
            cmd += ["-e", pattern, str(aroot)]
            try:
                proc = subprocess.Popen(  # host-only: gated above
                    cmd,
                    cwd=rg_cwd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                with _helpers_lock:
                    _helpers.add(proc)
                try:
                    out, _err = proc.communicate(timeout=30)
                except BaseException:
                    proc.kill()
                    proc.communicate()
                    raise
                finally:
                    with _helpers_lock:
                        _helpers.discard(proc)
                if _WALK_STOP.is_set():
                    return WALK_STOPPED
                r = proc
                if r.returncode >= 2:
                    raise OSError(f"rg exit {r.returncode}")
                if not out.strip():
                    return f"no matches for {pattern!r} in {root}"
                if mode in ("files_with_matches", "count"):
                    lines = out.strip().splitlines()
                    if len(lines) > MAX_MATCHES:
                        kept = lines[:MAX_MATCHES]
                        more = len(lines) - MAX_MATCHES
                        return "\n".join(kept) + (
                            f"\n[{more} more files — pass a glob to narrow]"
                        )
                    return out.strip()
                kept, dropped, nfiles = spread(out.splitlines(), MAX_MATCHES)
                # Truncate only the content after the
                # path:line: prefix, so a long line gets the
                # full MAX_COLUMNS rather than losing columns
                # to the prefix.
                return "\n".join(_cut_line(l) for l in kept) + _more_note(
                    dropped, nfiles, capped=_hit_cap(out)
                )
            except (subprocess.TimeoutExpired, OSError):
                pass  # fall through to the pure-python path

        try:
            rx = re.compile(
                re.escape(pattern) if literal else pattern,
                re.I if ignore_case else 0,
            )
        except re.error as e:
            return f"error: bad regular expression: {e}"
        hits: list[str] = []
        # For files_with_matches and count we collect per-file, not per
        # line.
        file_hits: dict[str, int] = {}

        # walk_files, not rglob: it prunes SKIP_DIRS as it descends
        # rather than walking node_modules and discarding it
        # afterwards.
        def _glob_ok(f: Path) -> bool:
            if not glob:
                return True
            if "/" in glob:
                try:
                    rel = f.relative_to(root).as_posix()
                except ValueError:
                    rel = f.name
                return fnmatch.fnmatch(rel, glob)
            return fnmatch.fnmatch(f.name, glob)

        files = [root] if root_st.is_file else walk_files(root)
        for f in files:
            if not _glob_ok(f):
                continue
            if not fence_opens(f):
                continue
            if _is_binary(f):
                if mode != "count" and _binary_matches(f, rx):
                    if mode == "files_with_matches":
                        file_hits[str(f)] = 1
                    else:
                        hits.append(f"{f}: binary file matches")
                continue
            try:
                lines_ = _read_text(f).splitlines()
                for i, line in enumerate(lines_, 1):
                    if not rx.search(line):
                        continue
                    if mode == "files_with_matches":
                        file_hits[str(f)] = 1
                        break  # one per file is enough
                    if mode == "count":
                        file_hits[str(f)] = file_hits.get(str(f), 0) + 1
                        continue
                    if ctx:
                        # Context lines carry a dash
                        # rather than a colon, as the
                        # original does, so a reader
                        # can still tell a match from
                        # its surroundings.
                        lo = max(0, i - 1 - ctx)
                        hi = min(len(lines_), i + ctx)
                        for k in range(lo, hi):
                            sep = ":" if k == i - 1 else "-"
                            hits.append(
                                f"{f}{sep}{k + 1}{sep}{lines_[k].strip()}"
                            )
                    else:
                        hits.append(f"{f}:{i}:{line.strip()}")
                    # Collect well past what is shown, so
                    # spread() has something from every
                    # file to choose between.
                    if len(hits) >= MAX_MATCHES * 20:
                        break
            except OSError:
                continue
            if len(hits) >= MAX_MATCHES * 20:
                break
        if _WALK_STOP.is_set():
            return WALK_STOPPED
        if mode == "files_with_matches":
            if not file_hits:
                return f"no matches for {pattern!r} in {root}"

            def _mtime(p: str) -> float:
                return _stat(p).mtime_ns / 1e9

            ordered = sorted(file_hits, key=_mtime, reverse=True)
            if len(ordered) > MAX_MATCHES:
                kept = ordered[:MAX_MATCHES]
                more = len(ordered) - MAX_MATCHES
                return "\n".join(kept) + (
                    f"\n[{more} more files — pass a glob to narrow]"
                )
            return "\n".join(ordered)
        if mode == "count":
            if not file_hits:
                return f"no matches for {pattern!r} in {root}"
            counts = [f"{p}:{n}" for p, n in sorted(file_hits.items())]
            if len(counts) > MAX_MATCHES:
                kept = counts[:MAX_MATCHES]
                more = len(counts) - MAX_MATCHES
                return "\n".join(kept) + (
                    f"\n[{more} more files — pass a glob to narrow]"
                )
            return "\n".join(counts)
        if not hits:
            return f"no matches for {pattern!r} in {root}"
        kept, dropped, nfiles = spread(hits, MAX_MATCHES)
        return "\n".join(_cut_line(l) for l in kept) + _more_note(
            dropped, nfiles, capped=False
        )


class Glob(Tool):
    display = "Find"
    name = "glob"
    read_only = True
    description = (
        f"Find files by name pattern. Use this instead of guessing "
        f"paths. Shows the {GLOB_SHOWN} newest matches and a count of "
        f"the rest; raise `limit` or narrow the pattern to see more. A "
        f"count ending in + means the walk stopped at {WALK_CAP} and the "
        f"number is a floor.\n"
        "Build and dependency directories are skipped, and so is every "
        "directory whose name begins with a dot: .git, .venv, "
        "node_modules, site-packages, dist, build, target, vendor and "
        "similar. To look inside one, use bash."
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "e.g. '**/*.py' or 'cert*'",
            },
            "path": {"type": "string", "description": "directory to search"},
            "ignore_case": {
                "type": "boolean",
                "description": "match without regard to case",
            },
            "limit": {
                "type": "integer",
                "description": (
                    f"how many to show, {GLOB_SHOWN} by default and "
                    f"{MAX_MATCHES} at most"
                ),
            },
        },
        "required": ["pattern"],
    }

    def row(self, args: dict) -> str:
        """The pattern, then where: `**/test_fog*.py in tests`."""
        pattern = str(args.get("pattern") or "*")
        where = args.get("path")
        return f"{pattern} in {rows.home(where)}" if where else pattern

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result)
        if text.startswith("error:"):
            return None
        if text == WALK_STOPPED:
            return {"kind": "text", "summary": "stopped", "items": []}
        if text.startswith("no files matching "):
            # `run()`'s sentence for none, which counted as one
            # file.
            return {
                "kind": "count",
                "count": 0,
                "summary": "no files",
                "items": [],
            }
        lines = [ln for ln in text.splitlines() if ln.strip()]
        head = lines[0] if lines else ""
        n = head.split(" ", 1)[0] if head[:1].isdigit() else str(len(lines))
        found = [
            rows.home(ln.strip().rsplit("  (", 1)[0])
            for ln in lines[1:]
            if not ln.startswith(("… ", "hint: "))
        ]
        floor = n.endswith("+")
        count = int(n.rstrip("+") or 0)
        # A `+` is the walk's floor and not a total; it stays on.
        what = f"{count:,}+ files" if floor else rows.count(count, "file")
        return {
            "kind": "count",
            "count": count,
            "summary": what,
            "short": what,
            "items": found,
            "items_total": count,
        }

    def run(
        self,
        pattern: str = "*",
        path: str = ".",
        ignore_case: bool = False,
        limit: int = GLOB_SHOWN,
    ) -> str:
        root = _resolve(path or ".")
        if not _stat(root).is_dir:
            return f"error: not a directory: {root}"
        try:
            shown = max(1, min(MAX_MATCHES, int(limit or GLOB_SHOWN)))
        except (TypeError, ValueError):
            shown = GLOB_SHOWN
        pat = pattern if any(c in pattern for c in "*?[") else f"*{pattern}*"
        # Only the last segment is matched against the filename; a
        # leading "**/" is how models habitually write "anywhere below
        # here".
        leaf = pat.rsplit("/", 1)[-1] or "*"
        t0 = time.monotonic()
        try:
            found = list(walk_files(root, names=leaf, ignore_case=ignore_case))
        except OSError as e:
            return f"error: {e}"
        elapsed = time.monotonic() - t0
        if _WALK_STOP.is_set():
            return WALK_STOPPED
        if not found:
            return (
                f"no files matching {pattern!r} under {root} "
                f"(build and vendor directories are skipped)"
            )
        stats = []
        for f in found:
            st = _stat(f)
            if not st.exists:
                continue
            stats.append((st.mtime_ns, st.size, f))
        stats.sort(reverse=True)
        capped = len(found) >= WALK_CAP
        n = f"{len(stats)}{'+' if capped else ''}"
        out = [
            f"{n} match{'es' if len(stats) != 1 else ''} for {pattern!r}"
            + (
                f" — the walk stopped at {WALK_CAP}, so this is a floor "
                f"and not a total"
                if capped
                else ""
            )
        ]
        out += [f"{f}  ({size:,} B)" for _, size, f in stats[:shown]]
        if len(stats) > shown:
            out.append(
                f"… +{len(stats) - shown} more — narrow the pattern, or "
                f"raise limit"
            )
        if elapsed > 5.5:
            out.append(
                f"hint: search stopped after {elapsed:.0f}s — give a "
                f"narrower path than {root}"
            )
        return "\n".join(out)


class ListDir(Tool):
    display = "List"
    name = "list_dir"
    read_only = True
    description = "List a directory. Directories first, then files by size."
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "the directory to list"},
        },
        "required": ["path"],
    }

    def row(self, args: dict) -> str:
        return rows.home(args.get("path") or ".")

    def view(self, args: dict, result: str) -> dict | None:
        text = str(result)
        if text.startswith("error:"):
            return None
        head = text.splitlines()[0] if text else ""
        if f := re.search(r" is a file \(([\d,]+) bytes\)$", head):
            from yvsai.ui.render import human_bytes

            size = human_bytes(int(f.group(1).replace(",", "")))
            return {
                "kind": "text",
                "summary": f"a file · {size}",
                # The result field is fourteen cells at sixty
                # columns.
                "short": "a file",
                "items": [],
            }
        m = re.search(r"\((\d+) dirs?, (\d+) files?\)", head)
        if not m:
            return None
        d, f = int(m.group(1)), int(m.group(2))
        if not d and not f:
            return {
                "kind": "count",
                "count": 0,
                "summary": "empty",
                "items": [],
            }
        # Every entry `run()` listed, and not its own `… N more` line,
        # which the cut note counted as an entry.
        names = [
            ln.strip().split("  ")[0]
            for ln in text.splitlines()[1:]
            if ln.strip() and not ln.strip().startswith("… ")
        ]
        said = [
            c
            for c in (f and rows.count(f, "file"), d and rows.count(d, "dir"))
            if c
        ]
        return {
            "kind": "count",
            "count": d + f,
            "summary": " · ".join(said),
            "short": said[0],
            "items": names,
            "items_total": d + f,
        }

    def run(self, path: str = ".") -> str:
        p = _resolve(path or ".")
        st = _stat(p)
        if not st.exists:
            return f"error: no such path: {p}"
        if st.is_file:
            return f"{p} is a file ({st.size:,} bytes)"
        try:
            entries = [p / name for name in backend.active().list(str(p))]
        except OSError as e:
            return f"error: {e}"
        stats = {e: _stat(e) for e in entries}
        dirs = sorted(e.name + "/" for e in entries if stats[e].is_dir)
        files = sorted(
            (e for e in entries if stats[e].is_file),
            key=lambda e: stats[e].size,
            reverse=True,
        )
        out = [f"{p}  ({len(dirs)} dirs, {len(files)} files)"]
        out += [f"  {d}" for d in dirs[:40]]
        out += [f"  {f.name}  ({stats[f].size:,} B)" for f in files[:40]]
        if len(dirs) + len(files) > 80:
            out.append(f"  … {len(dirs) + len(files) - 80} more")
        return "\n".join(out)


# -------------------------------------------------------------------------- A
# no-dependency RAG retriever.


class FolderRetriever(Retriever):
    name = "folder"

    def __init__(
        self,
        folder: str | Path,
        glob: str = "**/*",
        exts: tuple[str, ...] = (".md", ".txt", ".py", ".rst", ".json"),
        chunk_chars: int = 1200,
        top_k: int = 4,
    ):
        self.folder = Path(folder).expanduser()
        self.glob = glob
        self.exts = exts
        self.chunk_chars = chunk_chars
        self.top_k = top_k
        self._chunks: list[Document] = []
        self._indexed = False

    def index(self) -> int:
        self._chunks.clear()
        for f in walk_files(self.folder, names=self.glob.rsplit("/", 1)[-1]):
            if f.suffix.lower() not in self.exts:
                continue
            if not fence_opens(f):
                continue
            try:
                text = _read_text(f)
            except Exception:  # noqa: BLE001
                continue
            for i in range(0, len(text), self.chunk_chars):
                piece = text[i : i + self.chunk_chars].strip()
                if piece:
                    self._chunks.append(
                        Document(
                            text=piece,
                            source=f"{f.relative_to(self.folder)}:{i}",
                        )
                    )
        self._indexed = True
        return len(self._chunks)

    def retrieve(self, query: str, k: int | None = None) -> list[Document]:
        if not self._indexed:
            self.index()
        terms = {t.lower() for t in query.split() if len(t) > 2}
        if not terms:
            return []
        scored: list[Document] = []
        for c in self._chunks:
            low = c.text.lower()
            hits = sum(low.count(t) for t in terms)
            if hits:
                # normalise so long chunks don't dominate
                # purely by length
                scored.append(
                    Document(c.text, c.source, hits / (1 + len(c.text) / 1000))
                )
        scored.sort(key=lambda d: d.score, reverse=True)
        return scored[: (k or self.top_k)]


from yvsai.tools.fetch import FETCH_TOOLS
from yvsai.tools.job_tools import JOB_TOOLS
from yvsai.tools.present import PresentFile
from yvsai.tools.sudo_tool import SUDO_TOOLS
from yvsai.tools.skill_tools import SKILL_TOOLS
from yvsai.tools.agent_type_tools import AGENT_TYPE_TOOLS
from yvsai.tools.mcp_tools import MCP_TOOLS
from yvsai.tools.plugin_tools import PLUGIN_TOOLS
from yvsai.tools.feedback_tool import FEEDBACK_TOOLS
from yvsai.tools.skin_tool import SKIN_TOOLS

BUILTIN_TOOLS = (
    [
        Compute(),
        Command(),
        ReadFile(),
        WriteFile(),
        EditFile(),
        Grep(),
        Glob(),
        ListDir(),
        PresentFile(),
    ]
    + SKILL_TOOLS
    + AGENT_TYPE_TOOLS
    + MCP_TOOLS
    + PLUGIN_TOOLS
    + FEEDBACK_TOOLS
    + SKIN_TOOLS
    + FETCH_TOOLS
    + SUDO_TOOLS
    + JOB_TOOLS
    + RECALL_TOOLS
    + SEARCH_TOOLS
)
