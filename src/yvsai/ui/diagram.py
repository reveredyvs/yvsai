"""A mermaid flowchart drawn in box-drawing characters."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from rich.cells import cell_len

from yvsai.ui import caps

MAX_NODES = 60
# Past these the source is not read at all
MAX_LINE = 400
MAX_SOURCE = 20_000
MAX_EDGES = 120
LABEL_W = 20  # a node's text wraps inside this many cells
# Narrower, in turn, only when the drawing at the one before is too wide for
# the window
LABEL_WIDTHS = (LABEL_W, 14, 10)
EDGE_LABEL = 24  # an edge's label is cut at this many
# The way back: at most this many return paths are searched for, the searches
# together expand at most this many cells
MAX_BACK = 16
SEARCH_BUDGET = 20_000
MARGIN = 3
_BEND, _CROSS, _NEAR, _FLOW_PORT = 3, 6, 1, 6

U, D, L, R = 1, 2, 4, 8
_GLYPH = {
    U | D: "│",
    L | R: "─",
    D | R: "┌",
    D | L: "┐",
    U | R: "└",
    U | L: "┘",
    U | D | R: "├",
    U | D | L: "┤",
    D | L | R: "┬",
    U | L | R: "┴",
    U | D | L | R: "┼",
    U: "│",
    D: "│",
    L: "─",
    R: "─",
}
_ASCII = str.maketrans(
    {
        "│": "|",
        "─": "-",
        "▼": "v",
        "▲": "^",
        "▶": ">",
        "◀": "<",
        **{c: "+" for c in "┌┐└┘├┤┬┴┼╭╮╰╯"},
    }
)

_CONTROLS = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b.|[\x00-\x1f\x7f-\x9f]")


class NotDrawn(ValueError):
    """A diagram this does not lay out, and the words that say why."""


@dataclass
class Node:
    id: str
    label: str
    shape: str = "box"  # box, round, decision
    dummy: bool = False
    lines: list[str] = field(default_factory=list)
    w: int = 1
    h: int = 1
    layer: int = 0
    x: int = 0
    y: int = 0
    reach: int = 0


@dataclass
class Edge:
    src: str
    dst: str
    label: str = ""
    head: bool = True
    tail: bool = False  # an arrowhead at the source end too
    back: bool = False  # closes a cycle; drawn as a path of its own
    # A lane `_share_lanes` made: its tail arrowhead sits against its own
    # box, where `<-->`'s sits at the layer's edge
    snug: bool = False


# ------------------------------------------------------------------ parsing

_HEAD = re.compile(r"^(?:graph|flowchart)(?:\s+(\w+))?\s*;?\s*$", re.I)
_SKIP = re.compile(r"^(?:%%|classDef\s|class\s|style\s|linkStyle\s|click\s)")
_ID = re.compile(r"[^\W]\w*", re.U)
_SHAPES = (
    ("(((", ")))", "round"),
    ("((", "))", "round"),
    ("([", "])", "round"),
    ("[(", ")]", "round"),
    ("[[", "]]", "box"),
    ("{{", "}}", "decision"),
    ("[/", "/]", "box"),
    ("[\\", "\\]", "box"),
    ("[", "]", "box"),
    ("(", ")", "round"),
    ("{", "}", "decision"),
    (">", "]", "box"),
)
_PIPE = re.compile(
    r"\s*(<)?(-{2,}|={2,}|-\.+-)(>|o(?=\s)|x(?=\s))?\s*\|([^|]*)\|"
)
# The label starts and ends on a character that is not a space, so the spaces
# either side of it belong to `\s+` alone.
_TEXT = re.compile(
    r"\s*(<)?(--|==|-\.)\s+([^|>\s](?:[^|>]*?[^|>\s])?)\s+"
    r"(-{2,}>|={2,}>|\.+->|-{3,}|={3,}|\.+-)"
)
_PLAIN = re.compile(r"\s*(<)?(-{2,}|={2,}|-\.+-)(>|o(?=\s)|x(?=\s))?")


def _clean(s: str) -> str:
    return _CONTROLS.sub("", s).strip()


def _statements(src: str):
    """The body's statements, split on line ends and on `;` outside any bracket
    or quote."""
    for raw in src.split("\n"):
        line = raw.strip()
        if not line or _SKIP.match(line):
            continue
        part, depth, quote = "", 0, False
        for ch in line:
            if ch == '"':
                quote = not quote
            elif not quote and ch in "[({":
                depth += 1
            elif not quote and ch in "])}":
                depth = max(0, depth - 1)
            if ch == ";" and depth == 0 and not quote:
                if part.strip():
                    yield part.strip()
                part = ""
                continue
            part += ch
        if part.strip():
            yield part.strip()


class _Graph:
    def __init__(self) -> None:
        self.nodes: dict[str, Node] = {}
        self.edges: list[Edge] = []
        self.loops: list[Edge] = []  # an edge from a node to itself

    def node(self, s: str, pos: int) -> tuple[str, int]:
        while pos < len(s) and s[pos].isspace():
            pos += 1
        m = _ID.match(s, pos)
        if not m:
            raise NotDrawn("a statement this does not read")
        nid, pos = m.group(0), m.end()
        label, shape = None, "box"
        for opener, closer, kind in _SHAPES:
            if not s.startswith(opener, pos):
                continue
            body_at = pos + len(opener)
            if s.startswith('"', body_at):
                q = s.find('"', body_at + 1)
                if q < 0 or not s.startswith(closer, q + 1):
                    raise NotDrawn("a label this does not read")
                label, pos = s[body_at + 1 : q], q + 1 + len(closer)
            else:
                end = s.find(closer, body_at)
                if end < 0:
                    raise NotDrawn("a label this does not read")
                label, pos = s[body_at:end], end + len(closer)
            shape = kind
            break
        if s.startswith(":::", pos):
            m2 = _ID.match(s, pos + 3)
            pos = m2.end() if m2 else pos + 3
        rest = s[pos:].lstrip()
        if rest.startswith("&"):
            raise NotDrawn("& between nodes")
        have = self.nodes.get(nid)
        if have is None:
            if len(self.nodes) >= MAX_NODES:
                raise NotDrawn("too many nodes")
            self.nodes[nid] = Node(nid, nid if label is None else label, shape)
        elif label is not None:
            have.label, have.shape = label, shape
        return nid, pos

    def link(self, s: str, pos: int):
        for pat, kind in ((_PIPE, "pipe"), (_TEXT, "text"), (_PLAIN, "plain")):
            m = pat.match(s, pos)
            if not m:
                continue
            if kind == "pipe":
                tail, head, label = m.group(1), m.group(3), m.group(4)
            elif kind == "text":
                tail, label = m.group(1), m.group(3)
                head = ">" if m.group(4).endswith(">") else None
            else:
                tail, head, label = m.group(1), m.group(3), ""
            return (bool(head), bool(tail), _clean(label or "")), m.end()
        return None, pos

    def statement(self, s: str) -> None:
        a, pos = self.node(s, 0)
        while True:
            while pos < len(s) and s[pos].isspace():
                pos += 1
            if pos >= len(s):
                return
            got, pos = self.link(s, pos)
            if got is None:
                raise NotDrawn("a statement this does not read")
            head, tail, label = got
            b, pos = self.node(s, pos)
            if len(self.edges) + len(self.loops) >= MAX_EDGES:
                raise NotDrawn("too many edges")
            e = Edge(a, b, label[:EDGE_LABEL], head, tail)
            (self.loops if a == b else self.edges).append(e)
            a = b


def parse(src: str) -> tuple[str, _Graph]:
    lines = [ln for ln in (src or "").split("\n") if ln.strip()]
    while lines and lines[0].strip().startswith("%%"):
        lines.pop(0)
    if not lines:
        raise NotDrawn("nothing in it")
    # Before any pattern runs: `_HEAD` backtracks on a run of spaces,
    # quadratically and so cheaply under this length.
    if len(src) > MAX_SOURCE or any(len(ln) > MAX_LINE for ln in lines):
        raise NotDrawn("a line too long")
    m = _HEAD.match(lines[0].strip())
    if not m:
        first = _clean(lines[0]).split()
        word = first[0][:24] if first else ""
        raise NotDrawn(f"a {word} diagram" if word else "not a flowchart")
    direction = (m.group(1) or "TD").upper()
    if direction == "TB":
        direction = "TD"
    if direction not in ("TD", "LR"):
        raise NotDrawn(f"direction {direction}")
    g = _Graph()
    for stmt in _statements("\n".join(lines[1:])):
        word = stmt.split()[0].lower()
        if word in ("subgraph", "end", "direction"):
            raise NotDrawn("a subgraph")
        g.statement(stmt)
    if not g.nodes:
        raise NotDrawn("nothing in it")
    return direction, g


# ------------------------------------------------------------------- layout


def _wrap(label: str, width: int = LABEL_W) -> list[str]:
    out: list[str] = []
    text = re.sub(r"<br\s*/?>", "\n", label, flags=re.I)
    for para in text.split("\n"):
        words = _clean(para).split()
        line = ""
        for word in words:
            while cell_len(word) > width + 10:
                cut = ""
                for ch in word:
                    if cell_len(cut + ch) > width:
                        break
                    cut += ch
                if line:
                    out.append(line)
                    line = ""
                out.append(cut)
                word = word[len(cut) :]
            if not line:
                line = word
            elif cell_len(line) + 1 + cell_len(word) <= width:
                line += " " + word
            else:
                out.append(line)
                line = word
        if line or not out:
            out.append(line)
    return out or [""]


def _back_edges(g: _Graph) -> None:
    """Mark the edges that close a cycle, depth first in the author's order:
    from every node nothing points at, then from whatever is left."""
    succ: dict[str, list[Edge]] = {n: [] for n in g.nodes}
    indeg = {n: 0 for n in g.nodes}
    for e in g.edges:
        succ[e.src].append(e)
        indeg[e.dst] += 1
    state = dict.fromkeys(g.nodes, 0)  # 0 unseen, 1 on the stack, 2 done
    roots = [n for n in g.nodes if indeg[n] == 0] + list(g.nodes)
    for root in roots:
        if state[root]:
            continue
        state[root] = 1
        stack = [(root, iter(succ[root]))]
        while stack:
            n, it = stack[-1]
            for e in it:
                if state[e.dst] == 1:
                    e.back = True
                elif state[e.dst] == 0:
                    state[e.dst] = 1
                    stack.append((e.dst, iter(succ[e.dst])))
                    break
            else:
                state[n] = 2
                stack.pop()


def _share_lanes(g: _Graph) -> None:
    """An unlabelled pair `A --> B`, `B --> A` with no other line at either end
    of it is one lane with an arrowhead at each end, the module's own `A <-->
    B`: both ways in the fewest cells."""
    out: dict[str, int] = {}
    into: dict[str, int] = {}
    for e in g.edges:
        if not e.back:
            out[e.src] = out.get(e.src, 0) + 1
            into[e.dst] = into.get(e.dst, 0) + 1
    keep = []
    for b in g.edges:
        if b.back and not b.label and b.head and not b.tail:
            f = next(
                (
                    e
                    for e in g.edges
                    if not e.back
                    and (e.src, e.dst) == (b.dst, b.src)
                    and not e.label
                    and e.head
                    and not e.tail
                ),
                None,
            )
            if f and out.get(b.dst) == 1 and into.get(b.src) == 1:
                f.tail = f.snug = True
                continue
        keep.append(b)
    g.edges = keep


def _layers(g: _Graph, edges: list[Edge]) -> list[list[str]]:
    succ: dict[str, list[str]] = {n: [] for n in g.nodes}
    indeg = {n: 0 for n in g.nodes}
    for e in edges:
        succ[e.src].append(e.dst)
        indeg[e.dst] += 1
    order: list[str] = []
    ready = [n for n in g.nodes if indeg[n] == 0]
    left = dict(indeg)
    while ready:
        n = ready.pop(0)
        order.append(n)
        for m in succ[n]:
            left[m] -= 1
            if left[m] == 0:
                ready.append(m)
    if len(order) != len(g.nodes):
        raise NotDrawn("a cycle")
    for n in order:
        for m in succ[n]:
            g.nodes[m].layer = max(g.nodes[m].layer, g.nodes[n].layer + 1)
    depth = max(node.layer for node in g.nodes.values()) + 1
    layers: list[list[str]] = [[] for _ in range(depth)]
    for n in g.nodes:  # first appearance, the author's own order
        layers[g.nodes[n].layer].append(n)
    return layers


def _split_long(
    g: _Graph, layers: list[list[str]], edges: list[Edge]
) -> list[Edge]:
    """Every edge as one-layer steps, through pass-through points."""
    steps: list[Edge] = []
    n = 0
    for e in edges:
        a, b = g.nodes[e.src], g.nodes[e.dst]
        prev = e.src
        for lyr in range(a.layer + 1, b.layer):
            n += 1
            did = f"\x00{n}"
            g.nodes[did] = Node(did, "", dummy=True, layer=lyr)
            # Beside the edge's own source, so it starts out near
            # it.
            row = layers[lyr]
            row.append(did)
            step = Edge(prev, did, "", False, e.tail and prev == e.src)
            step.snug = e.snug
            steps.append(step)
            prev = did
        step = Edge(prev, e.dst, e.label, e.head, e.tail and prev == e.src)
        step.snug = e.snug
        steps.append(step)
    return steps


def _order(g: _Graph, layers: list[list[str]], steps: list[Edge]) -> None:
    preds: dict[str, list[str]] = {n: [] for n in g.nodes}
    succs: dict[str, list[str]] = {n: [] for n in g.nodes}
    for e in steps:
        preds[e.dst].append(e.src)
        succs[e.src].append(e.dst)

    def sweep(rng, near):
        for i in rng:
            ref = {
                n: k
                for k, n in enumerate(
                    layers[i - 1 if near is preds else i + 1]
                )
            }
            here = layers[i]
            keyed = []
            for k, n in enumerate(here):
                ns = [ref[m] for m in near[n] if m in ref]
                keyed.append((sum(ns) / len(ns) if ns else k, k, n))
            layers[i] = [n for _, _, n in sorted(keyed)]

    for _ in range(2):
        sweep(range(1, len(layers)), preds)
        sweep(range(len(layers) - 2, -1, -1), succs)
    sweep(range(1, len(layers)), preds)


def _size(g: _Graph, horizontal: bool, label_w: int = LABEL_W) -> None:
    for node in g.nodes.values():
        if node.dummy:
            node.w = node.h = 1
            continue
        node.lines = _wrap(node.label, label_w)
        node.w = max(cell_len(s) for s in node.lines) + 4
        node.h = len(node.lines) + 2
    ends: dict[str, int] = {}
    for e in g.edges:
        if e.back:
            ends[e.src] = ends.get(e.src, 0) + 1
            ends[e.dst] = ends.get(e.dst, 0) + 1
    for nid, k in ends.items():
        node, side = g.nodes[nid], 2 * -(-k // 2) + 1
        if horizontal:
            node.w = max(node.w, side)
        else:
            node.h = max(node.h, side)
    for e in g.loops:
        node, n = g.nodes[e.src], cell_len(e.label)
        if horizontal:
            node.w = max(node.w, 6 + n if n else 5)
            node.reach = max(node.reach, 2)
        else:
            node.h = max(node.h, 4)
            node.reach = max(node.reach, 3 + (n + 1 if n else 0))


class _Canvas:
    def __init__(self) -> None:
        self.mask: dict[tuple[int, int], int] = {}
        self.over: dict[tuple[int, int], tuple[str, str]] = {}
        # A mask for each way back, laid over the rest at the end so
        # that where one crosses a line it goes under it rather than
        # joining it.
        self.back: list[dict[tuple[int, int], int]] = []

    def line(self, pts: list[tuple[int, int]], mask=None) -> None:
        if mask is None:
            mask = self.mask
        for (x0, y0), (x1, y1) in zip(pts, pts[1:], strict=False):
            dx = (x1 > x0) - (x1 < x0)
            dy = (y1 > y0) - (y1 < y0)
            x, y = x0, y0
            while (x, y) != (x1, y1):
                nx, ny = x + dx, y + dy
                if dx:
                    mask[(x, y)] = mask.get((x, y), 0) | (R if dx > 0 else L)
                    mask[(nx, ny)] = mask.get((nx, ny), 0) | (
                        L if dx > 0 else R
                    )
                else:
                    mask[(x, y)] = mask.get((x, y), 0) | (D if dy > 0 else U)
                    mask[(nx, ny)] = mask.get((nx, ny), 0) | (
                        U if dy > 0 else D
                    )
                x, y = nx, ny

    def put(self, x: int, y: int, text: str, role: str) -> None:
        # A character of no width rides with the one before it.
        last = None
        for ch in text:
            n = cell_len(ch)
            if n == 0:
                if last is not None:
                    c, r = self.over[last]
                    self.over[last] = (c + ch, r)
                continue
            self.over[(x, y)] = (ch, role)
            last = (x, y)
            x += n
            if n == 2:
                self.over[(x - 1, y)] = ("", role)

    def free(self, x: int, y: int, n: int) -> bool:
        return all(
            (c, y) not in self.mask and (c, y) not in self.over
            for c in range(x - 1, x + n + 1)
        )

    def box(self, node: Node) -> None:
        x0, y0 = node.x, node.y
        x1, y1 = x0 + node.w - 1, y0 + node.h - 1
        self.line([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])
        if node.shape == "round":
            for (x, y), ch in (
                ((x0, y0), "╭"),
                ((x1, y0), "╮"),
                ((x0, y1), "╰"),
                ((x1, y1), "╯"),
            ):
                self.over[(x, y)] = (ch, "line")
        # A box made taller for the ways back its sides carry keeps its
        # words in the middle of it; every other box is as tall as
        # them.
        top = y0 + 1 + max(0, (node.h - 2 - len(node.lines)) // 2)
        for i, text in enumerate(node.lines):
            pad = node.w - 4 - cell_len(text)
            self.put(x0 + 2 + pad // 2, top + i, text, "text")
            if node.shape == "decision":
                self.over[(x0, top + i)] = ("<", "line")
                self.over[(x1, top + i)] = (">", "line")


@dataclass
class Drawing:
    cells: list[list[tuple[str, str]]]

    @property
    def width(self) -> int:
        return len(self.cells[0]) if self.cells else 0

    def plain(self) -> list[str]:
        out = []
        for row in self.cells:
            s = "".join(ch for ch, _ in row)
            out.append(s.translate(_ASCII) if caps.ASCII_ON else s)
        return out

    def rows(self, t) -> list[str]:
        """Rows of ANSI in the theme's roles: lines and borders in `border`, a
        node's words in `text`, an edge's in `muted`."""
        from yvsai.ui import render

        colour = {
            "line": render._ansi(t.border),
            "text": render._ansi(t.text),
            "label": render._ansi(t.muted),
        }
        out = []
        for row in self.cells:
            parts, role = [], None
            for ch, r in row:
                if ch == " " and r is None:
                    if role is not None:
                        parts.append(render.RESET)
                        role = None
                    parts.append(ch)
                    continue
                if r != role:
                    parts.append(colour.get(r or "", ""))
                    role = r
                parts.append(ch.translate(_ASCII) if caps.ASCII_ON else ch)
            if role is not None:
                parts.append(render.RESET)
            out.append("".join(parts))
        return out


class _TooWide(NotDrawn):
    """Wider than the window; worth a narrower wrap of the words."""


def layout(src: str, max_width: int) -> Drawing:
    """The diagram laid out within `max_width` cells, or `NotDrawn`."""
    wide: NotDrawn | None = None
    budget = [SEARCH_BUDGET]
    for label_w in LABEL_WIDTHS:
        direction, g = parse(src)
        try:
            return _layout(direction, g, max_width, label_w, budget)
        except _TooWide as e:
            wide = e
    raise wide or NotDrawn("too wide")


def _one_loop_each(g: _Graph) -> None:
    """Every loop on one node as one loop, its labels joined as the labels of
    edges into one box are: two loops drawn in one place wrote one's words over
    the other's."""
    by: dict[str, Edge] = {}
    for e in g.loops:
        have = by.get(e.src)
        if have is None:
            by[e.src] = Edge(e.src, e.dst, e.label, e.head, e.tail)
            continue
        if e.label and e.label not in have.label.split(" / "):
            have.label = " / ".join(w for w in (have.label, e.label) if w)
        have.head, have.tail = have.head or e.head, have.tail or e.tail
    for e in by.values():
        e.label = e.label[:EDGE_LABEL]
    g.loops = list(by.values())


def _layout(
    direction: str, g: _Graph, max_width: int, label_w: int, budget: list
):
    horizontal = direction == "LR"
    _one_loop_each(g)
    _back_edges(g)
    _share_lanes(g)
    dag = [e for e in g.edges if not e.back]
    layers = _layers(g, dag)
    steps = _split_long(g, layers, dag)
    _order(g, layers, steps)
    _size(g, horizontal, label_w)
    canvas = _Canvas()
    if horizontal:
        _place_lr(g, layers, steps, canvas)
    else:
        _place_td(g, layers, steps, canvas)
    back = [e for e in g.edges if e.back]
    if back or g.loops:
        _returns(g, canvas, back, horizontal, max_width, budget)
    return _finish(g, canvas, max_width)


def _cross(g, layers, steps, horizontal: bool) -> None:
    """Every node's position across its layer as near the middle of its
    neighbours as the nodes either side of it allow."""
    preds: dict[str, list[str]] = {n: [] for n in g.nodes}
    succs: dict[str, list[str]] = {n: [] for n in g.nodes}
    for e in steps:
        preds[e.dst].append(e.src)
        succs[e.src].append(e.dst)

    def size(n: str) -> int:
        node = g.nodes[n]
        return node.h if horizontal else node.w

    def gap(a: str, b: str) -> int:
        reach = g.nodes[a].reach
        if horizontal:
            return 1 + reach
        return (2 if g.nodes[a].dummy or g.nodes[b].dummy else 3) + reach

    pos: dict[str, int] = {}

    def centre(n: str) -> int:
        return pos[n] + size(n) // 2

    for i, row in enumerate(layers):
        edge = None
        prev = None
        for n in row:
            near = preds[n] if i else []
            want = (
                round(sum(centre(m) for m in near) / len(near)) - size(n) // 2
                if near
                else (edge + gap(prev, n) if edge is not None else 0)
            )
            if edge is not None:
                want = max(want, edge + gap(prev, n))
            pos[n] = want
            edge, prev = want + size(n), n

    def relax(row: list[str], near: dict[str, list[str]]) -> None:
        for k, n in enumerate(row):
            if not near[n]:
                continue
            want = round(sum(centre(m) for m in near[n]) / len(near[n]))
            want -= size(n) // 2
            if k:
                a = row[k - 1]
                want = max(want, pos[a] + size(a) + gap(a, n))
            if k + 1 < len(row):
                b = row[k + 1]
                want = min(want, pos[b] - gap(n, b) - size(n))
            pos[n] = want

    for _ in range(4):
        for row in reversed(layers):
            relax(row, succs)
        for row in layers:
            relax(row, preds)
    for n, p in pos.items():
        if horizontal:
            g.nodes[n].y = p
        else:
            g.nodes[n].x = p


def _place_td(g, layers, steps, canvas) -> None:
    _cross(g, layers, steps, horizontal=False)
    top = 0
    tops: list[int] = []
    heights = [max(g.nodes[n].h for n in row) for row in layers]
    for i, row in enumerate(layers):
        tops.append(top)
        lh = heights[i]
        for n in row:
            node = g.nodes[n]
            node.y = top
            if node.dummy:
                node.h = lh
        top += lh
        if i + 1 < len(layers):
            gap = [e for e in steps if g.nodes[e.src].layer == i]
            top = _route_td(g, gap, top, canvas)
    for node in g.nodes.values():
        if node.dummy:
            cx = node.x
            canvas.line([(cx, node.y), (cx, node.y + node.h - 1)])
        else:
            canvas.box(node)
            # A box shorter than its layer: its edges leave from
            # the layer's floor, so the line runs down to it.
            floor = tops[node.layer] + heights[node.layer] - 1
            bottom = node.y + node.h - 1
            if bottom < floor and any(e.src == node.id for e in steps):
                cx = node.x + node.w // 2
                canvas.line([(cx, bottom), (cx, floor)])


def _tracks(spans: list[tuple[int, int, str]]) -> dict[str, int]:
    """A row (or column) for each source's crossing, none overlapping."""
    ends: list[int] = []
    got: dict[str, int] = {}
    for lo, hi, key in sorted(spans):
        for k, end in enumerate(ends):
            if end < lo - 1:
                ends[k] = hi
                got[key] = k
                break
        else:
            got[key] = len(ends)
            ends.append(hi)
    return got


def _labels_meet(gap: list[Edge]) -> None:
    """Edges into one box share its arrow, so a label beside the arrow cannot
    say which of them it belongs to: `A -->|yes| C` beside `B --> C` would read
    as both."""
    into: dict[str, int] = {}
    labelled: set[str] = set()
    for e in gap:
        into[e.dst] = into.get(e.dst, 0) + 1
        if e.label:
            labelled.add(e.dst)
    if any(into[d] > 1 for d in labelled):
        raise NotDrawn("labelled edges that meet")


def _route_td(g, gap: list[Edge], top: int, canvas) -> int:
    """Route one gap top-down from row `top`; returns the next layer's top row."""
    _labels_meet(gap)

    def px(e):
        n = g.nodes[e.src]
        return n.x if n.dummy else n.x + n.w // 2

    def cx(e):
        n = g.nodes[e.dst]
        return n.x if n.dummy else n.x + n.w // 2

    spans: dict[str, list[int]] = {}
    for e in gap:
        if px(e) != cx(e):
            s = spans.setdefault(e.src, [px(e), px(e)])
            s[0], s[1] = min(s[0], cx(e)), max(s[1], cx(e))
    track = _tracks([(lo, hi, k) for k, (lo, hi) in spans.items()])
    k = max(track.values(), default=-1) + 1
    labelled = any(e.label for e in gap)
    tailed = any(e.tail for e in gap)
    stub = top
    arrow = top + 1 + k + (1 if labelled else 0) + (1 if tailed else 0)
    child_top = arrow + 1
    labels: dict[str, list[str]] = {}
    for e in gap:
        x0, x1 = px(e), cx(e)
        start = (x0, stub - 1)
        dst = g.nodes[e.dst]
        end_y = child_top if dst.dummy or not e.head else arrow
        if x0 == x1:
            pts = [start, (x1, end_y)]
        else:
            ty = stub + 1 + track[e.src]
            pts = [start, (x0, ty), (x1, ty), (x1, end_y)]
        canvas.line(pts)
        if e.head and not dst.dummy:
            canvas.over[(x1, arrow)] = ("▼", "line")
        if e.tail:
            src = g.nodes[e.src]
            y = src.y + src.h if e.snug else stub
            canvas.over[(x0, y)] = ("▲", "line")
        if e.label:
            labels.setdefault(e.dst, [])
            if e.label not in labels[e.dst]:
                labels[e.dst].append(e.label)
    for dst, words in labels.items():
        text = " / ".join(words)
        x = cx(next(e for e in gap if e.dst == dst))
        n = cell_len(text)
        y = arrow - 1
        for at in (x + 2, x - 1 - n):
            if canvas.free(at, y, n):
                canvas.put(at, y, text, "label")
                break
        else:
            raise NotDrawn("labels that overlap")
    return child_top


def _place_lr(g, layers, steps, canvas) -> None:
    _cross(g, layers, steps, horizontal=True)
    left = 0
    for i, row in enumerate(layers):
        nodes = [g.nodes[n] for n in row]
        colw = max(n.w for n in nodes)
        for n in nodes:
            n.x = left
            if n.dummy:
                n.w = colw
        right = left + colw
        if i + 1 < len(layers):
            gap = [e for e in steps if g.nodes[e.src].layer == i]
            left = _route_lr(g, gap, right, canvas)
    for node in g.nodes.values():
        if node.dummy:
            canvas.line([(node.x, node.y), (node.x + node.w - 1, node.y)])
        else:
            canvas.box(node)


def _route_lr(g, gap: list[Edge], col: int, canvas) -> int:
    """Route one gap left-to-right from column `col`; returns the next layer's
    left column."""
    _labels_meet(gap)

    def py(e):
        n = g.nodes[e.src]
        return n.y if n.dummy else n.y + n.h // 2

    def cy(e):
        n = g.nodes[e.dst]
        return n.y if n.dummy else n.y + n.h // 2

    spans: dict[str, list[int]] = {}
    for e in gap:
        if py(e) != cy(e):
            s = spans.setdefault(e.src, [py(e), py(e)])
            s[0], s[1] = min(s[0], cy(e)), max(s[1], cy(e))
    track = _tracks([(lo, hi, k) for k, (lo, hi) in spans.items()])
    k = max(track.values(), default=-1) + 1
    words: dict[str, list[str]] = {}
    for e in gap:
        if e.label and e.label not in words.setdefault(e.dst, []):
            words[e.dst].append(e.label)
    room = max((cell_len(" / ".join(w)) for w in words.values()), default=0)
    stub = col
    arrow = col + 1 + k + max(2, room + 2)
    child_left = arrow + 1
    for e in gap:
        y0, y1 = py(e), cy(e)
        src = g.nodes[e.src]
        start = (src.x + src.w - 1, y0)
        dst = g.nodes[e.dst]
        end_x = child_left if dst.dummy or not e.head else arrow
        if y0 == y1:
            pts = [start, (end_x, y1)]
        else:
            tx = stub + 1 + track[e.src]
            pts = [start, (tx, y0), (tx, y1), (end_x, y1)]
        canvas.line(pts)
        if e.head and not dst.dummy:
            canvas.over[(arrow, y1)] = ("▶", "line")
        if e.tail:
            x = src.x + src.w if e.snug else stub
            canvas.over[(x, y0)] = ("◀", "line")
    for dst, ws in words.items():
        text = " / ".join(ws)
        y = cy(next(e for e in gap if e.dst == dst))
        n = cell_len(text)
        x = stub + 1 + k + 1
        for row in (y - 1, y + 1):
            if canvas.free(x, row, n):
                canvas.put(x, row, text, "label")
                break
        else:
            raise NotDrawn("labels that overlap")
    return child_left


# ------------------------------------------------------------- the way back

_ARROW = {(1, 0): "▶", (-1, 0): "◀", (0, 1): "▼", (0, -1): "▲"}
_DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))


def _returns(
    g, canvas: _Canvas, back: list[Edge], horizontal, max_width, budget
):
    """Draw every loop on one node, then every back edge, as a path of its own
    over cells nothing else holds."""
    for e in g.loops:
        _self_loop(g, canvas, e, horizontal)
    x0, y0, x1, y1 = _bounds(canvas)
    width = x1 - x0 + 1
    if width > max_width:
        # Before any search: a drawing that cannot fit is not worth
        # one.
        raise _TooWide(f"too wide for {max_width} columns")
    if not back:
        return
    if len(back) > MAX_BACK:
        raise NotDrawn("too many cycles")
    slack = max_width - width
    left = min(MARGIN, slack // 3)
    words = max((cell_len(e.label) for e in back), default=0)
    right = min(slack - left, MARGIN + words + 3)
    window = (x0 - left, y0 - MARGIN, x1 + right, y1 + MARGIN)
    walls = set()
    for node in g.nodes.values():
        if not node.dummy:
            for yy in range(node.y, node.y + node.h):
                for xx in range(node.x, node.x + node.w):
                    walls.add((xx, yy))
    near = {(x + a, y + b) for x, y in walls for a, b in _DIRS} - walls
    bits = _merged(canvas)
    grid = _Grid(window, walls, near, canvas, bits)

    def far(e):
        a, b = g.nodes[e.src], g.nodes[e.dst]
        return abs(a.x - b.x) + abs(a.y - b.y)

    for e in sorted(back, key=far):
        src, dst = g.nodes[e.src], g.nodes[e.dst]
        starts = _ports(src, canvas, bits, horizontal)
        goals = {
            cell: ((-dx, -dy), cost)
            for cell, (dx, dy), cost in _ports(dst, canvas, bits, horizontal)
        }
        avoid: set = set()
        for _attempt in range(3):
            path = _search(grid, starts, goals, dst, budget, avoid)
            if path is None:
                raise NotDrawn(
                    "cycles too tangled to draw"
                    if budget[0] <= 0
                    else "a cycle with no room to draw it"
                )
            spot = _label_spot(canvas, e.label, path, walls, bits, window)
            if spot is not None:
                break
            # No room for its words along this path: look for
            # another that keeps off this one.
            avoid |= set(path)
        else:
            raise NotDrawn("labels that overlap")
        before = set(canvas.over)
        mask = _draw_path(canvas, e, src, dst, path)
        for cell, b in mask.items():
            bits[cell] = bits.get(cell, 0) | b
        if e.label:
            _put_label(canvas, e.label, spot)
        grid.add(mask, {c: canvas.over[c] for c in set(canvas.over) - before})


def _self_loop(g, canvas: _Canvas, e: Edge, horizontal: bool) -> None:
    """`├─┐` over `│◀┘` on a box's right side top-down; `┬ ▲` over `└─┘` under
    it left-to-right, the label beside, in the room `_size` kept for both."""
    n = g.nodes[e.src]
    mask: dict[tuple[int, int], int] = {}
    canvas.back.append(mask)
    if horizontal:
        yb, c1, c2 = n.y + n.h - 1, n.x + 1, n.x + 3
        start = (c1, yb) if not e.tail else (c1, yb + 1)
        end = (c2, yb + 1) if e.head else (c2, yb)
        canvas.line([start, (c1, yb + 2), (c2, yb + 2), end], mask)
        if e.head:
            canvas.over[(c2, yb + 1)] = ("▲", "line")
        if e.tail:
            canvas.over[(c1, yb + 1)] = ("▲", "line")
        at = (c2 + 2, yb + 2)
    else:
        xb = n.x + n.w - 1
        r1 = n.y + n.h // 2 - 1
        r2 = r1 + 1
        start = (xb, r1) if not e.tail else (xb + 1, r1)
        end = (xb + 1, r2) if e.head else (xb, r2)
        canvas.line([start, (xb + 2, r1), (xb + 2, r2), end], mask)
        if e.head:
            canvas.over[(xb + 1, r2)] = ("◀", "line")
        if e.tail:
            canvas.over[(xb + 1, r1)] = ("◀", "line")
        at = (xb + 4, r2)
    if e.label:
        canvas.put(at[0], at[1], e.label, "label")


def _ports(node: Node, canvas: _Canvas, bits, horizontal: bool):
    """The bare cells beside `node` a way back may leave or enter by: each
    cell, the step that leaves the box through it, and what using it costs."""
    out = []
    x0, y0 = node.x, node.y
    x1, y1 = x0 + node.w - 1, y0 + node.h - 1
    sides = (
        ((1, 0), [((x1, r), (x1 + 1, r)) for r in range(y0 + 1, y1)], U | D),
        ((-1, 0), [((x0, r), (x0 - 1, r)) for r in range(y0 + 1, y1)], U | D),
        ((0, -1), [((c, y0), (c, y0 - 1)) for c in range(x0 + 1, x1)], L | R),
        ((0, 1), [((c, y1), (c, y1 + 1)) for c in range(x0 + 1, x1)], L | R),
    )
    for step, cells, plain in sides:
        across = step[0] != 0
        cost = _FLOW_PORT if across == horizontal else 0
        if step == (-1, 0) and not horizontal:
            # Right before left: the window has its room on the
            # right, where a label beside the way up has somewhere
            # to go.
            cost += 2
        along = (0, 1) if across else (1, 0)
        for border, cell in cells:
            if (
                bits.get(border, 0) != plain
                or border in canvas.over
                or cell in bits
                or cell in canvas.over
            ):
                continue
            # Never beside another line's port: `▼▼` reads as one
            # arrow and `┴┴` as one line, so past the room a side
            # has the cycle is not drawn at all.
            beside = [
                (cell[0] + k * along[0], cell[1] + k * along[1])
                for k in (-1, 1)
            ]
            if any(c in bits or c in canvas.over for c in beside):
                continue
            # And one in from a corner where the side has room:
            # `┌─┴──` reads as a line leaving the box, `┌┴───` as
            # one along it.
            corner = len(cells) > 3 and (border, cell) in (cells[0], cells[-1])
            out.append((cell, step, cost + (_BEND if corner else 0)))
    return out


class _Grid:
    """The search window as flat arrays, a cell by its index: whether a box, an
    arrowhead or a label holds it, the line bits in it, and whether it is
    beside a box."""

    def __init__(self, window, walls, near, canvas: _Canvas, bits) -> None:
        wx0, wy0, wx1, wy1 = window
        self.x0, self.y0 = wx0, wy0
        self.w, self.h = wx1 - wx0 + 1, wy1 - wy0 + 1
        n = self.w * self.h
        self.block = bytearray(n)
        self.near = bytearray(n)
        self.line = [0] * n
        for cell in walls:
            self._set(self.block, cell, 1)
        for cell in near:
            self._set(self.near, cell, 1)
        self.add(bits, canvas.over)

    def index(self, cell) -> int:
        x, y = cell[0] - self.x0, cell[1] - self.y0
        if 0 <= x < self.w and 0 <= y < self.h:
            return y * self.w + x
        return -1

    def cell(self, i: int) -> tuple[int, int]:
        y, x = divmod(i, self.w)
        return x + self.x0, y + self.y0

    def _set(self, arr, cell, value) -> None:
        i = self.index(cell)
        if i >= 0:
            arr[i] = value

    def add(self, bits, over) -> None:
        for cell, b in bits.items():
            i = self.index(cell)
            if i >= 0:
                self.line[i] |= b
        for cell, (_, role) in over.items():
            self._set(self.block, cell, 1)
            if role == "label":
                # Two cells clear either side of any words
                x, y = cell
                for k in (-2, -1, 1, 2):
                    self._set(self.block, (x + k, y), 1)


_DIR_AT = {d: k for k, d in enumerate(_DIRS)}


def _search(grid: _Grid, starts, goals, dst: Node, budget, avoid=()):
    """The cheapest path from a start port to a goal port: A* over (cell,
    heading), a step costing one, a turn `_BEND`, a crossing `_CROSS`, a cell
    beside a box `_NEAR`."""
    import heapq

    W, n = grid.w, grid.w * grid.h
    block, line, near = grid.block, grid.line, grid.near
    offs = (1, -1, W, -W)  # the order of `_DIRS`
    back_of = (1, 0, 3, 2)
    crossable = (U | D, U | D, L | R, L | R)
    gx0, gy0 = dst.x - 1 - grid.x0, dst.y - 1 - grid.y0
    gx1, gy1 = dst.x + dst.w - grid.x0, dst.y + dst.h - grid.y0
    goal: dict[int, tuple[int, int]] = {}
    for cell, (into, cost) in goals.items():
        i = grid.index(cell)
        if i >= 0:
            goal[i] = (_DIR_AT[into], cost)
    shun = {grid.index(c) for c in avoid}
    inf = 1 << 30
    best: dict[int, int] = {}
    parent: dict[int, int] = {}
    heap: list = []
    for cell, step, cost in starts:
        i = grid.index(cell)
        if i < 0 or block[i]:
            continue
        s = i * 4 + _DIR_AT[step]
        if cost < best.get(s, inf):
            best[s] = cost
            parent[s] = -1
            heapq.heappush(heap, (cost, cost, s))
    pop, push = heapq.heappop, heapq.heappush
    while heap:
        if budget[0] <= 0:
            return None
        budget[0] -= 1
        _, cost, s = pop(heap)
        if cost > best[s]:
            continue
        i, d = s >> 2, s & 3
        if i in goal:
            path = []
            while s >= 0:
                path.append(grid.cell(s >> 2))
                s = parent[s]
            return path[::-1]
        x = i % W
        on = line[i]
        for nd in range(4):
            if nd == back_of[d] or (on and nd != d):
                continue
            if (nd == 0 and x == W - 1) or (nd == 1 and x == 0):
                continue
            j = i + offs[nd]
            if j < 0 or j >= n or block[j]:
                continue
            step_cost = 1 if nd == d else 1 + _BEND
            lb = line[j]
            at_goal = goal.get(j)
            if lb:
                if at_goal is not None or lb != crossable[nd]:
                    continue
                step_cost += _CROSS
            if near[j]:
                step_cost += _NEAR
            if j in shun:
                step_cost += _BEND
            if at_goal is not None:
                # An arrowhead may end a bend, `▼──┐`, which
                # costs less than the jog a straight approach
                # needs in a corridor along the box
                step_cost += at_goal[1] + (0 if at_goal[0] == nd else _BEND)
            t = j * 4 + nd
            c = cost + step_cost
            if c < best.get(t, inf):
                best[t] = c
                parent[t] = s
                jy, jx = divmod(j, W)
                hx = gx0 - jx if jx < gx0 else (jx - gx1 if jx > gx1 else 0)
                hy = gy0 - jy if jy < gy0 else (jy - gy1 if jy > gy1 else 0)
                push(heap, (c + hx + hy, c, t))
    return None


def _draw_path(canvas, e: Edge, src: Node, dst: Node, path) -> dict:
    """The path in a mask of its own, touching its source's border (or an
    arrowhead pointing into it, for `<-->`), its arrowhead on its last cell
    pointing into the target (or touching its border, for `---`)."""
    mask: dict[tuple[int, int], int] = {}
    canvas.back.append(mask)

    def toward(cell, node):
        x, y = cell
        if x < node.x:
            return (1, 0)
        if x >= node.x + node.w:
            return (-1, 0)
        return (0, 1) if y < node.y else (0, -1)

    first, last = path[0], path[-1]
    din = toward(last, dst)
    dout = toward(first, src)
    pts = list(path)
    if e.tail:
        canvas.over[first] = (_ARROW[dout], "line")
    else:
        pts.insert(0, (first[0] + dout[0], first[1] + dout[1]))
    if e.head:
        canvas.over[last] = (_ARROW[din], "line")
    else:
        pts.append((last[0] + din[0], last[1] + din[1]))
    canvas.line(pts, mask)
    return mask


def _runs(path):
    """The path's straight runs, longest first: (cells, horizontal)."""
    runs, cur = [], [path[0]]
    for a, b in zip(path, path[1:], strict=False):
        if len(cur) >= 2:
            p, q = cur[-2], cur[-1]
            if (q[0] - p[0], q[1] - p[1]) != (b[0] - a[0], b[1] - a[1]):
                runs.append(cur)
                cur = [cur[-1]]
        cur.append(b)
    runs.append(cur)
    return sorted(
        ((r, r[0][1] == r[-1][1]) for r in runs if len(r) > 1),
        key=lambda rh: -len(rh[0]),
    )


def _label_spot(canvas, label, path, walls, bits, window):
    """Where a way back's label goes, or None for no room: written on the line
    itself where a straight run has room for it else beside a run, never where
    a box, a line or another label is."""
    if not label:
        return ""
    n = cell_len(label)
    wx0, wy0, wx1, wy1 = window
    ends = {path[0], path[-1]}
    cells = set(path)

    def room(x, y) -> bool:
        """`n` cells at (x, y) and two clear either side, but for the label's
        own line one space away: nearer its line than any other."""
        if not (wx0 <= x and x + n - 1 <= wx1 and wy0 <= y <= wy1):
            return False
        for c in range(x - 2, x + n + 2):
            if (c, y) in cells and c in (x - 2, x + n + 1):
                continue
            if (
                (c, y) in walls
                or (c, y) in bits
                or (c, y) in canvas.over
                or (c, y) in cells
            ):
                return False
        return True

    runs = _runs(path)
    for run, flat in runs:
        if not flat or len(run) < n + 4:
            continue
        xs = sorted(c[0] for c in run)
        y = run[0][1]
        lo, hi = xs[0] + 1, xs[-1] - n - 2
        mid = (lo + hi) // 2
        for x in sorted(range(lo, hi + 1), key=lambda x: abs(x - mid)):
            span = [(c, y) for c in range(x, x + n + 2)]
            if any(c in ends or c in canvas.over or c in bits for c in span):
                continue
            return ("on", x, y)
    for run, flat in runs:
        mid = len(run) // 2
        for i in sorted(range(len(run)), key=lambda i: abs(i - mid)):
            x, y = run[i]
            spots = (
                [(x - n // 2, y - 1), (x - n // 2, y + 1)]
                if flat
                else [(x + 2, y), (x - 1 - n, y)]
            )
            for sx, sy in spots:
                if room(sx, sy):
                    return ("beside", sx, sy)
    return None


def _put_label(canvas, label: str, spot) -> None:
    kind, x, y = spot
    if kind == "on":
        n = cell_len(label)
        canvas.put(x, y, " ", "label")
        canvas.put(x + 1, y, label, "label")
        canvas.put(x + n + 1, y, " ", "label")
    else:
        canvas.put(x, y, label, "label")


def _merged(canvas: _Canvas) -> dict[tuple[int, int], int]:
    """Every line's bits, a way back laid over what was drawn before it."""
    merged = dict(canvas.mask)
    for m in canvas.back:
        for cell, bits in m.items():
            have = merged.get(cell, 0)
            if not _crossing(have, bits):
                merged[cell] = have | bits
    return merged


def _crossing(a: int, b: int) -> bool:
    return {a, b} == {U | D, L | R}


def _bounds(canvas: _Canvas) -> tuple[int, int, int, int]:
    keys = list(canvas.mask) + list(canvas.over)
    for m in canvas.back:
        keys += list(m)
    xs = [x for x, _ in keys]
    ys = [y for _, y in keys]
    return min(xs), min(ys), max(xs), max(ys)


def _finish(g, canvas: _Canvas, max_width: int) -> Drawing:
    x0, y0, x1, y1 = _bounds(canvas)
    w, h = x1 - x0 + 1, y1 - y0 + 1
    if w > max_width:
        raise _TooWide(f"too wide for {max_width} columns")
    cells = [[(" ", None)] * w for _ in range(h)]
    for (x, y), bits in _merged(canvas).items():
        cells[y - y0][x - x0] = (_GLYPH.get(bits, "┼"), "line")
    for (x, y), (ch, role) in canvas.over.items():
        cells[y - y0][x - x0] = (ch, role)
    # A wide glyph's second cell holds "" so each row's cells still add up
    # to `w` columns when joined.
    return Drawing(cells)
