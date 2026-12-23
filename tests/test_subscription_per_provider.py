"""Per-provider subscription config: each subscription carries its own url and
start command, so several can coexist instead of one global slot.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.backend.providers import Provider  # noqa: E402


def _p(name, url, **kw):
    return Provider(name=name, base_url=url, **kw)


class PerProviderSubscriptionConfig(unittest.TestCase):
    def test_provider_with_own_url_uses_it(self):
        p = _p(
            "deepseek-web",
            "http://localhost:8787/v1",
            subscription_url="http://localhost:8787/v1",
            subscription_command="cd /gateway && node src/index.js",
        )
        url, cmd = p.subscription_config("http://127.0.0.1:8317/v1", "old")
        self.assertEqual(url, "http://localhost:8787/v1")
        self.assertEqual(cmd, "cd /gateway && node src/index.js")

    def test_provider_without_own_url_falls_back_to_global(self):
        p = _p("cliproxy", "http://127.0.0.1:8317/v1")
        url, cmd = p.subscription_config(
            "http://127.0.0.1:8317/v1", "global-cmd"
        )
        self.assertEqual(url, "http://127.0.0.1:8317/v1")
        self.assertEqual(cmd, "global-cmd")

    def test_provider_with_own_url_but_no_command_keeps_global_command(self):
        p = _p(
            "deepseek-web",
            "http://localhost:8787/v1",
            subscription_url="http://localhost:8787/v1",
        )
        url, cmd = p.subscription_config(
            "http://127.0.0.1:8317/v1", "global-cmd"
        )
        self.assertEqual(url, "http://localhost:8787/v1")
        self.assertEqual(cmd, "global-cmd")

    def test_subscription_fields_round_trip_through_to_dict(self):
        p = _p(
            "deepseek-web",
            "http://localhost:8787/v1",
            subscription_url="http://localhost:8787/v1",
            subscription_command="node src/index.js",
        )
        d = p.to_dict()
        self.assertEqual(d["subscription_url"], "http://localhost:8787/v1")
        self.assertEqual(d["subscription_command"], "node src/index.js")


if __name__ == "__main__":
    unittest.main()
