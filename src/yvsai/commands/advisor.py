"""`/advisor`: turn the advisor tool on or off, and pick its model."""

from __future__ import annotations

from yvsai.commands import command
from yvsai.core import changes
from yvsai.commands.loop import _provider_models
from yvsai.tools.registry import registry
from yvsai.ui import render
from yvsai.ui.palette import Item


def _models(app) -> list[Item]:
    rows = [
        Item(
            "default",
            label="model · default (the worker's own model)",
            hint="fresh eyes, same weights",
        )
    ]
    for pair in _provider_models(app):
        rows.append(
            Item(
                value=pair,
                label=f"model · {pair}",
                hint="consult this model — a stronger reviewer",
            )
        )
    return rows


@command(
    "advisor",
    "the reviewer the model consults",
    group="tools",
    choices=lambda app: [
        Item("on", hint="let the model call the advisor tool"),
        Item("off", hint="turn it off — remove the tool"),
        Item(
            "model",
            hint="which model the advisor consults",
            choices=_models,
        ),
    ],
    verbs={
        "on": "let the model consult the advisor while it works",
        "off": "stop it consulting the advisor",
        "model": "which model reviews the model's work when it asks",
    },
    view=True,
    live=True,
    dialog=True,
    switch=lambda arg: (
        arg.split()[:1] in (["on"], ["off"])
        or (arg.split()[:1] == ["model"] and len(arg.split()) > 1)
    ),
)
def cmd_advisor(app, arg: str = "") -> None:
    t, R = app.t, render
    from yvsai.store import settings as store
    import yvsai.commands as C

    said = (arg or "").strip()
    if not said and C.open_dialog(app, lambda: _advisor_spec(app)):
        return
    head = said.split(maxsplit=1)
    verb = head[0].lower() if head else ""

    was = bool(app.settings.get("advisor_enabled", False))
    if verb == "on":
        app.settings["advisor_enabled"] = True
        store.save_settings(app.settings)
        # The tool is always registered (HARNESS names it); this only
        # flips whether a call consults.
        from yvsai.tools.advisor import AdvisorTool

        if "advisor" not in registry.tools:
            registry.add_tool(AdvisorTool())
        changes.changed(
            app,
            "advisor",
            was,
            True,
            meaning="the model may consult it (advise / critic)",
        )
        return

    if verb == "off":
        app.settings["advisor_enabled"] = False
        store.save_settings(app.settings)
        # Removed, not left answering "turn me on": the rules leave the
        # prompt with it, so nothing sends the model to a tool it
        # lacks.
        registry.remove_tool("advisor")
        changes.changed(
            app,
            "advisor",
            was,
            False,
            meaning="the tool and its rules leave the prompt",
        )
        return

    if verb == "model":
        rest = head[1].strip() if len(head) > 1 else ""
        _set_model(app, rest)
        return

    if verb:
        R.error(f"unknown: /advisor {verb} — on | off | model <p:m>", t)
        return

    # No verb: status.
    on = bool(app.settings.get("advisor_enabled", False))
    cur = str(app.settings.get("advisor_model", "") or "")
    eff = str(app.settings.get("advisor_effort", "xhigh") or "xhigh")
    R.info(f"advisor: {'on' if on else 'off'}", t)
    shown = cur or "default (same as the worker)"
    R.info(f"  model: {shown}", t)
    R.info(f"  effort: {eff}   (/set advisor_effort <level>)", t)
    R.info("  /advisor on | off | model <provider:model>", t)


def _advisor_spec(app):
    """The switch, the model it consults and how hard it thinks, in words."""
    from yvsai.commands.config import _THINK
    from yvsai.core.params import ALL
    from yvsai.ui import dialog as D

    st = app.settings
    pairs = ["default", *_provider_models(app)]
    on_by_default = bool(ALL["advisor_enabled"].default)
    effort_default = str(ALL["advisor_effort"].default)

    def model() -> str:
        return str(st.get("advisor_model", "") or "") or "default"

    def shown(v) -> str:
        # The empty setting in words: "default" says nothing about
        # whose.
        return "the worker's own" if v == "default" else str(v)

    rows = [
        D.Row(
            "advisor",
            "Advisor",
            D.TOGGLE,
            help="Lets the model ask a reviewer for advice or a critique "
            "while it works. Off takes the tool and its rules out of the "
            "prompt.",
            tail="a reviewer the model consults",
            get=lambda: bool(st.get("advisor_enabled", on_by_default)),
            default=on_by_default,
            line=lambda v: f"/advisor {'on' if v else 'off'}",
        ),
        D.Row(
            "model",
            "Model",
            D.CHOICE,
            help="Which model reviews the work when it is asked. The "
            "worker's own is fresh eyes on the same weights; a stronger "
            "one is a better reviewer.",
            tail="reviews the work",
            get=model,
            default="default",
            values=pairs,
            show=shown,
            line=lambda v: f"/advisor model {v}",
        ),
        D.Row(
            "advisor_effort",
            "Effort",
            D.CHOICE,
            help="How hard the advisor thinks before it answers. A consult "
            "is worth the deliberation.",
            tail="how hard it thinks",
            get=lambda: str(
                st.get("advisor_effort", effort_default) or effort_default
            ),
            default=effort_default,
            values=list(_THINK),
            line=lambda v: f"/set advisor_effort {v}",
            live=False,
            words="advisor_effort thinking",
        ),
    ]
    return D.Spec(
        "Advisor",
        [("advisor", rows)],
        placeholder="Search advisor settings…",
        about="The reviewer the model consults on its own work.",
    )


def model_pair(rest: str, picker: str) -> tuple[str, str]:
    """`(provider:model, "")` for what somebody typed, or `("", why)`."""
    from yvsai.backend import providers as prov
    from yvsai.tools.agent import spawn_target

    name, model, ask = spawn_target(
        rest, prov.providers.current(), prov.providers.items
    )
    if ask:
        from yvsai.core import provenance

        return "", provenance.unharness(ask).strip().strip("[]")
    if not model:
        return "", f"could not resolve a model from {rest!r}"
    if len(model.split()) > 1:
        # No endpoint names a model with a space in it.
        return "", (
            f"{model!r} is not a model name — a model id has no spaces; "
            f"pick one from {picker}"
        )
    return (f"{name}:{model}" if name else model), ""


def say_model_refused(why: str, picker: str, t) -> None:
    """A second model's name refused, as one ✗ row: what was wrong on it, the
    command that lists the choices as its tail, and the whole sentence behind
    it."""
    from yvsai.core import provenance

    why = provenance.unharness(why).strip().strip("[]")
    head, _, rest = why.partition(". ")
    head = head.removeprefix("error: ").rstrip(".")
    render.result_row(
        "Model",
        head,
        t,
        mark="✗",
        tail=picker,
        lines=[why] if rest else [],
    )


def _set_model(app, rest: str) -> None:
    t, R = app.t, render
    from yvsai.store import settings as store

    if not rest:
        cur = str(app.settings.get("advisor_model", "") or "")
        shown = cur or "default (same as the worker)"
        R.info(f"advisor model: {shown}", t)
        R.info("  pick from /advisor model, or give a provider:model", t)
        return
    was = str(app.settings.get("advisor_model", "") or "") or "default"
    if rest.lower() in ("default", "off", "none", "clear", "-"):
        app.settings["advisor_model"] = ""
        store.save_settings(app.settings)
        changes.changed(
            app,
            "advisor_model",
            was,
            "default",
            meaning="the worker's own model reviews",
        )
        return
    pair, why = model_pair(rest, "/advisor model")
    if why:
        say_model_refused(why, "/advisor model", t)
        return
    app.settings["advisor_model"] = pair
    store.save_settings(app.settings)
    changes.changed(app, "advisor_model", was, pair)
