"""Whether a turn is allowed to start."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.harness import ready_to_send
from yvsai.backend.providers import Provider  # noqa: E402

REMOTE = Provider(name="deepseek", base_url="https://x/v1", model="m")


class ReadyToSend(unittest.TestCase):
    def test_a_hosted_provider_needs_no_local_server(self):
        """The reported failure, exactly."""
        self.assertTrue(
            ready_to_send(client=object(), remote=REMOTE, server_running=False)
        )

    def test_locally_the_server_must_be_up(self):
        self.assertFalse(
            ready_to_send(client=object(), remote=None, server_running=False)
        )
        self.assertTrue(
            ready_to_send(client=object(), remote=None, server_running=True)
        )

    def test_no_client_is_never_ready(self):
        for remote in (None, REMOTE):
            with self.subTest(remote=remote):
                self.assertFalse(
                    ready_to_send(
                        client=None, remote=remote, server_running=True
                    )
                )

    def test_a_hosted_provider_still_needs_a_client(self):
        self.assertFalse(
            ready_to_send(client=None, remote=REMOTE, server_running=False)
        )


class TheMessageSaysWhatToDo(unittest.TestCase):
    def test_local_advice_is_to_load_a_model(self):
        from yvsai.core.harness import not_ready_reason

        self.assertIn("/model", not_ready_reason(None))

    def test_hosted_advice_does_not_tell_you_to_load_a_local_model(self):
        from yvsai.core.harness import not_ready_reason

        msg = not_ready_reason(REMOTE)
        self.assertNotIn("/model N", msg)
        self.assertIn("deepseek", msg)

    def test_with_no_local_model_there_is_no_n_to_type(self):
        """With no local model the two real routes are a hosted provider or a
        file under ~/models, and the message says both."""
        from yvsai.core.harness import not_ready_reason

        msg = not_ready_reason(None, local=0)
        self.assertNotIn("/model N", msg)
        self.assertIn("/provider add", msg)
        self.assertIn(".gguf", msg)

    def test_with_local_models_the_number_is_offered(self):
        from yvsai.core.harness import not_ready_reason

        self.assertIn("/model N", not_ready_reason(None, local=3))


class TheBootReadoutCountsWhatExists(unittest.TestCase):
    """Boot on an empty home said "no local .gguf under ~/models" and then "0
    model(s) available."""

    def test_no_models_is_no_line_the_warning_already_said_it(self):
        from yvsai.core.harness import models_readout

        self.assertEqual(models_readout([], last=""), "")

    def test_the_last_model_is_offered_by_name(self):
        from yvsai.core.harness import models_readout

        line = models_readout(["a.gguf", "b.gguf"], last="b.gguf")
        self.assertIn("b.gguf", line)
        self.assertIn("/model", line)

    def test_otherwise_the_count_is_offered(self):
        from yvsai.core.harness import models_readout

        line = models_readout(["a.gguf", "b.gguf"], last="gone.gguf")
        self.assertIn("2 model", line)
        self.assertIn("/model", line)


if __name__ == "__main__":
    unittest.main()


class TheContextLabel(unittest.TestCase):
    """The status bar printed settings["ctx"]."""

    def _label(self, remote, effective, settings_ctx):
        from yvsai.core.harness import ctx_label

        return ctx_label(remote, effective, settings_ctx)

    def test_locally_it_is_the_server_window(self):
        self.assertEqual(self._label(None, 32768, 32768), "32k")

    def test_a_provider_with_a_known_window_shows_it(self):
        p = Provider(name="d", base_url="x", model="m", context=128000)
        self.assertEqual(self._label(p, 128000, 32768), "125k")

    def test_an_unknown_hosted_window_is_marked_as_a_guess(self):
        """Showing 32k unqualified is asserting something false about the
        endpoint."""
        p = Provider(name="d", base_url="x", model="m", context=0)
        self.assertEqual(self._label(p, 32768, 32768), "32k?")

    def test_a_million_token_window_is_not_shown_as_976k(self):
        """//1024 is arithmetically true and useless at this size."""
        p = Provider(name="d", base_url="x", model="m", context=1_000_000)
        self.assertEqual(self._label(p, 1_000_000, 32768), "1M")

    def test_a_large_but_not_million_window_stays_in_k(self):
        p = Provider(name="d", base_url="x", model="m", context=131072)
        self.assertEqual(self._label(p, 131072, 32768), "128k")

    def test_a_per_model_window_is_known_not_guessed(self):
        """`context` is one number for a whole endpoint."""
        p = Provider(
            name="cliproxy",
            base_url="http://127.0.0.1:8317/v1",
            model="big",
            info={"big": {"ctx": 1_000_000}},
        )
        self.assertEqual(self._label(p, 1_000_000, 32768), "1M")

    def test_and_a_model_with_no_window_is_still_marked(self):
        """The distinction has to survive: one of these is known and the other
        is the local -c flag wearing the endpoint's name."""
        p = Provider(
            name="cliproxy",
            base_url="http://127.0.0.1:8317/v1",
            model="unlisted",
            info={"big": {"ctx": 1_000_000}},
        )
        self.assertEqual(self._label(p, 32768, 32768), "32k?")

    def test_it_never_shows_the_local_flag_for_a_hosted_model(self):
        p = Provider(name="d", base_url="x", model="m", context=128000)
        self.assertNotIn("32", self._label(p, 128000, 32768))


class PersistenceIsBlockedEvenUnderYolo(unittest.TestCase):
    """/yolo turns off prompts."""

    def setUp(self):
        from yvsai.tools import permissions

        self.P = permissions
        self.P.approvals.session_yolo = True
        self.addCleanup(setattr, self.P.approvals, "session_yolo", False)

    def _blocked(self, cmd):
        v = self.P.approvals.check(cmd)
        return not v.allowed and not v.needs_prompt

    def test_ssh_keys_cannot_be_written(self):
        for cmd in (
            "echo key >> ~/.ssh/authorized_keys",
            "cp /tmp/k ~/.ssh/authorized_keys",
            "sed -i s/a/b/ ~/.ssh/config",
            "tee -a ~/.ssh/authorized_keys",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self._blocked(cmd))

    def test_shell_profiles_cannot_be_written(self):
        for cmd in (
            "echo evil >> ~/.bashrc",
            "echo evil > ~/.zshrc",
            "sed -i s/a/b/ ~/.profile",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self._blocked(cmd))

    def test_world_writable_root_is_blocked(self):
        self.assertTrue(self._blocked("chmod -R 777 /"))

    def test_obfuscation_does_not_get_through(self):
        """The normaliser is where the security actually is."""
        for cmd in (
            "echo k >>${IFS}~/.ssh/authorized_keys",
            "e''cho k >> ~/.ssh/authorized_keys",
        ):
            with self.subTest(cmd=cmd):
                self.assertTrue(self._blocked(cmd))

    def test_reading_them_is_still_fine(self):
        """Blocking a write is not a reason to stop the agent looking."""
        v = self.P.approvals.check("cat ~/.ssh/config")
        self.assertTrue(v.allowed)

    def test_ordinary_destruction_still_only_prompts(self):
        """The hardline tier stays small. rm -rf on a project is recoverable
        from git and is not persistence."""
        self.P.approvals.session_yolo = False
        v = self.P.approvals.check("rm -rf ~/some-project")
        self.assertTrue(v.needs_prompt)
