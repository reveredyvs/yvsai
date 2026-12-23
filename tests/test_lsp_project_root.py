"""A language server starts where the edited file's project is."""

from __future__ import annotations

from pathlib import Path

from tests.test_lsp_servers import Case


class _Here(Case):
    def project(self, rel: str, marker: str = "pyproject.toml") -> Path:
        d = self.work / rel
        d.mkdir(parents=True, exist_ok=True)
        if marker:
            (d / marker).write_text("")
        return d

    def venv(self, folder: Path, name: str = ".venv") -> Path:
        v = folder / name
        (v / "bin").mkdir(parents=True, exist_ok=True)
        (v / "pyvenv.cfg").write_text("home = /usr/bin\n")
        return v

    def started(self, inst) -> list[dict]:
        return [m for m in self.sent(inst) if m.get("method") == "_started"]

    def inits(self, inst) -> list[dict]:
        return [m for m in self.sent(inst) if m.get("method") == "initialize"]


class TheRootIsTheFilesProject(_Here):
    def test_the_nearest_project_file_above_the_file(self):
        inst = self.add()
        guard = self.project("wa-guard")
        (guard / "tests").mkdir()
        p = guard / "tests" / "test_x.py"
        p.write_text("x\n")
        self.lsp.after_write(str(p))
        (init,) = self.inits(inst)
        self.assertEqual(init["params"]["rootUri"], guard.as_uri())
        (start,) = self.started(inst)
        self.assertEqual(start["cwd"], str(guard))

    def test_a_git_folder_when_no_project_file(self):
        inst = self.add()
        repo = self.project("repo", marker="")
        (repo / ".git").mkdir()
        (repo / "deep").mkdir()
        p = repo / "deep" / "a.py"
        p.write_text("x\n")
        self.lsp.after_write(str(p))
        (init,) = self.inits(inst)
        self.assertEqual(init["params"]["rootUri"], repo.as_uri())

    def test_the_session_folder_when_nothing_says(self):
        inst = self.add()
        self.lsp.after_write(str(self.file("x\n")))
        (init,) = self.inits(inst)
        self.assertEqual(init["params"]["rootUri"], self.work.as_uri())

    def test_never_above_the_session_folder(self):
        (self.work.parent / "package.json").write_text("{}")
        self.addCleanup((self.work.parent / "package.json").unlink)
        self.assertEqual(
            self.lsp.project_root(str(self.file("x\n"))), self.work
        )

    def test_a_file_outside_the_session_folder_is_the_session_folder(self):
        self.assertEqual(self.lsp.project_root("/usr/lib/x.py"), self.work)

    def test_two_projects_two_servers(self):
        inst = self.add()
        a, b = self.project("a"), self.project("b", marker="package.json")
        (a / "x.py").write_text("x\n")
        (b / "y.py").write_text("y\n")
        self.lsp.after_write(str(a / "x.py"))
        self.lsp.after_write(str(b / "y.py"))
        roots = sorted(m["params"]["rootUri"] for m in self.inits(inst))
        self.assertEqual(roots, sorted([a.as_uri(), b.as_uri()]))
        self.assertEqual(len(self.lsp.pids()), 2)

    def test_one_project_one_server(self):
        inst = self.add()
        a = self.project("a")
        (a / "x.py").write_text("x\n")
        (a / "y.py").write_text("y\n")
        self.lsp.after_write(str(a / "x.py"))
        self.lsp.after_write(str(a / "y.py"))
        self.assertEqual(len(self.inits(inst)), 1)

    def test_a_folder_the_plugin_names_still_wins(self):
        inst = self.add(workspaceFolder="${CLAUDE_PROJECT_DIR}")
        a = self.project("a")
        (a / "x.py").write_text("x\n")
        self.lsp.after_write(str(a / "x.py"))
        (init,) = self.inits(inst)
        self.assertEqual(init["params"]["rootUri"], self.work.as_uri())


class ItsToolsComeFirst(_Here):
    def test_a_dot_venv_is_the_environment(self):
        inst = self.add()
        guard = self.project("wa-guard")
        v = self.venv(guard)
        (guard / "m.py").write_text("x\n")
        self.lsp.after_write(str(guard / "m.py"))
        (start,) = self.started(inst)
        self.assertEqual(start["VIRTUAL_ENV"], str(v))
        self.assertTrue(start["PATH"].startswith(str(v / "bin")))

    def test_a_plain_venv_too(self):
        inst = self.add()
        a = self.project("a")
        v = self.venv(a, "venv")
        (a / "m.py").write_text("x\n")
        self.lsp.after_write(str(a / "m.py"))
        (start,) = self.started(inst)
        self.assertEqual(start["VIRTUAL_ENV"], str(v))

    def test_a_folder_named_venv_without_its_file_is_not_one(self):
        inst = self.add()
        a = self.project("a")
        (a / ".venv" / "bin").mkdir(parents=True)
        (a / "m.py").write_text("x\n")
        self.lsp.after_write(str(a / "m.py"))
        (start,) = self.started(inst)
        self.assertEqual(start["VIRTUAL_ENV"], "")

    def test_node_modules_bin(self):
        inst = self.add()
        a = self.project("web", marker="package.json")
        (a / "node_modules" / ".bin").mkdir(parents=True)
        (a / "m.py").write_text("x\n")
        self.lsp.after_write(str(a / "m.py"))
        (start,) = self.started(inst)
        self.assertTrue(
            start["PATH"].startswith(str(a / "node_modules" / ".bin"))
        )

    def test_the_rest_of_path_is_kept(self):
        import os

        inst = self.add()
        a = self.project("a")
        self.venv(a)
        (a / "m.py").write_text("x\n")
        self.lsp.after_write(str(a / "m.py"))
        (start,) = self.started(inst)
        self.assertTrue(start["PATH"].endswith(os.environ["PATH"]))

    def test_a_path_the_plugin_sets_wins(self):
        inst = self.add(
            env={
                "FAKE_LSP_LOG": "${CLAUDE_PLUGIN_DATA}/sent.jsonl",
                "PATH": "/plugin/says",
            }
        )
        a = self.project("a")
        self.venv(a)
        (a / "m.py").write_text("x\n")
        self.lsp.after_write(str(a / "m.py"))
        (start,) = self.started(inst)
        self.assertEqual(start["PATH"], "/plugin/says")


class AMissingEnvironmentIsSaid(_Here):
    def test_mostly_unresolved_imports_name_the_root_and_the_door(self):
        self.add()
        a = self.project("a")
        p = a / "m.py"
        p.write_text("import x  # UNRESOLVED\nimport y  # UNRESOLVED\n")
        got = self.lsp.after_write(str(p))
        self.assertEqual(got.errors, 2)
        head = got.note.split("<untrusted_data_")[0]
        self.assertIn("import could not be found", head)
        self.assertIn("started at a", head)
        self.assertIn("no environment", head)
        self.assertIn('lsp(action="root"', head)

    def test_it_names_the_environment_it_had(self):
        self.add()
        a = self.project("a")
        self.venv(a)
        p = a / "m.py"
        p.write_text("import x  # UNRESOLVED\n")
        head = self.lsp.after_write(str(p)).note.split("<untrusted_data_")[0]
        self.assertIn("a/.venv", head)

    def test_real_errors_beside_one_import_say_nothing_more(self):
        self.add()
        p = self.file("import x  # UNRESOLVED\ny  # ERROR\nz  # ERROR\n")
        got = self.lsp.after_write(str(p))
        self.assertEqual(got.errors, 3)
        self.assertNotIn('lsp(action="root"', got.note)

    def test_a_clean_file_says_nothing(self):
        self.add()
        self.assertEqual(self.lsp.after_write(str(self.file("x\n"))).note, "")


class TheModelMayPointIt(_Here):
    def test_a_root_and_an_environment(self):
        inst = self.add()
        top = self.project("mono", marker="package.json")
        sub = self.project("mono/py", marker="")
        v = self.venv(self.work, "envs-py")
        out = self.lsp.point(str(sub), str(v))
        self.assertNotIn("error", out)
        (sub / "m.py").write_text("x\n")
        self.lsp.after_write(str(sub / "m.py"))
        (init,) = self.inits(inst)
        self.assertEqual(init["params"]["rootUri"], sub.as_uri())
        (start,) = self.started(inst)
        self.assertEqual(start["VIRTUAL_ENV"], str(v))
        self.assertNotEqual(top, sub)

    def test_a_server_already_running_there_is_started_again(self):
        inst = self.add()
        a = self.project("a")
        (a / "m.py").write_text("x\n")
        self.lsp.after_write(str(a / "m.py"))
        v = self.venv(a, "other")
        self.lsp.point(str(a), str(v))
        self.lsp.after_write(str(a / "m.py"))
        starts = self.started(inst)
        self.assertEqual(len(starts), 2)
        self.assertEqual(starts[-1]["VIRTUAL_ENV"], str(v))
        self.assertEqual(len(self.lsp.pids()), 1)

    def test_only_inside_the_session_folder(self):
        out = self.lsp.point("/usr", "")
        self.assertTrue(out.startswith("error:"), out)
        a = self.project("a")
        out = self.lsp.point(str(a), "/usr")
        self.assertTrue(out.startswith("error:"), out)

    def test_a_folder_that_is_not_there(self):
        out = self.lsp.point(str(self.work / "nope"), "")
        self.assertTrue(out.startswith("error:"), out)

    def test_an_environment_needs_its_bin(self):
        a = self.project("a")
        out = self.lsp.point(str(a), str(a))
        self.assertTrue(out.startswith("error:"), out)

    def test_a_reset_forgets_it(self):
        a = self.project("a", marker="")
        self.lsp.point(str(a), "")
        self.lsp.reset()
        (a / "m.py").write_text("x\n")
        self.assertEqual(self.lsp.project_root(str(a / "m.py")), self.work)


class ThroughTheTool(_Here):
    def setUp(self):
        super().setUp()
        from yvsai.tools.registry import registry

        self.registry = registry

        def forget():
            registry.remove_tool("lsp")
            registry.parked.pop("lsp", None)

        self.addCleanup(forget)

    def call(self, **args):
        self.add()
        self.lsp.sync_tool()
        self.registry.unpark(["lsp"])
        return self.registry.dispatch_view("lsp", args)

    def test_root_needs_no_line_or_column(self):
        a = self.project("a")
        v = self.venv(a)
        out, _view = self.call(action="root", path=str(a), env=str(v))
        self.assertFalse(out.startswith("error"), out)
        self.assertIn("a/.venv", out)

    def test_navigation_still_needs_them(self):
        out, _view = self.call(action="hover", path=str(self.file("x\n")))
        self.assertIn("line and column", out)

    def test_the_row_says_where(self):
        from yvsai.tools.lsp_tool import LspTool

        row = LspTool().row({"action": "root", "path": "a", "env": "a/.venv"})
        self.assertIn("root", row)
        self.assertIn("a/.venv", row)


if __name__ == "__main__":
    import unittest

    unittest.main()
