"""Hosted API endpoints, and where their keys live."""

from __future__ import annotations

import json
import math
import os
import re
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from yvsai import paths
from yvsai.store import config_io

# Resolved per call, never frozen at import.


def config_dir():
    return paths.home()


def providers_file():
    return paths.providers_file()


def fallback_keys():
    """Only when no keyring is reachable."""
    return paths.keys_file()


_HEADER = """yvsai providers — hosted API endpoints.
Never contains an API key: those are stored in the OS keyring.
_active names the endpoint currently in use."""
SERVICE = "yvsai"

# Well-known endpoints, so `/provider add openai` needs no URL.
KNOWN: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "together": "https://api.together.xyz/v1",
    "mistral": "https://api.mistral.ai/v1",
    "xai": "https://api.x.ai/v1",
    "fireworks": "https://api.fireworks.ai/inference/v1",
    "cerebras": "https://api.cerebras.ai/v1",
    "nous": "https://inference-api.nousresearch.com/v1",
    "ollama": "http://127.0.0.1:11434/v1",
    "lmstudio": "http://127.0.0.1:1234/v1",
    "google": "https://generativelanguage.googleapis.com/v1beta/openai",
    "perplexity": "https://api.perplexity.ai/orchestrator/v1",
    "moonshot": "https://api.moonshot.ai/v1",
    "qwen": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "zai": "https://api.z.ai/api/paas/v4",
    "minimax": "https://api.minimax.io/v1",
    "deepinfra": "https://api.deepinfra.com/v1/openai",
    "huggingface": "https://router.huggingface.co/v1",
    "cohere": "https://api.cohere.ai/compatibility/v1",
    "nebius": "https://api.tokenfactory.nebius.com/v1",
}


@dataclass(frozen=True)
class Preset:
    """What a user choosing a preset needs to know of it, beside its address in
    `KNOWN`."""

    name: str
    title: str
    about: str
    key_page: str
    regions: tuple[tuple[str, str], ...] = ()
    plans: tuple[tuple[str, str], ...] = ()
    local: bool = False
    # `(choice label, key page)` for a region or a plan whose keys are made
    # somewhere else
    key_pages: tuple[tuple[str, str], ...] = ()
    # The path under the root a key check asks in place of `models`, where
    # the model list itself answers without a key
    check_path: str = ""
    # The model list answers anybody, as its vendor's docs show, and no
    # path that needs the key is documented
    public_list: bool = False

    def key_page_at(self, choice: str) -> str:
        """Where keys are made for the region or plan called `choice`: its own
        page where it has one, the preset's otherwise."""
        return dict(self.key_pages).get(choice, self.key_page)


_QWEN_KEYS = "https://www.alibabacloud.com/help/en/model-studio/get-api-key"

# Every `KNOWN` name, in the order a list of them is read: the labs that make
# their own models, then the hosts of many, then this machine's.
PRESETS: dict[str, Preset] = {
    p.name: p
    for p in (
        Preset(
            "openai",
            "OpenAI",
            "GPT models from the lab that made ChatGPT.",
            "https://platform.openai.com/api-keys",
            # Its data residency guide; the United Arab Emirates is
            # left out, being reached through its sales team.
            regions=(
                ("Global", KNOWN["openai"]),
                ("United States", "https://us.api.openai.com/v1"),
                ("Europe", "https://eu.api.openai.com/v1"),
                ("United Kingdom", "https://gb.api.openai.com/v1"),
                ("Canada", "https://ca.api.openai.com/v1"),
                ("Australia", "https://au.api.openai.com/v1"),
                ("Japan", "https://jp.api.openai.com/v1"),
                ("India", "https://in.api.openai.com/v1"),
                ("Singapore", "https://sg.api.openai.com/v1"),
                ("South Korea", "https://kr.api.openai.com/v1"),
            ),
        ),
        Preset(
            "anthropic",
            "Anthropic",
            "Claude models, known for careful writing and code.",
            "https://platform.claude.com/settings/keys",
        ),
        Preset(
            "google",
            "Google Gemini",
            "Gemini models, with long context windows and image input.",
            "https://aistudio.google.com/apikey",
        ),
        Preset(
            "xai",
            "xAI",
            "Grok models, made by xAI.",
            "https://console.x.ai/team/default/api-keys",
            regions=(
                ("Global", KNOWN["xai"]),
                ("United States", "https://us.api.x.ai/v1"),
            ),
        ),
        Preset(
            "deepseek",
            "DeepSeek",
            "DeepSeek's own chat and reasoning models.",
            "https://platform.deepseek.com/api_keys",
        ),
        Preset(
            "mistral",
            "Mistral AI",
            "Mistral's models from Paris, open-weight ones among them.",
            "https://console.mistral.ai/api-keys",
        ),
        Preset(
            "moonshot",
            "Moonshot (Kimi)",
            "Kimi models, known for long context and agentic coding.",
            "https://platform.kimi.ai/console/api-keys",
            # Kimi Code is the coding plan, with keys of its own.
            plans=(
                ("Pay as you go", KNOWN["moonshot"]),
                ("Kimi Code", "https://api.kimi.ai/coding/v1"),
            ),
            key_pages=(("Kimi Code", "https://www.kimi.com/code/console"),),
        ),
        Preset(
            "qwen",
            "Qwen (Alibaba Cloud)",
            "Alibaba's Qwen models, through Model Studio.",
            "https://modelstudio.console.alibabacloud.com/ap-southeast-1/"
            "settings/api-key",
            # A key is bound to its region.
            regions=(
                ("International", KNOWN["qwen"]),
                (
                    "China (Beijing)",
                    "https://dashscope.aliyuncs.com/compatible-mode/v1",
                ),
                (
                    "United States (Virginia)",
                    "https://dashscope-us.aliyuncs.com/compatible-mode/v1",
                ),
                (
                    "Hong Kong",
                    "https://cn-hongkong.dashscope.aliyuncs.com/"
                    "compatible-mode/v1",
                ),
            ),
            key_pages=tuple(
                (where, _QWEN_KEYS)
                for where in (
                    "China (Beijing)",
                    "United States (Virginia)",
                    "Hong Kong",
                )
            ),
        ),
        Preset(
            "zai",
            "Z.ai (GLM)",
            "GLM models, strong at coding and agent work.",
            "https://z.ai/manage-apikey/apikey-list",
            plans=(
                ("Pay as you go", KNOWN["zai"]),
                ("GLM Coding Plan", "https://api.z.ai/api/coding/paas/v4"),
            ),
        ),
        Preset(
            "minimax",
            "MiniMax",
            "MiniMax's long-context text models.",
            "https://platform.minimax.io/user-center/basic-information/"
            "interface-key",
            regions=(
                ("International", KNOWN["minimax"]),
                ("China", "https://api.minimax.cn/v1"),
            ),
            key_pages=(
                (
                    "China",
                    "https://platform.minimax.cn/user-center/"
                    "basic-information/interface-key",
                ),
            ),
        ),
        Preset(
            "cohere",
            "Cohere",
            "Command models, built for search and retrieval at work.",
            "https://dashboard.cohere.com/api-keys",
        ),
        Preset(
            "perplexity",
            "Perplexity",
            "Answers grounded in a live web search, with their sources.",
            "https://console.perplexity.ai/project/keys",
        ),
        Preset(
            "nous",
            "Nous Research",
            "Hermes models, made by Nous Research.",
            "https://portal.nousresearch.com",
        ),
        Preset(
            "openrouter",
            "OpenRouter",
            "Hundreds of models from many labs behind one key.",
            "https://openrouter.ai/keys",
            check_path="models/user",
        ),
        Preset(
            "groq",
            "Groq",
            "Open models served very fast on Groq's own chips.",
            "https://console.groq.com/keys",
        ),
        Preset(
            "cerebras",
            "Cerebras",
            "Open models served at very high speed on wafer-scale chips.",
            "https://cloud.cerebras.ai",
        ),
        Preset(
            "together",
            "Together AI",
            "Open models such as Llama, Qwen and DeepSeek, hosted.",
            "https://api.together.ai/settings/projects/~current/api-keys",
            regions=(
                ("Global", KNOWN["together"]),
                ("United States only", "https://us-api.together.ai/v1"),
            ),
        ),
        Preset(
            "fireworks",
            "Fireworks AI",
            "Fast hosting for open models and their fine-tunes.",
            "https://app.fireworks.ai/settings/users/api-keys",
        ),
        Preset(
            "deepinfra",
            "DeepInfra",
            "Many open models hosted behind one key.",
            "https://deepinfra.com/dash/keys",
            public_list=True,
        ),
        Preset(
            "huggingface",
            "Hugging Face",
            "Open models from the Hub, served by its inference providers.",
            "https://huggingface.co/settings/tokens",
            public_list=True,
        ),
        Preset(
            "nebius",
            "Nebius Token Factory",
            "Open models hosted in Nebius's own data centres.",
            "https://tokenfactory.nebius.com/project/api-keys",
        ),
        Preset(
            "ollama",
            "Ollama",
            "Models run by Ollama on this machine.",
            "",
            local=True,
        ),
        Preset(
            "lmstudio",
            "LM Studio",
            "Models run by LM Studio on this machine.",
            "",
            local=True,
        ),
    )
}


def redact(secret: str | None) -> str:
    """How a key is allowed to appear on screen."""
    if not secret:
        return "—"
    s = secret.strip()
    if len(s) <= 8:
        return "•" * len(s)
    return f"{s[:3]}…{s[-4:]}"


# ESC[200~ ... ESC[201~ wrap anything pasted into a terminal with bracketed
# paste enabled, which prompt_toolkit turns on.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class PromptUnavailable(RuntimeError):
    """The terminal could not be asked."""


def prompt_secret(prompt: str, note: str = "") -> str:
    """Read a secret from the controlling terminal, echo off."""
    import io
    import termios

    # Not open("/dev/tty", "r+"): buffered text mode wants a seekable
    # stream and refuses a tty. Raw fd wrapped by hand, the way getpass
    # does it.
    try:
        raw = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError as e:
        raise PromptUnavailable(f"no controlling terminal: {e}") from e
    with io.TextIOWrapper(io.FileIO(raw, "r+"), write_through=True) as tty:
        try:
            fd = tty.fileno()
            before = termios.tcgetattr(fd)
            quiet = list(before)
            quiet[3] &= ~termios.ECHO  # lflag
            if note:
                tty.write(f"  {note}\n")
            tty.write(prompt)
            tty.flush()
            termios.tcsetattr(fd, termios.TCSADRAIN, quiet)
            try:
                line = tty.readline()
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, before)
                tty.write("\n")
                tty.flush()
        except termios.error as e:
            raise PromptUnavailable(f"terminal refused: {e}") from e
    if not line:
        raise PromptUnavailable("terminal closed before an answer")
    return clean_secret(line)


def strip_ansi(text: str) -> str:
    """Escape sequences a terminal injected, removed."""
    return _ANSI.sub("", text or "")


def clean_secret(raw: str) -> str:
    """What the user meant to type, with what the terminal added removed."""
    text = strip_ansi(raw)
    text = "".join(c for c in text if c.isprintable())
    return text.strip()


def normalise_root(url: str) -> str:
    """base_url is the complete API root."""
    url = (url or "").strip()
    if not url:
        return url
    if not urllib.parse.urlsplit(url).path:
        return url.rstrip("/") + "/v1"
    return url.rstrip("/")


_CTX_KEYS = (
    "context_length",
    "context_window",
    "max_context_length",
    "max_context",
    "context",
)


# Enough to choose from without turning the prompt block into a catalogue.
# OpenRouter alone lists hundreds; nobody picks the four hundredth.
MAX_REMEMBERED = 2000


def _price(raw) -> float | None:
    """USD per token, as the API sends it."""
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if v >= 0 else None


def model_facts(entries: list) -> dict[str, dict]:
    """Id -> {ctx, in, out}, for the models an endpoint listed."""
    out: dict[str, dict] = {}
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        mid = str(e.get("id") or e.get("name") or "").strip()
        if not mid:
            continue
        fact: dict = {}
        ctx = 0
        for k in _CTX_KEYS:
            v = e.get(k)
            if not isinstance(v, bool) and isinstance(v, int) and v > ctx:
                ctx = v
        # OpenRouter also states it under the serving provider, and
        # that is the one actually in force when the request is routed.
        top = e.get("top_provider")
        if isinstance(top, dict):
            for k in _CTX_KEYS:
                v = top.get(k)
                if not isinstance(v, bool) and isinstance(v, int) and v > 0:
                    ctx = v
                    break
        if ctx:
            fact["ctx"] = ctx
        # Whose model it is, as the endpoint says.
        owner = e.get("owned_by")
        if isinstance(owner, str) and owner.strip():
            fact["owner"] = owner.strip()
        # What it will accept.
        modes = e.get("input_modalities")
        arch = e.get("architecture")
        if not modes and isinstance(arch, dict):
            modes = arch.get("input_modalities") or arch.get("modality")
        if isinstance(modes, str):
            modes = modes.replace("+", ",").split(",")
        if isinstance(modes, list) and modes:
            low = [str(m).strip().lower() for m in modes]
            fact["vision"] = any("image" in m for m in low)
            fact["audio"] = any("audio" in m for m in low)
            fact["video"] = any("video" in m for m in low)
        pricing = e.get("pricing")
        if isinstance(pricing, dict):
            pin = _price(pricing.get("prompt"))
            pout = _price(pricing.get("completion"))
            if pin is not None and pout is not None:
                fact["in"] = pin
                fact["out"] = pout
                # What a cache READ costs, where the endpoint
                # states one. Worth carrying because this
                # program's prompt is a large frozen prefix by
                # design.
                for k in ("input_cache_read", "cache_read_input_tokens"):
                    if (v := _price(pricing.get(k))) is not None:
                        fact["cache_in"] = v
                        break
        out[mid] = fact
    return out


def fmt_window(n: int) -> str:
    """A window, as somebody reads it."""
    if not n or n <= 0:
        return ""
    if n >= 1_000_000:
        a, b = n / 1_000_000, n / (1024 * 1024)
    elif n >= 1000:
        a, b = n / 1000, n / 1024
    else:
        return str(n)
    suffix = "M" if n >= 1_000_000 else "k"
    v = min((a, b), key=lambda x: abs(x - round(x)))
    return (
        f"{v:.0f}{suffix}" if abs(v - round(v)) < 0.01 else f"{v:.1f}{suffix}"
    )


def fmt_price(fact: dict) -> str:
    """Per million tokens, in and out."""
    if not isinstance(fact, dict) or "in" not in fact or "out" not in fact:
        return ""
    a, b = fact["in"] * 1_000_000, fact["out"] * 1_000_000
    if a == 0 and b == 0:
        return "free"

    def one(v: float) -> str:
        if v >= 10:
            return f"{v:.0f}"
        if v >= 1:
            return f"{v:.2f}".rstrip("0").rstrip(".")
        return f"{v:.2f}"

    return f"${one(a)}/${one(b)}"


_DECLARED = {
    "_vision_declared": ("vision",),
    "_audio_declared": ("audio",),
    "_video_declared": ("video",),
    "_price_declared": ("in", "out", "cache_in"),
}


def _declared(fact: dict) -> dict:
    """Marker -> the stated values it covers, for one model's facts."""
    out: dict[str, dict] = {}
    for marker, keys in _DECLARED.items():
        if not fact.get(marker):
            continue
        if vals := {k: fact[k] for k in keys if k in fact}:
            out[marker] = vals
    return out


# Past this many prompt tokens a provider that prices long context bills the
# whole request at that rate (models.dev's `context_over_200k`).
LONG_CONTEXT = 200_000


def cost_of(
    fact: dict,
    prompt: int,
    completion: int,
    cached: int = 0,
    written: int = 0,
) -> float | None:
    """USD for one request from token counts, or None when no price is known."""
    if not isinstance(fact, dict) or "in" not in fact or "out" not in fact:
        return None
    pin, pout = float(fact["in"]), float(fact["out"])
    rate = float(fact.get("cache_in", pin))
    wrate = float(fact.get("cache_write", pin))
    total = int(prompt or 0)
    if total > LONG_CONTEXT and "long_in" in fact and "long_out" in fact:
        scale = float(fact["long_in"]) / pin if pin > 0 else 1.0
        pin, pout = float(fact["long_in"]), float(fact["long_out"])
        rate, wrate = rate * scale, wrate * scale
    hit = max(0, min(int(cached or 0), total))
    put = max(0, min(int(written or 0), total - hit))
    fresh = max(0, total - hit - put)
    return (
        fresh * pin
        + hit * rate
        + put * wrate
        + max(0, int(completion or 0)) * pout
    )


def fmt_spend(usd: float, estimated: bool = False) -> str:
    """What has been spent, at a glance."""
    try:
        v = float(usd)
    except (TypeError, ValueError):
        return ""
    if v <= 0:
        return ""
    mark = "~" if estimated else ""
    if v < 0.001:
        return f"{mark}<$0.001"
    if v < 1:
        return f"{mark}${v:.3f}"
    if v < 100:
        return f"{mark}${v:.2f}"
    return f"{mark}${v:.0f}"


# A release date pinned onto the end of an id. The proxy serves
# `claude-haiku-4-5-20251001`; a catalogue lists the same model undated.
_DATED = re.compile(r"[-_]?20\d{6}$")


def _same_model(mid: str) -> str:
    """A comparable key for one model id, however it is punctuated."""
    text = str(mid or "").strip().lower()
    head, sep, variant = text.partition(":")
    head = _DATED.sub("", head)
    head = head.replace(".", "").replace("-", "").replace("_", "")
    return head + (sep + variant if sep else "")


def borrow_window(model: str, catalogue: dict, skip: str = "") -> int:
    """The window another configured endpoint recorded for the same model."""
    want = str(model or "").strip()
    if not want or not catalogue:
        return 0
    # The namespace comes off BOTH sides. A query may arrive bare from a
    # proxy (`gpt-5.2`) or namespaced from a catalogue (`openai/gpt-5.2`).
    key = _same_model(want.rpartition("/")[2])
    for name, p in (catalogue or {}).items():
        if name == skip:
            continue
        for known, fact in (getattr(p, "info", None) or {}).items():
            if _same_model(known.rpartition("/")[2]) != key:
                continue
            if ctx := int((fact or {}).get("ctx") or 0):
                return ctx
    from yvsai.backend import scout

    for known, fact in scout.facts().items():
        if _same_model(known.rpartition("/")[2]) != key:
            continue
        if ctx := int((fact or {}).get("ctx") or 0):
            return ctx
    return 0


def price_key(mid: str) -> str:
    """The key `price_index` files a model under."""
    return _same_model(str(mid or "").rpartition("/")[2])


def borrow_price(
    model: str, catalogue: dict, skip: str = ""
) -> tuple[dict, str]:
    """Prices another configured endpoint recorded for the same model, and
    whose they are."""
    want = str(model or "").strip()
    if not want or not catalogue:
        return {}, ""
    idx = price_index(catalogue, skip=skip)
    return idx.get(price_key(want), ({}, ""))


def price_index(catalogue: dict, skip: str = "") -> dict:
    """Every price anybody here knows, keyed by comparable model id."""
    out: dict[str, tuple[dict, str]] = {}
    for name, p in (catalogue or {}).items():
        if name == skip:
            continue
        # Every tier lends, including a subscription.
        for known, fact in (getattr(p, "info", None) or {}).items():
            if not isinstance(fact, dict):
                continue
            if "in" not in fact or "out" not in fact:
                continue
            key = price_key(known)
            held = out.get(key)
            if held is None or fact["in"] + fact["out"] > (
                held[0]["in"] + held[0]["out"]
            ):
                out[key] = (fact, name)
    # The scout's list fills only what nobody configured here priced
    from yvsai.backend import scout

    for known, fact in scout.facts().items():
        if "in" not in fact or "out" not in fact:
            continue
        out.setdefault(price_key(known), (fact, scout.NAME))
    return out


def scout_fact(model: str) -> dict:
    """The public list's facts for one model (`scout.fact`), or {}."""
    if not model:
        return {}
    from yvsai.backend import scout

    try:
        got = scout.fact(str(model))
    except Exception:  # noqa: BLE001
        return {}
    return got if isinstance(got, dict) else {}


def context_from_models(entries: list) -> int:
    """The largest context window the endpoint admits to, or 0."""
    best = 0
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        for k in _CTX_KEYS:
            v = e.get(k)
            if isinstance(v, bool) or not isinstance(v, int):
                continue
            if v > best:
                best = v
    return best


# What OpenRouter's provider object accepts, and what each field means, from
# its own documentation.
_ROUTING_LISTS = ("order", "only", "ignore", "quantizations")
_ROUTING_BOOLS = ("allow_fallbacks", "require_parameters")
_ROUTING_ENUMS = {
    "sort": ("price", "throughput", "latency"),
    "data_collection": ("allow", "deny"),
}


def set_routing(current: dict, field_name: str, value: str) -> dict:
    """One routing field, edited."""
    out = {
        k: dict(v) if isinstance(v, dict) else v for k, v in current.items()
    }
    prov_obj = dict(out.get("provider", {}))
    v = (value or "").strip()

    if field_name == "zdr":
        if v.lower() in ("on", "true", "yes", "1"):
            prov_obj["zdr"] = True
        else:
            prov_obj.pop("zdr", None)
    elif field_name in _ROUTING_BOOLS:
        if not v:
            prov_obj.pop(field_name, None)
        else:
            prov_obj[field_name] = v.lower() in ("on", "true", "yes", "1")
    elif field_name in _ROUTING_LISTS:
        items = [x.strip() for x in v.split(",") if x.strip()]
        if items:
            prov_obj[field_name] = items
        else:
            prov_obj.pop(field_name, None)
    elif field_name in _ROUTING_ENUMS:
        if not v:
            prov_obj.pop(field_name, None)
        elif v in _ROUTING_ENUMS[field_name]:
            prov_obj[field_name] = v
        else:
            raise ValueError(
                f"{field_name} takes {' or '.join(_ROUTING_ENUMS[field_name])}"
            )
    else:
        known = ["zdr", *_ROUTING_BOOLS, *_ROUTING_LISTS, *_ROUTING_ENUMS]
        raise ValueError(
            f"unknown routing field {field_name!r} — {', '.join(known)}"
        )

    if prov_obj:
        out["provider"] = prov_obj
    else:
        out.pop("provider", None)
    return out


def chat_settings(settings: dict, remote: Provider | None) -> dict:
    """Settings for one turn, carrying the hosted model id when there is one."""
    if remote is None:
        return settings
    out = dict(settings)
    out["_hosted"] = True
    if remote.model:
        out["_model_id"] = remote.model
    if remote.extra_body:
        out["_extra_body"] = dict(remote.extra_body)
    # The built-in subscription is CLIProxyAPI, and its models keep their
    # thinking to themselves unless asked in words
    if remote.kind == "subscription":
        out["_summaries"] = True
    if remote.sees() is False:
        out["_no_images"] = True
    # Audio and video are the other way round: rare enough that "not
    # stated" is treated as no, so a clip only survives to a model that
    # affirmed it.
    if remote.hears() is not True:
        out["_no_audio"] = True
    if remote.watches() is not True:
        out["_no_video"] = True
    out.update(model_flags(remote.facts()))
    out["_facts_for"] = str(remote.model or "")
    # The fast mode, where the user switched it on for this model
    mode = remote.mode()
    if isinstance(mode.get("body"), dict) and mode["body"]:
        out["_mode_body"] = dict(mode["body"])
    if isinstance(mode.get("headers"), dict) and mode["headers"]:
        out["_mode_headers"] = {
            str(k): str(v) for k, v in mode["headers"].items()
        }
    return out


MODEL_FLAGS = (
    "_no_temperature",
    "_no_reasoning",
    "_efforts",
    "_mode_body",
    "_mode_headers",
)


def model_flags(fact: dict) -> dict:
    """The request's model-dependent flags off one model's facts."""
    out: dict = {}
    if fact.get("temperature") is False:
        out["_no_temperature"] = True
    if fact.get("reasoning") is False:
        out["_no_reasoning"] = True
    if isinstance(fact.get("efforts"), list) and fact["efforts"]:
        out["_efforts"] = list(fact["efforts"])
    return out


def should_activate(p: Provider, key_stored: bool) -> bool:
    """Whether adding an endpoint should switch to it."""
    return key_stored or p.is_local


def listed_provider(name: str) -> dict:
    """A provider the public list knows and yvsai's presets do not: {api, env,
    doc, name}, or {}."""
    key = str(name or "").strip().lower()
    if not key or key in KNOWN:
        return {}
    from yvsai.backend import scout

    try:
        got = scout.providers().get(key)
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(got, dict):
        return {}
    api = str(got.get("api") or "").strip()
    if not api.startswith("https://") or len(api) <= len("https://"):
        return {}
    out = {"api": api}
    env = [str(e) for e in got.get("env") or () if isinstance(e, str)]
    if env:
        out["env"] = env
    for k in ("doc", "name"):
        if isinstance(got.get(k), str) and got[k].strip():
            out[k] = got[k].strip()
    return out


def env_var_for(name: str) -> str:
    return "YVSAI_" + re.sub(r"[^A-Z0-9]", "_", name.upper()) + "_API_KEY"


_KEY_SHAPES = (
    ("sk-ant-", "anthropic"),
    ("sk-or-", "openrouter"),
    ("gsk_", "groq"),
    ("xai-", "xai"),
    ("pplx-", "perplexity"),
    ("hf_", "huggingface"),
    ("csk-", "cerebras"),
    ("fw_", "fireworks"),
)


def key_belongs_to(key: str) -> str:
    """The preset whose key this looks like, or "" where its shape names
    nobody."""
    k = clean_secret(key or "")
    for prefix, name in _KEY_SHAPES:
        if k.startswith(prefix):
            return name
    return ""


class SecretStore:
    """Keyring when available, 0600 file when not."""

    def __init__(self) -> None:
        self._backend: str | None = None

    def backend(self) -> str:
        """'keyring: <Name>' or 'file (0600)'."""
        if self._backend is None:
            self._backend = self._probe()
        return self._backend

    def _probe(self) -> str:
        try:
            import keyring
            from keyring.backends.fail import Keyring as FailKeyring

            kr = keyring.get_keyring()
            if isinstance(kr, FailKeyring):
                return "file (0600)"
            # A backend can exist but be unusable (locked, no bus).
            # Prove it.
            keyring.set_password(SERVICE, "__probe__", "1")
            ok = keyring.get_password(SERVICE, "__probe__") == "1"
            try:
                keyring.delete_password(SERVICE, "__probe__")
            except Exception:  # noqa: BLE001
                pass
            return f"keyring: {kr.__class__.__name__}" if ok else "file (0600)"
        except Exception:  # noqa: BLE001
            return "file (0600)"

    # -- file fallback ----------------------------------------------------

    @staticmethod
    def _read_file() -> dict[str, str]:
        try:
            return json.loads(fallback_keys().read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _write_file(d: dict[str, str]) -> None:
        config_dir().mkdir(parents=True, exist_ok=True)
        target = fallback_keys()
        tmp = target.with_suffix(".tmp")
        # create with 0600 from the start
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(d, fh, indent=2)
        os.replace(tmp, target)
        os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)

    # -- api --------------------------------------------------------------

    def get(self, name: str) -> str | None:
        # 1. environment always wins and is never persisted by us
        if v := os.getenv(env_var_for(name)):
            return v
        if self.backend().startswith("keyring"):
            try:
                import keyring

                if v := keyring.get_password(SERVICE, name):
                    return v
            except Exception:  # noqa: BLE001
                pass
        return self._read_file().get(name)

    def set(self, name: str, secret: str) -> str:
        if self.backend().startswith("keyring"):
            try:
                import keyring

                keyring.set_password(SERVICE, name, secret)
                return self.backend()
            except Exception:  # noqa: BLE001
                pass
        d = self._read_file()
        d[name] = secret
        self._write_file(d)
        return "file (0600)"

    def delete(self, name: str) -> None:
        try:
            import keyring

            keyring.delete_password(SERVICE, name)
        except Exception:  # noqa: BLE001
            pass
        d = self._read_file()
        if d.pop(name, None) is not None:
            self._write_file(d)

    def source_of(self, name: str) -> str:
        if os.getenv(env_var_for(name)):
            return f"env {env_var_for(name)}"
        if self.backend().startswith("keyring"):
            try:
                import keyring

                if keyring.get_password(SERVICE, name):
                    return self.backend()
            except Exception:  # noqa: BLE001
                pass
        return "file (0600)" if name in self._read_file() else "not set"


secrets = SecretStore()


@dataclass
class Provider:
    name: str
    base_url: str
    model: str = ""
    note: str = ""
    # The model's context window. A hosted model's window has nothing to do
    # with the local server's -c flag.
    context: int = 0
    # How this endpoint wants the key.
    auth_header: str = "Authorization"
    auth_prefix: str = "Bearer "
    extra_headers: dict[str, str] = field(default_factory=dict)
    # Request-body fields this endpoint understands and the OpenAI shape
    # does not.
    extra_body: dict = field(default_factory=dict)
    # What this endpoint offers, as last fetched.
    models: list[str] = field(default_factory=list)
    # id -> {ctx, in, out}, as last fetched. The window belongs here and
    # not on the provider.
    info: dict[str, dict] = field(default_factory=dict)
    # "api" or "subscription", or "" to let tier() work it out. An API key
    # bills per token and the price is on screen.
    kind: str = ""
    # Where this subscription is served locally, and how to start it.
    subscription_url: str = ""
    subscription_command: str = ""
    # This endpoint's own thinking level, when it should differ from the
    # global `/think` dial.
    think: str = ""
    # The models of this endpoint switched to their fast mode (`/model fast
    # on`), where the public list gives one.
    fast: list[str] = field(default_factory=list)

    def tier(self) -> str:
        """ "api" or "subscription"."""
        if self.kind in ("api", "subscription"):
            return self.kind
        return "subscription" if (self.is_local and not self.key()) else "api"

    def subscription_config(
        self, global_url: str = "", global_command: str = ""
    ) -> tuple[str, str]:
        """Where this subscription lives and how to start it."""
        url = self.subscription_url or global_url
        cmd = self.subscription_command or global_command
        return str(url or "").rstrip("/"), str(cmd or "")

    def window(self, model: str = "", catalogue: dict | None = None) -> int:
        """The context window in force, or 0 for unknown."""
        mid = str(model or self.model or "")
        fact = self.info.get(mid) or {}
        own = int(fact.get("ctx") or 0) or int(self.context or 0)
        if own or not catalogue:
            return own
        # A local proxy publishes bare ids and nothing else, so its
        # models have no window
        return borrow_window(mid, catalogue, skip=self.name)

    def sees(self, model: str = "") -> bool | None:
        """Whether this model takes images: True, False, or not known."""
        return self._can("vision", model)

    def facts(self, model: str = "") -> dict:
        """Everything known of one model: the public list's facts
        (`scout.fact`), with this endpoint's own `info` over them."""
        mid = str(model or self.model or "")
        out = dict(scout_fact(mid)) if mid else {}
        out.update(self.info.get(mid) or {})
        return out

    def mode(self, model: str = "") -> dict:
        """The fast mode this model's requests go out in, or {}: only where the
        user switched it on for this model AND the public list still gives the
        model one."""
        mid = str(model or self.model or "")
        if not mid or mid not in self.fast:
            return {}
        got = (scout_fact(mid).get("modes") or {}).get("fast")
        return dict(got) if isinstance(got, dict) else {}

    def _can(self, kind: str, model: str = "") -> bool | None:
        """`sees`/`hears`/`watches`: the endpoint's or the user's word first,
        then the public list's, then not known."""
        got = self.facts(model).get(kind)
        return bool(got) if isinstance(got, bool) else None

    def declare_vision(self, model: str, value: bool | None) -> None:
        """Say whether a model takes images, when the endpoint will not."""
        mid = str(model or self.model or "")
        if not mid:
            return
        fact = dict(self.info.get(mid) or {})
        if value is None:
            fact.pop("vision", None)
            fact.pop("_vision_declared", None)
        else:
            fact["vision"] = bool(value)
            # Marked as yours, so a refresh can keep it where the
            # endpoint still says nothing.
            fact["_vision_declared"] = True
        if fact:
            self.info[mid] = fact
        else:
            self.info.pop(mid, None)

    def hears(self, model: str = "") -> bool | None:
        """Whether this model takes audio input."""
        return self._can("audio", model)

    def watches(self, model: str = "") -> bool | None:
        """Whether this model takes video input."""
        return self._can("video", model)

    def declare_audio(self, model: str, value: bool | None) -> None:
        """Say a model takes audio, when the endpoint's /models will not."""
        self._declare_modality("audio", model, value)

    def declare_video(self, model: str, value: bool | None) -> None:
        """Say a model takes video, when the endpoint's /models will not."""
        self._declare_modality("video", model, value)

    def _declare_modality(self, kind: str, model: str, value) -> None:
        mid = str(model or self.model or "")
        if not mid:
            return
        fact = dict(self.info.get(mid) or {})
        marker = f"_{kind}_declared"
        if value is None:
            fact.pop(kind, None)
            fact.pop(marker, None)
        else:
            fact[kind] = bool(value)
            fact[marker] = True
        if fact:
            self.info[mid] = fact
        else:
            self.info.pop(mid, None)

    def price_fact(
        self, model: str = "", catalogue: dict | None = None
    ) -> tuple[dict, str]:
        """The prices in force for one model, and whose they are."""
        mid = str(model or self.model or "")
        fact = self.info.get(mid) or {}
        if "in" in fact and "out" in fact:
            return fact, ""
        if not catalogue:
            return {}, ""
        return borrow_price(mid, catalogue, skip=self.name)

    def price(self, model: str = "", catalogue: dict | None = None) -> str:
        """`$3/$15` per million, `free`, or "" when nobody gave one."""
        return fmt_price(self.price_fact(model, catalogue)[0])

    def declare_price(
        self,
        model: str,
        per_m_in: float | None,
        per_m_out: float | None = None,
    ) -> None:
        """Say what a model costs, when the endpoint's /models will not."""
        mid = str(model or self.model or "")
        if not mid:
            return
        fact = dict(self.info.get(mid) or {})
        if per_m_in is None:
            fact.pop("in", None)
            fact.pop("out", None)
            fact.pop("cache_in", None)
            fact.pop("_price_declared", None)
        else:
            pin = float(per_m_in) / 1_000_000
            pout = (
                float(per_m_in if per_m_out is None else per_m_out) / 1_000_000
            )
            if pin < 0 or pout < 0:
                raise ValueError("a price cannot be negative")
            fact["in"], fact["out"] = pin, pout
            # A hand-set price says nothing about caching, and the
            # stale cache rate beside it would be applied to the
            # new one.
            fact.pop("cache_in", None)
            fact["_price_declared"] = True
        if fact:
            self.info[mid] = fact
        else:
            self.info.pop(mid, None)

    def cost(
        self,
        prompt: int,
        completion: int,
        cached: int = 0,
        model: str = "",
        catalogue: dict | None = None,
        written: int = 0,
    ) -> float | None:
        """USD for one request against the prices in force for this model."""
        fact, _src = self.price_fact(model, catalogue)
        # A model switched to its fast mode costs the mode's price,
        # which the list states beside its body (`mode()`)
        mode = self.mode(model)
        if "in" in mode and "out" in mode:
            fact = {k: v for k, v in mode.items() if not isinstance(v, dict)}
            return cost_of(fact, prompt, completion, cached, written)
        return cost_of(
            self._priced(fact, model), prompt, completion, cached, written
        )

    def _priced(self, fact: dict, model: str = "") -> dict:
        """`fact` with the public list's cache-write and long-context prices
        where it lacks them and its own price IS the list's."""
        listed = scout_fact(str(model or self.model or ""))
        if (
            not fact
            or not listed
            or fact.get("in") != listed.get("in")
            or fact.get("out") != listed.get("out")
        ):
            return fact
        out = dict(fact)
        for k in ("cache_write", "long_in", "long_out"):
            if k in listed:
                out.setdefault(k, listed[k])
        return out

    @property
    def is_local(self) -> bool:
        """On this machine."""
        return self._host in (
            "127.0.0.1",
            "localhost",
            "::1",
            "[::1]",
            "0.0.0.0",
        )

    @property
    def _host(self) -> str:
        if "//" not in self.base_url:
            return ""
        rest = self.base_url.split("//", 1)[1].split("/", 1)[0]
        if rest.startswith("["):  # ipv6 literal
            return rest.split("]", 1)[0] + "]"
        return rest.split(":")[0]

    @property
    def insecure(self) -> bool:
        """Plain http to somewhere other than this machine sends the key in the
        clear."""
        if not self.base_url.startswith("http://"):
            return False
        return not self.is_local

    def key(self) -> str | None:
        return secrets.get(self.name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "model": self.model,
            "note": self.note,
            "auth_header": self.auth_header,
            "auth_prefix": self.auth_prefix,
            "extra_headers": dict(self.extra_headers),
            "extra_body": dict(self.extra_body),
            "context": self.context,
            "models": list(self.models),
            "info": dict(self.info),
            "kind": self.kind,
            "subscription_url": self.subscription_url,
            "subscription_command": self.subscription_command,
            "think": self.think,
            "fast": list(self.fast),
        }


def model_label(p: Provider, mdl: str) -> str:
    """How a model is named on screen: `deepseek:deepseek-chat` for an API, and
    `subscription · anthropic · claude-opus-5` for a plan, whatever the
    provider is called."""
    if p.tier() != "subscription":
        return f"{p.name}:{mdl}"
    owner = str((p.info.get(mdl) or {}).get("owner") or "").strip()
    return " · ".join(b for b in ("subscription", owner, mdl) if b)


FAMILY = re.compile(r"[a-z]{3,20}")


def is_family(word: str) -> bool:
    """Whether `word` reads as a family name and not as a model id."""
    return bool(FAMILY.fullmatch(str(word or "").strip()))


def _scout_fact(model_id: str) -> dict:
    """What the model scout knows of `model_id`, its `family` and `released`
    among the rest."""
    return scout_fact(model_id)


def _name_key(model_id: str, family: str) -> tuple | None:
    """How new `model_id` reads by its name, where the name says it is of
    `family`, or None."""
    last = str(model_id).rsplit("/", 1)[-1].lower()
    parts = re.split(r"[^a-z0-9]+", last)
    if family not in parts:
        return None
    nums = tuple(int(x) for x in parts if x.isdigit() and len(x) < 6)
    dates = [int(x) for x in parts if x.isdigit() and len(x) == 8]
    return (nums, 0 if dates else 1, max(dates, default=0))


def newest_of_family(p: Provider, family: str) -> str:
    """The newest model of `family` that `p` lists, or "" for none."""
    fam = str(family or "").strip().lower()
    if not fam:
        return ""
    by_scout, by_name = [], []
    for mid in p.models or []:
        mid = str(mid)
        key = _name_key(mid, fam)
        fact = _scout_fact(mid)
        said = str(fact.get("family") or "").strip().lower()
        if said and (said == fam or said.endswith("-" + fam)):
            by_scout.append((str(fact.get("released") or ""), key or (), mid))
        if key is not None:
            by_name.append((key, mid))
    if by_scout:
        return max(by_scout)[2]
    return max(by_name)[1] if by_name else ""


def _looks_like_url(s: str) -> bool:
    """Did somebody put the endpoint where the name goes?"""
    t = str(s or "").strip().lower()
    if t.startswith(("http://", "https://")):
        return True
    head = t.split("/", 1)[0]
    return "/" in t and "." in head and " " not in t


def _name_from_url(url: str) -> str:
    """A short name from a host: api.abliteration.ai -> abliteration."""
    host = str(url or "").split("//", 1)[-1].split("/", 1)[0].split(":")[0]
    parts = [p for p in host.lower().split(".") if p]
    parts = [p for p in parts if p not in ("api", "www")]
    if len(parts) >= 2:
        return parts[-2]
    return parts[0] if parts else "provider"


class Providers:
    """Every hosted endpoint this home knows, as one process holds them."""

    def __init__(self) -> None:
        self.items: dict[str, Provider] = {}
        self.active: str | None = None
        self._base_active: str | None = None
        self._active_set = False
        self._base: dict[str, dict] = {}
        # The names this process removed: a reload does not take one
        # back.
        self._dropped: set[str] = set()
        # The file's stat as last read or written, so a refresh with
        # nothing moved reads nothing.
        self._seen: tuple | None = None
        self.load()

    @staticmethod
    def _stat_now() -> tuple | None:
        try:
            st = os.stat(providers_file())
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    @staticmethod
    def _entry(name: str, cfg: dict) -> Provider:
        return Provider(
            name=name,
            base_url=cfg.get("base_url", ""),
            model=cfg.get("model", ""),
            note=cfg.get("note", ""),
            auth_header=cfg.get("auth_header", "Authorization"),
            auth_prefix=cfg.get("auth_prefix", "Bearer "),
            extra_headers=dict(cfg.get("extra_headers", {})),
            extra_body=dict(cfg.get("extra_body", {})),
            context=int(cfg.get("context", 0) or 0),
            models=[str(m) for m in cfg.get("models", []) or []],
            info=dict(cfg.get("info", {}) or {}),
            kind=str(cfg.get("kind", "") or ""),
            subscription_url=str(cfg.get("subscription_url", "") or ""),
            subscription_command=str(
                cfg.get("subscription_command", "") or ""
            ),
            think=str(cfg.get("think", "") or ""),
            fast=[str(m) for m in cfg.get("fast", []) or []],
        )

    def load(self) -> None:
        # config_io reads TOML and falls back to the legacy .json
        # sibling, so an upgrade does not lose your endpoints.
        self._seen = self._stat_now()
        d = config_io.load(providers_file())
        if not d:
            return
        self.active = self._base_active = d.get("_active")
        for name, cfg in d.items():
            if name.startswith("_") or not isinstance(cfg, dict):
                continue
            p = self._entry(name, cfg)
            self.items[name] = p
            self._base[name] = p.to_dict()

    def refresh(self) -> list[str]:
        """Take in the providers another process added since this one last read
        or wrote the file; the names added, in the file's order."""
        now = self._stat_now()
        if now == getattr(self, "_seen", None):
            return []
        d = config_io.load(providers_file())
        self._seen = now
        added: list[str] = []
        dropped = getattr(self, "_dropped", set())
        for name, cfg in d.items():
            if name.startswith("_") or not isinstance(cfg, dict):
                continue
            if name in self.items or name in dropped:
                continue
            p = self._entry(name, cfg)
            self.items[name] = p
            self._base[name] = p.to_dict()
            added.append(name)
        return added

    def _locked(self):
        """The file held against another process's save, by an `flock` on a
        file beside it, for one read-merge-write; a home where the lock cannot
        be made saves without it, as it always did."""
        import contextlib

        @contextlib.contextmanager
        def held():
            fh = None
            try:
                import fcntl

                fh = open(config_dir() / ".providers.lock", "a")  # noqa: SIM115
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            except (OSError, ImportError):
                if fh is not None:
                    fh.close()
                fh = None
            try:
                yield
            finally:
                if fh is not None:
                    fh.close()

        return held()

    def remember_models(
        self, p: Provider, models: list[str], entries: list | None = None
    ) -> None:
        """Keep what an endpoint said it offers, and what each one costs."""
        clean = sorted({str(m).strip() for m in models if str(m).strip()})
        if not clean:
            return
        p.models = clean[:MAX_REMEMBERED]
        if entries:
            facts = model_facts(entries)
            # Only for ids that survived, and only when there is
            # something to say. A declaration survives where the
            # endpoint still says nothing.
            kept = {
                m: d for m, f in (p.info or {}).items() if (d := _declared(f))
            }
            fresh = {m: facts[m] for m in p.models if m in facts and facts[m]}
            for m, decls in kept.items():
                for marker, vals in decls.items():
                    # A declaration survives only where the
                    # endpoint still says nothing.
                    got = fresh.get(m) or {}
                    if any(k in got for k in vals):
                        continue
                    fresh.setdefault(m, {}).update({**vals, marker: True})
            p.info = fresh
        self.save()

    def inventory(self, used: list[str] | None = None) -> str:
        """What is configured, for the model to read."""
        if not self.items:
            return (
                "No hosted providers are configured. "
                "/provider add <name> <url> adds one."
            )
        lines = ["Hosted providers configured here:"]
        for name, p in sorted(self.items.items()):
            mark = " (active)" if name == self.active else ""
            # "using" is only true of the active provider
            if p.model:
                verb = "using " if name == self.active else ""
                on = f" — {verb}{p.model}"
            else:
                on = ""
            lines.append(f"  {name}{mark}{on}")
        # What has been used, not every model a provider offers:
        # openrouter alone lists 400+, and the full catalog belonged in
        # /model, not the frozen prefix.
        if used:
            lines.append("Models you have used: " + ", ".join(used))
        lines.append(
            "Refer to one as provider:model; /model lists every model a "
            "provider offers, and a model id absent here may still be valid."
        )
        return "\n".join(lines)

    def save(self) -> None:
        config_dir().mkdir(parents=True, exist_ok=True)
        base = getattr(self, "_base", {})
        with self._locked():
            d: dict[str, Any] = config_io.load(providers_file())
            mine = {n: p.to_dict() for n, p in self.items.items()}
            for name, entry in mine.items():
                if base.get(name) != entry:
                    d[name] = entry
            for name in base:
                if name not in mine:
                    d.pop(name, None)
            chose = getattr(self, "_active_set", False) or (
                self.active != getattr(self, "_base_active", None)
            )
            if chose or "_active" not in d:
                d["_active"] = self.active
            config_io.save(providers_file(), d, _HEADER)
            # This file names endpoints but never holds a key.
            # Still owner-only, because a base_url can be internal.
            try:
                providers_file().chmod(0o600)
            except OSError:
                pass
            self._seen = self._stat_now()
        self._base = mine
        self._base_active = self.active
        self._active_set = False
        try:
            from yvsai.core import livereload

            if self is globals().get("providers"):
                livereload.note(("providers",))
        except Exception:  # noqa: BLE001
            pass

    def add(
        self, name: str, base_url: str = "", model: str = "", note: str = ""
    ) -> Provider:
        """Register an endpoint, or update one already registered."""
        existing = self.items.get(name)
        getattr(self, "_dropped", set()).discard(name)
        url = (
            base_url
            or (existing.base_url if existing else "")
            or KNOWN.get(name, "")
            or listed_provider(name).get("api", "")
        )
        if not url:
            # A URL where the name goes. The generic answer is true
            # and cannot help.
            if _looks_like_url(name):
                guess = _name_from_url(name)
                raise ValueError(
                    f"the first word is the NAME to call it by, not the "
                    f"URL — try: /provider add {guess} {name.rstrip('/')}"
                )
            raise ValueError(
                f"no base_url given and {name!r} is not a known "
                f"provider ({', '.join(sorted(KNOWN))})"
            )
        if existing is not None:
            existing.base_url = normalise_root(url)
            if model:
                existing.model = model
            if note:
                existing.note = note
            self.save()
            return existing
        p = Provider(
            name=name, base_url=normalise_root(url), model=model, note=note
        )
        self.items[name] = p
        self.save()
        return p

    def resolve(self, name: str) -> str | None:
        """The provider this name means, or None if it means none of them."""
        want = str(name or "").strip()
        if not want:
            return None
        if want in self.items:
            return want
        low = want.lower()
        for known in self.items:
            if known.lower() == low:
                return known
        return None

    def remove(self, name: str) -> None:
        self.items.pop(name, None)
        if not hasattr(self, "_dropped"):
            self._dropped = set()
        self._dropped.add(name)
        secrets.delete(name)
        if self.active == name:
            self.active = None
        self.save()

    def use(self, name: str) -> Provider:
        if name not in self.items:
            raise KeyError(name)
        self.active = name
        self._active_set = True
        self.save()
        return self.items[name]

    def names(self) -> list[str]:
        """Every name worth offering, each once."""
        return list(dict.fromkeys(list(self.items) + list(KNOWN)))

    def current(self) -> Provider | None:
        return self.items.get(self.active or "")

    # -- probing ----------------------------------------------------------

    @staticmethod
    def model_entries(
        p: Provider,
        timeout: int = 20,
        key: str | None = None,
        path: str = "models",
    ) -> list:
        """The raw /models payload, for anything that needs more than ids."""
        req = urllib.request.Request(f"{p.base_url}/{path}")
        for h, v in p.extra_headers.items():
            req.add_header(h, v)
        k = key if key is not None else p.key()
        if k and p.auth_header:
            req.add_header(p.auth_header, f"{p.auth_prefix}{k}")
        with _open_listing(req, timeout) as r:
            d = json.load(r)
        items = d.get("data") or d.get("models") or []
        return [m for m in items if isinstance(m, dict)]

    @staticmethod
    def ids_from(entries: list) -> list[str]:
        """The ids in a /models response, in the order it gave them."""
        out = []
        for m in entries or []:
            mid = (
                m.get("id") or m.get("name") if isinstance(m, dict) else str(m)
            )
            if mid:
                out.append(str(mid))
        return out

    @staticmethod
    def list_models(p: Provider, timeout: int = 20) -> list[str]:
        req = urllib.request.Request(f"{p.base_url}/models")
        for h, v in p.extra_headers.items():
            req.add_header(h, v)
        if (k := p.key()) and p.auth_header:
            req.add_header(p.auth_header, f"{p.auth_prefix}{k}")
        with _open_listing(req, timeout) as r:
            d = json.load(r)
        items = d.get("data") or d.get("models") or []
        out = []
        for m in items:
            mid = (
                m.get("id") or m.get("name") if isinstance(m, dict) else str(m)
            )
            if mid:
                out.append(mid)
        return sorted(out)

    @staticmethod
    def test(p: Provider, timeout: int = 30) -> tuple[bool, str]:
        """Cheapest possible auth check."""
        try:
            models = Providers.list_models(p, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read(400).decode(errors="replace")
            except Exception:  # noqa: BLE001
                pass
            if k := p.key():
                body = body.replace(k, redact(k))
            hint = {
                401: " — key rejected",
                403: " — key lacks access",
                404: " — is the base_url right?",
            }.get(e.code, "")
            return False, f"HTTP {e.code}{hint}  {body[:160]}"
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if k := p.key():
                msg = msg.replace(k, redact(k))
            return False, msg[:200]
        return True, f"{len(models)} model(s)"


providers = Providers()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is answered as the status it is, never followed."""

    def redirect_request(self, *a, **kw):  # noqa: ARG002
        return None


_KEYED: urllib.request.OpenerDirector | None = None


def _keyed() -> urllib.request.OpenerDirector:
    global _KEYED
    if _KEYED is None:
        _KEYED = urllib.request.build_opener(_NoRedirect)
    return _KEYED


def _open_listing(req: urllib.request.Request, timeout):
    """Open a model list."""
    if req.header_items():
        return _keyed().open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


CHECK_WALL = 10.0


@dataclass
class KeyCheck:
    """What asking an endpoint's model list with a pasted key came to."""

    ok: bool | None
    models: list[str]
    said: str
    entries: list = field(default_factory=list)


def check_key(
    name: str,
    key: str,
    *,
    base_url: str = "",
    timeout: float = CHECK_WALL,
    stop=None,
) -> KeyCheck:
    """Ask `name`'s model list with `key`, before the key is kept."""
    secret = clean_secret(key or "")
    if not secret:
        return KeyCheck(None, [], "Nothing was pasted")
    have = providers.items.get(name)
    url = base_url or (have.base_url if have else "") or KNOWN.get(name, "")
    if not url:
        return KeyCheck(None, [], f"{name} has no address to ask")
    p = Provider(name=name, base_url=normalise_root(url))
    if have is not None:
        p.auth_header = have.auth_header
        p.auth_prefix = have.auth_prefix
        p.extra_headers = dict(have.extra_headers)
    host = urllib.parse.urlsplit(p.base_url).hostname or p.base_url
    preset = PRESETS.get(name)
    path = (preset.check_path if preset else "") or "models"
    box: dict = {}

    def ask() -> None:
        try:
            box["entries"] = Providers.model_entries(
                p, timeout=max(1, math.ceil(timeout)), key=secret, path=path
            )
        except urllib.error.HTTPError as e:
            box["status"] = e.code
            try:
                e.close()
            except Exception:  # noqa: BLE001
                pass
        except (ValueError, TypeError, AttributeError):
            box["shape"] = True
        except Exception:  # noqa: BLE001
            box["unreached"] = True

    worker = threading.Thread(target=ask, daemon=True, name="key-check")
    worker.start()
    end = time.monotonic() + float(timeout)
    while worker.is_alive():
        if stop is not None and stop():
            return KeyCheck(None, [], "Stopped before an answer came")
        left = end - time.monotonic()
        if left <= 0:
            return KeyCheck(
                None, [], f"{host} did not answer in {float(timeout):g} s"
            )
        worker.join(min(0.1, left))
    if stop is not None and stop():
        return KeyCheck(None, [], "Stopped before an answer came")
    if "status" in box:
        if box["status"] in (401, 403):
            return KeyCheck(False, [], "This key was refused")
        if 300 <= box["status"] < 400:
            return KeyCheck(
                None,
                [],
                f"{host} answered with a redirect, and a key is never sent "
                "on to another address, so the key could not be checked",
            )
        if box["status"] == 404:
            # The list is not there: Qwen, Z.ai, Cohere, Fireworks
            # and Nous document none on their OpenAI-shaped roots,
            # and a missing path says nothing of the key.
            return KeyCheck(
                None,
                [],
                f"{host} has no model list, so the key is not checked",
            )
        return KeyCheck(
            None,
            [],
            f"{host} answered HTTP {box['status']}, so the key could not "
            "be checked",
        )
    if box.get("unreached"):
        return KeyCheck(None, [], f"{host} could not be reached")
    if "entries" not in box:
        return KeyCheck(
            None,
            [],
            f"{host} answered with something that is not a model list",
        )
    entries = box["entries"]
    models = sorted({m.strip() for m in Providers.ids_from(entries) if m})
    if not models:
        return KeyCheck(
            True, [], "✓ The key works, but it lists no models", entries
        )
    n = len(models)
    said = f"✓ {n} model{'' if n == 1 else 's'}"
    if preset is not None and preset.public_list:
        said += " · the list answers without a key, so the key is tried "
        said += "at the first message"
    return KeyCheck(True, models, said, entries)
