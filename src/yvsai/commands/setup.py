"""`/setup`: one question and a walk to a working one down each answer."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from typing import Any

from yvsai.commands import command
from yvsai.ui import render
from yvsai.ui.screen import CANCELLED

# The presets that take a key, in the order the card lists them; the two local
# servers in `providers.KNOWN` need none.
API_CHOICES = (
    "openai",
    "anthropic",
    "openrouter",
    "deepseek",
    "groq",
    "mistral",
    "xai",
    "together",
    "fireworks",
    "cerebras",
    "nous",
)

KEY_PAGES = {
    "openai": "https://platform.openai.com/api-keys",
    "anthropic": "https://console.anthropic.com/settings/keys",
    "openrouter": "https://openrouter.ai/keys",
    "deepseek": "https://platform.deepseek.com/api_keys",
    "groq": "https://console.groq.com/keys",
    "mistral": "https://console.mistral.ai/api-keys",
    "xai": "https://console.x.ai",
    "together": "https://api.together.ai/settings/api-keys",
    "fireworks": "https://app.fireworks.ai/settings/users/api-keys",
    "cerebras": "https://cloud.cerebras.ai",
}

# How many models a card offers; the card's write-in takes any other.
MODEL_ROWS = 6

# The vendor a plan's own models are filed under, by the proxy's `owned_by`, so
# they lead its model card.
_PLAN_OWNER = {
    "claude": "anthropic",
    "chatgpt": "openai",
    "google": "google",
    "grok": "xai",
}


def wanted(fresh: bool, works: bool, env=None) -> bool:
    """Whether a start offers the setup: a home's first start, or any start
    where nothing answers."""
    env = os.environ if env is None else env
    if env.get("YVSAI_NO_SETUP"):
        return False
    return fresh or not works


@command(
    "setup",
    "choose how yvsai reaches a model: a plan you pay for, an API key, or "
    "a model on this machine",
    group="model",
    verbs={
        "subscription": "Signs in with a plan you already pay for; a "
        "plan's name after it signs in to that one.",
        "api": "Asks which provider a key is from, takes the key and "
        "offers that provider's models.",
        "local": "Offers a model found on this machine, or downloads one "
        "from a Hugging Face link.",
    },
    dialog=True,
)
def cmd_setup(app, arg: str = ""):
    verb, _, rest = (arg or "").strip().partition(" ")
    if not verb:
        # The dialog where there is a screen to put it on; the cards
        # where there is not
        if not _open(app):
            run(app)
        return
    _path(app, verb, rest.strip())


def _ask(app, question: str, options, header: str = "") -> str:
    """One card."""
    from yvsai.core.ask import Question

    answers = app.screen.ask_question(
        Question(question=question, options=list(options), header=header)
    )
    labels, typed = (answers or [([], "")])[0]
    if str(typed or "").strip():
        return str(typed).strip()
    picked = [x for x in (labels or []) if str(x).strip()]
    return str(picked[0]) if picked else ""


def run(app) -> bool:
    """The setup."""
    t, R = app.t, render
    from yvsai.core.ask import Option

    if getattr(app, "screen", None) is None:
        R.info("/setup needs the terminal: it asks on cards", t)
        return False
    pick = _ask(
        app,
        "How should yvsai reach a model?",
        [
            Option(
                "Subscription",
                "sign in with a plan you already pay for — Claude, ChatGPT, "
                "Google, Grok, Kimi",
            ),
            Option(
                "API key",
                "a key from OpenAI, Anthropic, OpenRouter, DeepSeek and others",
            ),
            Option("Local model", "a model that runs on this machine"),
            Option("Later", "/setup opens this again"),
        ],
        header="Setup",
    )
    paths_ = {
        "Subscription": _subscription,
        "API key": _api_key,
        "Local model": _local,
    }
    if pick not in paths_:
        R.info("nothing set up — /setup opens this again", t)
        return False
    ok = paths_[pick](app)
    if ok:
        _offer_memory(app)
    return ok


def _offer_memory(app) -> None:
    """Asked only where it is missing, the setting is on and a llama-server
    here can run it; where none can, the two commands are said instead of a
    card whose yes would install a model nothing runs."""
    t, R = app.t, render
    from yvsai import paths
    from yvsai.backend import embedder
    from yvsai.backend import server as srv
    from yvsai.core.ask import Option

    if not (getattr(app, "settings", None) or {}).get("embeddings", True):
        return
    if embedder.installed():
        return
    if srv.find_binary() is None and paths.vendor_llama() is None:
        R.info(
            "memory is recalled by words only: /server install, then "
            "/server install embedder, recalls it by meaning too",
            t,
        )
        return
    pick = _ask(
        app,
        "Memory is recalled by words until a small model (25 MB) recalls "
        "it by meaning too. Install it?",
        [
            Option("Install", "downloaded from yvsai's public npm package"),
            Option("Not now", "/server install embedder fetches it later"),
        ],
        header="Memory",
    )
    if pick != "Install":
        R.info("not installed — /server install embedder fetches it", t)
        return
    R.info(f"fetching the embedding model ({embedder.MODEL_FILE})…", t)
    try:
        path = embedder.install_embedder()
    except (srv.InstallError, OSError) as e:
        R.error(f"not installed: {e}", t)
        return
    R.result_row(
        "Memory",
        "embedding model installed — memory is recalled by meaning from "
        "the next session",
        t,
        tail="next session",
        lines=[str(path)],
    )


def _choose_model(app, p, first: list[str]) -> bool:
    """A model card for provider `p`, `first` leading it; the switch is `/model
    provider:model`, the line a user would type."""
    t, R = app.t, render
    from yvsai.backend import providers as prov
    from yvsai.core.ask import Option

    order = [m for m in first if m in p.models]
    order += [m for m in p.models if m not in order]
    if not order:
        R.info(f"{p.name} lists no models yet — /model picks one later", t)
        return False
    # A subscription's row says the plan and vendor; an API's would only
    # repeat `provider:model` under the model's own name.
    sub = p.tier() == "subscription"
    rows = [
        Option(m, prov.model_label(p, m) if sub else "")
        for m in order[:MODEL_ROWS]
    ]
    mdl = _ask(app, f"Which model of {p.name}?", rows, header="Model")
    if not mdl:
        R.info("no model chosen — /model picks one", t)
        return False
    app.cmd(f"/model {p.name}:{mdl}")
    return True


def _subscription(app, word: str = "") -> bool:
    """A plan signed in."""
    from yvsai.commands import model as model_cmd
    from yvsai.core import cliproxy as cp
    from yvsai.core.ask import Option

    if word:
        acct = cp.account(word)
        if acct is None:
            render.info(
                f"no plan called {word!r} — /subscription lists them", app.t
            )
            return False
        return bool(model_cmd._sub_login(app, [acct.word]))
    label = _ask(
        app,
        "Which plan do you sign in with?",
        [
            Option(a.label, f"/subscription login {a.word}")
            for a in cp.ACCOUNTS
        ],
        header="Plan",
    )
    acct = next(
        (a for a in cp.ACCOUNTS if label in (a.label, a.word)), None
    ) or cp.account(label)
    if acct is None:
        if label:
            render.info(
                f"no plan called {label!r} — /subscription lists them", app.t
            )
        return False
    # The sign-in offers the plan's models itself, as typed or from here.
    return bool(model_cmd._sub_login(app, [acct.word]))


def plan_models(app, p, acct) -> bool:
    owner = _PLAN_OWNER.get(acct.word, "")
    mine = [
        m
        for m in p.models
        if owner and (p.info.get(m) or {}).get("owner") == owner
    ]
    return _choose_model(app, p, mine)


def _api_options() -> list:
    """The presets, in their order, then every provider the public list knows
    that they do not, by its id: a preset is this program's own and leads; the
    rest are offered, never promoted."""
    from yvsai.backend import providers as prov
    from yvsai.backend import scout
    from yvsai.core.ask import Option

    out = [Option(n, prov.KNOWN[n]) for n in API_CHOICES]
    try:
        listed = sorted(scout.providers())
    except Exception:  # noqa: BLE001
        listed = []
    for n in listed:
        if got := prov.listed_provider(n):
            out.append(Option(n, got.get("name") or got["api"]))
    return out


def _api_key(app) -> bool:
    t, R = app.t, render
    from yvsai.backend import providers as prov
    from yvsai.commands import model as model_cmd

    name = _ask(
        app,
        "Which provider is the key from?",
        _api_options(),
        header="Provider",
    ).lower()
    if not name:
        R.info("nothing set up — /setup opens this again", t)
        return False
    # A provider already added takes a key the same way as a preset.
    target = prov.providers.resolve(name)
    listed = prov.listed_provider(name)
    if target is None and name not in prov.KNOWN and not listed:
        R.info(
            f"no preset for {name!r} — /provider add {name} <its API address> "
            f"adds it, then /provider key {name}",
            t,
        )
        return False
    if target is None:
        prov.providers.add(name, prov.KNOWN.get(name) or listed["api"])
        prov.providers.save()
        target = name
    p = prov.providers.items[target]
    if page := KEY_PAGES.get(name):
        R.info(f"a key for {name} is made at {page}", t)
    elif listed:
        env = (listed.get("env") or [""])[0]
        doc = listed.get("doc", "")
        R.info(
            f"{name} is from the public model list"
            + (f"; its own docs call its key {env}" if env else "")
            + (f" ({doc})" if doc else ""),
            t,
        )
    k = app.ask_secret(f"  key for {target}> ", f"key for {target}")
    if k is None:
        R.warn("no prompt available for the key", t)
        return False
    if k is CANCELLED or not k:
        R.info(f"no key stored — /provider key {target} asks again", t)
        return False
    where = prov.secrets.set(target, k)
    R.ok(f"key {prov.redact(k)} stored in {where}", t)
    if not model_cmd._refresh_models(app, p):
        R.warn(
            f"{target} listed no models for that key — check it, and "
            f"/provider key {target} replaces it",
            t,
        )
        return False
    return _choose_model(app, p, [p.model] if p.model else [])


# The models card's row for a model that is not here yet.
HUB_ROW = "From Hugging Face"


def _local(app) -> bool:
    """A model on this machine: llama.cpp first where it is missing, then one
    found here, or one from a Hugging Face link."""
    t, R = app.t, render
    from yvsai.backend import hub
    from yvsai.commands import model as model_cmd
    from yvsai.core.ask import Option

    if not _have_llama(app):
        return False
    models = list(getattr(app, "models", None) or [])
    if models:
        rows = [
            Option(m.name, f"{m.size_gb:.1f} GB")
            for m in models[: MODEL_ROWS - 1]
        ]
        rows.append(
            Option(HUB_ROW, "download one — paste a huggingface.co link next")
        )
        name = _ask(app, "Which model on this machine?", rows, header="Model")
        idx = next((i for i, m in enumerate(models) if m.name == name), None)
        if idx is not None:
            app.cmd(f"/model {idx}")
            return True
        if not name:
            R.info("no model chosen — /model picks one", t)
            return False
        if name != HUB_ROW:
            # Written in: a link is pulled, anything else is not a
            # model.
            try:
                hub.parse(name)
            except hub.LinkError:
                R.info(f"no model called {name!r} here — /model lists them", t)
                return False
            return model_cmd.pull_model(app, name)
    link = _ask(
        app,
        "Which model should yvsai download? Paste a Hugging Face link — "
        "huggingface.co/owner/repo, or owner/repo:Q4_K_M",
        [Option("Not now", "/model pull <link> downloads one later")],
        header="Hugging Face",
    )
    if not link or link == "Not now":
        R.info("no model downloaded — /model pull <link> downloads one", t)
        return False
    return model_cmd.pull_model(app, link)


def _have_llama(app) -> bool:
    """A llama-server to run models with: one found, or the pinned build that
    runs best here, installed on a yes."""
    t, R = app.t, render
    from yvsai.backend import builds
    from yvsai.backend import server as srv
    from yvsai.commands import model as model_cmd
    from yvsai.core.ask import Option

    if srv.find_binary() is not None:
        return True
    hw = builds.probe()
    ranked = builds.choose(hw)
    if not ranked:
        R.info(
            "no pinned llama.cpp build for this system — install "
            "llama-server yourself (Homebrew on a Mac) and it is found",
            t,
        )
        return False
    flavour, why = ranked[0]
    size = srv.build_bytes(flavour) / 1e6
    pick = _ask(
        app,
        "llama.cpp runs local models and is not on this machine. Install "
        "the build that runs best here?",
        [
            Option("Install", f"{why} · {size:,.0f} MB from GitHub"),
            Option("Not now", "/server install fetches it later"),
        ],
        header="llama.cpp",
    )
    if pick != "Install":
        R.info("nothing installed — /server install fetches llama.cpp", t)
        return False
    return model_cmd.install_build(app, hw=hw) is not None


# -- the onboarding ----------------------------------------------------

STEPS = 4

# The three levels in the notice card's order: its labels and its words
# (`telemetry.notice_question`) are the rows.
LEVELS = ("all", "failures", "off")

# What each level sends, under its row while it is highlighted.
LEVEL_SAID = {
    "all": "Once a day, a count of what was used and what is installed, "
    "and a report when yvsai itself fails. /telemetry sent shows every "
    "copy.",
    "failures": "Only a report when yvsai itself fails: the error's class "
    "and where in its own code. /telemetry sent shows every copy.",
    "off": "Nothing is sent. /telemetry on turns it back on.",
}

# The level as the ready step names it: `set_level`'s own receipts.
LEVEL_WORDS = {
    "all": "counts and failures",
    "failures": "failures only",
    "off": "nothing is sent",
}

PATH_WORDS = {
    "subscription": "a plan you pay for",
    "api": "an API key",
    "local": "a model on this machine",
}

# Three things to try, on the ready step: what a first session reaches for and
# cannot guess.
TRY = (
    ("/help", "every command, grouped by what it is for"),
    ("/model", "another model, or the one in use again"),
    ("Shift+Tab", "ask before each command, plan only, or ask nothing"),
)


@dataclass
class Flow:
    """One onboarding, from its dialog opening to its end."""

    path: str = ""
    away: str = ""
    level: str | None = None
    sent: bool = False
    shared: bool = False
    over: bool = False
    missing: list | None = None
    spec: Any = None

    def leave(self, verb: str) -> str:
        self.away = verb.split()[0]
        return f"/setup {verb}"

    def send_level(self, app) -> str:
        self.sent = True
        return f"/set telemetry {self.level or _in_force(app)}"


def owns_notice(app) -> bool:
    """Whether a flow is up and owes the telemetry notice: its third step IS
    the notice, and where it ends before that step it puts the old card up
    itself."""
    flow = getattr(app, "_setup_flow", None)
    return flow is not None and not flow.over


def _open(app) -> bool:
    flow = Flow()
    if not _show(app, flow, 1):
        return False
    app._setup_flow = flow
    # Probed here, on the worker, and never on the key that opens the
    # helpers: a probe asks the keyring and starts a dozen programs.
    _probe(flow)
    return True


def _probe(flow: Flow) -> list:
    if flow.missing is None:
        from yvsai.core import deps

        try:
            flow.missing = list(deps.missing())
        except Exception:  # noqa: BLE001
            flow.missing = []
    return flow.missing


def _dialog(app):
    screen = getattr(app, "screen", None)
    return getattr(screen, "dialog", None) if screen is not None else None


def _schedule(app, fn) -> None:
    sched = getattr(app, "_schedule", None)
    if callable(sched):
        sched(fn)
    else:
        fn()


def _show(app, flow: Flow, step: int, at: str = "") -> bool:
    """Put the flow up at `step` (1 or 2), the first step's highlight on `at`."""
    import yvsai.commands as C

    dlg = _dialog(app)
    if dlg is None or getattr(app, "_no_dialog", False):
        return False
    old = flow.spec
    if old is not None and dlg.spec is old:
        # Replaced by its own next step, not left.
        old.on_close = None
    spec = _spec(app, flow, at)
    flow.spec = spec
    if not C.open_dialog(app, spec):
        return False
    if step > 1:

        def deeper() -> None:
            if dlg.spec is spec:
                dlg.push(_helpers(app, flow))

        _schedule(app, deeper)
    return True


def _spec(app, flow: Flow, at: str = ""):
    from yvsai.ui import dialog as D

    def leaving(verb: str):
        return lambda _v: flow.leave(verb)

    rows = [
        D.Row(
            "subscription",
            "Subscription",
            D.PICK,
            help="Sign in with a plan you already pay for: Claude, ChatGPT, "
            "Google, Grok, Kimi. Its card says what signing in risks first.",
            tail="a plan you already pay for",
            get=lambda: flow.path == "subscription",
            page=lambda: _plans(app, flow),
        ),
        D.Row(
            "api",
            "API key",
            D.PICK,
            help="A key from OpenAI, Anthropic, OpenRouter, DeepSeek and "
            "others: pick the provider, paste the key, pick a model.",
            tail="a key from a provider",
            get=lambda: flow.path == "api",
            line=leaving("api"),
            closes=True,
        ),
        D.Row(
            "local",
            "Local model",
            D.PICK,
            help="A model that runs on this machine: one found here, or one "
            "downloaded from a Hugging Face link.",
            tail="runs on this machine",
            get=lambda: flow.path == "local",
            line=leaving("local"),
            closes=True,
        ),
        D.Row(
            "later",
            "Later",
            D.PICK,
            help="Go on without a model for now; /setup opens this again.",
            tail="go on without one",
            page=lambda: _helpers(app, flow),
        ),
    ]
    spec = D.Spec(
        "Setup",
        [("", rows)],
        start=at,
        subtitle=f"step 1 of {STEPS} · how yvsai will reach a model",
        placeholder="Search the ways in…",
    )
    spec.on_close = lambda: _closed(app, flow, spec)
    return spec


def _plans(app, flow: Flow):
    from yvsai.core import cliproxy as cp
    from yvsai.ui import dialog as D

    rows = [
        D.Row(
            a.word,
            a.label,
            D.PICK,
            help=f"Signs in to your {a.label} plan through {a.maker}'s own "
            "client. The next card says the vendor may refuse it, before "
            "anything is signed in.",
            tail=a.maker,
            line=lambda _v, w=a.word: flow.leave(f"subscription {w}"),
            closes=True,
        )
        for a in cp.ACCOUNTS
    ]
    return D.Page(
        D.LIST,
        "Plan",
        subtitle=f"step 1 of {STEPS}",
        about="Which plan do you sign in with?",
        tabs=[("", rows)],
    )


def _helpers(app, flow: Flow):
    from yvsai.core import deps
    from yvsai.ui import dialog as D

    gone = _probe(flow)
    rows = []
    for n in gone:
        if n.kind == deps.SYS:
            how = f"set by hand: {n.note}" if n.note else "set by hand"
            rows.append(
                D.Row(
                    n.key,
                    n.key,
                    D.ACTION,
                    help=f"What it is for: {n.why}.",
                    off=how,
                )
            )
            continue
        rows.append(
            D.Row(
                f"install {n.key}",
                f"Install {n.key}",
                D.ACTION,
                help=f"What it is for: {n.why}. Runs /deps install "
                f"{n.key}; a system "
                "package is queued as one /sudo line for you to run.",
                tail=f"for {n.why}",
                line=lambda _v, k=n.key: f"/deps install {k}",
                note=lambda k=n.key: f"sent as /deps install {k}",
            )
        )
    rows.append(
        D.Row(
            "continue",
            "Continue",
            D.PICK,
            help="On to what yvsai shares with its developer. /deps shows "
            "what is missing at any time.",
            tail="what is shared",
            page=lambda: _sharing(app, flow),
        )
    )
    about = (
        "Missing on this machine, each with what it is for."
        if gone
        else "Nothing is missing on this machine."
    )
    return D.Page(
        D.LIST,
        "Helpers",
        subtitle=f"step 2 of {STEPS}",
        about=about,
        tabs=[("", rows)],
        # Enter by habit moves on; it never installs.
        sel=len(rows) - 1,
    )


def _in_force(app) -> str:
    from yvsai.core import telemetry

    try:
        level = telemetry.level()
    except Exception:  # noqa: BLE001
        level = None
    settings = getattr(app, "settings", None) or {}
    return str(level or settings.get("telemetry", "all"))


def _chosen(app, flow: Flow) -> str:
    return flow.level if flow.level is not None else _in_force(app)


def _sharing(app, flow: Flow):
    from yvsai.commands import telemetry as tcmd
    from yvsai.ui import dialog as D

    flow.shared = True
    options = tcmd.notice_question().options
    rows = [
        D.Row(
            level,
            opt.label,
            D.PICK,
            help=LEVEL_SAID[level],
            tail=opt.description,
            get=lambda lv=level: _chosen(app, flow) == lv,
            page=lambda lv=level: _choose(app, flow, lv),
        )
        for level, opt in zip(LEVELS, options, strict=False)
    ]
    now = _chosen(app, flow)
    return D.Page(
        D.LIST,
        "Sharing",
        subtitle=f"step 3 of {STEPS}",
        about="Sent under a random id: never a prompt, an answer, a file "
        "name or a path.",
        tabs=[("", rows)],
        sel=LEVELS.index(now) if now in LEVELS else 0,
    )


def _choose(app, flow: Flow, level: str):
    flow.level = level
    flow.sent = False
    return _ready(app, flow)


def _model_in_use(app) -> str:
    from yvsai.ui import status

    try:
        name = status.model_name(app)
    except Exception:  # noqa: BLE001
        name = ""
    return "" if name == "no model" else name


def _ready(app, flow: Flow):
    from yvsai.ui import dialog as D

    gone = flow.missing or []
    helpers = f"{len(gone)} missing — /deps lists them" if gone else "all here"
    model = _model_in_use(app)
    reached = PATH_WORDS.get(flow.path) or (
        "as before" if model else "nothing yet — /setup opens this again"
    )
    facts = [
        ("Model", model or "none yet — /model picks one"),
        ("Reached by", reached),
        ("Helpers", helpers),
        ("Shared", LEVEL_WORDS.get(_chosen(app, flow), "")),
    ]
    rows = [
        D.Row(
            "done",
            "Done",
            D.ACTION,
            help="Keeps what is shared and closes. Esc goes back a step.",
            tail="close the setup",
            line=lambda _v: flow.send_level(app),
            closes=True,
        )
    ]
    return D.Page(
        D.DETAIL,
        "Ready",
        subtitle=f"step 4 of {STEPS}",
        facts=facts,
        section=("Try", [(k, w, False) for k, w in TRY]),
        tabs=[("", rows)],
    )


# -- its end -------------------------------------------------------------


def _closed(app, flow: Flow, spec) -> None:
    """The dialog went."""
    if flow.spec is not spec or flow.away or flow.over:
        return
    _settle(app, flow)


def _send(app, line: str, echo: bool = True) -> None:
    import yvsai.commands as C

    sub = getattr(app, "_submit", None)
    if not echo and callable(sub):
        sub(line, echo=False)
        return
    C.submit(app, line, lambda: app.cmd(line))


def _settle(app, flow: Flow) -> None:
    """The flow's end, however it ended."""
    from yvsai.commands import telemetry as tcmd

    if flow.over:
        return
    flow.over = True
    if flow.level is not None and not flow.sent:
        flow.sent = True
        _send(app, f"/set telemetry {flow.level}")
    if not flow.shared:
        if tcmd.wanted(_in_force(app)):
            _send(app, "/telemetry notice", echo=False)
        return
    _when_free(app, lambda: _finish(app, flow))


def _finish(app, flow: Flow) -> None:
    from yvsai.commands import telemetry as tcmd
    from yvsai.core import telemetry
    from yvsai.core.report import consent

    if flow.level is not None and _in_force(app) != flow.level:
        if tcmd.wanted(_in_force(app)):
            _send(app, "/telemetry notice", echo=False)
        return
    consent.mark_shown()
    telemetry.refresh()


def _when_free(app, fn) -> None:
    """Run `fn` once the worker and every line queued behind it have run: the
    level's line goes through the worker, and the notice is marked shown only
    after it is in force."""
    w = getattr(app, "_worker", None)
    if w is not None and w.is_alive():

        def wait() -> None:
            w.join()
            _schedule(app, lambda: _when_free(app, fn))

        threading.Thread(target=wait, daemon=True, name="setup-end").start()
        return
    if getattr(app, "_queued", None):
        # Between one worker and the next the queue holds the line.
        t = threading.Timer(
            0.1, lambda: _schedule(app, lambda: _when_free(app, fn))
        )
        t.daemon = True
        t.start()
        return
    fn()


# -- a path and back -------------------------------------------------------


def _path(app, verb: str, rest: str) -> None:
    flow = getattr(app, "_setup_flow", None)
    if flow is None or flow.over:
        flow = Flow()
    _after_close(app)
    flow.away = ""
    took = {
        "subscription": lambda: _subscription(app, rest),
        "api": lambda: _api(app, flow),
        "local": lambda: _local(app),
    }[verb]
    ok = took()
    if ok is None:
        # The provider list has it, and comes back by itself.
        return
    _back(app, flow, verb, bool(ok))


def _after_close(app) -> None:
    """Wait, on the worker, for the event loop to have run what the dialog's
    close queued."""
    screen = getattr(app, "screen", None)
    loop = getattr(getattr(screen, "app", None), "loop", None)
    if loop is None:
        return
    try:
        import asyncio

        if asyncio.get_running_loop() is loop:
            return
    except RuntimeError:
        pass
    done = threading.Event()
    try:
        loop.call_soon_threadsafe(lambda: loop.call_soon(done.set))
    except RuntimeError:  # the loop has gone
        return
    done.wait(1.0)


def _back(app, flow: Flow, verb: str, ok: bool) -> None:
    if ok:
        flow.path = verb
        _offer_memory(app)
    if _show(app, flow, 2 if ok else 1, at=verb):
        if flow.missing is None:
            _probe(flow)
        app._setup_flow = flow
    elif getattr(app, "_setup_flow", None) is flow:
        _settle(app, flow)


def _api(app, flow: Flow):
    """The API key path: the twenty-provider list (`commands/provider_ pick`),
    the cards where it cannot open."""
    from yvsai.commands import provider_pick

    if _by_list(app, flow, provider_pick):
        return None
    return _api_key(app)


def _by_list(app, flow: Flow, pick) -> bool:
    """Open the provider list and come back from it."""
    opener = getattr(pick, "open_list", None)
    dlg = _dialog(app)
    if opener is None or dlg is None:
        return False
    state: dict = {"ok": False, "landed": None, "list": None}

    def land(ok: bool) -> None:
        if state["landed"] == ok:
            return
        state["landed"] = ok
        # On a thread: the memory model's card waits for an answer, and
        # this may be called on the event loop.
        threading.Thread(
            target=lambda: _back(app, flow, "api", ok),
            daemon=True,
            name="setup-back",
        ).start()

    def after(*_a, **_k) -> None:
        state["ok"] = True
        if not state["opening"] and dlg.spec is not state["list"]:
            land(True)

    state["opening"] = True
    try:
        if not opener(app, after=after):
            return False
    except Exception:  # noqa: BLE001
        return False
    finally:
        state["opening"] = False
    state["list"] = dlg.spec

    def closed() -> None:
        def check() -> None:
            other = dlg.spec
            if other is not None and other is not flow.spec:
                _chain(other, closed)
                return
            land(state["ok"])

        _schedule(app, check)

    if state["list"] is not None:
        _chain(state["list"], closed)
    return True


def _chain(spec, fn) -> None:
    prev = spec.on_close

    def both() -> None:
        if prev is not None:
            prev()
        fn()

    spec.on_close = both
