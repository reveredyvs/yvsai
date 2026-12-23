"""Find a real CA store when the SSL layer's baked-in default is empty."""

from __future__ import annotations

import os
import ssl
from collections.abc import MutableMapping

# CA bundle files by distro, Debian/Ubuntu first because that is the miss this
# exists for; then RHEL/Fedora, SUSE, the BSD/openssl default.
BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",  # Debian, Ubuntu, Arch, Alpine
    "/etc/pki/tls/certs/ca-bundle.crt",  # RHEL, Fedora, CentOS
    "/etc/ssl/ca-bundle.pem",  # openSUSE
    "/etc/pki/tls/cacert.pem",  # older RHEL
    "/etc/ssl/cert.pem",  # macOS, BSD, Alpine
    "/usr/lib/ssl/cert.pem",  # some Debian derivatives
)


def default_ok() -> bool:
    """Whether the SSL layer's own default verify paths resolve to certs."""
    p = ssl.get_default_verify_paths()
    if p.cafile and os.path.exists(p.cafile):
        return True
    try:
        if p.capath and os.path.isdir(p.capath) and os.listdir(p.capath):
            return True
    except OSError:
        pass
    return False


def find_bundle(candidates=BUNDLES) -> str | None:
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def _vendored() -> str | None:
    try:
        from importlib import resources

        p = resources.files("yvsai") / "data" / "cacert.pem"
        return str(p) if p.is_file() else None
    except (ImportError, ModuleNotFoundError, OSError):
        return None


def ensure(
    env: MutableMapping[str, str] | None = None,
    candidates=BUNDLES,
    vendored: str | None = None,
    default_ok=default_ok,
) -> str | None:
    """Point `SSL_CERT_FILE` at a real store if the default is empty."""
    env = os.environ if env is None else env
    existing = env.get("SSL_CERT_FILE")
    if existing and os.path.exists(existing):
        return None
    if not existing and default_ok():
        return None
    chosen = find_bundle(candidates)
    if not chosen:
        v = vendored if vendored is not None else _vendored()
        if v and os.path.exists(v):
            chosen = v
    if chosen:
        env["SSL_CERT_FILE"] = chosen
        return chosen
    return None
