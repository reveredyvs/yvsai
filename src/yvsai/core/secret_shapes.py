"""What a secret looks like, read by the dreamer and by the security check."""

from __future__ import annotations

import bisect
import hashlib
import re
from typing import NamedTuple

# What `find` calls a match.
KINDS = (
    "key",
    "password",
    "pin",
    "named",
    "account",
    "iban",
    "card",
    "hex",
    "base64",
)

_REDACTED = "[redacted]"
_PASSWORD = re.compile(r"(?i)\b(pass(?:word|wd|phrase)?|pwd)\s*[:=]\s*(\S+)")
_PASSWORD_SAID = re.compile(
    r"(?i)\b(?:password|passwd|passphrase)(?:\s+is)?\s+"
    r"(\S*[0-9!@#$%^&*]\S*)"
)
# A PIN is digits: "pin: numpy==1.26" is a version pin.
_PIN = re.compile(
    r"(?i)\bpin\b(?:\s*[:=]|\s+is|\s+code)?\s*(\d{4,8})(?![\d\-./:])"
)
# A key after its name.
_KEYED = re.compile(
    r"(?i)(?<![A-Za-z0-9])(api[ _-]?key|token|secret|bearer)\b"
    r"(\s*[:=]\s*|\s+)([A-Za-z0-9_\-./+=]{7,}[A-Za-z0-9_+=])"
)
# What an ordinary word looks like: letters, lower case after the first, under
# sixteen of them. Anything else after a key's name is taken for a key.
_WORD = re.compile(r"[A-Za-z][a-z]{0,14}")
# The number is a group for `find`'s hash; `redact` reads the word alone.
_ACCOUNT = re.compile(
    r"(?i)\b(account|acct|iban|ssn|social security|passport|routing|"
    r"tax id|national id|id(?= *(?:number|no\b|no\.|#|:)))"
    r"(?:\s*(?:number|no\.?|#))?(?:\s*[:#])?\s*"
    r"([A-Za-z0-9-]+)"
)
_ACCOUNT_NUMBER = re.compile(r"[A-Za-z0-9-]*\d[A-Za-z0-9-]{3,}")
# How far back from the end of a run that is not a number a name can start and
# still lead to a value past it
_ACCOUNT_BACK = 24


def _accounts(s: str, sub) -> str:
    """`_ACCOUNT.sub(sub, s)` for the runs that hold a number."""
    out: list[str] = []
    pos = told = 0
    while (m := _ACCOUNT.search(s, pos)) is not None:
        if _ACCOUNT_NUMBER.fullmatch(m.group(2)):
            out.append(s[told : m.start()])
            out.append(sub(m))
            pos = told = m.end()
        else:
            pos = max(m.start(2), m.end() - _ACCOUNT_BACK)
    out.append(s[told:])
    return "".join(out)


_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_CARD = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")
# Long hex is a key: except a git object name (40) or a sha256 (64) that the
# words before it call one
_HEX = re.compile(r"\b[0-9a-fA-F]{32,}\b")
_DIGEST_LENGTHS = (40, 64)
_DIGEST_WORDS = frozenset(
    "commit sha sha1 sha-1 sha256 sha-256 merge-base rev revision hash "
    "digest checksum blob tree object".split()
)
# The words that make a name a secret's, split out of an identifier on `_` and
# `-`.
_SECRET_WORDS = frozenset(
    "token secret apikey password passwd pwd bearer credential "
    "credentials".split()
)
# What a digest is OF, in a name such as MODEL_SHA or BUNDLE_SHA256.
_DIGEST_OF = _DIGEST_WORDS | frozenset(
    "model git file image build release tarball archive asset source src "
    "head base parent content expected actual pinned upstream merge llama "
    "bundle layer manifest package pkg wheel sdist binary bin data lock "
    "pack docker oci".split()
)
_NAME_BEFORE = re.compile(r"(?<![\w-])([A-Za-z][\w-]*)[\s:=\"']{0,4}$")
_PIN_BEFORE = re.compile(r"[\w.-]+/[\w.-]+@$")
# A value after a secret's name the whole name read, segments on both sides of
# the word (the commit's security review, a third time).
_NAMED = re.compile(
    r"(?<![\w-])([A-Za-z][\w-]*)(\s*[:=]\s*[\"']?)(?=[^\s\"',;]{8})"
)
_VALUE = re.compile(r"[^\s\"',;]+")


# Where a name breaks into words: `_`, `-`, and where camel case turns upper.
# Opened with a group, not a bracket.
_WORD_BREAK = re.compile(r"(?:[_-]|(?<=[a-z0-9])(?=[A-Z]))")


def _segments(name: str) -> list[str]:
    """A name's words: split on `_` and `-` and where camel case turns upper,
    so `accessToken` is two words (the commit's security review, a fourth
    time), and each two neighbours joined as well."""
    camel = [p.lower() for p in _WORD_BREAK.split(name) if p]
    return camel + [a + b for a, b in zip(camel, camel[1:], strict=False)]


def _secret_name(name: str) -> bool:
    segs = _segments(name)
    return bool(set(segs) & _SECRET_WORDS) or ("key" in segs and len(segs) > 1)


def _digest_named(text: str, at: int) -> bool:
    """The words just before `at` call what follows a digest."""
    start = max(0, at - 200)
    before = text[start:at]
    if _PIN_BEFORE.search(before):
        return True
    m = _NAME_BEFORE.search(before)
    if m is None or (m.start(1) == 0 and start > 0):
        return False
    name = m.group(1)
    if name.lower() in _DIGEST_WORDS:
        return True
    words = [p.lower() for p in _WORD_BREAK.split(name) if p]
    # Only a name that says what it is: a digest word last, and before it
    # only words that name a thing with a digest
    return words[-1] in _DIGEST_WORDS and all(
        w in _DIGEST_OF for w in words[:-1]
    )


_B64 = re.compile(r"(?<![\w/+])[A-Za-z0-9+/]{40,}={0,2}")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _card(m: re.Match) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    return (
        _REDACTED if 13 <= len(digits) <= 19 and _luhn(digits) else m.group(0)
    )


def _b64(m: re.Match) -> str:
    s = m.group(0)
    mixed = (
        re.search(r"\d", s)
        and re.search(r"[a-z]", s)
        and re.search(r"[A-Z]", s)
    )
    return _REDACTED if mixed else s


def _keyed(m: re.Match) -> str:
    if not m.group(2).strip() and _WORD.fullmatch(m.group(3)):
        return m.group(0)
    return f"{m.group(1)} {_REDACTED}"


def _hex(m: re.Match) -> str:
    v = m.group(0)
    if len(v) in _DIGEST_LENGTHS and _digest_named(m.string, m.start()):
        return v
    return _REDACTED


def _named_all(s: str, note=None) -> str:
    """Every `name: value` whose name is a secret's, its value redacted."""
    out: list[str] = []
    pos = 0
    while (m := _NAMED.search(s, pos)) is not None:
        at = m.end()
        out.append(s[pos:at])
        if _secret_name(m.group(1)):
            end = _VALUE.match(s, at).end()
            if note is not None:
                quoted = m.group(2).endswith(('"', "'"))
                note("named", "named", s[at:end], quoted, m.group(1))
            out.append(_REDACTED)
            pos = end
        else:
            pos = at
    out.append(s[pos:])
    return "".join(out)


def _value_out(m: re.Match) -> str:
    whole = m.group(0)
    return whole[: m.start(1) - m.start(0)] + _REDACTED


class _Hit(NamedTuple):
    kind: str
    shape: str
    value: str
    quoted: bool  # written as a string literal
    name: str


_QUOTES = ('"', "'")
_TRAILING = ",;)]}`"


def _literal(value: str) -> str:
    """The text inside the quotes a value opens with, or a bare value without
    the punctuation after it."""
    q = value[:1]
    if q in _QUOTES:
        end = value.find(q, 1)
        return value[1:end] if end > 0 else value[1:]
    return value.rstrip(_TRAILING)


def _scan(text: str, hits: list | None) -> str:
    """The redaction, step by step, in the order it has always run."""
    from yvsai.core import trace

    def note(kind, shape, value, quoted=False, name=""):
        if hits is not None and value and _REDACTED not in value:
            hits.append(_Hit(kind, shape, value, quoted, name))

    def prefix(m: re.Match) -> str:
        note("key", "prefix", m.group(0))
        return _REDACTED

    def flag(m: re.Match) -> str:
        v = m.group(2)
        note(
            "password", "flag", _literal(v), v.startswith(_QUOTES), m.group(1)
        )
        return m.group(1) + _REDACTED

    def password(m: re.Match) -> str:
        v = m.group(2)
        # A bare "pass" is a password's name in a conversation and, in
        # a file, every "If tests pass:" in a report.
        shape = "pass" if m.group(1).lower() == "pass" else "password"
        note("password", shape, _literal(v), v.startswith(_QUOTES))
        return f"{m.group(1)}: {_REDACTED}"

    def said(m: re.Match) -> str:
        note("password", "said", m.group(1))
        return _value_out(m)

    def pin(m: re.Match) -> str:
        note("pin", "pin", m.group(1))
        return _value_out(m)

    def keyed(m: re.Match) -> str:
        out = _keyed(m)
        if out != m.group(0):
            note("named", "keyed", m.group(3), False, m.group(1))
        return out

    def account(m: re.Match) -> str:
        shape = "id" if m.group(1).lower() == "id" else "account"
        note("account", shape, m.group(2))
        return f"{m.group(1)} {_REDACTED}"

    def iban(m: re.Match) -> str:
        note("iban", "iban", m.group(0))
        return _REDACTED

    words = _Words()

    def taken(kind: str, fn):
        def sub(m: re.Match) -> str:
            out = fn(m)
            if hits is not None and out != m.group(0):
                note(kind, words.shape(kind, m), m.group(0))
            return out

        return sub

    s = str(text or "")
    s = trace._SECRET_VALUE.sub(prefix, s)
    s = trace._SECRET_FLAG.sub(flag, s)
    s = _PASSWORD.sub(password, s)
    s = _PASSWORD_SAID.sub(said, s)
    s = _PIN.sub(pin, s)
    s = _named_all(s, note if hits is not None else None)
    s = _KEYED.sub(keyed, s)
    s = _accounts(s, account)
    s = _IBAN.sub(iban, s)
    s = _CARD.sub(taken("card", _card), s)
    s = _HEX.sub(taken("hex", _hex), s)
    s = _B64.sub(taken("base64", _b64), s)
    return s


def redact(text: str) -> str:
    """Anything shaped like a secret, gone; everything else kept, the sensitive
    topics included."""
    return _scan(text, None)


# How `find` reads a text. `prose` is the dreamer's reading, everything
# `redact` takes.
MODES = ("prose", "code", "file")

# Shapes neither a program nor a file is read for: `{id: 1001}` is a record in
# a fixture
_NOT_IN_FILES = frozenset({"id", "url", "not a card", "pass"})
_NOT_IN_CODE = _NOT_IN_FILES | {"flag"}
# The shapes that read a value after a name, which is an expression in a
# program unless it is quoted.
_VALUE_AFTER_NAME = frozenset({"password", "named", "keyed"})
# A value that names where a secret comes from rather than being one:
# `"${secret:x}"`, `"<your key here>"`, `"{{ secrets.TOKEN }}"`, `%(pw)s`.
_PLACEHOLDER = ("$", "<", "{", "%(")
# A value that is itself a name: in one case with an underscore or a dot in it,
# or an address with nobody's password in it.
_IDENTIFIER = re.compile(
    r"_*[a-z][a-z0-9]*(?:[_.]+[a-z0-9]+)+_*"
    r"|_*[A-Z][A-Z0-9]*(?:[_.]+[A-Z0-9]+)+_*"
    r"|_+[a-z][a-z0-9]*"
)
_ADDRESS = re.compile(r"[a-z][a-z0-9+.-]*://[^@\s]*")
_EXPRESSION = frozenset("()[]{}")
# Shorter than this, a value is a mark or a placeholder (`"✓"`, `""`, `str`),
# not something anybody would steal.
_SHORTEST = 4
# The words that make a name a password's, where a plain word can be the secret
_PASSWORD_WORDS = frozenset({"password", "passwd", "pwd", "passphrase"})
_WORD_END = re.compile(r"[\s\"'`(<]")


_SCHEME = re.compile(r"://")


class _Words:
    """The shape a card, a hex or a base64 run was, for the modes."""

    def __init__(self):
        self._of: str | None = None
        self._starts: list[int] = []
        self._schemes: list[int] = []

    def shape(self, kind: str, m: re.Match) -> str:
        if kind == "card":
            first = re.sub(r"\D", "", m.group(0))[:1]
            return "card" if first in "23456" else "not a card"
        s, at = m.string, m.start()
        if self._of is not s:
            self._of = s
            self._starts = [x.end() for x in _WORD_END.finditer(s)]
            self._schemes = [x.start() for x in _SCHEME.finditer(s)]
        i = bisect.bisect_right(self._starts, at)
        begin = self._starts[i - 1] if i else 0
        j = bisect.bisect_left(self._schemes, begin)
        inside = j < len(self._schemes) and self._schemes[j] + 3 <= at
        return "url" if inside else kind


def _a_value(h: _Hit, *, quoted_only: bool) -> bool:
    """Whether what a name's shape took is a value somebody could steal, rather
    than an expression, a placeholder, a name or a word."""
    if quoted_only and not h.quoted:
        return False
    inner = _literal(h.value)
    if (
        len(inner) < _SHORTEST
        or inner.startswith(_PLACEHOLDER)
        or _IDENTIFIER.fullmatch(inner)
        or _ADDRESS.fullmatch(inner)
    ):
        return False
    if not h.quoted and set(inner) & _EXPRESSION:
        return False
    if h.shape == "named" and not set(_segments(h.name)) & _PASSWORD_WORDS:
        return not _WORD.fullmatch(inner)
    return True


def _a_flag(h: _Hit) -> bool:
    """An inline credential in a file: `-phunter2` glued to its flag,
    `--password=x` or `--token x` with a real value after it, `-u user:pass`.
    """
    inner = _literal(h.value)
    if (
        len(inner) < _SHORTEST
        or inner.startswith(_PLACEHOLDER)
        or inner.startswith("-")
        or not any(c.isalnum() for c in inner)
    ):
        return False
    word = h.name.strip("-= ").lower()
    glued = not h.name.endswith((" ", "="))
    if glued and not (word == "p" and not h.name.startswith("--")):
        # The rest of a longer option's name: `--project-dir`,
        # `--prefix`, `--tokenizer`, `-tokenfile`. Only mysql's
        # `-pSECRET` glues one.
        return False
    if word in ("u", "user"):
        secret = inner.partition(":")[2]
        return bool(secret) and not secret.isdigit()
    if word == "p":
        return glued and any(c.isdigit() for c in inner)
    return True


def _counts(h: _Hit, mode: str) -> bool:
    if mode == "prose":
        return True
    if h.shape in (_NOT_IN_CODE if mode == "code" else _NOT_IN_FILES):
        return False
    if h.shape == "flag":
        return _a_flag(h)
    if h.shape in _VALUE_AFTER_NAME:
        return _a_value(h, quoted_only=mode == "code")
    return True


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def find(
    text: str, *, mode: str = "prose", digest=None
) -> list[tuple[str, str]]:
    """`(kind, fingerprint)` for every secret-shaped value in `text`, line by
    line, in the order `redact` would take them."""
    if mode not in MODES:
        raise ValueError(f"mode is one of {', '.join(MODES)}, not {mode!r}")
    digest = digest or _sha256
    out: list[tuple[str, str]] = []
    for line in str(text or "").splitlines():
        hits: list[_Hit] = []
        _scan(line, hits)
        for h in hits:
            if _counts(h, mode):
                out.append((h.kind, digest(h.value)))
    return out
