"""What a plugin's manifest says about how it installs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import zipfile
from pathlib import Path

from yvsai.store.skills import scrubbed, unprintable

_HEX = re.compile(r"#[0-9A-Fa-f]{6}")
_SHORT = 120
_PROMPT = 300
_PROMPTS = 6
_HOSTS = 64
# A bundle's own manifest; real ones are a few kilobytes.
_BUNDLE_MANIFEST_MAX = 1_000_000
BUNDLE_EXT = (".mcpb", ".dxt")
_CHANNEL_KEYS = frozenset({"server", "displayName", "userConfig"})
# A dependency in its object form.
_DEP_KEYS = frozenset({"name", "marketplace", "version"})


def _text(value, n: int = _SHORT) -> str:
    """Display text: one line, scrubbed, capped; "" for what is not."""
    if not isinstance(value, str):
        return ""
    text = scrubbed(" ".join(value.split()))
    return text if len(text) <= n else text[: n - 1] + "…"


def _vendor(m: dict) -> dict:
    ext = m.get("extensions")
    v = ext.get("com.openai") if isinstance(ext, dict) else None
    return v if isinstance(v, dict) else {}


def _face(m: dict) -> dict:
    """The top wins."""
    out: dict = {}
    for face in (_vendor(m).get("interface"), m.get("interface")):
        if isinstance(face, dict):
            out.update(face)
    return out


def read(r) -> None:
    """Every key above into `r.plan`."""
    m = r.manifest if isinstance(r.manifest, dict) else {}
    _dependencies(r, m)
    _default_enabled(r, m)
    _network(r, m)
    _interface(r, m)
    _bundle_config(r)
    _channels(r, m)


def _dependencies(r, m: dict) -> None:
    from yvsai.store.plugins.manifest import name_refusal

    if "dependencies" not in m:
        return
    raw = m["dependencies"]
    if not isinstance(raw, list):
        r.problem("the manifest's dependencies is not a list")
        return
    out: list[tuple[str, str, str]] = []
    for item in raw:
        if isinstance(item, str):
            name, _, market = item.partition("@")
            version = ""
            if "@" in item and not market:
                r.problem(
                    f"the dependency {_text(item)!r} names no marketplace"
                )
                continue
        elif isinstance(item, dict) and set(item) <= _DEP_KEYS:
            name = item.get("name")
            market = item.get("marketplace") or ""
            version = item.get("version") or ""
            if not all(isinstance(x, str) for x in (name, market, version)):
                r.problem(
                    "a dependency's name, marketplace or version is not text"
                )
                continue
        else:
            r.problem(
                "a dependency is neither a name nor an object of name, "
                "marketplace and version"
            )
            continue
        why = name_refusal(name) or (market and name_refusal(market))
        if why:
            r.problem(f"the dependency {_text(str(name))!r}: {why}")
            continue
        if unprintable(version) or len(version) > 64:
            r.problem(f"the dependency {name}'s version is not a version")
            continue
        if name == r.plan.name and market in ("", None):
            r.problem(f"{name} names itself as a dependency")
            continue
        dep = (name, market, version)
        if dep not in out:
            out.append(dep)
    r.plan.dependencies = out


def _default_enabled(r, m: dict) -> None:
    if "defaultEnabled" not in m:
        return
    v = m["defaultEnabled"]
    if not isinstance(v, bool):
        r.problem("the manifest's defaultEnabled is not true or false")
        return
    r.plan.default_enabled = v


def _network(r, m: dict) -> None:
    if "network" not in m:
        return
    net = m["network"]
    hosts = net.get("hosts") if isinstance(net, dict) else None
    if not isinstance(net, dict) or (
        "hosts" in net and not isinstance(hosts, list)
    ):
        r.problem("the manifest's network is not an object with a hosts list")
        return
    out = []
    for h in hosts or []:
        text = _text(h, 255)
        if text and text not in out:
            out.append(text)
    if len(out) > _HOSTS:
        r.problem(
            f"the manifest's network lists more than {_HOSTS} hosts, more "
            "than a card can name"
        )
        return
    r.plan.network_hosts = out


def _interface(r, m: dict) -> None:
    face = _face(m)
    plan = r.plan
    plan.display_name = _text(m.get("displayName")) or _text(
        face.get("displayName")
    )
    plan.category = _text(face.get("category") or m.get("category"), 40)
    colour = face.get("brandColor")
    if isinstance(colour, str) and _HEX.fullmatch(colour.strip()):
        plan.brand_color = colour.strip().upper()
    elif colour is not None:
        r.unused("brandColor: not a #RRGGBB colour, left out")
    logo = face.get("logo")
    if logo is not None:
        p = r.manifest_path("logo", logo)
        if p is not None:
            plan.logo = r.rel(p)
    prompts = face.get("defaultPrompt")
    if isinstance(prompts, str):
        prompts = [prompts]
    if isinstance(prompts, list):
        plan.default_prompts = [
            t for t in (_text(x, _PROMPT) for x in prompts) if t
        ][:_PROMPTS]
    skill = m.get("onboardingSkill", _vendor(m).get("onboardingSkill"))
    if skill is not None:
        p = r.manifest_path("onboardingSkill", skill)
        if p is not None:
            folder = p.parent if p.name == "SKILL.md" else p
            held = {Path(f).resolve().parent: n for n, f in plan.skills}
            name = held.get(folder.resolve())
            if name:
                plan.onboarding_skill = name
            else:
                r.unused(
                    "onboardingSkill: names no skill this plugin loads, "
                    "left out"
                )


def _channels(r, m: dict) -> None:
    from yvsai.store.plugins.manifest import _CONFIG_KEY

    if "channels" not in m:
        return
    raw = m["channels"]
    if not isinstance(raw, list):
        r.problem("the manifest's channels is not a list")
        return
    out = []
    for entry in raw:
        if not isinstance(entry, dict):
            r.problem("a channel is not an object")
            continue
        extra = set(entry) - _CHANNEL_KEYS
        if extra:
            r.problem(
                "a channel has keys it may not: "
                + ", ".join(sorted(_text(str(k), 40) for k in extra))
            )
            continue
        server = entry.get("server")
        if not isinstance(server, str) or server not in r.plan.servers:
            r.problem(
                f"a channel names the server {_text(str(server))!r}, which "
                "this plugin does not have"
            )
            continue
        cfg = entry.get("userConfig") or {}
        if not isinstance(cfg, dict):
            r.problem(f"channel {server}'s userConfig is not an object")
            continue
        for key, spec in cfg.items():
            if not _CONFIG_KEY.fullmatch(str(key)) or not isinstance(
                spec, dict
            ):
                r.problem(
                    f"channel {server}'s setting {_text(str(key))!r} is not "
                    "a variable name with an object"
                )
                continue
            if key in r.plan.user_config:
                r.problem(f"channel {server}'s setting {key} is asked twice")
                continue
            r.plan.user_config[key] = spec
        name = _text(entry.get("displayName"), 40) or server
        out.append({"server": server, "name": name})
    r.plan.channels = out


def is_bundle(value) -> bool:
    return isinstance(value, str) and value.lower().endswith(BUNDLE_EXT)


def take_bundles(r, value):
    """`mcpServers` with its bundles taken out and read into `r.bundle_servers`
    and `r.bundle_config`; what is left is read as before (a JSON file's path,
    or the inline map)."""
    if isinstance(value, dict):
        return value
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list):
        return value
    rest = []
    for v in items:
        if not is_bundle(v):
            rest.append(v)
            continue
        if re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", v.strip()):
            r.problem(
                f"the MCP bundle at the address {_text(v, 80)!r} is not "
                "fetched: a bundle is code, and a plugin's code is read "
                "only from inside its own folder, where its digest holds it"
            )
            continue
        p = r.manifest_path("mcpServers", v)
        if p is not None:
            _read_bundle(r, p)
    if isinstance(value, str):
        return rest[0] if rest else []
    return rest


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_bundle(r, p: Path) -> None:
    from yvsai.store.plugins.manifest import MAX_NAME, _COMPONENT

    rel = r.rel(p)
    real = r.contained(p)
    try:
        st = os.lstat(real) if real is not None else None
    except OSError:
        st = None
    if st is None or not stat.S_ISREG(st.st_mode):
        r.problem(f"{rel}: an MCP bundle that is not a regular file")
        return
    try:
        with zipfile.ZipFile(real) as z:
            info = z.getinfo("manifest.json")
            if info.file_size > _BUNDLE_MANIFEST_MAX:
                raise ValueError("its manifest.json is too large")
            data = json.loads(z.read(info).decode("utf-8").lstrip("﻿"))
        sha = _sha256(real)
    except KeyError:
        r.problem(f"{rel}: an MCP bundle with no manifest.json")
        return
    except (OSError, ValueError, zipfile.BadZipFile, RecursionError) as e:
        r.problem(f"{rel}: not an MCP bundle this program reads ({e})")
        return
    server = data.get("server") if isinstance(data, dict) else None
    cfg = server.get("mcp_config") if isinstance(server, dict) else None
    if not isinstance(cfg, dict) or not isinstance(cfg.get("command"), str):
        r.problem(f"{rel}: its manifest.json names no server to run")
        return
    # Linux's own entry over the rest, as the bundle format has it.
    over = cfg.get("platform_overrides")
    if isinstance(over, dict) and isinstance(over.get("linux"), dict):
        cfg = {**cfg, **over["linux"]}
    stem = p.name.rsplit(".", 1)[0]
    name = data.get("name")
    key = (
        name
        if isinstance(name, str)
        and len(name) <= MAX_NAME
        and _COMPONENT.fullmatch(name)
        else stem
    )
    if not _COMPONENT.fullmatch(stem):
        stem = "bundle"
    folder = f"{stem}-{sha[:12]}"
    here = "${CLAUDE_PLUGIN_DATA}/mcpb/" + folder

    def put(v):
        if isinstance(v, str):
            return (
                v.replace("${__dirname}", here)
                .replace("${/}", "/")
                .replace("${pathSeparator}", "/")
            )
        if isinstance(v, list):
            return [put(x) for x in v]
        if isinstance(v, dict):
            return {k: put(x) for k, x in v.items()}
        return v

    spec = {"command": put(cfg["command"])}
    if isinstance(cfg.get("args"), list):
        spec["args"] = [put(str(a)) for a in cfg["args"]]
    if isinstance(cfg.get("env"), dict):
        spec["env"] = {str(k): put(str(v)) for k, v in cfg["env"].items()}
    if not hasattr(r, "bundle_servers"):
        r.bundle_servers, r.bundle_config = {}, {}
    r.bundle_servers[key] = spec
    r.plan.bundles[key] = {"path": rel, "sha256": sha, "dir": folder}
    asked = data.get("user_config")
    if isinstance(asked, dict):
        for k, v in asked.items():
            if isinstance(v, dict):
                r.bundle_config[str(k)] = v


def _bundle_config(r) -> None:
    """A bundle's own `user_config`, asked as the plugin's `userConfig` is: its
    values substitute into the bundle server's `env`, which reads them by the
    same `${user_config.KEY}`."""
    from yvsai.store.plugins.manifest import _CONFIG_KEY

    for key, spec in getattr(r, "bundle_config", {}).items():
        if not _CONFIG_KEY.fullmatch(key):
            r.problem(
                f"a bundle's setting {_text(key)!r} is not a variable name"
            )
            continue
        if key in r.plan.user_config:
            r.problem(
                f"a bundle's setting {key} is one the plugin asks for too"
            )
            continue
        r.plan.user_config[key] = spec
