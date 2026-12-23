"""Esc Esc and bare `/rewind`: the prompts you sent, newest first, to rewind
to.
"""

from __future__ import annotations

from yvsai.ui import render

TITLE = "Rewind"

# Why the files cannot go back, on both rows that would put them back.
COMPACTED = (
    "not after a compaction: the snapshots are numbered by the prompts as "
    "they were before it"
)


def _files(n: int | None) -> str:
    """`3 files`, `no files`, or "" where files cannot be put back."""
    if n is None:
        return ""
    if not n:
        return "no files"
    return f"{n} file" if n == 1 else f"{n} files"


def _flat(text) -> str:
    return " ".join(str(text or "").split())


def _page(row: dict, files_ok: bool):
    """The page behind one prompt: when, what was written since, the prompt,
    and the three acts."""
    from yvsai.ui import dialog as D

    n = int(row["n"])
    files = _files(row.get("files"))
    if not files_ok:
        written = "not tracked after a compaction"
    elif files == "no files":
        written = "none written since"
    else:
        written = f"{files} written since"
    off = "" if files_ok else COMPACTED
    rows = [
        D.Row(
            "msg",
            "The conversation",
            D.ACTION,
            help="Drops every message after this one and puts the prompt "
            "back in the composer; files stay as they are.",
            tail="files stay as they are",
            line=lambda _v: f"/rewind {n} msg",
            closes=True,
            live=False,
        ),
        D.Row(
            "both",
            "The conversation and the files",
            D.ACTION,
            help="Drops every message after this one and puts back the "
            "files the file tools wrote since; what bash changed stays.",
            tail="files put back too",
            line=lambda _v: f"/rewind {n} both",
            off=off,
            closes=True,
            live=False,
        ),
        D.Row(
            "code",
            "The files alone",
            D.ACTION,
            help="Puts back the files the file tools wrote since this "
            "prompt and keeps the conversation as it is.",
            tail="the conversation stays",
            line=lambda _v: f"/rewind {n} code",
            off=off,
            closes=True,
            live=False,
        ),
        D.back_row(),
    ]
    facts = [("Sent", str(row.get("when") or "")), ("Files", written)]
    return D.Page(
        D.DETAIL,
        f"to message {n}",
        facts=[(k, v) for k, v in facts if v],
        text=str(row.get("text") or ""),
        tabs=[("", rows)],
    )


def spec(rows: list[dict]):
    """The dialog over `rows` (oldest first, as `rewind_rows` gives them):
    newest first, each a prompt with its time and files."""
    from yvsai.ui import dialog as D

    newest = list(reversed(rows))
    files_ok = all(r.get("files") is not None for r in newest)
    items = []
    for r in newest:
        bits = (str(r.get("when") or ""), _files(r.get("files")))
        items.append(
            D.Row(
                str(r["n"]),
                _flat(r.get("text")) or f"message {r['n']}",
                D.PICK,
                help="Enter shows what going back to this prompt puts "
                "back; nothing goes back until you choose.",
                tail=" · ".join(b for b in bits if b),
                page=lambda r=r: _page(r, files_ok),
            )
        )
    count = f"{len(newest)} prompt" + ("" if len(newest) == 1 else "s")
    return D.Spec(
        TITLE,
        [("", items)],
        subtitle=count if files_ok else f"{count} · conversation only",
        placeholder="Search prompts…",
        about="Files are counted from the snapshots the file tools keep; "
        "what bash changed is not tracked.",
    )


def open(screen) -> bool:
    """Open the dialog; False, with a line saying so, when there is nothing to
    go back to, and False where there is no dialog to open."""
    rows = list(screen.rewind_rows() if screen.rewind_rows else [])
    if not rows:
        render.info("nothing to rewind to yet", screen.theme)
        screen.invalidate()
        return False
    dlg = getattr(screen, "dialog", None)
    if dlg is None:
        return False
    dlg.open(spec(rows))
    return True
