"""`/usage`: how much of each subscription plan's limits is used."""

from __future__ import annotations

import time

from yvsai.commands import command


def _words(now: float) -> list[str]:
    from yvsai.core import cliproxy
    from yvsai.core import planlimits as PL

    mgr = PL.managed()
    # On this command's own thread (it is live): the record is a loopback
    # read, and a vendor is asked only where its floor allows.
    PL.STORE.refresh(mgr)
    plans = PL.STORE.plans()
    if plans:
        return PL.lines(plans, now)
    try:
        installed = cliproxy.installed() is not None
    except Exception:  # noqa: BLE001
        installed = False
    return PL.nothing(PL.why_empty(PL.STORE, mgr, installed))


def _spec(words: list[str]):
    from yvsai.ui import dialog as D

    return D.Spec(
        "Usage",
        [
            (
                "",
                [
                    D.Row(
                        "subscription",
                        "Subscription",
                        D.ACTION,
                        # Beside the name, a few words;
                        # under the rows, the sentence.
                        tail="its accounts",
                        help="Opens /subscription, where a plan is signed "
                        "in or out.",
                        line=lambda _v: "/subscription",
                        closes=True,
                        live=False,
                    )
                ],
            )
        ],
        subtitle="subscription",
        code=words,
    )


@command(
    "usage",
    "how much of each subscription plan's 5-hour and weekly limits is used",
    group="model",
    view=True,
    live=True,
    dialog=True,
)
def cmd_usage(app, arg: str = "") -> None:
    import yvsai.commands as C

    words = _words(time.time())
    if C.open_dialog(app, lambda: _spec(words)):
        return
    C.show_panel(app, "Usage", words)
