"""`/voice`: speech to text: on or off, the engine, and its install."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.core import changes
from yvsai.ui import render

_WORD = {
    "uv": "the installer (uv)",
    "environment": "the speech runtime",
    "model": "the model",
}


def _engines():
    from yvsai.core.voice import engines

    return engines


def _current(app) -> tuple[str, str]:
    st = app.settings
    engine = str(st.get("voice_engine", "parakeet") or "parakeet")
    lang = str(st.get("voice_language", "en") or "en")
    return engine, lang


def _heard(name: str) -> str:
    """The languages an engine hears, in words, for its row."""
    e = _engines().get(name)
    if e is None:
        return ""
    langs = ", ".join(e.languages.values())
    if e.per_language:
        return f"one at a time: {langs}"
    return langs


def _set(app, name: str, value, meaning: str = "") -> None:
    from yvsai.store import settings as store

    was = app.settings.get(name)
    if was is None:
        from yvsai.core.params import ALL

        was = ALL[name].default if name in ALL else ""
    app.settings[name] = value
    store.save_settings(app.settings)
    changes.changed(app, name, was, value, meaning=meaning)


def _install(app, engine: str, lang: str) -> bool:
    """Whatever is missing for `engine` in `lang`, after a card with the sizes."""
    t, R = app.t, render
    import yvsai.commands as C
    from yvsai.core import fetching
    from yvsai.core.voice import install

    e = _engines().get(engine)
    try:
        needs = install.missing(engine, lang)
    except install.InstallError as err:
        R.error(str(err), t)
        return False
    if not needs:
        R.info(f"{e.title if e else engine} is already installed", t)
        return True
    total = sum(n.mb for n in needs)
    parts = " · ".join(f"{_WORD.get(n.what, n.what)} {n.mb} MB" for n in needs)
    heard = (
        e.languages.get(lang, lang)
        if e is not None and e.per_language
        else "its languages"
    )
    what = f"install speech recognition: {e.title if e else engine}"
    why = (
        f"downloads about {total:,} MB into ~/.yvsai/voice ({parts}), "
        f"hearing {heard}. It runs on this machine; nothing you say leaves "
        "it. Esc stops the download."
    )
    if e is not None and e.restricted(lang):
        why += f" The {heard} model's licence does not allow commercial use."
    if not C.confirmed(app, what, why):
        return False
    act = getattr(app, "_activity", None)
    word = getattr(act, "label", "")

    def progress(step, done, total_):
        if act is None:
            return
        name = _WORD.get(step, step)
        if total_:
            act.label = (
                f"installing {name} · {done / 1e6:,.0f} of "
                f"{total_ / 1e6:,.0f} MB"
            )
        else:
            act.label = f"installing {name}…"

    try:
        install.install(engine, lang, on_progress=progress)
    except fetching.Stopped:
        R.info("stopped — what was not finished is not installed", t)
        return False
    except install.InstallError as err:
        R.error(f"not installed: {err}", t)
        return False
    except OSError as err:
        R.error(f"not installed: {err}", t)
        return False
    finally:
        if act is not None:
            act.label = word
    R.notice_row(
        "Voice",
        "installed",
        t,
        tail=e.title if e else engine,
        mark="⧫",
    )
    return True


def _why_not() -> str | None:
    from yvsai.core.voice import record

    return record.why_not()


@command(
    "voice",
    "Speech to text: hold space to talk.",
    group="session",
    verbs={
        "on": "hold space to talk, installing what is missing first",
        "off": "space is a space again, and the speech server goes",
        "install": "download whatever the chosen engine still needs",
        "engine": "which engine hears you: parakeet or moonshine",
        "language": "the one language Moonshine listens for",
        "send": "what letting go of space does: edit or send",
        "mic": "the microphone to record from, or default",
        "status": "what is on, installed and chosen",
    },
    dialog=True,
    lists=("status",),
    switch=lambda arg: (
        arg.split()[:1]
        in (["off"], ["engine"], ["language"], ["send"], ["mic"])
    ),
)
def cmd_voice(app, arg: str = "") -> None:
    t, R = app.t, render
    import yvsai.commands as C

    said = (arg or "").strip()
    if not said and C.open_dialog(app, lambda: _voice_spec(app)):
        return
    head = said.split(maxsplit=1)
    verb = head[0].lower() if head else "status"
    rest = head[1].strip() if len(head) > 1 else ""
    engines = _engines()
    engine, lang = _current(app)

    if verb == "on":
        why = _why_not()
        if why:
            R.error(f"voice stays off: {why}", t)
            return
        from yvsai.core.voice import install

        if not install.installed(engine, lang):
            if not _install(app, engine, lang):
                R.info("voice stays off", t)
                return
        _set(app, "voice", True, meaning="hold space to talk")
        return

    if verb == "off":
        _set(app, "voice", False, meaning="space is a space")
        try:
            from yvsai.core.voice import client

            client.release()
        except Exception:  # noqa: BLE001
            pass
        return

    if verb == "install":
        _install(app, engine, lang)
        return

    if verb == "engine":
        name = rest.lower()
        if engines.get(name) is None:
            R.error(f"no engine {rest!r} — " + " | ".join(engines.ENGINES), t)
            return
        _set(app, "voice_engine", name, meaning=_heard(name))
        from yvsai.core.voice import install

        if not install.installed(name, lang):
            R.info("not installed yet: /voice install", t)
        return

    if verb == "language":
        e = engines.get("moonshine")
        code = rest.lower()
        if e is None or code not in e.languages:
            choices = " | ".join(e.languages) if e is not None else ""
            R.error(f"Moonshine has no {rest!r} model — {choices}", t)
            return
        _set(app, "voice_language", code, meaning=e.languages[code])
        if engine == "moonshine":
            from yvsai.core.voice import install

            if not install.installed("moonshine", code):
                R.info("not installed yet: /voice install", t)
        return

    if verb == "send":
        mode = rest.lower()
        if mode not in ("edit", "send"):
            R.error("/voice send edit | send", t)
            return
        _set(
            app,
            "voice_send",
            mode,
            meaning=(
                "letting go sends it"
                if mode == "send"
                else "the words wait in the composer"
            ),
        )
        return

    if verb == "mic":
        name = "" if rest.lower() in ("", "default") else rest
        _set(app, "voice_mic", name, meaning=name or "the system's default")
        return

    _status(app)


def _status(app) -> None:
    t, R = app.t, render
    from yvsai.core.voice import install

    engine, lang = _current(app)
    e = _engines().get(engine)
    on = bool(app.settings.get("voice", False))
    R.info(f"voice: {'on' if on else 'off'}", t)
    R.info(f"  engine: {e.title if e else engine} — {_heard(engine)}", t)
    if e is not None and e.per_language:
        R.info(f"  language: {e.languages.get(lang, lang)}", t)
    try:
        ok = install.installed(engine, lang)
    except Exception:  # noqa: BLE001
        ok = False
    R.info(f"  installed: {'yes' if ok else 'no — /voice install'}", t)
    send = str(app.settings.get("voice_send", "edit") or "edit")
    R.info(f"  letting go: {send}", t)
    mic = str(app.settings.get("voice_mic", "") or "") or "default"
    R.info(f"  microphone: {mic}", t)
    why = _why_not()
    if why:
        R.warn(f"  cannot record here: {why}", t)


def _voice_spec(app):
    from yvsai.core.voice import install, record
    from yvsai.ui import dialog as D

    st = app.settings
    engines = _engines()
    engine, lang = _current(app)
    moon = engines.get("moonshine")
    why = _why_not()
    try:
        ok = install.installed(engine, lang)
        needs = [] if ok else install.missing(engine, lang)
    except Exception:  # noqa: BLE001
        ok, needs = False, []
    mb = sum(n.mb for n in needs)
    mics = record.devices()
    names = {n: d for n, d in mics}

    def show_engine(name) -> str:
        e = engines.get(name)
        title = e.title if e is not None else name
        return f"{title} — {_heard(name)}"

    rows = [
        D.Row(
            "voice",
            "Voice",
            D.TOGGLE,
            help="Hold space to talk: the microphone records while the key "
            "is held, and what was said is written where the cursor is. "
            "On installs what is missing first.",
            tail="hold space to talk",
            get=lambda: bool(st.get("voice", False)),
            default=False,
            line=lambda v: f"/voice {'on' if v else 'off'}",
            off=f"Cannot record here: {why}." if why else "",
            live=False,
        ),
        D.Row(
            "engine",
            "Engine",
            D.CHOICE,
            help=lambda: (
                "Which engine hears you. Parakeet: the most accurate, "
                "and works out the language by itself. Moonshine: "
                "smaller, shows the words while you speak, one language "
                "at a time."
            ),
            tail="which engine hears you",
            get=lambda: _current(app)[0],
            default="parakeet",
            values=list(engines.ENGINES),
            show=show_engine,
            line=lambda v: f"/voice engine {v}",
        ),
        D.Row(
            "language",
            "Language",
            D.CHOICE,
            help="The language Moonshine listens for. It has one model a "
            "language, downloaded by Install.",
            tail="Moonshine's one language",
            get=lambda: _current(app)[1],
            default="en",
            values=list(moon.languages) if moon is not None else ["en"],
            show=lambda v: moon.languages.get(v, v) if moon else v,
            line=lambda v: f"/voice language {v}",
            off=(
                ""
                if engine == "moonshine"
                else "Parakeet works out the language by itself."
            ),
        ),
        D.Row(
            "install",
            "Install",
            D.ACTION,
            help=(
                "Everything the engine needs is here."
                if ok
                else f"Downloads about {mb:,} MB into ~/.yvsai/voice: "
                "whatever is missing, after a card with the sizes."
            ),
            tail="installed" if ok else f"about {mb:,} MB to download",
            line=lambda _v=None: "/voice install",
            closes=True,
            live=False,
        ),
        D.Row(
            "send",
            "After release",
            D.CHOICE,
            help="edit: the words wait in the composer for Enter, so a "
            "misheard word can be fixed. send: they go as your message.",
            tail="what letting go does",
            get=lambda: str(st.get("voice_send", "edit") or "edit"),
            default="edit",
            values=["edit", "send"],
            line=lambda v: f"/voice send {v}",
        ),
        D.Row(
            "mic",
            "Microphone",
            D.CHOICE,
            help="The microphone to record from. Default is the system's "
            "own choice.",
            tail="where the voice comes from",
            get=lambda: str(st.get("voice_mic", "") or "") or "default",
            default="default",
            values=["default", *names],
            show=lambda v: (
                "the system's default" if v == "default" else names.get(v, v)
            ),
            line=lambda v: f"/voice mic {v}",
        ),
    ]
    return D.Spec(
        "Voice",
        [("voice", rows)],
        placeholder="Search voice settings…",
        about="Speech to text on this machine: hold space to talk.",
    )
