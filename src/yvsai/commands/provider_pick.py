"""Twenty providers, one paste: choose a hosted provider, paste its key, pick
the model.
"""

from __future__ import annotations

import os
import threading
import urllib.parse

from yvsai.backend import providers as prov
from yvsai.ui import dialog as D

# The presets that host many labs' models; every other hosted preset is a lab
# serving its own. Display order is `PRESETS`' own.
HOSTS = frozenset(
    {
        "openrouter",
        "groq",
        "cerebras",
        "together",
        "fireworks",
        "deepinfra",
        "huggingface",
        "nebius",
    }
)
MAKERS = "Model makers"
HOSTED = "Model hosts"

ABOUT = "Choose a provider, paste its key, then pick a model."


def open_list(app, *, after=None) -> bool:
    """Open the providers list on `app`'s screen."""
    from yvsai.commands import open_dialog

    screen = getattr(app, "screen", None)
    if screen is None or getattr(screen, "dialog", None) is None:
        return False
    if getattr(app, "_no_dialog", False):
        return False
    # What another terminal of this home added since this one last read the
    # file: its key and its models are on its page (`refresh`).
    try:
        prov.providers.refresh()
    except Exception:  # noqa: BLE001
        pass
    flow = _Flow(app, after)
    return open_dialog(app, flow.spec)


def _hosted() -> list[str]:
    return [n for n, p in prov.PRESETS.items() if not p.local]


def _has_key(name: str) -> bool:
    if os.getenv(prov.env_var_for(name)):
        return True
    if name not in prov.providers.items:
        return False
    try:
        return bool(prov.secrets.get(name))
    except Exception:  # noqa: BLE001
        return False


def _host(url: str) -> str:
    """`platform.openai.com/api-keys`: an address as a user reads one."""
    parts = urllib.parse.urlsplit(url or "")
    host = parts.hostname or url or ""
    path = parts.path.rstrip("/")
    return f"{host}{path}" if path else host


def _hostname(url: str) -> str:
    return urllib.parse.urlsplit(url or "").hostname or url or ""


def _model_id(text: str) -> str:
    mid = (text or "").strip()
    if not mid or any(c.isspace() for c in mid):
        raise ValueError("a model's id, as the provider names it")
    return mid


class _Flow:
    """One list's state: which presets hold a key, the region or plan chosen on
    each page, a check in flight, and the model picked."""

    def __init__(self, app, after) -> None:
        self.app = app
        self.after = after
        self.dlg = app.screen.dialog
        self.keys = {n for n in _hosted() if _has_key(n)}
        self.where: dict[str, str] = {}
        self.busy: set[str] = set()
        self.picked = ""
        self.spec = D.Spec(
            "Add a provider",
            [("", [self._row(n) for n in _hosted()])],
            subtitle=self._count,
            placeholder="Search providers…",
            about=ABOUT,
            on_close=self._closed,
        )

    def _count(self) -> str:
        n = len(self.keys)
        return f"{n} with a key" if n else f"{len(_hosted())} providers"

    def _on(self, page) -> bool:
        """`page` is still up, in this list: the user has not left it."""
        return self.dlg.spec is self.spec and any(
            pg is page for pg in self.dlg.stack
        )

    # -- the list ------------------------------------------------------

    def _row(self, name: str) -> D.Row:
        p = prov.PRESETS[name]
        return D.Row(
            name,
            p.title,
            D.PICK,
            help=lambda: self._said(name),
            get=lambda: name in self.keys,
            tail=p.about,
            page=lambda: self._page(name),
            words=f"{_host(p.key_page)} {p.about}",
            group=HOSTED if name in HOSTS else MAKERS,
        )

    def _said(self, name: str) -> str:
        p = prov.PRESETS[name]
        if name in self.keys:
            return f"{p.about} A key is set."
        return f"{p.about} Keys are made at {_host(p.key_page)}."

    # -- a provider's page ---------------------------------------------

    def _choices(self, name: str) -> tuple[tuple[str, str], ...]:
        p = prov.PRESETS[name]
        return p.regions or p.plans

    def _chosen(self, name: str) -> str:
        """The region or plan in force on the page: the one chosen here, else
        the one the provider already added uses, else the preset's."""
        pairs = self._choices(name)
        if not pairs:
            return ""
        if name in self.where:
            return self.where[name]
        have = prov.providers.items.get(name)
        if have is not None:
            for label, url in pairs:
                if prov.normalise_root(url) == have.base_url:
                    return label
            return ""
        return pairs[0][0]

    def _url(self, name: str) -> str:
        have = prov.providers.items.get(name)
        chosen = dict(self._choices(name)).get(self._chosen(name))
        if chosen:
            return chosen
        return have.base_url if have is not None else prov.KNOWN[name]

    def _key_page(self, name: str) -> str:
        return prov.PRESETS[name].key_page_at(self._chosen(name))

    def _page(self, name: str) -> D.Page:
        p = prov.PRESETS[name]
        keyed = name in self.keys
        rows: list[D.Row] = []
        if keyed:
            rows.append(
                D.Row(
                    f"{name}:models",
                    "Choose a model",
                    D.ACTION,
                    help=f"The models {p.title} offers; Enter on one "
                    "switches to it.",
                    page=lambda: self._models(name),
                )
            )
        pairs = self._choices(name)
        if pairs:
            kind = "Region" if p.regions else "Plan"
            rows.append(
                D.Row(
                    f"{name}:where",
                    kind,
                    D.CHOICE,
                    help=lambda: self._where_said(name),
                    get=lambda: self._chosen(name),
                    show=lambda v: v or "as added",
                    default=pairs[0][0],
                    values=[label for label, _url in pairs],
                    keep=lambda v: self._choose(name, v),
                )
            )
        rows.append(
            D.Row(
                f"{name}:page",
                "Get a key",
                D.ACTION,
                help=lambda: self._page_said(name),
                run=lambda: self._open_page(name),
            )
        )
        rows.append(
            D.Row(
                f"{name}:paste",
                "Paste a new key…" if keyed else "Paste key…",
                D.ACTION,
                help=lambda: (
                    f"Masked, checked with {_hostname(self._url(name))} at "
                    "once, and kept with your other keys. It is never shown."
                ),
                run=lambda: self._paste(name),
            )
        )
        rows.append(D.back_row())
        var = prov.env_var_for(name)
        if os.getenv(var):
            state = f"set, from {var}"
        else:
            state = "set" if keyed else "not set yet"
        return D.Page(
            D.DETAIL,
            p.title,
            subtitle="key set" if keyed else "no key yet",
            about=p.about,
            facts=[("Key", state)],
            tabs=[("", rows)],
        )

    def _where_said(self, name: str) -> str:
        p = prov.PRESETS[name]
        tail = (
            "A key made for one region may not work in another."
            if p.regions
            else "A plan's key is its own."
        )
        return f"Sent to {_hostname(self._url(name))}. {tail}"

    def _page_said(self, name: str) -> str:
        url = self._key_page(name)
        return f"Opens {_hostname(url)} in your browser: {url}"

    def _choose(self, name: str, label) -> None:
        """A region or plan chosen on the page."""
        url = dict(self._choices(name)).get(label)
        if not url:
            return
        self.where[name] = label
        have = prov.providers.items.get(name)
        if have is None or prov.normalise_root(url) == have.base_url:
            return
        try:
            have = prov.providers.add(name, url)
        except Exception:  # noqa: BLE001
            self.dlg.error[f"{name}:where"] = (
                "the address could not be saved, so requests still go to "
                f"{_hostname(have.base_url)}"
            )
            return
        remote = getattr(self.app, "remote", None)
        client = getattr(self.app, "client", None)
        if getattr(remote, "name", None) == name and client is not None:
            client.base_url = have.base_url.rstrip("/")
        self.dlg.error.pop(f"{name}:where", None)
        self.dlg.receipts[f"{name}:where"] = (
            f"requests go to {_hostname(have.base_url)} now"
        )

    def _open_page(self, name: str) -> None:
        url = self._key_page(name)
        try:
            opened = bool(self.app.screen.open_link(url))
        except Exception:  # noqa: BLE001
            opened = False
        self.dlg.receipts[f"{name}:page"] = (
            "opened in your browser" if opened else f"open {url}"
        )

    # -- the paste -----------------------------------------------------

    def _paste(self, name: str) -> None:
        """Enter on "Paste key…": the card and the check go on a thread, since
        both wait; one check a provider at a time."""
        if name in self.busy:
            return
        page = self.dlg.page
        row = f"{name}:paste"
        self.dlg.error.pop(row, None)
        self.dlg.receipts.pop(row, None)
        self.busy.add(name)
        threading.Thread(
            target=self._take,
            args=(name, page),
            daemon=True,
            name="provider-paste",
        ).start()

    def _say(self, page, row: str, text: str, *, err: bool = False) -> None:
        def put() -> None:
            if not self._on(page):
                return
            if err:
                self.dlg.receipts.pop(row, None)
                self.dlg.error[row] = text
            else:
                self.dlg.error.pop(row, None)
                self.dlg.receipts[row] = text
            self.dlg.screen.invalidate()

        self.dlg.soon(put)

    def _take(self, name: str, page) -> None:
        row = f"{name}:paste"
        try:
            self._check(name, page, row)
        finally:
            self.busy.discard(name)

    def _check(self, name: str, page, row: str) -> None:
        p = prov.PRESETS[name]
        # The dialog's own card: Escape on it cancels the paste and
        # leaves a running turn alone (`Dialog.asking_secret`).
        with self.dlg.asking_secret():
            got = self.app.ask_secret(f"{p.title} API key")
        if got is None:
            self._say(page, row, "no answer came, so nothing was kept")
            return
        secret = prov.clean_secret(got) if isinstance(got, str) else ""
        if not secret:
            self._say(page, row, "nothing pasted")
            return
        looks = prov.key_belongs_to(secret)
        like = ""
        if looks and looks != name and looks in prov.PRESETS:
            like = f" · it looks like a {prov.PRESETS[looks].title} key"
        url = self._url(name)
        self._say(page, row, f"checking with {_hostname(url)}…{like}")
        res = prov.check_key(
            name, secret, base_url=url, stop=lambda: not self._on(page)
        )
        if not self._on(page):
            return
        if res.ok is False:
            self._say(page, row, f"{res.said}{like}", err=True)
            return
        try:
            prov.secrets.set(name, secret)
            added = prov.providers.add(name, url)
            if res.models:
                prov.providers.remember_models(added, res.models, res.entries)
        except Exception:  # noqa: BLE001
            self._say(page, row, "the key could not be kept", err=True)
            return
        self.keys.add(name)
        said = res.said if res.ok else f"{res.said} · the key is kept"
        fresh = self._page(name)
        models = self._models(name, said) if res.models else None
        self.dlg.soon(lambda: self._show(name, page, fresh, models, said))

    def _show(self, name, page, fresh, models, said) -> None:
        """Back on the loop: the page again, now with its key, and the models
        where the check listed any."""
        dlg = self.dlg
        if not self._on(page):
            return
        root = dlg.stack[0]
        root.subtitle = self._count()
        if dlg.page is page:
            dlg.pop()
            dlg.push(fresh)
            fresh.row = page.row
        dlg.receipts[f"{name}:paste"] = said
        dlg.error.pop(f"{name}:paste", None)
        if models is not None and dlg.page is fresh:
            dlg.push(models)
        dlg.screen.invalidate()

    # -- the model -----------------------------------------------------

    def _models(self, name: str, said: str = "") -> D.Page:
        p = prov.PRESETS[name]
        have = prov.providers.items.get(name)
        listed = list(have.models) if have is not None else []
        host = _hostname(self._url(name))
        remote = getattr(self.app, "remote", None)
        in_use = (
            have.model
            if have is not None and getattr(remote, "name", None) == name
            else ""
        )

        def released(m: str) -> str:
            try:
                return str(have.facts(m).get("released") or "")
            except Exception:  # noqa: BLE001
                return ""

        ordered = sorted(listed)
        ordered.sort(key=released, reverse=True)
        if in_use in ordered:
            ordered.remove(in_use)
            ordered.insert(0, in_use)
        rows = [
            D.Row(
                f"{name}:{m}",
                m,
                D.PICK,
                help=f"{m} at {host}.",
                tail=_tail(have, m),
                get=lambda m=m: m == in_use,
                line=lambda _v, m=m: self._pick(name, m),
                closes=True,
                words=name,
            )
            for m in ordered
        ]
        rows.append(
            D.Row(
                f"{name}:other",
                "Another model",
                D.TEXT,
                help="Write a model's id, as the provider's own "
                "documentation names it.",
                get=lambda: "",
                show=lambda _v: "",
                check=_model_id,
                line=lambda v: self._pick(name, v),
                closes=True,
            )
        )
        if not said:
            n = len(ordered)
            said = (
                f"{n} model{'' if n == 1 else 's'}"
                if n
                else "No model list is kept: write the model's id."
            )
        return D.Page(
            D.LIST, "Models", subtitle=p.title, about=said, tabs=[("", rows)]
        )

    def _pick(self, name: str, model: str) -> str:
        self.picked = name
        return f"/model {name}:{model}"

    def _closed(self) -> None:
        name, self.picked = self.picked, ""
        if name and self.after is not None:
            threading.Thread(
                target=self.after,
                args=(self.app, name),
                daemon=True,
                name="provider-after",
            ).start()


def _tail(have, model: str) -> str:
    """What tells two models apart beside their names: the window and the price
    `/model` shows, where the listing stated them."""
    if have is None:
        return ""
    try:
        from yvsai.commands.model import model_hint

        hint = model_hint(have, model)
    except Exception:  # noqa: BLE001
        return ""
    return "" if hint == "hosted" else hint
