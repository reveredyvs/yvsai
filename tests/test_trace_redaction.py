"""What the trace hides, and what it must stop mangling."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.core.trace import _clean  # noqa: E402


class CredentialsAreStillCaught(unittest.TestCase):
    def test_an_inline_password_flag(self):
        self.assertNotIn("hunter2", _clean("mysql -phunter2"))

    def test_a_spaced_user_flag(self):
        self.assertNotIn("alice:secret", _clean("curl -u alice:secret"))

    def test_a_long_flag_with_equals(self):
        self.assertNotIn("hunter2", _clean("psql --password=hunter2"))

    def test_a_token_flag(self):
        self.assertNotIn("abc123def", _clean("run --token abc123def"))

    def test_an_api_key_flag(self):
        self.assertNotIn("zzz999", _clean("cli --api-key zzz999"))

    def test_token_shaped_values_anywhere(self):
        for v in (
            "sk-abcdefghijklmnopqrstuvwx",
            "ghp_abcdefghijklmnopqrstuvwxyz12",
            "AKIAABCDEFGHIJKLMNOP",
        ):
            with self.subTest(value=v):
                self.assertEqual(_clean(f"here is {v} ok").count(v), 0)

    def test_a_key_named_field_is_replaced_whole(self):
        # Not the value's shape: the field's NAME. A secret that looks
        # like nothing in particular is still a secret.
        self.assertEqual(_clean("whatever", key="api_token"), "[redacted]")


class OrdinaryEnglishIsLeftAlone(unittest.TestCase):
    """The bug."""

    def test_the_one_that_was_found(self):
        self.assertEqual(
            _clean("multi-provider support"), "multi-provider support"
        )

    def test_the_rest_of_the_family(self):
        for s in (
            "re-use the buffer",
            "a sub-project",
            "non-persistent cache",
            "well-understood",
            "user-facing text",
            "pre-commit hook",
        ):
            with self.subTest(text=s):
                self.assertEqual(_clean(s), s)

    def test_a_bare_word_is_not_a_flag(self):
        self.assertEqual(
            _clean("password rotation policy"), "password rotation policy"
        )


class TheShapeOfTheValueIsPreserved(unittest.TestCase):
    def test_a_dict_is_walked(self):
        got = _clean({"cmd": "mysql -phunter2", "note": "multi-provider"})
        self.assertNotIn("hunter2", got["cmd"])
        self.assertEqual(got["note"], "multi-provider")

    def test_a_list_is_walked(self):
        got = _clean(["multi-provider", "curl -u a:b"])
        self.assertEqual(got[0], "multi-provider")
        self.assertNotIn("a:b", got[1])

    def test_non_strings_pass_through(self):
        self.assertEqual(_clean(41), 41)
        self.assertIs(_clean(None), None)


JWT = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    ".eyJzdWIiOiIxMjM0NTY3ODkwIn0"
    ".dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
)


class AJwtIsReadOncePerRun(unittest.TestCase):
    """The JWT shape read the rest of a run from every `eyJ` inside it, so a
    line of `eyJeyJ…` was its length squared."""

    BOUND = 0.5

    def test_a_megabyte_of_eyj(self):
        from yvsai.core import secret_shapes

        line = "eyJ" * 350_000
        for fn in (_clean, secret_shapes.redact):
            with self.subTest(fn=fn.__module__):
                start = time.monotonic()
                fn(line)
                self.assertLess(time.monotonic() - start, self.BOUND)

    def test_a_token_where_tokens_are_written_is_still_caught(self):
        from yvsai.core import secret_shapes

        for text in (
            f"Authorization: Bearer {JWT}",
            f'{{"token":"{JWT}"}}',
            f"token={JWT}",
            f"id_token: {JWT}",
        ):
            for fn in (_clean, secret_shapes.redact):
                with self.subTest(text=text[:24], fn=fn.__module__):
                    self.assertNotIn(JWT[:20], fn(text))


if __name__ == "__main__":
    unittest.main()


class AnOptionGluedToItsNameIsAnOption(unittest.TestCase):
    """`_SECRET_FLAG` took `-p` followed by any letters for mysql's `-pSECRET`."""

    def test_find_and_long_options_keep_their_names(self):
        for s in (
            "find . -not -path '*/node_modules/*'",
            "find . -name x -printf '%p'",
            "find . -prune",
            "ftp --passive host",
            "git config --username-hint x",
            "train --tokenizer bpe",
            "gcc -pthread a.c",
        ):
            with self.subTest(text=s):
                self.assertEqual(_clean(s), s)

    def test_a_glued_password_with_a_digit_is_still_cut(self):
        self.assertNotIn("hunter2", _clean("mysql -phunter2"))
        self.assertNotIn("s3cret", _clean("mysql -uroot -ps3cret db"))
