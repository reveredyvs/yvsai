"""TeX math as text: a common subset in Unicode, and display math stacked."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from rich.cells import cell_len

GREEK = {
    "alpha": "α",
    "beta": "β",
    "gamma": "γ",
    "delta": "δ",
    "epsilon": "ε",
    "varepsilon": "ε",
    "zeta": "ζ",
    "eta": "η",
    "theta": "θ",
    "vartheta": "ϑ",
    "iota": "ι",
    "kappa": "κ",
    "lambda": "λ",
    "mu": "μ",
    "nu": "ν",
    "xi": "ξ",
    "omicron": "ο",
    "pi": "π",
    "varpi": "ϖ",
    "rho": "ρ",
    "varrho": "ϱ",
    "sigma": "σ",
    "varsigma": "ς",
    "tau": "τ",
    "upsilon": "υ",
    "phi": "φ",
    "varphi": "φ",
    "chi": "χ",
    "psi": "ψ",
    "omega": "ω",
    "Gamma": "Γ",
    "Delta": "Δ",
    "Theta": "Θ",
    "Lambda": "Λ",
    "Xi": "Ξ",
    "Pi": "Π",
    "Sigma": "Σ",
    "Upsilon": "Υ",
    "Phi": "Φ",
    "Psi": "Ψ",
    "Omega": "Ω",
}

# Binary operators: spaced, unless they open an expression (a unary minus).
BIN = {
    "pm": "±",
    "mp": "∓",
    "times": "×",
    "div": "÷",
    "cup": "∪",
    "cap": "∩",
    "oplus": "⊕",
    "otimes": "⊗",
    "setminus": "∖",
    "wedge": "∧",
    "land": "∧",
    "vee": "∨",
    "lor": "∨",
}

# Relations: always spaced.
REL = {
    "le": "≤",
    "leq": "≤",
    "ge": "≥",
    "geq": "≥",
    "ne": "≠",
    "neq": "≠",
    "approx": "≈",
    "equiv": "≡",
    "sim": "∼",
    "simeq": "≃",
    "cong": "≅",
    "propto": "∝",
    "ll": "≪",
    "gg": "≫",
    "in": "∈",
    "notin": "∉",
    "ni": "∋",
    "subset": "⊂",
    "subseteq": "⊆",
    "supset": "⊃",
    "supseteq": "⊇",
    "to": "→",
    "rightarrow": "→",
    "leftarrow": "←",
    "gets": "←",
    "leftrightarrow": "↔",
    "Rightarrow": "⇒",
    "implies": "⇒",
    "Leftarrow": "⇐",
    "Leftrightarrow": "⇔",
    "iff": "⇔",
    "mapsto": "↦",
    "perp": "⊥",
    "parallel": "∥",
    "mid": "|",
}

# Symbols with no spacing of their own.
ORD = {
    "cdot": "·",
    "cdots": "⋯",
    "ldots": "…",
    "dots": "…",
    "vdots": "⋮",
    "ddots": "⋱",
    "infty": "∞",
    "partial": "∂",
    "nabla": "∇",
    "forall": "∀",
    "exists": "∃",
    "nexists": "∄",
    "neg": "¬",
    "lnot": "¬",
    "emptyset": "∅",
    "varnothing": "∅",
    "circ": "∘",
    "bullet": "•",
    "star": "⋆",
    "prime": "′",
    "angle": "∠",
    "hbar": "ℏ",
    "ell": "ℓ",
    "Re": "ℜ",
    "Im": "ℑ",
    "aleph": "ℵ",
    "degree": "°",
    "langle": "⟨",
    "rangle": "⟩",
    "lfloor": "⌊",
    "rfloor": "⌋",
    "lceil": "⌈",
    "rceil": "⌉",
    "vert": "|",
    "Vert": "‖",
    "lbrace": "{",
    "rbrace": "}",
}

# Big operators: limits above and below in display math.
BIG = {
    "sum": "Σ",
    "prod": "Π",
    "coprod": "∐",
    "int": "∫",
    "iint": "∬",
    "oint": "∮",
    "bigcup": "⋃",
    "bigcap": "⋂",
}

# Function names, set upright with a space either side.
FUNCS = {
    "log",
    "ln",
    "lg",
    "exp",
    "sin",
    "cos",
    "tan",
    "cot",
    "sec",
    "csc",
    "arcsin",
    "arccos",
    "arctan",
    "sinh",
    "cosh",
    "tanh",
    "lim",
    "liminf",
    "limsup",
    "max",
    "min",
    "sup",
    "inf",
    "det",
    "dim",
    "ker",
    "deg",
    "gcd",
    "lcm",
    "arg",
    "Pr",
    "mod",
    "bmod",
}

SPACES = {
    ",": " ",
    ":": " ",
    ";": " ",
    " ": " ",
    "!": "",
    "quad": "  ",
    "qquad": "    ",
}

BLACKBOARD = {
    "R": "ℝ",
    "N": "ℕ",
    "Z": "ℤ",
    "Q": "ℚ",
    "C": "ℂ",
    "P": "ℙ",
    "H": "ℍ",
}

# Combining marks over a single character.
ACCENTS = {
    "hat": "̂",
    "bar": "̄",
    "overline": "̅",
    "tilde": "̃",
    "dot": "̇",
    "ddot": "̈",
    "vec": "⃗",
}

# Commands whose one argument is set as it is written.
TEXTY = {
    "text",
    "textrm",
    "textit",
    "textbf",
    "mathrm",
    "mathit",
    "mathbf",
    "mathsf",
    "mathtt",
    "mathcal",
    "boldsymbol",
    "operatorname",
}

SUP = dict(
    zip(
        "0123456789+-=()nijkhlmoprstuvwxyzabcdefgABDEGHIJKLMNOPRTUVWαβγδθφχ′",
        "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱʲᵏʰˡᵐᵒᵖʳˢᵗᵘᵛʷˣʸᶻᵃᵇᶜᵈᵉᶠᵍᴬᴮᴰᴱᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾᴿᵀᵁⱽᵂᵅᵝᵞᵟᶿᵠᵡ′",
        strict=True,
    )
)
SUP["−"] = "⁻"
SUB = dict(
    zip(
        "0123456789+-=()aehijklmnoprstuvxβγρφχ",
        "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓᵦᵧᵨᵩᵪ",
        strict=True,
    )
)
SUB["−"] = "₋"


class Unparsed(ValueError):
    """The source is not something this can draw; leave it as written."""


# ------------------------------------------------------------------ parsing


@dataclass
class Atom:
    text: str
    kind: str = "ord"  # ord bin rel op fn open close punct raw


@dataclass
class Group:
    items: list = field(default_factory=list)


@dataclass
class Frac:
    num: Group
    den: Group


@dataclass
class Sqrt:
    body: Group
    index: Group | None = None


@dataclass
class Scripts:
    base: object
    sup: Group | None = None
    sub: Group | None = None


_TOKEN = re.compile(r"\\([A-Za-z]+)|\\(.)|([{}^_])|(\s+)|(.)", re.S)


class _Parser:
    def __init__(self, src: str) -> None:
        self.src = src
        self.toks = [
            (m.start(), m.end(), m.groups()) for m in _TOKEN.finditer(src)
        ]
        self.i = 0

    def peek(self):
        while self.i < len(self.toks) and self.toks[self.i][2][3]:
            self.i += 1  # space between atoms means nothing in math
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self):
        tok = self.peek()
        if tok is None:
            raise Unparsed("ended early")
        self.i += 1
        return tok

    def seq(self, close: str | None = None) -> Group:
        g = Group()
        while True:
            tok = self.peek()
            if tok is None:
                if close:
                    raise Unparsed("unclosed group")
                return g
            if tok[2][2] == "}":
                if close != "}":
                    raise Unparsed("stray brace")
                self.i += 1
                return g
            if close == "]" and tok[2][4] == "]":
                self.i += 1
                return g
            g.items.append(self.scripted(self.atom()))

    def scripted(self, base):
        sup = sub = None
        while True:
            tok = self.peek()
            if tok is None or tok[2][2] not in ("^", "_"):
                break
            self.i += 1
            arg = self.argument()
            if tok[2][2] == "^":
                if sup is not None:
                    raise Unparsed("double superscript")
                sup = arg
            else:
                if sub is not None:
                    raise Unparsed("double subscript")
                sub = arg
        if sup is None and sub is None:
            return base
        return Scripts(base, sup, sub)

    def argument(self) -> Group:
        tok = self.peek()
        if tok is None:
            raise Unparsed("missing argument")
        if tok[2][2] == "{":
            self.i += 1
            return self.seq("}")
        return Group([self.atom()])

    def raw_group(self) -> str:
        """A braced argument's text as written, braces balanced."""
        tok = self.take()
        if tok[2][2] != "{":
            return self.src[tok[0] : tok[1]]
        depth, start = 1, tok[1]
        while self.i < len(self.toks):
            s, e, gr = self.toks[self.i]
            self.i += 1
            if gr[2] == "{":
                depth += 1
            elif gr[2] == "}":
                depth -= 1
                if depth == 0:
                    return self.src[start:s]
        raise Unparsed("unclosed group")

    def atom(self):
        start, end, (cmd, sym, struct, _sp, ch) = self.take()
        if struct == "{":
            return self.seq("}")
        if struct in ("}", "^", "_"):
            raise Unparsed(f"stray {struct}")
        if sym is not None:
            if sym in SPACES:
                return Atom(SPACES[sym], "space")
            if sym in "{}%$&#_|":
                return Atom(sym)
            raise Unparsed(f"unknown \\{sym}")
        if cmd is not None:
            return self.command(cmd, start)
        if ch in "+*":
            return Atom(ch, "bin")
        if ch == "-":
            return Atom("−", "bin")
        if ch in "=<>":
            return Atom(ch, "rel")
        if ch in "([":
            return Atom(ch, "open")
        if ch in ")]":
            return Atom(ch, "close")
        if ch in ",;":
            return Atom(ch, "punct")
        if ch == "'":
            return Atom("′")
        if ch == "~":
            return Atom(" ", "space")
        if ch == "&" or ch == "\\":
            raise Unparsed("alignment")
        return Atom(ch)

    def command(self, cmd: str, start: int):
        if cmd in GREEK:
            return Atom(GREEK[cmd])
        if cmd in BIN:
            return Atom(BIN[cmd], "bin")
        if cmd in REL:
            return Atom(REL[cmd], "rel")
        if cmd in ORD:
            return Atom(ORD[cmd])
        if cmd in BIG:
            return Atom(BIG[cmd], "op")
        if cmd in FUNCS:
            return Atom(cmd, "fn")
        if cmd in SPACES:
            return Atom(SPACES[cmd], "space")
        if cmd in ("frac", "dfrac", "tfrac"):
            return Frac(self.argument(), self.argument())
        if cmd == "sqrt":
            index = None
            tok = self.peek()
            if tok is not None and tok[2][4] == "[":
                self.i += 1
                index = self.seq("]")
            return Sqrt(self.argument(), index)
        if cmd in TEXTY:
            text = self.raw_group()
            if cmd != "text" and ("\\" in text or "{" in text):
                raise Unparsed("nested markup")
            return Atom(text, "fn" if cmd == "operatorname" else "ord")
        if cmd == "mathbb":
            text = self.raw_group().strip()
            if len(text) == 1 and text in BLACKBOARD:
                return Atom(BLACKBOARD[text])
            return Atom(text)
        if cmd in ACCENTS:
            text = self.raw_group().strip()
            if len(text) == 1:
                return Atom(text + ACCENTS[cmd])
            return self._raw(start)
        if cmd in ("left", "right", "bigl", "bigr", "Bigl", "Bigr", "big"):
            tok = self.take()
            _s, _e, (c2, s2, _st, _sp, ch2) = tok
            delim = ch2 or s2 or ORD.get(c2 or "", "")
            if delim == ".":
                return Atom("", "space")
            kind = "open" if cmd in ("left", "bigl", "Bigl") else "close"
            return Atom(delim, kind)
        if cmd in ("displaystyle", "textstyle", "limits", "nolimits"):
            return Atom("", "space")
        return self._raw(start)

    def _raw(self, start: int) -> Atom:
        """An unknown command and its braced arguments, as written."""
        end = self.toks[self.i - 1][1]
        while True:
            tok = self.peek()
            if tok is None or tok[2][2] != "{":
                break
            self.raw_group()
            end = self.toks[self.i - 1][1]
        return Atom(self.src[start:end], "raw")


def parse(src: str) -> Group:
    p = _Parser(src)
    return p.seq()


# ------------------------------------------------------------------- inline


def _compact(node) -> str:
    """A script's or a root's contents, with no spacing added."""
    return _flat(node, spaced=False)


def _items(node) -> list:
    return node.items if isinstance(node, Group) else [node]


def _top_level_ops(node) -> bool:
    """Whether a part has an operator outside any bracket, which is what
    decides if `a/b` needs parentheses round a side."""
    depth = 0
    for it in _items(node):
        if isinstance(it, Atom):
            if it.kind == "open":
                depth += 1
            elif it.kind == "close":
                depth = max(0, depth - 1)
            elif depth == 0 and it.kind in ("bin", "rel", "punct", "fn"):
                return True
        elif depth == 0 and isinstance(it, Frac):
            return True
    return False


def _script(text: str, table: dict, mark: str) -> str:
    if text and all(c in table for c in text):
        return "".join(table[c] for c in text)
    return f"{mark}{text}" if len(text) == 1 else f"{mark}({text})"


def _flat(node, spaced: bool = True) -> str:
    if isinstance(node, Atom):
        return node.text
    if isinstance(node, Frac):
        a, b = _flat(node.num), _flat(node.den)
        if _top_level_ops(node.num):
            a = f"({a})"
        if _top_level_ops(node.den):
            b = f"({b})"
        return f"{a}/{b}"
    if isinstance(node, Sqrt):
        body = _flat(node.body)
        if len(_items(node.body)) > 1 or _top_level_ops(node.body):
            body = f"({body})"
        head = "√"
        if node.index is not None:
            idx = _compact(node.index)
            head = (
                "".join(SUP[c] for c in idx)
                if idx and all(c in SUP for c in idx)
                else f"{idx}"
            ) + "√"
        return head + body
    if isinstance(node, Scripts):
        out = _flat(node.base)
        if node.sub is not None:
            out += _script(_compact(node.sub), SUB, "_")
        if node.sup is not None:
            out += _script(_compact(node.sup), SUP, "^")
        return out
    return _join([_flat(x, spaced) for x in node.items], node.items, spaced)


def _kind(node) -> str:
    if isinstance(node, Atom):
        return node.kind
    if isinstance(node, Scripts):
        return _kind(node.base)
    return "ord"


def _join(parts: list[str], items: list, spaced: bool) -> str:
    """Parts joined the way TeX spaces them, near enough: a relation always, a
    binary operator at the top level only and a function name apart from its
    argument."""
    out = ""
    prev = None
    depth = 0
    for text, it in zip(parts, items, strict=True):
        k = _kind(it)
        if not spaced:
            out += text
            prev = k
            continue
        if k == "rel":
            out = out.rstrip() + f" {text} " if out else f"{text} "
        elif k == "bin":
            unary = prev in (None, "bin", "rel", "open", "punct", "op")
            if unary or depth:
                out += text
            else:
                out = out.rstrip() + f" {text} "
        elif k in ("fn", "op"):
            if out and not out.endswith((" ", "(", "[")):
                out += " "
            out += text + " "
        elif k == "punct":
            out = out.rstrip() + text + " "
        elif k == "close" or (k == "open" and prev in ("fn", "op")):
            out = out.rstrip() + text
        else:
            out += text
        if k == "open":
            depth += 1
        elif k == "close":
            depth = max(0, depth - 1)
        prev = k
    return out.strip() if spaced else out


def inline(src: str) -> str | None:
    """`src` as one line of Unicode, or None when it does not parse."""
    try:
        return _flat(parse(src))
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ display


@dataclass
class Box:
    rows: list[str]
    base: int = 0

    @property
    def width(self) -> int:
        return max((cell_len(r) for r in self.rows), default=0)


def _pad(s: str, w: int) -> str:
    return s + " " * (w - cell_len(s))


def _centre(s: str, w: int) -> str:
    gap = w - cell_len(s)
    left = gap // 2
    return " " * left + s + " " * (gap - left)


def _hcat(boxes: list[Box]) -> Box:
    boxes = [b for b in boxes if b.rows]
    if not boxes:
        return Box([""])
    above = max(b.base for b in boxes)
    below = max(len(b.rows) - b.base - 1 for b in boxes)
    rows = [""] * (above + below + 1)
    for b in boxes:
        w = b.width
        top = above - b.base
        for r in range(len(rows)):
            i = r - top
            rows[r] += _pad(b.rows[i] if 0 <= i < len(b.rows) else "", w)
    return Box(rows, above)


def _vstack(parts: list[Box], base_part: int) -> Box:
    """Parts centred one above another; the baseline is `base_part`'s."""
    w = max(p.width for p in parts)
    rows: list[str] = []
    base = 0
    for n, p in enumerate(parts):
        if n == base_part:
            base = len(rows) + p.base
        rows.extend(_centre(r, w) for r in p.rows)
    return Box(rows, base)


def _box(node, spaced: bool = True) -> Box:
    """A node as a box of rows."""
    if isinstance(node, Atom):
        return Box([node.text])
    if isinstance(node, Frac):
        num, den = _box(node.num), _box(node.den)
        w = max(num.width, den.width)
        return _vstack([num, Box(["─" * w]), den], 1)
    if isinstance(node, Sqrt):
        body = _box(node.body)
        if node.index is not None and len(body.rows) == 1:
            return Box([_flat(node)])
        w = body.width
        rows = [" " + "─" * w]
        for i, r in enumerate(body.rows):
            rows.append(("√" if i == body.base else " ") + _pad(r, w))
        return Box(rows, body.base + 1)
    if isinstance(node, Scripts):
        if _kind(node.base) == "op":
            parts = []
            if node.sup is not None:
                parts.append(_box(node.sup, False))
            parts.append(_box(node.base))
            if node.sub is not None:
                parts.append(_box(node.sub, False))
            return _vstack(parts, 1 if node.sup is not None else 0)
        sub = _compact(node.sub) if node.sub is not None else ""
        sup = _compact(node.sup) if node.sup is not None else ""
        if all(c in SUB for c in sub) and all(c in SUP for c in sup):
            return Box([_flat(node)])
        base = _box(node.base)
        hi = _box(node.sup, False) if node.sup is not None else Box([])
        lo = _box(node.sub, False) if node.sub is not None else Box([])
        col = Box(hi.rows + [""] + lo.rows, len(hi.rows))
        return _hcat([base, col])
    return _seq_box(node, spaced)


def _seq_box(group: Group, spaced: bool = True) -> Box:
    boxes: list[Box] = []
    prev = None
    depth = 0
    gap = Box([" "])
    for it in group.items:
        k = _kind(it)
        b = _box(it, spaced)
        before = after = False
        if not spaced:
            pass
        elif k == "rel":
            before = after = bool(boxes)
        elif k == "bin":
            unary = prev in (None, "bin", "rel", "open", "punct", "op")
            before = after = not unary and not depth
        elif k in ("fn", "op"):
            before = bool(boxes) and prev != "open"
            after = True
        elif k == "punct":
            after = True
        if before and boxes and boxes[-1] is not gap:
            boxes.append(gap)
        if k == "close" and boxes and boxes[-1] is gap:
            boxes.pop()
        boxes.append(b)
        if after:
            boxes.append(gap)
        if k == "open":
            depth += 1
        elif k == "close":
            depth = max(0, depth - 1)
        prev = k
    while boxes and boxes[-1] is gap:
        boxes.pop()
    return _hcat(boxes)


def display(src: str) -> list[str] | None:
    """Display math as rows of one width, or None when it does not parse."""
    try:
        box = _box(parse(src))
    except Exception:  # noqa: BLE001
        return None
    w = box.width
    return [_pad(r, w) for r in box.rows]


# ------------------------------------------------------------- in the prose

# A span longer than this is left as written: nobody writes an inline formula
# that long, and the parser is not asked to walk one.
SPAN_MAX = 400

_COMMAND = re.compile(r"\\[A-Za-z]")
_SCRIPT = re.compile(r"[\^_](?:\{|[A-Za-z0-9](?![A-Za-z0-9]))")
_ARITH = re.compile(r"^[\w\s+\-*/=<>().,]+$")
_SHOUTED = re.compile(r"[A-Z]{3,}")


def has_signal(content: str) -> bool:
    """Whether display contents look like TeX at all: a command, a script, or
    short arithmetic with a relation."""
    return bool(
        _COMMAND.search(content) or _SCRIPT.search(content) or is_math(content)
    )


def is_math(content: str) -> bool:
    """Whether a `$…$` span's contents are TeX rather than a shell's."""
    c = content
    if not c or c[0] in "{(" or c[0].isspace() or c[-1].isspace():
        return False
    if _COMMAND.search(c) or _SCRIPT.search(c):
        return True
    if re.fullmatch(r"[A-Za-z]", c):
        return True
    return bool(
        len(c) <= 40
        and _ARITH.match(c)
        and re.search(r"[=<>+]", c)
        and not _SHOUTED.search(c)
    )


_SPANS = re.compile(
    r"(`[^`]+`)"
    r"|(?<!\\)\$\$([^$`]{1,400}?)\$\$(?!\w)"
    # `\(…\)` is also a sed or grep group, so it must stand apart from a
    # slash, a quote, a backslash or a word on either side.
    r"|(?<![\w/'\"\\])\\\((?!\s)(.{1,400}?)(?<!\s)\\\)(?![\w/'\"\\])"
    r"|(?<![\\\w$])\$([^\s$`](?:[^$`]{0,398}?[^\s$`\\])?)\$(?![\w$])"
)


def spans(text: str, hold) -> str:
    """`text` with each inline math span replaced by `hold(converted)`; a span
    that is not math, or does not parse, is left as written."""

    def one(m: re.Match) -> str:
        if m.group(1):
            return m.group(0)
        body = m.group(2) or m.group(3) or m.group(4)
        if len(body) > SPAN_MAX:
            return m.group(0)
        if m.group(4) is not None and not is_math(body):
            return m.group(0)
        if m.group(3) is not None and not (
            _COMMAND.search(body) or _SCRIPT.search(body)
        ):
            # A lone letter does not count here: `\(a\)` is a regex
            # group far more often than it is an `a`.
            return m.group(0)
        if m.group(2) is not None and not (
            _COMMAND.search(body) or _SCRIPT.search(body) or is_math(body)
        ):
            return m.group(0)
        out = inline(body)
        return m.group(0) if out is None else hold(out)

    if "$" not in text and "\\(" not in text:
        return text
    return _SPANS.sub(one, text)
