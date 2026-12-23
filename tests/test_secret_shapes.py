"""The secret shapes, one module for the dreamer and the security check."""

from __future__ import annotations

import hashlib
import time
import unittest

from yvsai.core import secret_shapes as S
from yvsai.core.dream import read

H40 = "84f500a37cb022c1aad0c4f942a4d0570b16d026"
H64 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

GOLDEN = (
    (
        "before sk-ant-api03-AbCdEfGhIjKlMnOpQrStUv after",
        "before [redacted] after",
    ),
    ("before -phunter2 after", "before -p[redacted] after"),
    (
        "before password=correct-horse after",
        "before password: [redacted] after",
    ),
    ("before 4111 1111 1111 1111 after", "before [redacted] after"),
    ("before DE89370400440532013000 after", "before [redacted] after"),
    (
        "before dGhpcyBpcyBhIGxvbmcgYmFzZTY0IHNlY3JldCB0b2tlbiBzdHJpbmc= after",
        "before [redacted] after",
    ),
    (
        "before account number 12345678 after",
        "before account [redacted] after",
    ),
    (
        "the wifi password is hunter2 for now",
        "the wifi password is [redacted] for now",
    ),
    ("my pin is 4821", "my pin is [redacted]"),
    ("the api key 3f9a8b7c6d5e4f3a2b1c here", "the api key [redacted] here"),
    (f"GITHUB_TOKEN={H40}", "GITHUB_TOKEN=[redacted]"),
    (
        "aws_secret_access_key: wJalrXUtnFEMIK7MDENG",
        "aws_secret_access_key: [redacted]",
    ),
    (
        "url=https://x.org/cb?privateKey=AbCd1234efgh",
        "url=https://x.org/cb?privateKey=[redacted]",
    ),
    ("DB_PassWord=hunter2abc", "DB_PassWord=[redacted]"),
    ("my ID: 4455667788", "my ID [redacted]"),
    ("bearer abcdefghijklmnopqrstuv", "bearer [redacted]"),
    (
        "before 0123456789abcdef0123456789abcdef after",
        "before [redacted] after",
    ),
    # And what must come back untouched.
    ("token counting is slow", "token counting is slow"),
    (f"commit {H40} moved the marks", f"commit {H40} moved the marks"),
    (f'MODEL_SHA = "{H64}"', f'MODEL_SHA = "{H64}"'),
    ("pin: numpy==1.26", "pin: numpy==1.26"),
    (
        "tracking 1234567812345678 is not a card",
        "tracking 1234567812345678 is not a card",
    ),
)


def fp(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class TheMoveChangedNothing(unittest.TestCase):
    def test_redact_is_the_dreamers_byte_for_byte(self):
        for text, want in GOLDEN:
            with self.subTest(text=text):
                self.assertEqual(S.redact(text), want)
                self.assertEqual(read.redact(text), want)

    def test_the_dreamers_names_are_still_there(self):
        """`store/plugins/pack.py` asks the dreamer's module for two of the
        private helpers by name, and the dreamer's run for the three public
        ones."""
        for name in ("redact", "redact_value", "redact_candidate"):
            self.assertTrue(callable(getattr(read, name)), name)
        self.assertTrue(read._secret_name("GITHUB_TOKEN"))
        self.assertEqual(read._segments("dbPassWd")[:2], ["db", "pass"])


class FindSaysWhereAndWhatKind(unittest.TestCase):
    KINDS = (
        ("before sk-ant-api03-AbCdEfGhIjKlMnOpQrStUv after", "key"),
        ("before -phunter2 after", "password"),
        ("before password=correct-horse after", "password"),
        ("the wifi password is hunter2 for now", "password"),
        ("my pin is 4821", "pin"),
        (f"GITHUB_TOKEN={H40}", "named"),
        ("the api key 3f9a8b7c6d5e4f3a2b1c here", "named"),
        ("before account number 12345678 after", "account"),
        ("before DE89370400440532013000 after", "iban"),
        ("before 4111 1111 1111 1111 after", "card"),
        ("before 0123456789abcdef0123456789abcdef after", "hex"),
        (
            "before dGhpcyBpcyBhIGxvbmcgYmFzZTY0IHNlY3JldCB0b2tlbiBzdHJpbmc= "
            "after",
            "base64",
        ),
    )

    def test_find_names_the_kind_and_never_the_value(self):
        for text, kind in self.KINDS:
            with self.subTest(text=text):
                got = S.find(text)
                self.assertEqual([k for k, _ in got], [kind])
                for k, f in got:
                    self.assertIn(k, S.KINDS)
                    self.assertRegex(f, r"^[0-9a-f]{64}$")
                # Not a byte of the value in what comes back.
                self.assertNotIn("hunter2", repr(got))
                self.assertNotIn("AbCdEfGh", repr(got))

    def test_the_fingerprint_is_the_values_hash(self):
        """The value alone, never its name: the same key under another name is
        the same secret, and Task 5 asks the file now holds it."""
        self.assertEqual(
            S.find("x sk-ant-api03-AbCdEfGhIjKlMnOpQrStUv y"),
            [("key", fp("sk-ant-api03-AbCdEfGhIjKlMnOpQrStUv"))],
        )
        self.assertEqual(
            S.find("password=correct-horse"),
            [("password", fp("correct-horse"))],
        )
        self.assertEqual(
            S.find(f"GITHUB_TOKEN={H40}"), S.find(f"OTHER_TOKEN={H40}")
        )

    def test_one_password_is_one_fingerprint_however_it_is_quoted(self):
        """The password shape takes everything up to a space, so its quotes and
        a trailing comma came with it: one secret, written three ways in one
        file, read as three."""
        want = [("password", fp("hunter2abc"))]
        for line in (
            'password = "hunter2abc"',
            'password="hunter2abc",',
            "password: hunter2abc",
            "password=hunter2abc;",
        ):
            with self.subTest(line=line):
                self.assertEqual(S.find(line), want)

    def test_find_matches_what_redact_takes(self):
        """One engine, so the two cannot disagree about a line."""
        for text, _want in GOLDEN:
            with self.subTest(text=text):
                self.assertEqual(bool(S.find(text)), S.redact(text) != text)

    def test_a_value_is_found_once(self):
        """`GITHUB_TOKEN=sk-…` is the prefix's, and the name's step sees only
        the marker the first one left."""
        got = S.find("GITHUB_TOKEN=sk-ant-api03-AbCdEfGhIjKlMnOpQrStUv")
        self.assertEqual(
            got, [("key", fp("sk-ant-api03-AbCdEfGhIjKlMnOpQrStUv"))]
        )

    def test_find_reads_each_line_alone(self):
        a, b = "the wifi password is", "hunter2! for now"
        self.assertEqual(S.find(a + "\n" + b), S.find(a) + S.find(b))
        self.assertEqual(S.find(a + "\n" + b), [])
        two = "password=correct-horse\nmy pin is 4821"
        self.assertEqual(
            S.find(two),
            S.find("password=correct-horse") + S.find("my pin is 4821"),
        )


class InCodeAnExpressionIsNotASecret(unittest.TestCase):
    """The shapes were written for prose, where `token = x` is somebody saying
    what their token is."""

    EXPRESSIONS = (
        'api_key = os.environ["API_KEY"]',
        "token = get_token()",
        "def check(password: str) -> bool:",
        "password = request.form.get('pw')",
        'parser.add_argument("-p", "--port", type=int)',
        "return -price * qty",
        "self.secret = settings.SECRET_VALUE",
        "headers = {'Authorization': 'Bearer ' + token}",
        "items = [{id: 1001}, {id: 1002}]",
        # A quoted name is still a name: a setting's key, an error
        # code, the name of the variable a key is read from.
        'Param("advisor", api_key="_advisor_enabled", default=False)',
        'self.stub.token_error = "invalid_client"',
        'TOKEN_ENV = "YVSAI_TELEGRAM_API_KEY"',
        # A host, a page, a dotted key in the keyring, a mark, nothing.
        'TOKEN_HOST = "huggingface.co"',
        'TOKEN_PAGE = "https://huggingface.co/settings/tokens"',
        'SECRET = "hub.huggingface"',
        'PASS: "\u2713",',
        'password = ""',
        # And a placeholder is where a secret comes from, not one.
        'API_TOKEN = "${API_TOKEN_FROM_THE_ENVIRONMENT}"',
        # A URL's path after its host is not base64, and a nil UUID's
        # digits are not a card number.
        '("http://schemas.microsoft.com/office/2011/relationships/'
        'commentsExtended", "commentsExtended.xml"),',
        'session(sid + "-0000-0000-0000-000000000000")',
    )
    LITERALS = (
        ('password = "hunter2abc"', "password"),
        ('password="hunter2abc",', "password"),
        ('CARD = "4111 1111 1111 1111"', "card"),
        ('password = "correct-horse"', "password"),
        ('DB_SECRET = "postgres://app:hunter2abc@db.internal/app"', "named"),
        ("API_TOKEN = 'AbCdEf123456ghij'", "named"),
        (
            'client = Client(api_key="sk-ant-api03-AbCdEfGhIjKlMnOpQrStUv")',
            "key",
        ),
        ('aws = "AKIAABCDEFGHIJKLMNOP"', "key"),
        ('DB_URL_SECRET = "0123456789abcdef0123456789abcdef"', "named"),
    )

    def test_an_expression_is_not_found(self):
        for line in self.EXPRESSIONS:
            with self.subTest(line=line):
                self.assertEqual(S.find(line, mode="code"), [])

    def test_a_literal_is(self):
        for line, kind in self.LITERALS:
            with self.subTest(line=line):
                self.assertIn(kind, [k for k, _ in S.find(line, mode="code")])

    def test_code_finds_a_subset_of_what_prose_finds(self):
        """Code mode only drops a match, never adds one, so a secret the check
        raised from a line is still present when the whole file is read the
        broad way, and is never closed as fixed by mistake."""
        for line in self.EXPRESSIONS + tuple(t for t, _ in self.LITERALS):
            with self.subTest(line=line):
                broad = S.find(line)
                for hit in S.find(line, mode="code"):
                    self.assertIn(hit, broad)


class InAFileThatIsNotAProgram(unittest.TestCase):
    """A shell script, a Dockerfile, a YAML file, the docs: read for what is
    written in them, where an unquoted value IS a value."""

    NOT_SECRETS = (
        "mkdir -p build/out",
        "docker run -p 8080:80 nginx",
        "pip install --user requests",
        "docker run -u 1000:1000 image",
        'yvsai -p "what does src/x.py do"',
        "- the cron ticker (a `-p` run never fires scheduled tasks);",
        "**If tests pass:** continue to Step 2.",
        "docker login --password-stdin < token.txt",
        'curl -H "Authorization: Bearer $TOKEN" --token "$GH_TOKEN" x',
        'xmlns:wpc="http://schemas.microsoft.com/office/word/2010/'
        'wordprocessingCanvas"',
        'default="{00000000-0000-0000-0000-000000000000}"/>',
        "`entry.ts` reads `#session=<id>&token=<token>` and erases it.",
        'token = store.mint_token("busy")',
        "def check(password: str) -> bool:",
        "    token: opts.token,",
        'self.client(token="nonsense").stream_chat(',
        "  id: 12345",
        "scripts/start-server.sh --project-dir /path/to/project --open",
        "npm --prefix frontend/web run build",
        "qpdf --empty --pages in.pdf 1-3 -- out.pdf",
        "train --tokenizer bpe --userdir ./x",
        'api_key="_embeddings",',
        "find . -name '*.txt' -printf '%p\\n'",
        "find . emits ./-prefixed paths",
        '<img src="https://mintcdn.com/x/a.png?fit=max&n=4Bny2bjzuGBK7o00'
        '&s=87782ff239b297d9a9e8e1b72ed72db9" />',
    )
    SECRETS = (
        ("mysql -phunter2 -u root", "password"),
        ("curl -u admin:s3cretpass https://x.example", "password"),
        ("app --password=hunter2abc --verbose", "password"),
        ("PASSWORD=swordfish", "password"),
        ("DB_PASSWORD=swordfish", "named"),
        ("API_TOKEN=AbCdEf123456ghij", "named"),
        ("export GITHUB_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz0123", "key"),
        ("  password: hunter2abc", "password"),
        ("the deploy key is 0123456789abcdef0123456789abcdef", "hex"),
    )

    def test_these_are_not_found(self):
        for line in self.NOT_SECRETS:
            with self.subTest(line=line):
                self.assertEqual(S.find(line, mode="file"), [])

    def test_these_are(self):
        for line, kind in self.SECRETS:
            with self.subTest(line=line):
                self.assertIn(kind, [k for k, _ in S.find(line, mode="file")])

    def test_a_file_finds_a_subset_of_what_prose_finds(self):
        for line in self.NOT_SECRETS + tuple(t for t, _ in self.SECRETS):
            with self.subTest(line=line):
                broad = S.find(line)
                for hit in S.find(line, mode="file"):
                    self.assertIn(hit, broad)

    def test_an_unknown_mode_is_refused(self):
        with self.assertRaises(ValueError):
            S.find("x", mode="yaml")


H32 = "0123456789abcdef0123456789abcdef"


class AHostileLineHoldsNothing(unittest.TestCase):
    """The shapes run on the review's thread and in `security_dismiss`'s own
    dispatch, and a shape that reads the rest of the line again at every place
    it could start holds the GIL."""

    BOUND = 0.5

    def took(self, fn, *args, **kw) -> float:
        start = time.monotonic()
        fn(*args, **kw)
        return time.monotonic() - start

    def test_a_line_of_nested_assignments(self):
        line = "a=" * 30_000
        self.assertLess(self.took(S.redact, line), self.BOUND)
        self.assertLess(self.took(S.find, line), self.BOUND)

    def test_a_line_of_hex_runs(self):
        line = " ".join([H32] * 6_000)
        self.assertLess(self.took(S.redact, line), self.BOUND)
        self.assertLess(self.took(S.find, line, mode="file"), self.BOUND)

    def test_a_line_of_account_words(self):
        """`ssn-` again and again, with no digit: each word read the rest of
        the line for one, since a hyphen does not end the value."""
        line = "ssn-" * 15_000
        self.assertLess(self.took(S.redact, line), self.BOUND)
        self.assertLess(self.took(S.find, line), self.BOUND)

    def test_an_account_number_is_still_taken_whole(self):
        number = "ab-" * 20 + "12345678" + "-cd" * 300
        self.assertEqual(
            S.redact(f"account number {number} after"),
            "account [redacted] after",
        )
        self.assertEqual(S.find(f"ssn: {number}"), [("account", fp(number))])

    def test_a_long_line_is_read_whole_and_at_once(self):
        """A minified bundle is one line."""
        line = "eyJ" * 350_000
        self.assertLess(self.took(S.find, line, mode="file"), self.BOUND)

    def test_a_key_in_a_long_line_is_still_found(self):
        """Wherever it sits: the first cut read a line past 4 KB in pieces and
        cut a value where a piece ran out with no space in its second half,
        which a minified line mostly has not."""
        key = "AKIAZQ3MVX7P2KTH9WEB"
        alone = S.find(key, mode="file")
        self.assertEqual([k for k, _ in alone], ["key"])
        for line in (
            "x" * 10_000 + " " + key,
            "," * 4_090 + key + "," * 100,
            "a " * 2_047 + key + " tail",
        ):
            with self.subTest(at=line.index(key)):
                self.assertEqual(S.find(line, mode="file"), alone)

    def test_a_name_and_its_value_are_read_together_far_along(self):
        line = "x " * 2_040 + "password is hunter2! " + "y " * 50
        self.assertEqual(S.find(line), S.find("password is hunter2!"))

    def test_an_account_numbers_digits_may_start_anywhere_in_it(self):
        """A bound on what the shape costs must never become a bound on what it
        takes: the first cut looked for the digit in the run's first 64
        characters only (the commit's security review)."""
        for number in (
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ-1234",
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ" * 3 + "-1234",
            "a-" * 500 + "12345678",
        ):
            with self.subTest(n=len(number)):
                self.assertEqual(
                    S.redact(f"account: {number} after"),
                    "account [redacted] after",
                )
                self.assertEqual(
                    S.find(f"account: {number}"), [("account", fp(number))]
                )

    def test_a_long_gap_after_an_account_word_holds_nothing(self):
        """Every hostile line before this repeated a token; this one stretches
        a gap."""
        cases = (
            lambda gap: "account" + gap + "!",
            lambda gap: "ssn" + gap.replace(" ", "\t"),
            lambda gap: "id" + gap + ":" + gap + "!",
            lambda gap: "account" + gap + "number" + gap + "!",
        )
        for size in (1_000, 200_000):
            line = "my account" + "\n" * size
            self.assertLess(self.took(S.redact, line), self.BOUND)
            for make in cases:
                line = make(" " * size)
                self.assertLess(self.took(S.redact, line), self.BOUND)
                self.assertLess(
                    self.took(S.find, line, mode="file"), self.BOUND
                )
        for text in (
            "account   number   :   12345678",
            "account #  12345678",
            "id  :  12345",
        ):
            with self.subTest(text=text):
                self.assertNotIn("12345", S.redact(text))

    def test_a_word_that_is_not_a_number_leaves_the_next_one_read(self):
        """Read in a loop, a run with no number in it moves the scan on only as
        far as a word that could still lead to one: the next name after it, or
        a name that runs past it."""
        for text, want in (
            ("account: ssn 123456789", "account: ssn [redacted]"),
            ("account id: 12345", "account id [redacted]"),
            ("account no account 12345", "account no account [redacted]"),
            (
                "account: social security 123-45-6789",
                "account: social security [redacted]",
            ),
            ("see account x-ssnno.12345678", "see account x-ssn [redacted]"),
            ("an account of the day", "an account of the day"),
        ):
            with self.subTest(text=text):
                self.assertEqual(S.redact(text), want)

    def test_a_long_value_after_a_secrets_name_is_taken_whole(self):
        value = "Ab3" * 700
        self.assertEqual(
            S.redact(f"SECRET_KEY={value} after"),
            "SECRET_KEY=[redacted] after",
        )
        self.assertEqual(S.find(f"SECRET_KEY={value}"), [("named", fp(value))])
        self.assertEqual(
            S.find(f'SECRET_KEY = "{value}"', mode="code"),
            [("named", fp(value))],
        )

    def test_a_hex_far_along_a_url_is_still_the_urls(self):
        """A CDN's signature, three hundred characters past the `://`: a URL's
        path in a file, never a key."""
        url = "https://cdn.example.com/" + "p/" * 150 + "a.png?s=" + H32
        self.assertEqual(S.find(url, mode="file"), [])
        self.assertEqual([k for k, _ in S.find(url)], ["hex"])
        self.assertEqual([k for k, _ in S.find(H32, mode="file")], ["hex"])


if __name__ == "__main__":
    unittest.main()
