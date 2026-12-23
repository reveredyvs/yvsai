"""What survives a restart."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.params import ALL  # noqa: E402
from yvsai.store import settings as st  # noqa: E402


class YourPreferencesSurvive(unittest.TestCase):
    def _round_trip(self, key, value):
        import tempfile
        import os

        tmp = tempfile.mkdtemp()
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tmp
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        import importlib

        importlib.reload(st)
        s = st.load_settings()
        s[key] = value
        st.save_settings(s)
        return st.load_settings().get(key)

    def test_the_skin_comes_back(self):
        self.assertEqual(self._round_trip("_skin", "moon"), "moon")

    def test_timestamps_come_back(self):
        self.assertIs(self._round_trip("_timestamps", True), True)

    def test_autocompact_comes_back(self):
        self.assertIs(self._round_trip("autocompact", False), False)

    def test_the_old_switch_is_carried(self):
        import importlib
        import os
        import tempfile

        tmp = tempfile.mkdtemp()
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tmp
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        Path(tmp, "settings.json").write_text('{"_autocompact": false}')
        importlib.reload(st)
        s = st.load_settings()
        self.assertIs(s["autocompact"], False)
        self.assertNotIn("_autocompact", s)

    def test_the_mcp_mode_comes_back(self):
        self.assertEqual(self._round_trip("mcp_mode", "search"), "search")

    def test_the_last_model_still_comes_back(self):
        self.assertEqual(self._round_trip("_last_model", "qwen"), "qwen")


class PerTurnValuesAreNotPersisted(unittest.TestCase):
    """_model_id and _extra_body come from the active provider on every turn."""

    def test_they_are_declared_transient(self):
        self.assertIn("_model_id", st.TRANSIENT)
        self.assertIn("_extra_body", st.TRANSIENT)

    def test_they_are_not_in_the_persisted_list(self):
        for k in st.TRANSIENT:
            with self.subTest(key=k):
                self.assertNotIn(k, st.PERSISTED)


class NoSettingIsSilentlyWriteOnly(unittest.TestCase):
    """The bug class, not the bug."""

    def test_every_setting_read_in_the_source_is_accounted_for(self):
        src = Path(__file__).resolve().parents[1] / "src"
        keys = set()
        for f in src.rglob("*.py"):
            t = f.read_text()
            keys |= set(
                re.findall(r"settings\.get\(\s*[\"']([A-Za-z_]\w*)", t)
            )
            keys |= set(re.findall(r"settings\[\s*[\"']([A-Za-z_]\w*)", t))
        known = set(ALL) | set(st.PERSISTED) | set(st.TRANSIENT)
        unaccounted = sorted(k for k in keys if k not in known)
        self.assertEqual(
            unaccounted,
            [],
            "read from settings but neither persisted nor declared transient",
        )


if __name__ == "__main__":
    unittest.main()


class TheActiveProviderIsRestored(unittest.TestCase):
    def _p(self, **kw):
        from yvsai.backend.providers import Provider

        kw.setdefault("name", "deepseek")
        kw.setdefault("base_url", "https://api.deepseek.com/v1")
        return Provider(**kw)

    def _decide(self, provider, has_key):
        from yvsai.core.harness import should_restore_provider

        return should_restore_provider(provider, has_key)

    def test_a_configured_provider_with_a_key_is_restored(self):
        self.assertTrue(self._decide(self._p(model="deepseek-v4-flash"), True))

    def test_nothing_active_means_load_a_local_model(self):
        self.assertFalse(self._decide(None, False))

    def test_a_provider_with_no_key_is_not_restored(self):
        """Restoring it would stop the local server for an endpoint that cannot
        authenticate, and leave nothing able to answer."""
        self.assertFalse(self._decide(self._p(model="x"), False))

    def test_a_loopback_provider_needs_no_key(self):
        """Ollama and lmstudio take none."""
        self.assertTrue(
            self._decide(self._p(base_url="http://127.0.0.1:11434/v1"), False)
        )

    def test_a_provider_with_no_model_pinned_is_still_restored(self):
        """The switch offers the model list; that is better than silently
        landing somewhere else."""
        self.assertTrue(self._decide(self._p(model=""), True))


class ADefaultYouNeverChoseIsNotFrozenIntoYourFile(unittest.TestCase):
    """max_tokens defaulted to 1024, and the file records every parameter."""

    def setUp(self):
        import importlib
        import os
        import tempfile

        tmp = tempfile.mkdtemp()
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tmp
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(st)
        self.home = Path(tmp)

    def _file(self):
        return st.config_file()

    def test_settings_are_json(self):
        self.assertEqual(self._file().name, "settings.json")
        st.save_settings(st.load_settings())
        json.loads(self._file().read_text())  # raises if it is not JSON

    def test_a_value_equal_to_the_default_is_not_written(self):
        s = st.load_settings()
        self.assertEqual(s["max_tokens"], -1)
        st.save_settings(s)
        self.assertNotIn("max_tokens", json.loads(self._file().read_text()))

    def test_a_value_you_chose_is_written(self):
        s = st.load_settings()
        s["max_tokens"] = 4096
        st.save_settings(s)
        self.assertEqual(
            json.loads(self._file().read_text())["max_tokens"], 4096
        )
        self.assertEqual(st.load_settings()["max_tokens"], 4096)

    def test_a_superseded_default_is_dropped_on_load(self):
        self._file().write_text(json.dumps({"max_tokens": 1024}))
        self.assertEqual(st.load_settings()["max_tokens"], -1)

    def test_dropping_it_is_announced(self):
        self._file().write_text(json.dumps({"max_tokens": 1024}))
        st.load_settings()
        said = " ".join(st.migrations_applied())
        self.assertIn("max_tokens", said)
        self.assertIn("1024", said)

    def test_a_removed_setting_is_dropped_but_announced(self):
        self._file().write_text(json.dumps({"agent_soft_limit": 20}))
        s = st.load_settings()
        self.assertNotIn("agent_soft_limit", s)  # dropped
        said = " ".join(st.migrations_applied())
        self.assertIn("agent_soft_limit", said)
        self.assertIn("removed", said.lower())

    def test_choosing_the_old_default_again_is_left_alone(self):
        # Only ever dropped when it arrived from a file that predates
        # the change. Once you have set it yourself, it is yours.
        s = st.load_settings()
        s["max_tokens"] = 1024
        st.save_settings(s)
        self.assertEqual(
            json.loads(self._file().read_text())["max_tokens"], 1024
        )

    def test_an_existing_toml_is_read_and_then_superseded(self):
        (self.home).mkdir(parents=True, exist_ok=True)
        (self.home / "settings.toml").write_text(
            '_skin = "moon"\nmax_tokens = 1024\ntemperature = 0.55\n'
        )
        s = st.load_settings()
        self.assertEqual(s["_skin"], "moon")
        self.assertEqual(s["temperature"], 0.55)
        self.assertEqual(s["max_tokens"], -1)  # the frozen default, dropped
        st.save_settings(s)
        self.assertTrue(self._file().exists())
        self.assertFalse((self.home / "settings.toml").exists())


class TheDropIsSaidOutLoud(unittest.TestCase):
    def test_boot_reads_what_load_settings_dropped(self):
        src = (
            Path(__file__).resolve().parents[1] / "src" / "yvsai" / "app.py"
        ).read_text() + (
            Path(__file__).resolve().parents[1]
            / "src"
            / "yvsai"
            / "core"
            / "session.py"
        ).read_text()
        i = src.index("def boot(")
        self.assertIn("migrations_applied()", src[i : i + 4000])


class AHandEditedValueIsStillAValue(unittest.TestCase):
    """The file says "edit freely", so it has to survive being edited."""

    def setUp(self):
        import importlib
        import os
        import tempfile

        tmp = tempfile.mkdtemp()
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tmp
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(st)
        self.home = Path(tmp)

    def _write(self, payload):
        st.config_file().write_text(json.dumps(payload))

    def test_a_quoted_number_is_a_number(self):
        self._write({"max_tokens": "-1"})
        self.assertEqual(st.load_settings()["max_tokens"], -1)

    def test_and_it_reaches_the_request(self):
        # The whole point: -1 means omit the cap entirely.
        from yvsai.core.client import ChatClient, Message

        self._write({"max_tokens": "-1"})
        body = ChatClient("http://x/v1").chat_body(
            [Message("user", "hi")],
            {**st.load_settings(), "_model_id": "m"},
        )
        self.assertNotIn("max_tokens", body)

    def test_a_quoted_cap_is_sent_as_a_number(self):
        from yvsai.core.client import ChatClient, Message

        self._write({"max_tokens": "4096"})
        body = ChatClient("http://x/v1").chat_body(
            [Message("user", "hi")],
            {**st.load_settings(), "_model_id": "m"},
        )
        self.assertEqual(body["max_tokens"], 4096)

    def test_a_quoted_float(self):
        self._write({"temperature": "0.35"})
        self.assertEqual(st.load_settings()["temperature"], 0.35)

    def test_a_written_out_boolean(self):
        self._write({"trust_read_only": "on"})
        self.assertIs(st.load_settings()["trust_read_only"], True)

    def test_coercion_happens_before_the_migration_check(self):
        # "1024" is the superseded default typed as a string. It has to
        # be recognised as one, or the frozen cap survives a hand edit.
        self._write({"max_tokens": "1024"})
        self.assertEqual(st.load_settings()["max_tokens"], -1)

    def test_nonsense_falls_back_instead_of_crashing(self):
        self._write({"max_tokens": "lots"})
        self.assertEqual(st.load_settings()["max_tokens"], -1)

    def test_and_says_so_rather_than_silently_ignoring_you(self):
        self._write({"temperature": "hot"})
        st.load_settings()
        said = " ".join(st.migrations_applied())
        self.assertIn("temperature", said)
        self.assertIn("hot", said)

    def test_an_out_of_range_value_is_refused(self):
        # temperature is capped at 2.0; 50 is a typo, not an opinion.
        self._write({"temperature": 50})
        s = st.load_settings()
        self.assertEqual(s["temperature"], ALL["temperature"].default)

    def test_a_good_file_is_untouched(self):
        self._write({"max_tokens": 4096, "temperature": 0.5})
        s = st.load_settings()
        self.assertEqual(s["max_tokens"], 4096)
        self.assertEqual(s["temperature"], 0.5)
        self.assertEqual(st.migrations_applied(), [])


class AWarningFiresOnTheRiskItDescribes(unittest.TestCase):
    """`if p.warn:` printed on every change, in either direction."""

    def test_the_default_itself_is_quiet(self):
        for name in ("trust_read_only", "xtc_probability"):
            with self.subTest(name=name):
                p = ALL[name]
                self.assertFalse(p.should_warn(p.default))

    def test_leaving_a_safe_default_warns(self):
        self.assertTrue(ALL["trust_read_only"].should_warn(True))
        self.assertTrue(ALL["xtc_probability"].should_warn(0.5))

    def test_thinking_warns_about_the_slow_end_only(self):
        p = ALL["think"]
        self.assertTrue(p.should_warn("xhigh"))
        self.assertFalse(p.should_warn("low"))

    def test_a_param_with_no_warning_never_warns(self):
        self.assertFalse(ALL["temperature"].should_warn(1.9))

    def test_set_asks_before_printing(self):
        """Read from the handler itself rather than by gluing two files
        together."""
        import inspect

        from yvsai.commands import config as config_cmds

        self.assertIn("p.should_warn(", inspect.getsource(config_cmds.cmd_set))


class ARenamedKeyKeepsItsValue(unittest.TestCase):
    """ "proxy" reads to a model as interception, and every settings key is text
    it can see."""

    def _load(self, saved: dict) -> dict:
        import json
        import os
        import tempfile

        from yvsai.store import settings as store

        with tempfile.TemporaryDirectory() as d:
            prev = os.environ.get("YVSAI_HOME")
            os.environ["YVSAI_HOME"] = d
            try:
                import importlib

                from yvsai import paths

                importlib.reload(paths)
                (Path(d) / "settings.json").write_text(json.dumps(saved))
                return store.load_settings()
            finally:
                if prev:
                    os.environ["YVSAI_HOME"] = prev
                else:
                    os.environ.pop("YVSAI_HOME", None)
                import importlib

                from yvsai import paths

                importlib.reload(paths)

    def test_the_old_spelling_still_carries(self):
        s = self._load({"proxy_command": "/bin/thing -c x"})
        self.assertEqual(s["subscription_command"], "/bin/thing -c x")

    def test_and_it_says_so(self):
        from yvsai.store import settings as store

        self._load({"proxy_command": "/bin/thing -c x"})
        said = " ".join(store.migrations_applied())
        self.assertIn("proxy_command", said)
        self.assertIn("subscription_command", said)

    def test_the_new_spelling_wins_when_both_are_present(self):
        s = self._load({"proxy_command": "old", "subscription_command": "new"})
        self.assertEqual(s["subscription_command"], "new")

    def test_an_unrelated_unknown_key_is_still_dropped(self):
        s = self._load({"nonsense_key": 1})
        self.assertNotIn("nonsense_key", s)


class AProjectOverlayStaysInItsProject(unittest.TestCase):
    """load_settings merged projects/<scope>/settings.json over home, and
    save_settings wrote every non-default key back to HOME."""

    def setUp(self):
        import importlib
        import os
        import tempfile

        tmp = tempfile.mkdtemp()
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = tmp
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_HOME", prev)
                if prev
                else os.environ.pop("YVSAI_HOME", None)
            )
        )
        importlib.reload(st)
        from yvsai import paths

        self.paths = paths
        self._had = hasattr(paths._local, "scope")
        self._was = getattr(paths._local, "scope", "")
        paths._local.scope = "github.com/probe/overlay"
        self.overlay = paths.project_settings_file()
        self.overlay.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        if self._had:
            self.paths._local.scope = self._was
        else:
            del self.paths._local.scope

    def _home(self) -> dict:
        import json

        p = st.config_file()
        return json.loads(p.read_text()) if p.exists() else {}

    def _proj(self) -> dict:
        import json

        return json.loads(self.overlay.read_text())

    def test_an_overlay_key_is_not_promoted_to_home(self):
        import json

        self.overlay.write_text(
            json.dumps({"think": "high", "permission_mode": "manual"})
        )
        s = st.load_settings()
        st.save_settings(s)
        self.assertNotIn("think", self._home())
        self.assertNotIn("permission_mode", self._home())
        self.assertEqual(self._proj().get("think"), "high")

    def test_and_another_project_does_not_inherit_it(self):
        import json

        self.overlay.write_text(json.dumps({"think": "high"}))
        st.save_settings(st.load_settings())
        self.paths._local.scope = "github.com/other/project"
        self.assertNotEqual(st.load_settings().get("think"), "high")

    def test_changing_an_overlay_key_changes_the_overlay(self):
        # /yolo in a project that pinned manual flips THAT project, not
        # every project on the machine.
        import json

        self.overlay.write_text(json.dumps({"permission_mode": "manual"}))
        s = st.load_settings()
        s["permission_mode"] = "yolo"
        st.save_settings(s)
        self.assertEqual(self._proj().get("permission_mode"), "yolo")
        self.assertNotIn("permission_mode", self._home())

    def test_a_key_the_overlay_never_set_still_goes_home(self):
        import json

        self.overlay.write_text(json.dumps({"think": "high"}))
        s = st.load_settings()
        s["temperature"] = 0.3
        st.save_settings(s)
        self.assertEqual(self._home().get("temperature"), 0.3)
        self.assertNotIn("temperature", self._proj())
