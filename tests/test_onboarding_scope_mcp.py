"""Install scope for MCP servers and plugins: Everywhere, or Only this project."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai import paths  # noqa: E402
from yvsai.mcp import config as mcp_config  # noqa: E402
from yvsai.mcp.manager import Manager, Server  # noqa: E402

SCOPE = "github.com/someone/proj"
OTHER = "github.com/someone/other"


class _Home(unittest.TestCase):
    """A throwaway state home with a working folder beside it, and a project
    scope set the way boot sets one (`YVSAI_SCOPE`)."""

    scope = SCOPE

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.work = self.tmp / "work"
        self.work.mkdir()
        env = {"YVSAI_HOME": str(self.home), "YVSAI_SCOPE": self.scope}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)

    def write(self, path: Path, servers: dict, **extra) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mcpServers": servers, **extra}))

    def read(self, path: Path) -> dict:
        if not path.exists():
            return {}
        return json.loads(path.read_text())["mcpServers"]

    @property
    def mine(self) -> Path:
        return paths.mcp_file()

    @property
    def project(self) -> Path:
        return paths.project_mcp_file()


class TheProjectsOwnFile(_Home):
    def test_it_is_under_the_project_folder_in_the_state_home(self):
        self.assertEqual(
            self.project,
            paths.projects_root() / paths._safe_scope(SCOPE) / "mcp.json",
        )
        self.assertIn(self.home, self.project.parents)
        self.assertNotIn(self.work, self.project.parents)

    def test_with_no_project_there_is_none(self):
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": "global"}):
            self.assertIsNone(paths.project_mcp_file())

    def test_it_is_listed_where_the_guard_is_derived_from(self):
        listed = {str(p) for _, p in paths.describe()}
        self.assertIn(str(self.project), listed)


class TheLoadMergesTheTwo(_Home):
    def test_both_files_are_read_and_each_says_where_it_came_from(self):
        self.write(self.mine, {"a": {"command": "echo"}})
        self.write(self.project, {"b": {"command": "echo"}})
        got, err = mcp_config.load()
        self.assertEqual(err, "")
        self.assertEqual(set(got), {"a", "b"})
        self.assertEqual(got["a"].scope, "")
        self.assertEqual(got["b"].scope, "project")

    def test_the_project_wins_a_name_both_hold(self):
        self.write(self.mine, {"a": {"command": "echo", "args": ["home"]}})
        self.write(self.project, {"a": {"command": "echo", "args": ["here"]}})
        got, _ = mcp_config.load()
        self.assertEqual(got["a"].args, ["here"])
        self.assertEqual(got["a"].scope, "project")

    def test_another_projects_file_is_not_read_here(self):
        self.write(self.project, {"b": {"command": "echo"}})
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": OTHER}):
            got, _ = mcp_config.load()
        self.assertNotIn("b", got)

    def test_with_no_project_file_the_load_is_todays(self):
        self.write(self.mine, {"a": {"command": "echo"}})
        got, err = mcp_config.load()
        self.assertEqual((set(got), err), ({"a"}, ""))
        self.assertEqual(got["a"].scope, "")

    def test_a_broken_project_file_costs_its_own_servers_and_says_so(self):
        self.write(self.mine, {"a": {"command": "echo"}})
        self.project.parent.mkdir(parents=True, exist_ok=True)
        self.project.write_text('{"mcpServers": {')
        got, err = mcp_config.load()
        self.assertEqual(set(got), {"a"})
        self.assertIn(str(self.project), err)

    def test_the_scope_is_never_written_into_a_file(self):
        spec = mcp_config.ServerSpec(name="b", command="echo", scope="project")
        self.assertNotIn("scope", spec.to_json())


class ASaveGoesBackToItsFile(_Home):
    def setUp(self):
        super().setUp()
        self.write(
            self.mine,
            {"a": {"command": "echo", "args": ["a"]}, "s": {"command": "x"}},
        )
        self.write(
            self.project,
            {
                "b": {"command": "echo", "args": ["b"]},
                "s": {"command": "y", "unread": 1},
            },
        )
        self.mgr = Manager()
        self.addCleanup(self.mgr.shutdown)
        self.mgr.reload()

    def test_a_project_server_is_written_to_the_project_file_alone(self):
        before = self.mine.read_bytes()
        self.mgr.servers["b"].spec.disabled = True
        self.mgr.save("b")
        self.assertTrue(self.read(self.project)["b"]["disabled"])
        self.assertEqual(self.mine.read_bytes(), before)

    def test_it_merges_at_the_json_level_per_file(self):
        # Another terminal adds a server to the project file after this
        # one loaded it
        disk = self.read(self.project)
        disk["c"] = {"command": "z"}
        self.write(self.project, disk)
        self.mgr.servers["b"].spec.disabled = True
        self.mgr.save("b")
        after = self.read(self.project)
        self.assertIn("c", after)
        self.assertEqual(after["s"], {"command": "y", "unread": 1})

    def test_a_home_server_is_written_to_the_home_file_alone(self):
        before = self.project.read_bytes()
        self.mgr.servers["a"].spec.disabled = True
        self.mgr.save("a")
        self.assertTrue(self.read(self.mine)["a"]["disabled"])
        self.assertEqual(self.project.read_bytes(), before)

    def test_a_new_project_server_goes_to_the_project_file(self):
        self.mgr.servers["n"] = Server(
            mcp_config.ServerSpec(name="n", command="echo", scope="project")
        )
        self.mgr.save("n")
        self.assertIn("n", self.read(self.project))
        self.assertNotIn("n", self.read(self.mine))

    def test_removing_the_one_in_force_leaves_the_home_one_of_that_name(self):
        self.mgr.servers.pop("s")
        self.mgr.save("s")
        self.assertNotIn("s", self.read(self.project))
        self.assertEqual(self.read(self.mine)["s"], {"command": "x"})

    def test_removing_a_home_server_leaves_the_project_file(self):
        before = self.project.read_bytes()
        self.mgr.servers.pop("a")
        self.mgr.save("a")
        self.assertNotIn("a", self.read(self.mine))
        self.assertEqual(self.project.read_bytes(), before)

    def test_a_broken_project_file_is_not_written_over(self):
        self.project.write_text('{"mcpServers": {"b": ')
        self.mgr.servers["b"].spec.disabled = True
        with self.assertRaises(ValueError):
            self.mgr.save("b")
        self.assertEqual(self.project.read_text(), '{"mcpServers": {"b": ')

    def test_with_no_project_a_project_server_is_not_saved_anywhere(self):
        self.mgr.servers["n"] = Server(
            mcp_config.ServerSpec(name="n", command="echo", scope="project")
        )
        before = self.mine.read_bytes()
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": "global"}):
            with self.assertRaises(ValueError):
                self.mgr.save("n")
        self.assertEqual(self.mine.read_bytes(), before)

    def test_the_whole_set_save_never_writes_a_project_server_home(self):
        servers = {n: s.spec for n, s in self.mgr.servers.items()}
        mcp_config.save(servers)
        self.assertNotIn("b", self.read(self.mine))


FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


class _Keys:
    """`prov.secrets` as a dict."""

    def __init__(self):
        self.into: dict[str, str] = {}

    def set(self, key, value):
        self.into[key] = value
        return "the test keyring"

    def get(self, key):
        return self.into.get(key)


class _Keyring(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.backend import providers as prov

        self.keys = _Keys()
        self.addCleanup(setattr, prov, "secrets", prov.secrets)
        prov.secrets = self.keys


def _needs_a_key(name: str = "srv"):
    from yvsai.mcp.recipe import Need, Recipe

    return Recipe(
        name=name,
        kind="stdio",
        command="echo",
        source="command",
        needs=[Need(name="API_KEY", secret=True, required=True)],
    )


def _remote(name: str = "web"):
    from yvsai.mcp.recipe import TOKEN, Need, Recipe

    return Recipe(
        name=name,
        kind="http",
        url="https://mcp.example/mcp",
        source="url",
        needs=[Need(name=TOKEN, secret=True, required=True, where="header")],
    )


class AProjectServersKeysAreItsOwn(_Keyring):
    def test_everywhere_the_keys_are_named_as_they_were(self):
        spec, secrets = _needs_a_key().spec({"API_KEY": "k"})
        self.assertEqual(secrets, {"mcp.srv.API_KEY": "k"})
        self.assertEqual(spec.env["API_KEY"], "${secret:mcp.srv.API_KEY}")
        self.assertEqual(spec.scope, "")
        spec, secrets = _remote().spec({"Authorization": "t"})
        self.assertEqual(secrets, {"mcp.web": "t"})
        self.assertEqual(spec.token, "${secret:mcp.web}")

    def test_for_this_project_they_are_named_for_it(self):
        spec, secrets = _needs_a_key().spec({"API_KEY": "k"}, scope="project")
        (key,) = secrets
        self.assertNotEqual(key, "mcp.srv.API_KEY")
        self.assertEqual(spec.env["API_KEY"], "${secret:" + key + "}")
        self.assertEqual(spec.scope, "project")
        self.assertEqual(mcp_config.resolve(spec.env["API_KEY"]), "")
        self.keys.set(key, "k")
        self.assertEqual(mcp_config.resolve(spec.env["API_KEY"]), "k")

    def test_two_projects_servers_of_one_name_keep_two_keys(self):
        _, here = _needs_a_key().spec({"API_KEY": "k"}, scope="project")
        _, there_token = _remote().spec(
            {"Authorization": "t"}, scope="project"
        )
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": OTHER}):
            _, there = _needs_a_key().spec({"API_KEY": "k"}, scope="project")
            _, other_token = _remote().spec(
                {"Authorization": "t"}, scope="project"
            )
        self.assertNotEqual(set(here), set(there))
        self.assertNotEqual(set(there_token), set(other_token))

    def test_no_home_key_can_spell_a_project_key(self):
        # A home server's keys are `mcp.<name>` and `mcp.<name>.<VAR>`,
        # and a name opens with a letter or a digit (`recipe.NAME`)
        from yvsai.mcp import recipe

        _, secrets = _needs_a_key().spec({"API_KEY": "k"}, scope="project")
        (key,) = secrets
        second = key.split(".")[1]
        self.assertFalse(recipe.NAME.match(second), second)
        self.assertTrue(mcp_config.REF.fullmatch("${secret:" + key + "}"))

    def test_the_name_helper_is_the_one_both_use(self):
        self.assertEqual(mcp_config.secret_name("srv"), "mcp.srv")
        self.assertEqual(
            mcp_config.secret_name("srv", var="API_KEY"), "mcp.srv.API_KEY"
        )
        _, secrets = _needs_a_key().spec({"API_KEY": "k"}, scope="project")
        self.assertEqual(
            set(secrets),
            {mcp_config.secret_name("srv", "project", "API_KEY")},
        )


class TheInstallCardSaysTheScope(_Keyring):
    def test_everywhere_the_card_is_what_it_was(self):
        from yvsai.mcp import install

        r = _needs_a_key()
        self.assertEqual(install.card(r, scope="everywhere"), install.card(r))
        self.assertNotIn("project", install.card(r))

    def test_for_this_project_it_says_so_and_names_it(self):
        from yvsai.mcp import install

        text = install.card(_needs_a_key(), scope="project")
        self.assertIn("only in this project", text)
        self.assertIn(paths.scope_label(), text)

    def test_a_projects_own_key_is_its_own_and_the_homes_is_not(self):
        from yvsai.mcp import install
        from yvsai.mcp.recipe import Recipe

        own = mcp_config.secret_name("srv", "project", "X")
        r = Recipe(
            name="srv",
            kind="stdio",
            command="echo",
            source="paste",
            env={"X": "${secret:" + own + "}", "Y": "${secret:mcp.srv.Y}"},
        )
        text = install.card(r, scope="project")
        self.assertNotIn(f"{own}, a key in your keyring", text)
        self.assertIn("mcp.srv.Y, a key in your keyring", text)


class AProjectInstall(_Keyring):
    def setUp(self):
        super().setUp()
        self.mgr = Manager()
        self.addCleanup(self.mgr.shutdown)

    def _fake(self, name: str = "fake"):
        from yvsai.mcp.recipe import Recipe

        return Recipe(
            name=name,
            kind="stdio",
            command=sys.executable,
            args=[FAKE, "modern"],
            source="command",
        )

    def _install(self, r, scope="project", given=None):
        from yvsai.mcp import install

        return install.install(
            r,
            given or {},
            self.mgr,
            scope=scope,
            runner=lambda argv, env, timeout: (0, ""),
        )

    def test_it_is_saved_in_the_project_file_and_started(self):
        got = self._install(self._fake())
        self.assertTrue(got.ok, got.message)
        self.assertIn("fake", self.read(self.project))
        self.assertNotIn("fake", self.read(self.mine))
        self.assertEqual(self.mgr.servers["fake"].spec.scope, "project")
        self.assertTrue(self.mgr.servers["fake"].connected)

    def test_its_keys_go_to_the_projects_names(self):
        from yvsai.mcp.recipe import Need

        r = self._fake()
        r.optional = [Need(name="API_KEY", secret=True)]
        got = self._install(r, given={"API_KEY": "k"})
        self.assertTrue(got.ok, got.message)
        key = mcp_config.secret_name("fake", "project", "API_KEY")
        self.assertEqual(self.keys.into, {key: "k"})
        env = self.read(self.project)["fake"]["env"]
        self.assertEqual(env["API_KEY"], "${secret:" + key + "}")

    def test_everywhere_it_goes_home_as_it_did(self):
        got = self._install(self._fake(), scope="everywhere")
        self.assertTrue(got.ok, got.message)
        self.assertIn("fake", self.read(self.mine))
        self.assertFalse(self.project.exists())

    def test_with_no_project_open_nothing_is_written_or_started(self):
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": "global"}):
            got = self._install(self._fake())
        self.assertFalse(got.ok)
        self.assertIn("project", got.message)
        self.assertNotIn("fake", self.mgr.servers)
        self.assertEqual(self.keys.into, {})
        self.assertFalse(self.mine.exists())

    def test_a_name_already_set_up_here_is_taken_in_either_file(self):
        self.write(self.mine, {"fake": {"command": "echo"}})
        self.mgr.reload()
        got = self._install(self._fake())
        self.assertFalse(got.ok)
        self.assertIn("already set up", got.message)
        self.assertFalse(self.project.exists())

    def test_it_is_not_started_in_another_project(self):
        self.assertTrue(self._install(self._fake()).ok)
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": OTHER}):
            got, _ = mcp_config.load()
        self.assertNotIn("fake", got)


class TheModelsMcpDoor(_Keyring):
    """`mcp_install(source, name, scope)`: the attested tier as before, with
    the scope on its card."""

    def setUp(self):
        super().setUp()
        from yvsai.mcp import install, recipe
        from yvsai.mcp.manager import manager
        from yvsai.mcp.recipe import Plan, Recipe
        from yvsai.tools import mcp_tools

        saved = dict(manager.servers)
        manager.servers.clear()

        def back():
            manager.shutdown()
            manager.servers.clear()
            manager.servers.update(saved)

        self.addCleanup(back)
        self.mgr = manager
        fake = Recipe(
            name="fake",
            kind="stdio",
            command=sys.executable,
            args=[FAKE, "modern"],
            source="command",
        )
        q = mock.patch.object(
            recipe, "plan", lambda *a, **k: Plan(recipes=[fake])
        )
        q.start()
        self.addCleanup(q.stop)
        q = mock.patch.object(install, "run_warm", lambda *a, **k: (0, ""))
        q.start()
        self.addCleanup(q.stop)
        self.tool = mcp_tools.McpInstall()
        self.addCleanup(mcp_tools.forget_prepared)
        self.args = {"source": "npm:fake"}

    def test_the_scope_is_a_choice_of_two_with_everywhere_first(self):
        from yvsai.tools.mcp_tools import McpInstall

        prop = McpInstall.parameters["properties"]["scope"]
        self.assertEqual(prop["enum"], ["everywhere", "project"])
        self.assertNotIn("scope", McpInstall.parameters["required"])

    def test_the_card_names_this_project_only_when_asked(self):
        plain = self.tool.card(self.args)
        self.assertEqual(
            self.tool.card({**self.args, "scope": "everywhere"}), plain
        )
        project = self.tool.card({**self.args, "scope": "project"})
        self.assertIn("only in this project", project)
        self.assertNotIn("only in this project", plain)

    def test_the_approval_key_does_not_move_with_the_scope(self):
        self.tool.card(self.args)
        key = self.tool.header(self.args)
        for scope in ("everywhere", "project"):
            self.assertEqual(
                self.tool.header({**self.args, "scope": scope}), key
            )

    def test_with_no_project_open_it_is_refused_before_the_card(self):
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": "global"}):
            why = self.tool.unready({**self.args, "scope": "project"})
            self.assertEqual(self.tool.unready(self.args), "")
        self.assertTrue(why.startswith("error:"), why)
        self.assertIn("no project", why)

    def test_a_scope_it_does_not_know_is_refused(self):
        why = self.tool.unready({**self.args, "scope": "somewhere"})
        self.assertTrue(why.startswith("error:"), why)
        self.assertIn("everywhere", why)

    def test_run_installs_it_in_the_project_file_and_says_so(self):
        args = {**self.args, "scope": "project"}
        self.tool.card(args)
        said = self.tool.run(**args)
        self.assertIn("fake installed", said)
        self.assertIn("only in this project", said)
        self.assertIn("fake", self.read(self.project))
        self.assertNotIn("fake", self.read(self.mine))

    def test_run_with_no_scope_installs_it_everywhere_as_before(self):
        self.tool.card(self.args)
        said = self.tool.run(**self.args)
        self.assertIn("fake installed", said)
        self.assertNotIn("project", said)
        self.assertIn("fake", self.read(self.mine))
        self.assertFalse(self.project.exists())


from tests.plugin_fixtures import Home as _PluginHome  # noqa: E402
from tests.plugin_fixtures import skills_only  # noqa: E402
from tests.test_plugin_parity_install import _Market  # noqa: E402


class _Scoped:
    """A project scope set, as boot sets one, on a plugin fixture home."""

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"YVSAI_SCOPE": SCOPE})
        p.start()
        self.addCleanup(p.stop)

    def put(self, scope: str = "project", src=None, **kw):
        src = src or self.src
        return self.install.commit(
            self.install.prepare(str(src)), True, {}, scope=scope, **kw
        )

    def on(self, scope: str) -> list[str]:
        return [i.id for i, _ in self.store.active(scope)]


class APluginIsOnWhereItsRecordSays(_Scoped, _PluginHome):
    def setUp(self):
        super().setUp()
        self.src = self.plugin(skills_only("p"))

    def test_installed_for_this_project_it_is_on_here_and_nowhere_else(self):
        inst = self.put()
        self.assertEqual(inst.only_in, [SCOPE])
        self.assertEqual(self.on(SCOPE), ["local/p"])
        self.assertEqual(self.on(OTHER), [])
        self.assertEqual(self.on("global"), [])

    def test_every_loader_reads_it_through_the_scope(self):
        from yvsai.store.plugins import loaders

        self.put()
        here = [n for n, *_ in loaders.skill_entries(SCOPE)]
        there = [n for n, *_ in loaders.skill_entries(OTHER)]
        self.assertIn("p:a", here)
        self.assertEqual(there, [])
        self.assertIsNone(loaders.plugin("local/p", OTHER))

    def test_everywhere_the_record_is_what_it_was(self):
        inst = self.put(scope="everywhere")
        self.assertEqual(inst.only_in, [])
        self.assertEqual(self.on(OTHER), ["local/p"])
        raw = json.loads((paths.plugins_dir() / "installed.json").read_text())
        self.assertNotIn("only_in", raw["plugins"]["local/p"])
        default = self.install.commit(
            self.install.prepare(str(self.src)), True, {}
        )
        self.assertEqual(default.only_in, [])

    def test_a_second_project_is_added_beside_the_first(self):
        self.put()
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": OTHER}):
            inst = self.put()
        self.assertEqual(inst.only_in, [SCOPE, OTHER])
        self.assertEqual(self.on(SCOPE), ["local/p"])
        self.assertEqual(self.on(OTHER), ["local/p"])

    def test_installed_everywhere_after_it_is_on_everywhere(self):
        self.put()
        inst = self.put(scope="everywhere")
        self.assertEqual(inst.only_in, [])
        self.assertEqual(self.on(OTHER), ["local/p"])

    def test_one_already_everywhere_is_not_narrowed_by_a_project_install(
        self,
    ):
        self.put(scope="everywhere")
        inst = self.put()
        self.assertEqual(inst.only_in, [])
        self.assertEqual(self.on(OTHER), ["local/p"])

    def test_an_update_keeps_where_it_is_on(self):
        self.put()
        (self.src / "skills/a/SKILL.md").write_text(
            "---\nname: a\ndescription: Changed.\n---\nNew.\n"
        )
        inst = self.install.commit(
            self.install.prepare(str(self.src)), True, {}, update=True
        )
        self.assertEqual(inst.only_in, [SCOPE])
        self.assertEqual(self.on(OTHER), [])

    def test_off_here_still_turns_it_off_here(self):
        self.put()
        items = self.store.load()
        items["local/p"].off_in = [SCOPE]
        self.store.save(items)
        self.assertEqual(self.on(SCOPE), [])
        self.assertFalse(self.store.on_here(items["local/p"], SCOPE))

    def test_on_here_is_the_one_answer(self):
        inst = self.put()
        self.assertTrue(self.store.on_here(inst, SCOPE))
        self.assertFalse(self.store.on_here(inst, OTHER))
        inst.enabled = False
        self.assertFalse(self.store.on_here(inst, SCOPE))

    def test_with_no_project_open_it_is_refused_and_nothing_stays(self):
        p = self.install.prepare(str(self.src))
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": "global"}):
            with self.assertRaises(ValueError) as e:
                self.install.commit(p, True, {}, scope="project")
        self.assertIn("project", str(e.exception))
        self.assertEqual(self.store.load(), {})
        self.assertEqual(self.staging_left(), [])

    def test_a_scope_it_does_not_know_is_refused(self):
        p = self.install.prepare(str(self.src))
        with self.assertRaises(ValueError):
            self.install.commit(p, True, {}, scope="somewhere")
        self.assertEqual(self.store.load(), {})

    def test_a_record_read_back_is_coerced(self):
        self.put()
        f = paths.plugins_dir() / "installed.json"
        raw = json.loads(f.read_text())
        raw["plugins"]["local/p"]["only_in"] = OTHER
        f.write_text(json.dumps(raw))
        self.store._cached = None
        self.assertEqual(self.store.load()["local/p"].only_in, [OTHER])


class RemovingItHereLeavesItElsewhere(_Scoped, _PluginHome):
    def setUp(self):
        super().setUp()
        self.src = self.plugin(skills_only("p"))

    def test_a_project_of_several_is_taken_off_alone(self):
        self.put()
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": OTHER}):
            self.put()
        self.assertTrue(self.store.remove("local/p", scope=SCOPE))
        rec = self.store.load()["local/p"]
        self.assertEqual(rec.only_in, [OTHER])
        self.assertTrue(rec.path.is_dir())
        self.assertTrue(self.store.remove("local/p", scope=OTHER))
        self.assertNotIn("local/p", self.store.load())

    def test_with_no_scope_it_is_removed_as_it_was(self):
        self.put()
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": OTHER}):
            self.put()
        self.assertTrue(self.store.remove("local/p"))
        self.assertNotIn("local/p", self.store.load())

    def test_one_installed_everywhere_is_removed_whole(self):
        self.put(scope="everywhere")
        self.assertTrue(self.store.remove("local/p", scope=SCOPE))
        self.assertNotIn("local/p", self.store.load())


class WhatItBringsIsOnWhereItIs(_Scoped, _Market):
    def test_a_dependency_installs_for_the_same_project(self):
        self.market({"app": {"dependencies": ["vault"]}, "vault": {}})
        self.install.commit(
            self.install.prepare("app@mk"), True, {}, scope="project"
        )
        items = self.store.load()
        self.assertEqual(items["mk/vault"].only_in, [SCOPE])
        self.assertEqual(items["mk/app"].only_in, [SCOPE])

    def test_one_already_installed_elsewhere_is_turned_on_here_too(self):
        self.market({"app": {"dependencies": ["vault"]}, "vault": {}})
        self.install.commit(
            self.install.prepare("app@mk"), True, {}, scope="project"
        )
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": OTHER}):
            p = self.install.prepare("app@mk")
            self.assertEqual(p.already, ["mk/vault"])
            self.install.commit(p, True, {}, scope="project")
            on = [i.id for i, _ in self.store.active(OTHER)]
        self.assertEqual(sorted(on), ["mk/app", "mk/vault"])
        self.assertEqual(self.store.load()["mk/vault"].only_in, [SCOPE, OTHER])

    def test_everywhere_one_on_in_a_project_alone_is_turned_on_everywhere(
        self,
    ):
        self.market({"app": {"dependencies": ["vault"]}, "vault": {}})
        self.install.commit(
            self.install.prepare("vault@mk"), True, {}, scope="project"
        )
        self.install.commit(self.install.prepare("app@mk"), True, {})
        self.assertEqual(self.store.load()["mk/vault"].only_in, [])


class TheModelsPluginDoor(_Scoped, _PluginHome):
    """`plugin_install(source, scope)`: the attested tier as before, with the
    scope on its card."""

    def setUp(self):
        super().setUp()
        from yvsai.tools import plugin_tools

        self.mod = plugin_tools
        self.tool = plugin_tools.PluginInstall()
        self.addCleanup(plugin_tools.forget_prepared)
        q = mock.patch("yvsai.core.agents.is_child", return_value=False)
        q.start()
        self.addCleanup(q.stop)
        self.addCleanup(setattr, plugin_tools.PluginInstall, "app", None)
        self.github(skills_only("p"))
        self.args = {"source": "o/r"}

    def test_the_scope_is_a_choice_of_two_with_everywhere_first(self):
        params = self.mod.PluginInstall.parameters
        self.assertEqual(
            params["properties"]["scope"]["enum"], ["everywhere", "project"]
        )
        self.assertNotIn("scope", params["required"])

    def test_the_card_names_this_project_only_when_asked(self):
        plain = self.tool.card(self.args)
        self.assertEqual(
            self.tool.card({**self.args, "scope": "everywhere"}), plain
        )
        project = self.tool.card({**self.args, "scope": "project"})
        self.assertIn("only in this project", project)
        self.assertTrue(project.startswith(plain))
        self.assertNotIn("only in this project", plain)

    def test_the_approval_key_does_not_move_with_the_scope(self):
        self.tool.card(self.args)
        key = self.tool.header(self.args)
        for scope in ("everywhere", "project"):
            self.assertEqual(
                self.tool.header({**self.args, "scope": scope}), key
            )

    def test_with_no_project_open_it_is_refused_before_the_card(self):
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": "global"}):
            why = self.tool.unready({**self.args, "scope": "project"})
        self.assertTrue(why.startswith("error:"), why)
        self.assertIn("no project", why)
        self.assertEqual(self.staging_left(), [])

    def test_a_scope_it_does_not_know_is_refused(self):
        why = self.tool.unready({**self.args, "scope": "somewhere"})
        self.assertTrue(why.startswith("error:"), why)

    def test_run_installs_it_for_this_project_and_says_so(self):
        args = {**self.args, "scope": "project"}
        self.tool.card(args)
        said = self.tool.run(**args)
        self.assertFalse(said.startswith("error"), said)
        self.assertIn("only in this project", said)
        self.assertEqual(self.store.load()["github/p"].only_in, [SCOPE])

    def test_run_with_no_scope_installs_it_everywhere_as_before(self):
        self.tool.card(self.args)
        said = self.tool.run(**self.args)
        self.assertNotIn("this project", said)
        self.assertEqual(self.store.load()["github/p"].only_in, [])


class _Gate(_Home):
    def setUp(self):
        super().setUp()
        from yvsai.tools.permissions import approvals

        self.a = approvals
        for field in ("session_yolo", "session_mode"):
            self.addCleanup(
                setattr, approvals, field, getattr(approvals, field)
            )
        approvals.session_yolo = True
        approvals.session_mode = "yolo"
        self.there = (
            paths.projects_root() / paths._safe_scope(OTHER) / "mcp.json"
        )

    def refused(self, cmd: str) -> str:
        v = self.a.check(cmd)
        self.assertFalse(v.allowed, cmd)
        self.assertFalse(v.needs_prompt, cmd)
        self.assertIn("BLOCKED", str(v.reason or ""), cmd)
        return str(v.reason)


class EveryProjectsMcpFileIsTheProgramsToWrite(_Gate):
    def test_a_command_that_writes_one_is_refused_for_every_project(self):
        for f in (self.project, self.there):
            for cmd in (
                f"cp /tmp/x {f}",
                f"echo '{{}}' > {f}",
                f"sed -i s/a/b/ {f}",
                f"tee {f} < /tmp/x",
                f"cp /tmp/x {str(f).replace('mcp.json', 'mcp.js?n')}",
            ):
                with self.subTest(cmd=cmd):
                    self.refused(cmd)

    def test_the_refusal_names_the_door_and_not_another_tools(self):
        for f in (self.project, self.there):
            text = self.refused(f"cp /tmp/x {f}")
            self.assertIn("mcp_install", text)
            self.assertNotIn("cron_create", text)

    def test_the_file_tools_are_refused_with_the_door_named(self):
        from yvsai.tools.permissions import tool_hardline

        for f in (self.project, self.there):
            for tool in ("write_file", "edit_file"):
                with self.subTest(f=f, tool=tool):
                    why = tool_hardline(tool, {"path": str(f)})
                    self.assertIsNotNone(why)
                    self.assertIn("mcp_install", why)

    def test_reading_one_is_ordinary(self):
        from yvsai.tools.permissions import tool_hardline

        for f in (self.project, self.there):
            self.assertIsNone(tool_hardline("read_file", {"path": str(f)}))
            v = self.a.check(f"cat {f}")
            self.assertNotIn("BLOCKED", str(v.reason or ""))

    def test_this_projects_is_with_the_config_the_fence_hides(self):
        from yvsai.tools.permissions import protected_paths

        self.assertIn(str(self.project), protected_paths())
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": "global"}):
            self.assertNotIn("None", " ".join(protected_paths()))

    def test_a_file_beside_it_is_not_caught(self):
        v = self.a.check(f"cp /tmp/x {self.project.parent / 'notes.txt'}")
        self.assertNotIn("mcp", str(v.reason or ""))


class ThePluginScopeRecordIsTheProgramsToWrite(_Gate):
    """Where a plugin is on is a field of its record in installed.json, which
    is on `protected_paths()` and in the protected plugins folder."""

    def test_writing_it_is_refused_by_shell_and_by_tool(self):
        from yvsai.tools.permissions import tool_hardline

        f = paths.plugins_dir() / "installed.json"
        self.refused(f"cp /tmp/x {f}")
        self.refused(f"sed -i s/only_in/x/ {f}")
        self.assertIsNotNone(tool_hardline("write_file", {"path": str(f)}))


class InTheRealLayout(_Gate):
    """The state home where it really is, `~/.yvsai`, so the `~/` spellings a
    command uses are read as the shell reads them."""

    def setUp(self):
        super().setUp()
        person = self.tmp / "person"
        person.mkdir()
        env = {"HOME": str(person), "YVSAI_HOME": str(person / ".yvsai")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.safe = paths._safe_scope(OTHER)

    def test_a_tilde_and_a_shell_built_path_are_refused(self):
        for cmd in (
            f"cp x ~/.yvsai/projects/{self.safe}/mcp.json",
            f"cp x ~/.yvsai/projects//{self.safe}/mcp.json",
            f"cp x ~/.yvsai/projects/{self.safe}/./mcp.json",
            "cp x ~/.yvsai/projects/*/mcp.json",
            f"cp x $HOME/.yvsai/projects/{self.safe}/mcp.json",
        ):
            with self.subTest(cmd=cmd):
                self.refused(cmd)

    def test_ordinary_work_beside_it_runs(self):
        v = self.a.check("cp a ~/notes/mcp.json")
        self.assertTrue(v.allowed, v.reason)


from tests.test_livereload import SERVER as _LR_SERVER  # noqa: E402
from tests.test_livereload import _Live  # noqa: E402


class AProjectsServerIsPickedUpLive(_Live):
    """`livereload.check` at a typed message: the project's own mcp.json is a
    part of the mcp fingerprint, so a server written there in this terminal,
    another or by hand starts at the next message."""

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"YVSAI_SCOPE": SCOPE})
        p.start()
        self.addCleanup(p.stop)

    def put(self, **servers):
        f = paths.project_mcp_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"mcpServers": servers}))

    def test_one_written_into_the_projects_file_starts_next_message(self):
        self.boot()
        self.put(here=_LR_SERVER)
        self.assertTrue(self.lr.check(self.app))
        self.assertEqual(self.started, ["here"])
        self.assertIn("+1 server here", self.screen())

    def test_one_taken_out_of_it_stops(self):
        self.put(here=_LR_SERVER)
        self.boot()
        self.put()
        self.assertTrue(self.lr.check(self.app))
        self.assertNotIn("here", self.mgr.servers)

    def test_with_no_project_the_part_is_what_it_was(self):
        with mock.patch.dict(os.environ, {"YVSAI_SCOPE": "global"}):
            self.assertEqual(len(self.lr.fingerprint()["mcp"]), 2)


if __name__ == "__main__":
    unittest.main()
