"""The contract between a session and the phone daemon (`core/telegram/
proto.py`), and the daemon's files being the program's own.
"""

import os
import stat
import tempfile
import unittest
from unittest import mock

from yvsai import paths
from yvsai.core.telegram import proto


class AnEncodedLineReadsBack(unittest.TestCase):
    def test_one_message(self):
        m = {"t": "say", "id": "1", "text": "héllo\nthere"}
        self.assertEqual(proto.Reader().feed(proto.encode(m)), [m])

    def test_a_line_in_two_pieces_arrives_once(self):
        m = {"t": "ping", "id": "7"}
        data = proto.encode(m)
        r = proto.Reader()
        self.assertEqual(r.feed(data[:5]), [])
        self.assertEqual(r.feed(data[5:]), [m])

    def test_two_lines_in_one_read(self):
        a, b = {"t": "stop"}, {"t": "yield"}
        r = proto.Reader()
        self.assertEqual(r.feed(proto.encode(a) + proto.encode(b)), [a, b])


class ALineOverTheCapIsRefused(unittest.TestCase):
    def test_no_newline_past_the_cap(self):
        with self.assertRaises(proto.ProtoError):
            proto.Reader().feed(b"x" * (proto.MAX_LINE + 1))

    def test_encode_refuses(self):
        with self.assertRaises(proto.ProtoError):
            proto.encode({"t": "say", "id": "1", "text": "x" * proto.MAX_LINE})

    def test_not_an_object(self):
        with self.assertRaises(proto.ProtoError):
            proto.Reader().feed(b"[1,2]\n")
        with self.assertRaises(proto.ProtoError):
            proto.Reader().feed(b'{"no": "verb"}\n')


class EveryVerbHasItsFields(unittest.TestCase):
    def test_missing_field_is_named(self):
        why = proto.check({"t": "say", "id": "1"}, proto.IN)
        self.assertIn("text", why)

    def test_unknown_verb(self):
        self.assertIn("unknown", proto.check({"t": "nope"}, proto.IN))

    def test_a_whole_message_passes(self):
        self.assertIsNone(
            proto.check({"t": "say", "id": "1", "text": "x"}, proto.IN)
        )

    def test_hello_role_is_one_of_three(self):
        h = proto.hello("terminal", None)
        self.assertIsNone(proto.check(h, proto.IN))
        h["role"] = "root"
        self.assertIn("role", proto.check(h, proto.IN))


class NoVerbSpeaksForThePerson(unittest.TestCase):
    def test_none_of_the_persons_verbs_is_inbound(self):
        for verb in ("phone_message", "answer", "reply"):
            with self.subTest(verb=verb):
                self.assertNotIn(verb, proto.IN)
                self.assertIn(verb, proto.OUT)

    def test_taking_or_holding_a_message_names_it_and_carries_no_words(self):
        for verb in ("took", "held"):
            with self.subTest(verb=verb):
                self.assertEqual(proto.IN[verb], frozenset({"update"}))
                self.assertIsNone(
                    proto.check({"t": verb, "update": 7}, proto.IN)
                )


class TheKeyIsPrivate(unittest.TestCase):
    def test_mode_and_shape(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"YVSAI_HOME": d}):
                key = proto.make_key()
                path = paths.telegram_socket_key()
                mode = stat.S_IMODE(os.stat(path).st_mode)
                self.assertEqual(mode, 0o600)
                self.assertEqual(len(key), 64)
                self.assertEqual(proto.read_key(), key)
                self.assertNotEqual(proto.make_key(), key)

    def test_a_link_is_not_read(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"YVSAI_HOME": d}):
                path = paths.telegram_socket_key()
                path.parent.mkdir(parents=True)
                elsewhere = os.path.join(d, "other")
                with open(elsewhere, "w") as f:
                    f.write("a" * 64)
                os.symlink(elsewhere, path)
                self.assertIsNone(proto.read_key())


class NoDaemonIsAnOSError(unittest.TestCase):
    def test_connect_raises(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"YVSAI_HOME": d}):
                with self.assertRaises(OSError):
                    proto.connect(timeout=0.5)


class TheDaemonsFilesAreProtected(unittest.TestCase):
    def test_writes_are_refused_and_the_key_is_hidden(self):
        from yvsai.core import sandbox
        from yvsai.tools import permissions as perm

        for p in (
            paths.telegram_socket_key(),
            paths.telegram_topics_file(),
            paths.telegram_queue_dir() / "9.json",
        ):
            with self.subTest(p=p):
                self.assertTrue(perm.writing_here_is_hardline(str(p)))
        self.assertIn(str(paths.telegram_socket_key()), sandbox.config_paths())
        self.assertIn(
            str(paths.telegram_topics_file()), sandbox.config_paths()
        )
        self.assertIn(str(paths.telegram_dir()), perm.protected_dirs())

    def test_the_socket_path_fits_a_unix_address(self):
        # sun_path is 108 bytes on Linux; a home under a long tmp
        # folder is where it would first not fit.
        self.assertLess(len(str(paths.telegram_socket()).encode()), 108)


if __name__ == "__main__":
    unittest.main()
