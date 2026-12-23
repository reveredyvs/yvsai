"""Opening the pages memory for the running app."""

from __future__ import annotations

from yvsai import paths
from yvsai.store.memory_pages import Memory

PRONOUN = "you"


def open_memory(scope: str | None = None, t=None) -> Memory:
    """Build the Memory facade for the current project."""
    scope = scope or paths.current_scope()
    mem = Memory(
        global_dir=paths.global_memory_dir(),
        project_dir=paths.project_memory_dir(scope),
        index_path=paths.memory_index_file(scope),
        scope=scope,
    )
    clear_pronoun_authors(mem, t)
    fold_global_project(mem, t)
    return mem


def clear_pronoun_authors(mem: Memory, t=None) -> int:
    """Remove `author: you` from every page in both stores."""
    from yvsai.core import trace

    n = 0
    for store in (mem.global_store, mem.project_store):
        if store is None:
            continue
        for slug in store.list():
            page = store.read(slug)
            if page is not None and page.meta.get("author") == PRONOUN:
                store.amend(slug, author=None)
                n += 1
    if n:
        trace.event("memory_authors_cleared", pages=n)
    if n and t is not None:
        from yvsai.ui import render

        render.info(
            f"memory: cleared 'author: you' from {n} page(s) — the word "
            "named nobody; a page now carries the name of the process that "
            "wrote it, or no author at all",
            t,
        )
    return n


def fold_global_project(mem: Memory, t=None, say=None) -> int:
    """Move the old `global` project's pages about the user into the global
    store; say where the rest sit."""
    import shutil

    from yvsai.core import trace
    from yvsai.store.memory_pages import GLOBAL_INJECT
    from yvsai.store.pages import LEGACY_KINDS, PageStore

    old = paths.project_memory_dir("global") / "pages"
    if not old.is_dir():
        return 0
    dest = mem.global_store.pages_dir()
    n = 0
    left: list[str] = []
    for f in sorted(old.glob("*.md")):
        page = PageStore(old.parent).read(f.stem)
        kind = LEGACY_KINDS.get(page.kind, page.kind) if page else ""
        if kind not in GLOBAL_INJECT:
            left.append(f.stem)
            continue
        dest.mkdir(parents=True, exist_ok=True)
        if (dest / f.name).exists():
            continue
        shutil.move(str(f), str(dest / f.name))
        n += 1
    for d in (old, old.parent, old.parent.parent):
        try:
            d.rmdir()
        except OSError:
            break
    if n:
        trace.event("memory_global_folded", pages=n)
    if left:
        trace.event("memory_global_left", pages=len(left), names=left[:8])
    if t is None:
        return n
    from yvsai.ui import render

    say = say or (lambda msg: render.info(msg, t))
    if n:
        say(
            f"memory: moved {n} page(s) about you from the old global "
            "project into the global store — no session has had that "
            "scope since projects went per-directory"
        )
    if left:
        names = ", ".join(left[:4]) + (" …" if len(left) > 4 else "")
        say(
            f"memory: {len(left)} project page(s) of the old global "
            f"project have no project to go to and stay at {old}: "
            f"{names} — move or delete them by hand"
        )
    return n
