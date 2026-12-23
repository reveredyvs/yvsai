"""A plugin workflow's `meta`, read without running a line of it."""

from __future__ import annotations

import re

# The most of a script read for its meta.
META_CHARS = 64_000
# Nesting past this is refused for the same reason (a recursion bomb).
_DEPTH = 32

_HEAD = re.compile(r"export\s+const\s+meta\s*=\s*")
_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_NUMBER = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}


class _NotLiteral(Exception):
    pass


class _Reader:
    def __init__(self, text: str):
        self.s = text
        self.i = 0

    def blank(self) -> None:
        """Whitespace and both kinds of comment."""
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c in " \t\r\n﻿":
                self.i += 1
            elif s.startswith("//", self.i):
                end = s.find("\n", self.i)
                self.i = len(s) if end < 0 else end + 1
            elif s.startswith("/*", self.i):
                end = s.find("*/", self.i + 2)
                if end < 0:
                    raise _NotLiteral
                self.i = end + 2
            else:
                return

    def peek(self) -> str:
        self.blank()
        return self.s[self.i] if self.i < len(self.s) else ""

    def take(self, ch: str) -> None:
        if self.peek() != ch:
            raise _NotLiteral
        self.i += 1

    def value(self, depth: int = 0):
        if depth > _DEPTH:
            raise _NotLiteral
        c = self.peek()
        if c == "{":
            return self.obj(depth)
        if c == "[":
            return self.arr(depth)
        if c in "'\"`":
            return self.string()
        m = _NUMBER.match(self.s, self.i)
        if m:
            self.i = m.end()
            text = m.group()
            return float(text) if any(x in text for x in ".eE") else int(text)
        m = _IDENT.match(self.s, self.i)
        if m and m.group() in ("true", "false", "null"):
            self.i = m.end()
            return {"true": True, "false": False, "null": None}[m.group()]
        raise _NotLiteral

    def obj(self, depth: int) -> dict:
        self.take("{")
        out: dict = {}
        while True:
            c = self.peek()
            if c == "}":
                self.i += 1
                return out
            if c in "'\"`":
                key = self.string()
            else:
                m = _IDENT.match(self.s, self.i) or _NUMBER.match(
                    self.s, self.i
                )
                if not m:
                    raise _NotLiteral  # a spread, a computed key
                key = m.group()
                self.i = m.end()
            self.take(":")
            out[key] = self.value(depth + 1)
            if self.peek() == ",":
                self.i += 1
            elif self.peek() != "}":
                raise _NotLiteral

    def arr(self, depth: int) -> list:
        self.take("[")
        out: list = []
        while True:
            if self.peek() == "]":
                self.i += 1
                return out
            out.append(self.value(depth + 1))
            if self.peek() == ",":
                self.i += 1
            elif self.peek() != "]":
                raise _NotLiteral

    def string(self) -> str:
        q = self.s[self.i]
        self.i += 1
        out = []
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c == q:
                self.i += 1
                return "".join(out)
            if c == "\\":
                nxt = s[self.i + 1 : self.i + 2]
                if not nxt:
                    raise _NotLiteral
                out.append(_ESCAPES.get(nxt, nxt))
                self.i += 2
                continue
            if q == "`" and s.startswith("${", self.i):
                raise _NotLiteral  # interpolation is a computed value
            if c == "\n" and q != "`":
                raise _NotLiteral
            out.append(c)
            self.i += 1
        raise _NotLiteral


def read_meta(text: str) -> dict | None:
    """The script's `meta` object where its first statement is `export const
    meta = <pure literal>`, else None."""
    try:
        text = str(text)[:META_CHARS]
        if text.startswith("#!"):
            nl = text.find("\n")
            text = "" if nl < 0 else text[nl + 1 :]
        r = _Reader(text)
        r.blank()
        # One prologue is allowed ahead of it: "use strict" means
        # nothing to the meta and is what an editor's template may put
        # first.
        for prologue in ('"use strict"', "'use strict'"):
            if r.s.startswith(prologue, r.i):
                r.i += len(prologue)
                if r.peek() == ";":
                    r.i += 1
                r.blank()
        m = _HEAD.match(r.s, r.i)
        if not m:
            return None
        r.i = m.end()
        got = r.value()
        if not isinstance(got, dict):
            return None
        if r.peek() and r.peek() in ".+-*/%?[(=&|,`":
            return None
        return got
    except (_NotLiteral, RecursionError, ValueError):
        return None
