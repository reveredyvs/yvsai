"""The security review's types, and the per-project store of what it found."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from yvsai import paths

# How many unreadable reviews set a hunk aside: the dreamer's count for a range
# it cannot read, for its reason
STRIKES = 3

# The longest a review's text fields may be. A line past any of them is dropped
# by the review's parser, not cut: a cut finding reads as whole.
CAPS = {"title": 120, "why": 600, "fix": 400}

SEVERITIES = ("high", "medium", "low")
STATUSES = ("open", "fixed", "dismissed")
CLOSERS = ("model", "person", "program")

_FIX_SAID = "its code changed and a review of the file no longer raises it"
_GONE_SAID = "the value is no longer in the file"
_PINNED_SAID = "its manifest no longer declares that requirement"
_CLEARED_SAID = "the vulnerability check no longer finds it in its manifest"
_GONE_SAID = "its manifest is gone"


@dataclass(frozen=True)
class Hunk:
    """One hunk of a diff, as a review reads it."""

    path: str
    start: int
    lines: int
    text: str
    added: tuple[str, ...]

    @property
    def key(self) -> str:
        """The hunk's name in the record: its path and its text, hashed, so a
        hunk is reviewed again exactly when it changes."""
        raw = (self.path + "\0" + self.text).encode("utf-8", "surrogatepass")
        return hashlib.sha256(raw).hexdigest()[:24]


@dataclass
class Finding:
    """What a review, or a check that needs no model, raised.

    `source` says whose it is. `review` is a model's reading of the diff; the
    rest are this program's own observations: `git` a setting written under
    .git, `secret` a value of a secret's shape, `dependency` a requirement with
    no pinned version and `vuln` a version a vulnerability database lists.

    `fingerprint` is a keyed hash of a secret's value, so it can be told gone
    from the file without the value being kept. `wakes` is False for a finding
    that is listed and never wakes the model."""

    id: str
    severity: str
    file: str
    line: int
    title: str
    why: str
    fix: str
    source: str
    status: str = "open"
    closed_by: str = ""
    reason: str = ""
    found_at: float = 0.0
    session: int | None = None
    hunk: str = ""
    fingerprint: str = ""
    wakes: bool = True
    tree: str = ""
    # A dependency's or a vulnerability's own key, which the line is not.
    # "" before the fields.
    package: str = ""
    version: str = ""
    advisory: str = ""
    rule: str = ""


# The words `Finding.rule` may be, all this program's own.
RULES = frozenset(
    {
        "key",
        "password",
        "pin",
        "named",
        "account",
        "iban",
        "card",
        "hex",
        "base64",
        "unpinned",
        "vuln",
        "hook",
        "setting",
        "remote",
        "helper",
    }
)
# And `Finding.source`, for the same reader.
SOURCES = frozenset({"review", "git", "secret", "dependency", "vuln"})


@dataclass
class Owed:
    key: str
    path: str
    start_tree: str
    end_tree: str


_ID = re.compile(r"[Ss]?(\d+)")
# The ids a file that does not parse still names, and its count.
_ID_IN_TEXT = re.compile(r'"id"\s*:\s*"[Ss](\d+)"')
_ISSUED_IN_TEXT = re.compile(r'"issued"\s*:\s*(\d+)')
_STR_FIELDS = ("id", "file", "title", "why", "fix", "source")


def _norm_id(fid: str) -> str:
    s = str(fid or "").strip()
    m = _ID.fullmatch(s)
    return f"S{int(m.group(1))}" if m else s


def _id_number(fid: Any) -> int:
    m = _ID.fullmatch(fid) if isinstance(fid, str) else None
    return int(m.group(1)) if m and fid[:1] in "Ss" else 0


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _finding_from(raw: Any) -> Finding | None:
    """A finding off the file, or None for an entry that is not one."""
    if not isinstance(raw, dict):
        return None
    if not all(isinstance(raw.get(k), str) for k in _STR_FIELDS):
        return None
    if not _is_int(raw.get("line")):
        return None
    if raw.get("severity") not in SEVERITIES:
        return None
    status = raw.get("status", "open")
    if status not in STATUSES:
        return None
    found_at = raw.get("found_at", 0.0)
    session = raw.get("session")
    wakes = raw.get("wakes", True)
    optional = (
        raw.get(k, "")
        for k in (
            "closed_by",
            "reason",
            "hunk",
            "tree",
            "package",
            "version",
            "advisory",
            "rule",
        )
    )
    if not all(isinstance(v, str) for v in optional):
        return None
    if not isinstance(raw.get("fingerprint", ""), str):
        return None
    if not (_is_int(found_at) or isinstance(found_at, float)):
        return None
    if session is not None and not _is_int(session):
        return None
    if not isinstance(wakes, bool):
        return None
    return Finding(
        id=raw["id"],
        severity=raw["severity"],
        file=raw["file"],
        line=raw["line"],
        title=raw["title"],
        why=raw["why"],
        fix=raw["fix"],
        source=raw["source"],
        status=status,
        closed_by=raw.get("closed_by", ""),
        reason=raw.get("reason", ""),
        found_at=float(found_at),
        session=session,
        hunk=raw.get("hunk", ""),
        fingerprint=raw.get("fingerprint", ""),
        wakes=wakes,
        tree=raw.get("tree", ""),
        package=raw.get("package", ""),
        version=raw.get("version", ""),
        advisory=raw.get("advisory", ""),
        rule=raw.get("rule", ""),
    )


def _strs(v: Any) -> tuple[set[str], bool]:
    if not isinstance(v, list):
        return set(), False
    good = {s for s in v if isinstance(s, str)}
    return good, len(good) == len(v)


# One lock per folder for the threads of this process; the flock beside it is
# for every other process.
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_LOCK = threading.Lock()


def _thread_lock(folder: Path) -> threading.Lock:
    with _LOCKS_LOCK:
        return _LOCKS.setdefault(str(folder), threading.Lock())


def _same(f: Finding) -> tuple:
    """What makes two findings one, for `Store.add`."""
    if f.source == "vuln" and f.advisory:
        return (f.source, f.file, f.package, f.advisory)
    if f.source == "secret":
        return (f.source, f.file, f.line, f.fingerprint)
    return (f.source, f.file, f.line, f.title)


class Store:
    """One project's findings and its review record."""

    def __init__(self, scope: str):
        self.scope = scope
        self.dir = paths.security_dir(scope)

    # -- the files ---------------------------------------------------------

    def _load(self, name: str) -> tuple[Any, bool]:
        """The file's JSON and whether it read cleanly."""
        try:
            text = (self.dir / name).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None, True
        except (OSError, UnicodeDecodeError):
            return None, False
        try:
            return json.loads(text), True
        except ValueError:
            return None, False

    def _save(self, name: str, data: Any, clean: bool) -> None:
        """Through a temp file and a rename, so a reader never sees half a
        file."""
        dest = self.dir / name
        if not clean and dest.exists():
            stamp = time.strftime("%Y%m%d-%H%M%S")
            with contextlib.suppress(OSError):
                dest.rename(
                    dest.with_name(f"{name}.unreadable-{stamp}-{os.getpid()}")
                )
        # The pid and the thread in the name, as the cron store has
        # them
        tmp = dest.with_name(
            f".{name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            tmp.write_text(
                json.dumps(data, indent=1, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

    def _ensure_dir(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if self.dir.stat().st_mode & 0o777 != 0o700:
            os.chmod(self.dir, 0o700)

    @contextlib.contextmanager
    def _locked(self):
        self._ensure_dir()
        with _thread_lock(self.dir):
            with open(self.dir / ".lock", "a") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    # -- findings ----------------------------------------------------------

    def _ids_in_text(self) -> int:
        """The highest id a file that does not parse still names."""
        try:
            text = (self.dir / "findings.json").read_text(errors="replace")
        except OSError:
            return 0
        found = [int(n) for n in _ID_IN_TEXT.findall(text)]
        found += [int(n) for n in _ISSUED_IN_TEXT.findall(text)]
        return max(found, default=0)

    def _read_findings(self) -> tuple[list[Finding], int, bool]:
        """The findings, the highest id ever issued, and whether the file read
        cleanly."""
        data, clean = self._load("findings.json")
        if data is None:
            return [], 0 if clean else self._ids_in_text(), clean
        if not isinstance(data, dict):
            return [], self._ids_in_text(), False
        issued = data.get("issued", 0)
        top = issued if _is_int(issued) and issued > 0 else 0
        rows = data.get("findings")
        if not isinstance(rows, list):
            return [], max(top, self._ids_in_text()), False
        out: list[Finding] = []
        for raw in rows:
            if isinstance(raw, dict):
                top = max(top, _id_number(raw.get("id")))
            f = _finding_from(raw)
            if f is None:
                clean = False
                continue
            out.append(f)
        return out, top, clean

    def _write_findings(
        self, found: list[Finding], top: int, clean: bool
    ) -> None:
        self._save(
            "findings.json",
            {"issued": top, "findings": [asdict(f) for f in found]},
            clean,
        )

    def findings(self) -> list[Finding]:
        return self._read_findings()[0]

    def add(self, new: list[Finding]) -> list[Finding]:
        """Name and keep what a review raised; return what was added."""
        if not new:
            return []
        with self._locked():
            found, top, clean = self._read_findings()
            seen = {_same(f) for f in found if f.status == "open"}
            now = time.time()
            added: list[Finding] = []
            for f in new:
                tup = _same(f)
                if tup in seen:
                    continue
                top += 1
                f.id = f"S{top}"
                if not f.found_at:
                    f.found_at = now
                if f.status == "open":
                    seen.add(tup)
                found.append(f)
                added.append(f)
            if added:
                self._write_findings(found, top, clean)
            return added

    def dismiss(self, fid: str, reason: str, by: str) -> Finding:
        """Close a finding on somebody's word, with their reason."""
        if by not in CLOSERS:
            raise ValueError(
                f"{by!r} cannot close a finding; it is closed by "
                f"{', '.join(CLOSERS)}"
            )
        fid = _norm_id(fid)
        with self._locked():
            found, top, clean = self._read_findings()
            f = next((x for x in found if x.id == fid), None)
            if f is None:
                raise ValueError(f"there is no finding {fid} in this project")
            if f.status != "open":
                raise ValueError(
                    f"{fid} is already {f.status}"
                    + (f" by the {f.closed_by}" if f.closed_by else "")
                    + "; /security reopen puts it back"
                )
            why = str(reason or "").strip()
            if not why:
                raise ValueError(
                    f"{fid} needs a reason to be dismissed: say why it does "
                    f"not apply to this code"
                )
            f.status, f.closed_by, f.reason = "dismissed", by, why
            self._write_findings(found, top, clean)
            return f

    def reopen(self, fid: str) -> Finding:
        fid = _norm_id(fid)
        with self._locked():
            found, top, clean = self._read_findings()
            f = next((x for x in found if x.id == fid), None)
            if f is None:
                raise ValueError(f"there is no finding {fid} in this project")
            if f.status == "open":
                raise ValueError(f"{fid} is already open")
            f.status, f.closed_by, f.reason = "open", "", ""
            self._write_findings(found, top, clean)
            return f

    def _settle(self, closes) -> list[Finding]:
        with self._locked():
            found, top, clean = self._read_findings()
            done: list[Finding] = []
            for f in found:
                said = closes(f) if f.status == "open" else None
                if said:
                    f.status, f.closed_by, f.reason = "fixed", "program", said
                    done.append(f)
            if done:
                self._write_findings(found, top, clean)
            return done

    def settle_review(self, ids: set[str]) -> list[Finding]:
        """Close as fixed, on the program's word, the review's own open
        findings named in `ids`, and nothing else."""
        want = {_norm_id(i) for i in ids}
        if not want:
            return []

        def closes(f: Finding) -> str | None:
            return _FIX_SAID if f.source == "review" and f.id in want else None

        return self._settle(closes)

    def settle_deps(
        self, file: str, unpinned: set[tuple[str, str]]
    ) -> list[Finding]:
        """Close the dependency findings on `file` that its manifest, read
        whole just now (`checks.read_whole`), no longer bears out."""

        def closes(f: Finding) -> str | None:
            if f.source != "dependency" or f.file != file or not f.package:
                return None
            if (f.package, f.version) in unpinned:
                return None
            return _PINNED_SAID

        return self._settle(closes)

    def settle_vulns(
        self,
        file: str,
        declared: set[str],
        looked: set[str],
        held: set[tuple[str, str]],
        *,
        gone: bool = False,
    ) -> list[Finding]:
        """Close the vulnerability findings on `file` that a finished check of
        it (`checks.VulnReport`) no longer bears out, or every one where the
        file is `gone`."""

        def closes(f: Finding) -> str | None:
            if f.source != "vuln" or f.file != file:
                return None
            if not (f.package and f.advisory):
                return None
            if gone:
                return _GONE_SAID
            if (f.package, f.advisory) in held:
                return None
            if f.package in declared and f.package not in looked:
                return None
            return _CLEARED_SAID

        return self._settle(closes)

    def settle_secrets(self, file: str, present: set[str]) -> list[Finding]:
        """Close the secret findings on `file` whose value is gone from it,
        told by fingerprint, since the value itself is never kept."""

        def closes(f: Finding) -> str | None:
            if (
                f.source == "secret"
                and f.file == file
                and f.fingerprint not in present
            ):
                return _GONE_SAID
            return None

        return self._settle(closes)

    # -- what has been read ------------------------------------------------

    def _read_record(self) -> tuple[set[str], dict[str, int], set[str], bool]:
        data, clean = self._load("reviewed.json")
        if data is None:
            return set(), {}, set(), clean
        if not isinstance(data, dict):
            return set(), {}, set(), False
        keys, ok_k = _strs(data.get("keys", []))
        aside, ok_a = _strs(data.get("aside", []))
        raw = data.get("strikes", {})
        strikes: dict[str, int] = {}
        ok_s = isinstance(raw, dict)
        for k, n in raw.items() if ok_s else ():
            if isinstance(k, str) and _is_int(n) and n > 0:
                strikes[k] = n
            else:
                ok_s = False
        return keys, strikes, aside, clean and ok_k and ok_a and ok_s

    def _write_record(self, keys, strikes, aside, clean) -> None:
        self._save(
            "reviewed.json",
            {
                "keys": sorted(keys),
                "strikes": dict(sorted(strikes.items())),
                "aside": sorted(aside),
            },
            clean,
        )

    def reviewed(self, key: str) -> bool:
        """Whether a readable review has covered this hunk."""
        return key in self._read_record()[0]

    def aside(self) -> set[str]:
        """The hunks set aside after `STRIKES` failed reviews."""
        return self._read_record()[2]

    def mark_reviewed(self, keys: set[str]) -> None:
        """A readable review covered these: they are reviewed, their strikes
        are cleared, they are no longer set aside and they are owed no longer.
        """
        if not keys:
            return
        with self._locked():
            done, strikes, aside, clean = self._read_record()
            done |= set(keys)
            for k in keys:
                strikes.pop(k, None)
            aside -= set(keys)
            self._write_record(done, strikes, aside, clean)
            self._drop_owed(set(keys))

    def strike(self, keys: set[str]) -> set[str]:
        """Count a failed review against each hunk; return every one now at or
        past `STRIKES`, which is set aside."""
        if not keys:
            return set()
        with self._locked():
            done, strikes, aside, clean = self._read_record()
            out: set[str] = set()
            for k in keys:
                if k in done:
                    continue
                strikes[k] = strikes.get(k, 0) + 1
                if strikes[k] >= STRIKES:
                    aside.add(k)
                    out.add(k)
            self._write_record(done, strikes, aside, clean)
            return out

    def unaside(self, keys: set[str]) -> None:
        """Put hunks back to be reviewed automatically, with their strikes
        cleared, so each has `STRIKES` fresh tries rather than one."""
        if not keys:
            return
        with self._locked():
            done, strikes, aside, clean = self._read_record()
            aside -= set(keys)
            for k in keys:
                strikes.pop(k, None)
            self._write_record(done, strikes, aside, clean)

    # -- what is still owed ------------------------------------------------

    def _read_owed(self) -> tuple[list[Owed], bool]:
        data, clean = self._load("owed.json")
        if data is None:
            return [], clean
        rows = data.get("owed") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return [], False
        out: list[Owed] = []
        fields = ("key", "path", "start_tree", "end_tree")
        for raw in rows:
            if isinstance(raw, dict) and all(
                isinstance(raw.get(k), str) for k in fields
            ):
                out.append(Owed(*(raw[k] for k in fields)))
            else:
                clean = False
        return out, clean

    def owed(self) -> list[Owed]:
        rows, _ = self._read_owed()
        done, _, aside, _ = self._read_record()
        return [o for o in rows if o.key not in done and o.key not in aside]

    def owed_rows(self) -> list[Owed]:
        """Every hunk owed a review that none has covered, set-aside ones
        included: what a review of the whole file may pay (`review.run`)."""
        rows, _ = self._read_owed()
        done, _, _, _ = self._read_record()
        return [o for o in rows if o.key not in done]

    def owe(self, items: list[Owed]) -> None:
        """Keep hunks a review could not read."""
        if not items:
            return
        with self._locked():
            rows, clean = self._read_owed()
            done, _, aside, _ = self._read_record()
            have = {o.key for o in rows}
            for o in items:
                if o.key in have or o.key in done or o.key in aside:
                    continue
                have.add(o.key)
                rows.append(o)
            self._save("owed.json", {"owed": [asdict(o) for o in rows]}, clean)

    def _drop_owed(self, keys: set[str]) -> None:
        """Take these off the owed list; the caller holds the lock."""
        rows, clean = self._read_owed()
        kept = [o for o in rows if o.key not in keys]
        if len(kept) != len(rows) or not clean:
            self._save("owed.json", {"owed": [asdict(o) for o in kept]}, clean)

    def paid(self, keys: set[str]) -> None:
        """`mark_reviewed` already does this for what a review covered; kept
        for a caller that pays some other way."""
        if not keys:
            return
        with self._locked():
            self._drop_owed(set(keys))

    # -- the cards' answers ------------------------------------------------

    def _read_consent(self) -> tuple[dict[str, str], bool]:
        data, clean = self._load("consent.json")
        if data is None:
            return {}, clean
        if not isinstance(data, dict):
            return {}, False
        good = {k: v for k, v in data.items() if isinstance(v, str)}
        return good, clean and len(good) == len(data)

    def consent(self, name: str) -> str | None:
        """What the user answered on the card called `name`, or None where
        nobody has."""
        return self._read_consent()[0].get(name)

    def set_consent(self, name: str, value: str) -> None:
        """Keep the user's answer to a card, for this project."""
        with self._locked():
            answers, clean = self._read_consent()
            answers[name] = str(value)
            self._save("consent.json", answers, clean)
