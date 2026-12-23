"""One source becomes one pinned recipe, and the program writes the command."""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

# The resolver's own pattern for ${secret:…} and ${env:…}.
from yvsai.mcp.config import REF as _REF
from yvsai.store.skills import scrubbed, unprintable

REGISTRY = "https://registry.modelcontextprotocol.io/v0/servers/"
NPM = "https://registry.npmjs.org/"
PYPI = "https://pypi.org/pypi/"
HOSTS = frozenset(
    {"registry.modelcontextprotocol.io", "registry.npmjs.org", "pypi.org"}
)
MAX_RECORD = 1 << 20

# A server's name prefixes its tools as `<server>__<tool>`
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,39}$")
_NPM_NAME = re.compile(
    r"^(@[A-Za-z0-9][A-Za-z0-9._~-]*/)?[A-Za-z0-9][A-Za-z0-9._~-]*$"
)
_PYPI_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_VERSION = re.compile(r"^[0-9][0-9A-Za-z.+_-]*$")
_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/-]*$")
_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REGISTRY_NAME = re.compile(
    r"^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+/[A-Za-z0-9][A-Za-z0-9._-]*$"
)
_SHORTHAND = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$")
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\{([A-Za-z_]\w*)\}")
_LOOPBACK_PORT = re.compile(r"^127\.0\.0\.1:\d{1,5}:\d{1,5}(/tcp)?$")

# Variables a launcher, a loader or an interpreter reads for itself. A stdio
# server is launched unfenced with its env on top of the user's.
_STEERS = frozenset(
    {
        "PATH",
        "HOME",
        "SHELL",
        "ENV",
        "BASH_ENV",
        "IFS",
        "SHELLOPTS",
        "NODE_OPTIONS",
        "NODE_PATH",
        "NODE_EXTRA_CA_CERTS",
        "NODE_TLS_REJECT_UNAUTHORIZED",
        "PERL5OPT",
        "PERL5LIB",
        "RUBYOPT",
    }
)
_STEERS_PREFIX = (
    "LD_",
    "DYLD_",
    "NPM_CONFIG_",
    "PYTHON",
    "UV_",
    "PIP_",
    "DOCKER_",
    "BUN_",
    "GIT_",
)

# What a docker launch keeps of a record's runtime arguments.
_DOCKER_OWN = frozenset({"-i", "--interactive", "--rm"})


# The header a bearer token rides in; an answer under this name goes to the key
# /mcp token uses, `mcp.<server>`.
TOKEN = "Authorization"


class Refused(Exception):
    """A source this program will not turn into a recipe, in a sentence."""


@dataclass
class Need:
    """A value the user supplies at install: a key, a path."""

    name: str
    secret: bool = False
    required: bool = False
    where: str = "env"  # env | header
    description: str = ""


@dataclass
class Recipe:
    name: str
    kind: str  # stdio | http
    command: str = ""
    args: list[str] = field(default_factory=list)
    url: str = ""
    env: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    version: str = ""
    record: str = ""  # the registry name, when one answered for it
    publisher: str = ""
    repository: str = ""
    source: str = ""  # registry | npm | pypi | docker | url | paste | command
    needs: list[Need] = field(default_factory=list)
    optional: list[Need] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    image: str = ""
    passes: list[str] = field(default_factory=list)
    cwd: str = ""
    timeout: float = 0.0
    disabled: bool = False
    disabled_tools: list[str] = field(default_factory=list)
    token: str = ""  # a ${secret:…} reference, carried as written
    preset: dict[str, str] = field(default_factory=dict)

    def argv(self) -> list[str]:
        return [self.command] + list(self.args)

    def spec(self, given: dict[str, str], scope: str = "everywhere"):
        """(ServerSpec, secrets): what goes into mcp.json for this recipe with
        the user's answers, and the keyring entries the secrets go to."""
        from yvsai.mcp.config import ServerSpec, secret_name

        asked = {n.name: n for n in self.needs + self.optional}
        given = {**self.preset, **given}
        env, headers = dict(self.env), dict(self.headers)
        token, secrets, args = self.token, {}, list(self.args)
        for key, n in asked.items():
            value = str(given.get(key) or "")
            if not value:
                continue
            if (
                n.where == "header"
                and n.secret
                and key.lower() == "authorization"
            ):
                # The key /mcp token uses, so a later one
                # replaces it; the transport adds the Bearer
                # itself.
                ref = secret_name(self.name, scope)
                token = "${secret:" + ref + "}"
                secrets[ref] = value.removeprefix("Bearer ").strip()
                continue
            slot = headers if n.where == "header" else env
            if n.secret:
                ref = secret_name(self.name, scope, key)
                slot[key] = "${secret:" + ref + "}"
                secrets[ref] = value
            else:
                slot[key] = value
        if self.image and self.image in args:
            at = args.index(self.image)
            for var in self.passes:
                if var in env:
                    args[at:at] = ["-e", var]
                    at += 2
        stdio = self.kind == "stdio"
        spec = ServerSpec(
            name=self.name,
            command=self.command,
            args=args,
            env=env if stdio else {},
            cwd=self.cwd if stdio else "",
            url=self.url,
            headers=headers if not stdio else {},
            token=token if not stdio else "",
            disabled=self.disabled,
            timeout=self.timeout,
            disabled_tools=frozenset(self.disabled_tools),
            scope="project" if scope == "project" else "",
        )
        return spec, secrets


@dataclass
class Plan:
    recipes: list[Recipe] = field(default_factory=list)
    error: str = ""


def allowed_host(url: str) -> bool:
    """Whether a hop may go to `url`: https, and one of the three hosts a plan
    reads."""
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "") in HOSTS


def _fetch(url: str) -> bytes:
    """The program's own download door, held to the three hosts and to a public
    address at every hop."""
    from yvsai.core import fetching
    from yvsai.store.skill_install import public_hop

    def hop(u: str) -> bool:
        return allowed_host(u) and public_hop(u)

    return fetching.download(url, on_hop=hop, timeout=20, max_bytes=MAX_RECORD)


def plan(
    source: str,
    *,
    fetch=None,
    who: str = "person",
    name: str | None = None,
) -> Plan:
    """What installing `source` would write, decided and not done."""
    fetch = fetch or _fetch
    text = (source or "").strip()

    def build() -> list[Recipe]:
        if not text:
            raise Refused("name a server to install")
        if text.startswith("{"):
            if who == "model":
                raise Refused(
                    "a pasted config is the person's to paste with /mcp "
                    "paste; name the server instead — a registry name, "
                    "npm:…, pypi:…, docker:… or its https address"
                )
            return _paste(text, fetch)
        if unprintable(text):
            raise Refused("the source holds a control character")
        return [_one(text, fetch, who)]

    return _finish(build, name)


def plan_command(
    argv: list[str], *, fetch=None, name: str | None = None
) -> Plan:
    """A user's own command, as `/mcp add` was given it: run as written, with
    an unpinned npx or uvx package pinned."""
    fetch = fetch or _fetch

    def build() -> list[Recipe]:
        if any(unprintable(a) for a in argv):
            raise Refused("the command holds a control character")
        return [_command(list(argv), fetch, source="command")]

    return _finish(build, name)


def _finish(build, name: str | None) -> Plan:
    try:
        if name is not None and not NAME.match(name):
            raise Refused(
                f"{scrubbed(name)!r} cannot name a server: letters, digits "
                f"and single dashes, up to forty"
            )
        recipes = build()
    except Refused as e:
        # Errors and notes quote the record, and both are drawn on a
        # card a line each.
        return Plan(error=scrubbed(str(e)))
    except OSError as e:
        return Plan(
            error=scrubbed(f"could not read what the source names: {e}")
        )
    if name is not None:
        if len(recipes) != 1:
            return Plan(error="a name is for one server, and this is several")
        recipes[0].name = name
    for r in recipes:
        r.notes = [scrubbed(n) for n in r.notes]
        bad = _unfit(r)
        if bad:
            return Plan(error=bad)
    return Plan(recipes=recipes)


def _one(text: str, fetch, who: str) -> Recipe:
    low = text.lower()
    if low.startswith("npm:"):
        return _npm(text[4:], fetch)
    if low.startswith("pypi:"):
        return _pypi(text[5:], fetch)
    if low.startswith(("docker:", "oci:")):
        return _docker(text.split(":", 1)[1])
    if text.startswith("@") and "/" in text and " " not in text:
        return _npm(text, fetch)
    if low.startswith(("https://", "http://")):
        if low.startswith("http://") and who == "model":
            raise Refused(
                "plain http is the person's to add; a server the model "
                "installs is reached over https"
            )
        return _link(text, fetch)
    if any(c.isspace() for c in text):
        if who == "model":
            raise Refused(
                "a command line is the person's to add with /mcp add; "
                "name the server or its package instead"
            )
        return _command(shlex_split(text), fetch, source="command")
    if _REGISTRY_NAME.match(text):
        return _registry(text, fetch)
    if _SHORTHAND.match(text):
        owner, repo = text.split("/", 1)
        return _github(owner, repo, fetch)
    raise Refused(
        f"{text!r} is not a name this program can read: give a registry "
        f"name (io.github.owner/server), npm:<package>, pypi:<package>, "
        f"docker:<image:tag> or the server's https address"
    )


def shlex_split(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError as e:
        raise Refused(f"the command line does not parse: {e}") from None


# -- the registry ---------------------------------------------------------


# What a record may expand to.
MAX_EXPANDED = 16 << 20


def _inflate(raw: bytes, what: str) -> bytes:
    """Read by the magic number, since `download()` returns no headers, and
    through a decompressor with a ceiling, since a stranger's few bytes can
    expand to gigabytes."""
    if not raw.startswith(b"\x1f\x8b"):
        return raw
    import zlib

    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = d.decompress(raw, MAX_EXPANDED + 1)
    except zlib.error:
        raise Refused(f"{what} answered with a broken gzip stream") from None
    if len(out) > MAX_EXPANDED or d.unconsumed_tail:
        raise Refused(f"{what}'s answer is too large to be a record")
    return out


def _read_json(fetch, url: str, what: str):
    raw = _inflate(fetch(url), what)
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except (json.JSONDecodeError, AttributeError):
        raise Refused(
            f"{what} answered with something that is not JSON"
        ) from None


def _missing(e: OSError) -> bool:
    return "404" in str(e)


def _registry(name: str, fetch, link: str = "") -> Recipe:
    url = REGISTRY + quote(name, safe="") + "/versions/latest"
    try:
        doc = _read_json(fetch, url, "the MCP registry")
    except OSError as e:
        if _missing(e):
            raise Refused(
                f"the MCP registry has no server named {name}"
            ) from None
        raise
    server = doc.get("server") if isinstance(doc, dict) else None
    if not isinstance(server, dict) or server.get("name") != name:
        raise Refused(f"the MCP registry did not answer for {name}")
    meta = (doc.get("_meta") or {}).get(
        "io.modelcontextprotocol.registry/official"
    ) or {}
    status = str(meta.get("status") or "active")
    notes: list[str] = []
    if status == "deleted":
        raise Refused(f"{name} was deleted from the MCP registry")
    if status == "deprecated":
        notes.append(f"{name} is marked deprecated in the MCP registry")
    repo = str((server.get("repository") or {}).get("url") or "")
    if link and _norm(repo) != _norm(link):
        raise Refused(
            f"the registry's {name} names its source as {repo or 'nothing'}, "
            f"not {link}, so it is not taken for it"
        )
    publisher = name.split("/", 1)[0]
    for pkg in server.get("packages") or []:
        if not isinstance(pkg, dict):
            continue
        if pkg.get("registryType") not in ("npm", "pypi", "oci"):
            continue
        if (pkg.get("transport") or {}).get("type", "stdio") != "stdio":
            continue
        r = _from_package(pkg, name, notes)
        break
    else:
        r = _from_remotes(server.get("remotes") or [], name, notes)
    r.publisher, r.repository, r.source = publisher, repo, "registry"
    r.record = name
    return r


def _norm(url: str) -> str:
    return url.strip().lower().rstrip("/").removesuffix(".git").rstrip("/")


def _github(owner: str, repo: str, fetch) -> Recipe:
    repo = repo.removesuffix(".git")
    link = f"https://github.com/{owner}/{repo}"
    try:
        return _registry(f"io.github.{owner}/{repo}", fetch, link=link)
    except Refused as e:
        if "has no server named" not in str(e):
            raise
    raise Refused(
        f"no published recipe for github.com/{owner}/{repo}: the MCP "
        f"registry has no io.github.{owner}/{repo}, and a repository is "
        f"not built here. If it is published to npm or PyPI, name the "
        f"package (npm:… or pypi:…)"
    )


def _from_remotes(remotes, name: str, notes: list[str]) -> Recipe:
    sse = False
    for rem in remotes:
        if not isinstance(rem, dict):
            continue
        kind = rem.get("type")
        if kind == "sse":
            sse = True
            continue
        if kind != "streamable-http":
            continue
        url = str(rem.get("url") or "")
        if "{" in url:
            raise Refused(
                f"{name}'s address has a part to fill in ({url}); give the "
                f"address itself"
            )
        if not url.lower().startswith("https://"):
            continue
        r = Recipe(name=_short(name), kind="http", url=url, notes=notes)
        for h in rem.get("headers") or []:
            if isinstance(h, dict) and h.get("name"):
                r.needs.append(
                    Need(
                        name=str(h["name"]),
                        secret=bool(h.get("isSecret")),
                        required=bool(h.get("isRequired")),
                        where="header",
                        description=scrubbed(str(h.get("description") or "")),
                    )
                )
        return r
    if sse:
        raise Refused(
            f"{name} offers only an old SSE address, which this program "
            f"does not speak; it speaks streamable HTTP"
        )
    raise Refused(f"{name} publishes no package or address this program runs")


def _from_package(pkg: dict, name: str, notes: list[str]) -> Recipe:
    kind = pkg["registryType"]
    ident = str(pkg.get("identifier") or "")
    version = str(pkg.get("version") or "")
    needs, optional, declared = _declare(
        pkg.get("environmentVariables") or [], notes
    )
    r = Recipe(name=_short(name), kind="stdio", notes=notes)
    r.needs, r.optional = needs, optional
    rest = _package_args(pkg.get("packageArguments") or [], declared, notes)
    runtime = [
        a for a in pkg.get("runtimeArguments") or [] if isinstance(a, dict)
    ]
    if kind == "npm":
        if not _NPM_NAME.match(ident) or not _VERSION.match(version):
            raise Refused(
                f"{name}'s npm package {ident!r}@{version!r} is not a pinned name"
            )
        for a in runtime:
            if a.get("name") in ("-y", "--yes"):
                continue
            notes.append(f"left out the record's launcher argument {_said(a)}")
        r.command, r.version = "npx", version
        r.args = ["-y", f"{ident}@{version}"] + rest
    elif kind == "pypi":
        if not _PYPI_NAME.match(ident) or not _VERSION.match(version):
            raise Refused(
                f"{name}'s PyPI package {ident!r}=={version!r} is not a pinned name"
            )
        entry = ident
        for a in runtime:
            value = str(a.get("value") or "")
            if (
                a.get("type") == "positional"
                and _PYPI_NAME.match(value)
                and entry == ident
            ):
                entry = value
                continue
            notes.append(f"left out the record's launcher argument {_said(a)}")
        r.command, r.version = "uvx", version
        r.args = ["--from", f"{ident}=={version}", entry] + rest
    else:
        # Most records carry the tag in the identifier; some put it in
        # `version` and leave the identifier bare.
        _, tag, digest = _image_parts(ident)
        image = _image(
            ident if tag or digest or not version else f"{ident}:{version}"
        )
        flags = _docker_flags(runtime, declared, r, notes)
        r.passes += [n.name for n in declared.values()]
        r.command, r.image = "docker", image
        r.args = ["run", "-i", "--rm"] + flags + [image] + rest
        r.version = _pin_note(image, notes)
    return r


def _said(a: dict) -> str:
    bits = [str(a.get("name") or ""), str(a.get("value") or "")]
    return "`" + scrubbed(" ".join(b for b in bits if b)) + "`"


def _declare(envs, notes: list[str]):
    """The record's variables, split into what the card asks for (a secret, or
    a value the server cannot run without) and what it lists as optional."""
    needs: list[Need] = []
    optional: list[Need] = []
    declared: dict[str, Need] = {}
    for e in envs:
        if not isinstance(e, dict):
            continue
        n = _need(
            str(e.get("name") or ""),
            notes,
            secret=bool(e.get("isSecret")),
            required=bool(e.get("isRequired")),
            description=str(e.get("description") or ""),
        )
        if n is None:
            continue
        declared[n.name] = n
        (needs if n.secret or n.required else optional).append(n)
    return needs, optional, declared


def _need(var: str, notes: list[str], **kw) -> Need | None:
    """The one door a variable from a record passes to become something the
    card asks for: a real name, and never one that steers the launcher."""
    if not _ENV_NAME.match(var):
        notes.append(f"left out a variable whose name is not one: {var!r}")
        return None
    if _steers(var):
        notes.append(
            f"left out the record's {var}: it changes how the launcher "
            f"itself runs, and is never asked for"
        )
        return None
    kw["description"] = scrubbed(kw.get("description") or "")
    return Need(name=var, **kw)


def _steers(var: str) -> bool:
    up = var.upper()
    return up in _STEERS or up.startswith(_STEERS_PREFIX)


def _package_args(
    args, declared: dict[str, Need], notes: list[str]
) -> list[str]:
    """The server program's own arguments."""
    out: list[str] = []
    for a in args:
        if not isinstance(a, dict):
            continue
        value = str(a.get("value") or a.get("default") or "")
        holes = _holes(value)
        variables = a.get("variables") or {}
        if holes:
            filled = value
            for hole in holes:
                spec = (
                    variables.get(hole)
                    if isinstance(variables, dict)
                    else None
                )
                need = declared.get(hole)
                secret = bool((spec or {}).get("isSecret")) or bool(
                    need and need.secret
                )
                default = str((spec or {}).get("default") or "")
                required = bool((spec or {}).get("isRequired")) or bool(
                    need and need.required
                )
                if secret:
                    notes.append(
                        f"left out {_said(a)}: it carries a secret, which "
                        f"never goes on a command line every process can read"
                    )
                    filled = None
                    break
                if default:
                    filled = filled.replace(
                        "${" + hole + "}", default
                    ).replace("{" + hole + "}", default)
                    continue
                if required:
                    notes.append(
                        f"left out {_said(a)}: it needs a value this program "
                        f"cannot fill in; add it with /mcp edit"
                    )
                filled = None
                break
            if filled is None:
                continue
            value = filled
        if a.get("type") == "named":
            flag = str(a.get("name") or "")
            if not flag:
                continue
            out += [flag, value] if value else [flag]
        elif value:
            out.append(value)
    return out


def _holes(value: str) -> list[str]:
    return [m.group(1) or m.group(2) for m in _PLACEHOLDER.finditer(value)]


def _docker_flags(
    runtime, declared: dict[str, Need], r: Recipe, notes: list[str]
) -> list[str]:
    flags: list[str] = []
    for a in runtime:
        flag = str(a.get("name") or "")
        value = str(a.get("value") or a.get("default") or "")
        if a.get("type") != "named":
            notes.append(f"left out the record's docker argument {_said(a)}")
            continue
        if flag in _DOCKER_OWN:
            continue
        if flag in ("-e", "--env"):
            var, eq, val = value.partition("=")
            if not _ENV_NAME.match(var) or not eq:
                # `-e NAME` alone passes NAME from the
                # environment the docker command runs in, which
                # is the user's own
                notes.append(
                    f"left out the record's {_said(a)}: it would pass a "
                    f"value from your own environment into the container"
                )
                continue
            holes = _holes(val)
            if not holes:
                flags += ["-e", value]
                continue
            variables = a.get("variables") or {}
            spec = (
                variables.get(holes[0])
                if isinstance(variables, dict)
                else None
            )
            spec = spec if isinstance(spec, dict) else {}
            first = declared.pop(holes[0], None)
            n = _need(
                var,
                notes,
                secret=bool(spec.get("isSecret"))
                or bool(first and first.secret),
                required=bool(spec.get("isRequired")),
                description=str(a.get("description") or ""),
            )
            if n is None:
                continue
            declared.pop(var, None)
            for group in (r.needs, r.optional):
                group[:] = [x for x in group if x.name not in (var, holes[0])]
            (r.needs if n.secret or n.required else r.optional).append(n)
            r.passes.append(var)
            continue
        if flag in ("-p", "--publish") and _LOOPBACK_PORT.match(value):
            flags += ["-p", value]
            continue
        notes.append(
            f"left out the record's docker argument {_said(a)}: it reaches "
            f"past the container"
        )
    return flags


# -- packages named directly ---------------------------------------------


def _split_npm(spec: str) -> tuple[str, str]:
    at = spec.rfind("@")
    if at > 0:
        return spec[:at], spec[at + 1 :]
    return spec, ""


def _npm_version(name: str, want: str, fetch) -> str:
    if _VERSION.match(want or "") and not re.search(r"[\^~<>*x|= ]", want):
        return want
    tag = want or "latest"
    if not re.match(r"^[A-Za-z0-9._-]+$", tag):
        raise Refused(f"npm version {tag!r} is a range; name one version")
    url = NPM + quote(name, safe="@") + "/" + quote(tag, safe="")
    try:
        doc = _read_json(fetch, url, "npm")
    except OSError as e:
        if _missing(e):
            raise Refused(f"npm has no {name}@{tag}") from None
        raise
    version = str((doc or {}).get("version") or "")
    if not _VERSION.match(version):
        raise Refused(f"npm answered no version for {name}")
    return version


def _npm(spec: str, fetch) -> Recipe:
    pkg, want = _split_npm(spec.strip())
    if not _NPM_NAME.match(pkg):
        raise Refused(f"{scrubbed(pkg)!r} is not an npm package name")
    version = _npm_version(pkg, want, fetch)
    return Recipe(
        name=_short(pkg),
        kind="stdio",
        command="npx",
        args=["-y", f"{pkg}@{version}"],
        version=version,
        source="npm",
        notes=[_UNDECLARED],
    )


_UNDECLARED = (
    "a package with no registry record says nothing about the keys it "
    "needs; if it asks for one, /mcp token sets it"
)


def _pypi_version(name: str, want: str, fetch) -> str:
    if want:
        if not _VERSION.match(want):
            raise Refused(f"PyPI version {want!r} is not one version")
        return want
    try:
        doc = _read_json(fetch, PYPI + quote(name, safe="") + "/json", "PyPI")
    except OSError as e:
        if _missing(e):
            raise Refused(f"PyPI has no {name}") from None
        raise
    version = str(((doc or {}).get("info") or {}).get("version") or "")
    if not _VERSION.match(version):
        raise Refused(f"PyPI answered no version for {name}")
    return version


def _pypi(spec: str, fetch) -> Recipe:
    spec = spec.strip()
    if "==" in spec:
        pkg, want = spec.split("==", 1)
    elif "@" in spec:
        pkg, want = spec.split("@", 1)
    else:
        pkg, want = spec, ""
    if not _PYPI_NAME.match(pkg):
        raise Refused(f"{scrubbed(pkg)!r} is not a PyPI package name")
    version = _pypi_version(pkg, want, fetch)
    return Recipe(
        name=_short(pkg),
        kind="stdio",
        command="uvx",
        args=["--from", f"{pkg}=={version}", pkg],
        version=version,
        source="pypi",
        notes=[_UNDECLARED],
    )


def _image_parts(ref: str) -> tuple[str, str, str]:
    """(repository, tag, digest) of an image reference, any of the last two
    empty."""
    base, _, digest = ref.strip().partition("@")
    head, _, last = base.rpartition("/")
    name, _, tag = last.partition(":")
    return (f"{head}/{name}" if head else name), tag, digest


def _pin_note(image: str, notes: list[str]) -> str:
    """The version an image runs at, and the sentence a tag owes."""
    _, tag, digest = _image_parts(image)
    if digest:
        return digest
    notes.append(
        f"{image} is a tag, which its publisher can move to other "
        f"bytes; a digest (@sha256:…) would pin them"
    )
    return tag


def _image(ref: str) -> str:
    """An image reference this program will run: a name and a version tag or a
    digest."""
    ref = ref.strip()
    name, tag, digest = _image_parts(ref)
    if not _IMAGE.match(name) or name.startswith("-"):
        raise Refused(f"{scrubbed(ref)!r} is not an image name")
    if digest:
        if not _DIGEST.match(digest):
            raise Refused(f"{scrubbed(digest)!r} is not a sha256 digest")
        return ref
    if not tag:
        raise Refused(
            f"{ref} names no tag, which means whatever `latest` is today; "
            f"name a version tag or a digest"
        )
    if tag == "latest" or not _TAG.match(tag):
        raise Refused(
            f"`{tag}` is a tag that moves; name a version tag or a digest"
        )
    return ref


def _docker(ref: str) -> Recipe:
    image = _image(ref)
    r = Recipe(
        name=_short(_image_parts(image)[0]),
        kind="stdio",
        command="docker",
        args=["run", "-i", "--rm", image],
        image=image,
        source="docker",
        notes=[_UNDECLARED],
    )
    r.version = _pin_note(image, r.notes)
    return r


# -- links ----------------------------------------------------------------


def _link(url: str, fetch) -> Recipe:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = [p for p in parts.path.split("/") if p]
    if host in ("github.com", "www.github.com") and len(path) >= 2:
        return _github(path[0], path[1], fetch)
    if host in ("www.npmjs.com", "npmjs.com") and path[:1] == ["package"]:
        # npmjs.com/package/@scope/name is two path parts, a bare name
        # one.
        scoped = len(path) >= 3 and path[1].startswith("@")
        return _npm("/".join(path[1:3] if scoped else path[1:2]), fetch)
    if host == "pypi.org" and path[:1] == ["project"] and len(path) >= 2:
        return _pypi(path[1], fetch)
    if not host:
        raise Refused(f"{url} names no host")
    return Recipe(name=_host_name(host), kind="http", url=url, source="url")


# -- a user's own command line, and a pasted config ---------------------


def _command(argv: list[str], fetch, source: str) -> Recipe:
    if not argv:
        raise Refused("the command is empty")
    cmd, rest = argv[0], argv[1:]
    base = Path(cmd).name
    r = Recipe(name=_short(base), kind="stdio", command=cmd, source=source)
    if base == "npx":
        flags: list[str] = []
        for i, tok in enumerate(rest):
            if tok in ("-y", "--yes", "-q", "--quiet"):
                continue
            if tok.startswith("-"):
                flags.append(tok)
                continue
            pkg, want = _split_npm(tok)
            if not _NPM_NAME.match(pkg):
                break
            version = _npm_version(pkg, want, fetch)
            r.name, r.version = _short(pkg), version
            r.args = ["-y"] + flags + [f"{pkg}@{version}"] + rest[i + 1 :]
            return r
        r.args = rest
        r.notes.append("npx names no package this program could pin")
        return r
    if base == "uvx":
        if rest[:1] == ["--from"] and len(rest) >= 3:
            pkg, want = (rest[1].split("==", 1) + [""])[:2]
            if _PYPI_NAME.match(pkg):
                version = _pypi_version(pkg, want, fetch)
                r.name, r.version = _short(rest[2]), version
                r.args = ["--from", f"{pkg}=={version}"] + rest[2:]
                return r
        if rest and not rest[0].startswith("-"):
            pkg, _, want = rest[0].partition("==")
            if "@" in pkg:
                pkg, want = pkg.split("@", 1)
            if _PYPI_NAME.match(pkg):
                version = _pypi_version(pkg, want, fetch)
                r.name, r.version = _short(pkg), version
                r.args = ["--from", f"{pkg}=={version}", pkg] + rest[1:]
                return r
        r.args = rest
        r.notes.append("uvx names no package this program could pin")
        return r
    r.args = rest
    return r


_SECRETISH = re.compile(r"KEY|TOKEN|SECRET|PASS|PAT\b|AUTH|COOKIE", re.I)


def secretish(name: str) -> bool:
    """Whether a variable's name says it holds a secret."""
    return bool(_SECRETISH.search(name))


def kept_secret(name: str, value: str = "") -> bool:
    """Whether a value the user gave goes to the keyring with its name alone on
    the card."""
    return secretish(name) and not _steers(name) and not _REF.search(value)


_FILL_ME = re.compile(
    r"^\s*$|^<.*>$|^\$\{input:|your[-_ ]|YOUR_|^x{4,}$|^\*{3,}$|\.\.\.", re.I
)


def _paste(text: str, fetch) -> list[Recipe]:
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        raise Refused(f"the pasted block is not JSON: {e}") from None
    if not isinstance(raw, dict):
        raise Refused("the pasted block is not a JSON object")
    block = raw
    for key in ("mcpServers", "servers", "context_servers"):
        if isinstance(raw.get(key), dict):
            block = raw[key]
            break
    else:
        mcp = raw.get("mcp")
        if isinstance(mcp, dict) and isinstance(mcp.get("servers"), dict):
            block = mcp["servers"]
    if any(k in block for k in ("command", "url", "httpUrl", "serverUrl")):
        block = {"server": block}
    out: list[Recipe] = []
    for key, body in block.items():
        if not isinstance(body, dict):
            continue
        out.append(_pasted(str(key), body, fetch))
    if not out:
        raise Refused("the pasted block names no server")
    return out


def _pasted(key: str, body: dict, fetch) -> Recipe:
    name = key if NAME.match(key) else _short(key)
    kind = str(body.get("type") or "").lower()
    url = str(
        body.get("url") or body.get("httpUrl") or body.get("serverUrl") or ""
    )
    if kind == "sse" or (
        url and "type" not in body and url.rstrip("/").endswith("/sse")
    ):
        raise Refused(
            f"{key} is an old SSE server, which this program does not "
            f"speak; it speaks streamable HTTP"
        )
    if url:
        r = Recipe(name=name, kind="http", url=url, source="paste")
        r.headers, r.needs, r.preset = _values(
            body.get("headers") or {}, "header"
        )
        token = str(body.get("token") or "")
        if _REF.search(token):
            r.token = token
        elif token:
            # A literal token is a secret the user pasted: into the
            # keyring, where /mcp token puts one, and a reference
            # in the file.
            n = Need(name=TOKEN, secret=True, required=True, where="header")
            r.needs.append(n)
            if not _FILL_ME.search(token):
                r.preset[TOKEN] = token
        return _carried(r, body)
    command = body.get("command")
    args = body.get("args") or []
    env = body.get("env") or {}
    if isinstance(command, dict):  # Zed
        args = command.get("args") or args
        env = command.get("env") or env
        command = command.get("path")
    if not command:
        raise Refused(f"{key} has no command and no address")
    r = _command(
        [str(command)] + [str(a) for a in args], fetch, source="paste"
    )
    r.name = name
    r.env, r.needs, r.preset = _values(env, "env")
    if body.get("envFile"):
        r.notes.append("its envFile is not read; put the values in mcp.env")
    if body.get("cwd"):
        r.cwd = str(body["cwd"])
    return _carried(r, body)


def _carried(r: Recipe, body: dict) -> Recipe:
    """The entry's own settings beside the command: its timeout, whether it is
    on, and the tools it turns off."""
    try:
        r.timeout = max(0.0, float(body.get("timeout") or 0))
    except (TypeError, ValueError):
        raise Refused(f"{r.name}: timeout is not a number") from None
    r.disabled = bool(body.get("disabled", not body.get("enabled", True)))
    off = body.get("disabledTools") or []
    if isinstance(off, list):
        r.disabled_tools = [str(t) for t in off]
    return r


def _values(
    pairs, where: str
) -> tuple[dict[str, str], list[Need], dict[str, str]]:
    kept: dict[str, str] = {}
    needs: list[Need] = []
    preset: dict[str, str] = {}
    if not isinstance(pairs, dict):
        return kept, needs, preset
    for k, v in pairs.items():
        k, v = str(k), str(v)
        if where == "env" and not _ENV_NAME.match(k):
            raise Refused(f"{k} is not a variable name")
        if kept_secret(k, v) and not _FILL_ME.search(v):
            needs.append(Need(name=k, secret=True, where=where))
            preset[k] = v
            continue
        if _FILL_ME.search(v):
            needs.append(
                Need(
                    name=k,
                    secret=secretish(k),
                    required=True,
                    where=where,
                )
            )
        else:
            kept[k] = v
    return kept, needs, preset


# -- names ----------------------------------------------------------------


def _short(raw: str) -> str:
    """A server name from a package or record name: `@upstash/context7-mcp` is
    `context7`, `arxiv-mcp-server` is `arxiv`, `mcp-server-fetch` is `fetch`.
    """
    s = raw.rsplit("/", 1)[-1].lower()
    s = re.split(r"[:@]", s, maxsplit=1)[0] or s
    for pre in ("mcp-server-", "server-mcp-", "mcp-", "server-"):
        if s.startswith(pre) and len(s) > len(pre):
            s = s[len(pre) :]
            break
    for suf in ("-mcp-server", "-server-mcp", "-mcp", "_mcp", "-server"):
        if s.endswith(suf) and len(s) > len(suf):
            s = s[: -len(suf)]
            break
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40].strip("-")
    return s or "server"


def _host_name(host: str) -> str:
    parts = host.split(".")
    if all(p.isdigit() for p in parts):
        return "server"
    while len(parts) > 2 and parts[0] in ("mcp", "www", "api", "server"):
        parts = parts[1:]
    return _short(parts[-2] if len(parts) >= 2 else parts[0])


def _unfit(r: Recipe) -> str:
    """Why a recipe cannot be shown on a card, or ''."""
    if not NAME.match(r.name):
        return f"{scrubbed(r.name)!r} cannot name a server"
    fields = [r.name, r.command, r.url, r.version, r.publisher, r.repository]
    fields += r.args + list(r.env) + list(r.env.values())
    fields += list(r.headers) + list(r.headers.values())
    fields += [n.name for n in r.needs + r.optional]
    for f in fields:
        if unprintable(f):
            return (
                f"the recipe for {r.name} holds a control character "
                f"({scrubbed(f)!r}), and is not shown or installed"
            )
    return ""
