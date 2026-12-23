"""A model's own launch line, pasted once and kept."""

from __future__ import annotations

import io
import json
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_jobs import JobCase  # noqa: E402

REVS = """
  -m ~/models/qwen4-35b-a3b/UD-IQ2_XS/Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf \\
  -ngl 99 -ncmoe 99 -c 63488 -ctk q8_0 -ctv q8_0 -ub 512 -fa on -np 1 -t 8 --jinja
"""


class ReadingALine(unittest.TestCase):
    def parse(self, line):
        from yvsai.backend import modelflags

        return modelflags.parse(line)

    def refused(self, line) -> str:
        from yvsai.backend import modelflags

        with self.assertRaises(modelflags.Refused) as c:
            modelflags.parse(line)
        return str(c.exception)

    def test_revs_line_as_he_pasted_it(self):
        p = self.parse(REVS)
        self.assertEqual(
            p.settings,
            {
                "n_gpu_layers": 99,
                "n_cpu_moe": 99,
                "ctx": 63488,
                "cache_type_k": "q8_0",
                "cache_type_v": "q8_0",
                "ubatch": 512,
                "flash_attn": "on",
                "parallel": 1,
                "threads": 8,
            },
        )
        self.assertEqual(p.extra, [])
        self.assertTrue(
            p.model.endswith("Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf")
        )
        self.assertFalse(p.model.startswith("~"), "the home is spelled out")

    def test_the_programs_name_in_front_is_dropped(self):
        for lead in ("llama-server", "./llama-server", "/opt/x/llama-server"):
            self.assertEqual(
                self.parse(f"{lead} -t 8").settings, {"threads": 8}
            )

    def test_long_spellings_are_the_same_settings(self):
        p = self.parse(
            "--threads 8 --ctx-size 8192 --n-gpu-layers 20 --n-cpu-moe 37 "
            "--ubatch-size 256 --batch-size 1024 --parallel 2 "
            "--cache-type-k q4_0 --flash-attn off --no-kv-offload"
        )
        self.assertEqual(
            p.settings,
            {
                "threads": 8,
                "ctx": 8192,
                "n_gpu_layers": 20,
                "n_cpu_moe": 37,
                "ubatch": 256,
                "batch": 1024,
                "parallel": 2,
                "cache_type_k": "q4_0",
                "flash_attn": "off",
                "no_kv_offload": True,
            },
        )

    def test_a_switch_with_no_value_is_on(self):
        self.assertEqual(
            self.parse("--mlock --no-mmap").settings,
            {"mlock": True, "no_mmap": True},
        )
        self.assertEqual(self.parse("-fa -t 8").settings["flash_attn"], "on")

    def test_a_flag_this_program_has_no_setting_for_is_kept_as_written(self):
        p = self.parse("-t 8 --numa distribute --prio 2 --no-perf")
        self.assertEqual(p.settings, {"threads": 8})
        self.assertEqual(
            p.extra, ["--numa", "distribute", "--prio", "2", "--no-perf"]
        )

    def test_a_negative_number_is_a_value_not_a_flag(self):
        self.assertEqual(self.parse("--seed -1").extra, ["--seed", "-1"])

    def test_jinja_is_always_sent_so_it_is_not_kept(self):
        p = self.parse("--jinja -t 8")
        self.assertEqual((p.settings, p.extra), ({"threads": 8}, []))

    def test_what_is_this_programs_to_decide_is_refused(self):
        for flag in (
            "--port 9000",
            "--host 0.0.0.0",
            "--api-key secret",
            "--alias other",
            "-a other",
        ):
            said = self.refused(f"-t 8 {flag}")
            self.assertIn(flag.split()[0], said)
            self.assertNotIn("secret", said, "a refusal repeats no value")

    def test_a_value_out_of_range_says_which_flag(self):
        self.assertIn("-t", self.refused("-t 0"))
        self.assertIn("-ctk", self.refused("-ctk q99"))

    def test_a_flag_that_needs_a_value_and_has_none(self):
        self.assertIn("-c", self.refused("-t 8 -c"))
        self.assertIn("-c", self.refused("-c -t 8"))

    def test_a_word_that_is_no_flag(self):
        self.assertIn("banana", self.refused("-t 8 banana"))

    def test_nothing_at_all(self):
        self.assertIn("flag", self.refused("   "))
        self.assertIn("flag", self.refused("llama-server"))

    def test_only_a_model_path_is_nothing_to_save(self):
        self.assertIn("flag", self.refused("-m /tmp/x.gguf"))

    def test_an_unclosed_quote_is_said_not_raised(self):
        self.assertIn("quote", self.refused("-t 8 --x 'oops"))

    def test_nothing_a_terminal_would_act_on_is_kept(self):
        self.assertIn("printable", self.refused("--x \x1b[31m"))


class Kept(JobCase):
    """`JobCase` for its sealed home and nothing else."""

    def setUp(self):
        super().setUp()
        from yvsai.backend import modelflags

        self.mf = modelflags

    def test_saved_by_model_name_and_read_back(self):
        self.mf.save("qwen4", "-t 8 -c 8192 --numa distribute")
        got = self.mf.get("qwen4")
        self.assertEqual(got.settings, {"threads": 8, "ctx": 8192})
        self.assertEqual(got.extra, ["--numa", "distribute"])
        self.assertEqual(got.line, "-t 8 -c 8192 --numa distribute")
        self.assertIsNone(self.mf.get("other"))

    def test_the_line_kept_is_the_flags_without_the_model_or_the_program(self):
        self.mf.save("qwen4", "llama-server -m /x/y.gguf \\\n -t 8 --jinja")
        self.assertEqual(self.mf.get("qwen4").line, "-t 8")

    def test_a_refused_line_keeps_nothing_and_leaves_the_old_one(self):
        self.mf.save("qwen4", "-t 8")
        with self.assertRaises(self.mf.Refused):
            self.mf.save("qwen4", "-t 8 --port 1")
        self.assertEqual(self.mf.get("qwen4").settings, {"threads": 8})

    def test_clear(self):
        self.mf.save("qwen4", "-t 8")
        self.assertTrue(self.mf.clear("qwen4"))
        self.assertIsNone(self.mf.get("qwen4"))
        self.assertFalse(self.mf.clear("qwen4"))

    def test_it_is_a_file_under_the_home_that_is_protected(self):
        from yvsai import paths
        from yvsai.tools import permissions

        self.mf.save("qwen4", "-t 8")
        f = paths.model_flags_file()
        self.assertTrue(f.exists())
        self.assertTrue(str(f).startswith(str(paths.home())))
        self.assertIn(str(f), permissions.protected_paths())

    def test_a_broken_file_is_no_flags_and_not_a_crash(self):
        from yvsai import paths

        f = paths.model_flags_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("{not json")
        self.assertIsNone(self.mf.get("qwen4"))
        f.write_text(json.dumps({"qwen4": {"line": "--port 1"}}))
        self.assertIsNone(self.mf.get("qwen4"), "re-read through the parser")

    def test_what_is_on_disk_is_read_again_through_the_parser(self):
        """The file is a user's to edit; a setting written into it by hand is
        held to the same ranges a pasted one is."""
        from yvsai import paths

        f = paths.model_flags_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(
            json.dumps(
                {"qwen4": {"line": "-t 8", "settings": {"threads": 9999}}}
            )
        )
        self.assertEqual(self.mf.get("qwen4").settings, {"threads": 8})


class OnTopOfTheProfile(Kept):
    def apply(self, settings, name="qwen4"):
        return self.mf.apply(settings, name)

    def test_the_saved_settings_win_and_the_rest_stays(self):
        self.mf.save("qwen4", "-t 8 -c 63488")
        s = {"threads": 6, "ctx": 8192, "ubatch": 256}
        self.assertTrue(self.apply(s))
        self.assertEqual(
            (s["threads"], s["ctx"], s["ubatch"]), (8, 63488, 256)
        )

    def test_placing_layers_makes_the_launch_manual(self):
        self.mf.save("qwen4", "-ngl 99 -ncmoe 99")
        s = {"offload_strategy": "adaptive"}
        self.apply(s)
        self.assertEqual(s["offload_strategy"], "manual")
        self.assertEqual(s["_offload_before"], "adaptive")

    def test_a_line_that_places_nothing_leaves_the_strategy(self):
        self.mf.save("qwen4", "-t 8")
        s = {"offload_strategy": "adaptive"}
        self.apply(s)
        self.assertEqual(s["offload_strategy"], "adaptive")
        self.assertNotIn("_offload_before", s)

    def test_the_next_model_gets_the_strategy_back(self):
        """`manual` is written into the settings the way the profile is, and
        the settings outlive the model: without this the next model, which
        nobody tuned, would start `manual` on a guess."""
        self.mf.save("qwen4", "-ngl 99 -ncmoe 99")
        s = {"offload_strategy": "adaptive"}
        self.apply(s)
        self.assertFalse(self.apply(s, "another-model"))
        self.assertEqual(s["offload_strategy"], "adaptive")
        self.assertNotIn("_offload_before", s)
        self.assertNotIn("_extra_args", s)

    def test_twice_running_does_not_lose_what_it_was_before(self):
        self.mf.save("qwen4", "-ngl 99")
        s = {"offload_strategy": "adaptive"}
        self.apply(s)
        self.apply(s)
        self.assertEqual(s["_offload_before"], "adaptive")

    def test_the_marker_survives_a_restart(self):
        from yvsai.store import settings

        self.assertIn("_offload_before", settings.PERSISTED)

    def test_the_extra_words_ride_the_settings_to_the_launch(self):
        self.mf.save("qwen4", "-t 8 --numa distribute")
        s = {}
        self.apply(s)
        self.assertEqual(s["_extra_args"], ["--numa", "distribute"])


class TheLaunchLine(Kept):
    def argv(self, s):
        from yvsai.backend import models, server

        m = models.Model(path=Path("/x/q.gguf"), name="qwen4", size_bytes=1)
        return server.build_argv(m, s, binary=Path("/bin/llama-server"))

    def base(self):
        from yvsai.core.params import ALL

        return {p.name: p.default for p in ALL.values()}

    def test_a_saved_line_is_what_is_launched(self):
        self.mf.save("qwen4", REVS)
        s = self.base()
        self.mf.apply(s, "qwen4")
        argv = self.argv(s)
        text = " ".join(argv)
        for want in (
            "-ngl 99",
            "-ncmoe 99",
            "-c 63488",
            "-ctk q8_0",
            "-ctv q8_0",
            "-ub 512",
            "-fa on",
            "-np 1",
            "-t 8",
        ):
            self.assertIn(want, text)
        self.assertNotIn("--fit", argv, "placed by hand, not fitted")
        self.assertEqual(argv.count("--jinja"), 1)

    def test_without_one_the_launch_is_as_it_was(self):
        s = self.base()
        before = self.argv(dict(s))
        self.mf.apply(s, "qwen4")
        self.assertEqual(self.argv(s), before)
        self.assertIn("--fit", before)

    def test_the_extra_words_are_appended_as_written(self):
        self.mf.save("qwen4", "-t 8 --numa distribute")
        s = self.base()
        self.mf.apply(s, "qwen4")
        argv = self.argv(s)
        at = argv.index("--numa")
        self.assertEqual(argv[at : at + 2], ["--numa", "distribute"])

    def test_an_extra_word_the_server_refused_once_is_not_sent_again(self):
        from yvsai.backend import server

        self.mf.save("qwen4", "-t 8 --numa distribute --prio 2")
        server.note_refused("qwen4", ["--numa"])
        s = self.base()
        self.mf.apply(s, "qwen4")
        argv = self.argv(s)
        self.assertNotIn("--numa", argv)
        self.assertNotIn("distribute", argv)
        self.assertIn("--prio", argv)

    def test_what_rides_in_settings_cannot_carry_an_owned_flag(self):
        """`_extra_args` is read off the settings, which a file holds: held
        again where it is used."""
        s = self.base()
        s["_extra_args"] = ["--port", "1", "--numa", "x", 7, "--host", "h"]
        argv = self.argv(s)
        self.assertEqual(argv.count("--port"), 1, "the program's own")
        self.assertNotIn("h", argv)
        self.assertIn("--numa", argv)


class TheCommand(Kept):
    def setUp(self):
        super().setUp()
        from yvsai.backend import models
        from yvsai.ui import render, theme

        self.out = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.out)
        self.gguf = Path(self.tmp.name) / "q.gguf"
        self.gguf.write_bytes(b"GGUF")
        self.m = models.Model(path=self.gguf, name="qwen4", size_bytes=4)
        self.other = models.Model(
            path=Path(self.tmp.name) / "o.gguf", name="other", size_bytes=4
        )
        self.app = types.SimpleNamespace(
            t=theme.get(theme.DEFAULT),
            models=[self.m, self.other],
            model=self.other,
            remote=None,
            settings={},
            screen=None,
        )

    def run_cmd(self, arg) -> str:
        from yvsai.commands import model as cmd

        self.out.seek(0)
        self.out.truncate()
        cmd.set_flags(self.app, arg)
        return self.out.getvalue()

    def test_a_line_naming_a_model_is_saved_for_that_model(self):
        said = self.run_cmd(f"-m {self.gguf} -t 8 -c 8192")
        self.assertEqual(self.mf.get("qwen4").settings["threads"], 8)
        self.assertIsNone(self.mf.get("other"))
        self.assertIn("qwen4", said)

    def test_with_no_model_named_it_is_the_one_in_use(self):
        self.run_cmd("-t 8")
        self.assertEqual(self.mf.get("other").settings, {"threads": 8})

    def test_a_path_that_is_no_listed_model_saves_nothing(self):
        said = self.run_cmd("-m /nowhere/z.gguf -t 8")
        self.assertIn("/nowhere/z.gguf", said)
        self.assertIsNone(self.mf.get("other"))

    def test_no_model_in_use_and_none_named(self):
        self.app.model = None
        said = self.run_cmd("-t 8")
        self.assertIn("-m", said)

    def test_bare_shows_what_is_saved_or_says_there_is_none(self):
        self.assertIn("none", self.run_cmd(""))
        self.run_cmd("-t 8 --numa distribute")
        said = self.run_cmd("")
        self.assertIn("-t 8 --numa distribute", said)

    def test_clear(self):
        self.run_cmd("-t 8")
        self.run_cmd("clear")
        self.assertIsNone(self.mf.get("other"))

    def test_a_refusal_is_said_and_keeps_nothing(self):
        said = self.run_cmd("-t 8 --port 9")
        self.assertIn("--port", said)
        self.assertIsNone(self.mf.get("other"))

    def test_saving_for_the_model_in_use_says_how_to_apply_it(self):
        self.assertIn("/restart", self.run_cmd("-t 8"))
        self.assertNotIn("/restart", self.run_cmd(f"-m {self.gguf} -t 8"))

    def test_flags_is_a_verb_of_model(self):
        import yvsai.commands as C

        self.assertIn("flags", C.get("model").verbs)


class TheLoadAppliesIt(unittest.TestCase):
    def test_after_the_profile_and_before_the_start(self):
        import inspect

        from yvsai.app import Repl

        src = inspect.getsource(Repl.load)
        prof = src.index("m.profile.items()")
        mine = src.index("modelflags.apply(")
        start = src.index("self.srv.start(")
        self.assertLess(prof, mine)
        self.assertLess(mine, start)


if __name__ == "__main__":
    unittest.main()
