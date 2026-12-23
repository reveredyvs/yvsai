"""`lsp`: the model's questions to a plugin's language server."""

from __future__ import annotations

from tests.test_lsp_servers import Case
from yvsai.tools.registry import KIT_CORE, registry


class Offered(Case):
    def setUp(self):
        super().setUp()
        self.addCleanup(self._forget)

    def _forget(self):
        registry.remove_tool("lsp")
        registry.parked.pop("lsp", None)

    def known(self) -> bool:
        return "lsp" in registry.tools or "lsp" in registry.parked

    def test_only_while_a_server_is_configured(self):
        self.lsp.sync_tool()
        self.assertFalse(self.known())
        self.add()
        self.lsp.sync_tool()
        self.assertTrue(self.known())
        items = self.store.load()
        for inst in items.values():
            inst.enabled = False
        self.store.save(items)
        self.store._plans.clear()
        self.lsp.sync_tool()
        self.assertFalse(self.known())

    def test_it_is_parked_and_reads_only(self):
        from yvsai.tools.lsp_tool import LspTool

        self.assertNotIn("lsp", KIT_CORE)
        tool = LspTool()
        self.assertFalse(tool.dangerous)
        self.assertTrue(tool.read_only)

    def test_every_parameter_is_described(self):
        from yvsai.tools.lsp_tool import LspTool

        props = LspTool.parameters["properties"]
        self.assertEqual(
            set(props), {"action", "path", "line", "column", "env"}
        )
        for name, spec in props.items():
            with self.subTest(name=name):
                self.assertTrue(spec.get("description"))
        self.assertEqual(
            props["action"]["enum"],
            ["definition", "references", "hover", "root"],
        )


class Answered(Offered):
    SRC = "def thing():\n    pass\n\nthing()\n"

    def call(self, **args):
        self.add()
        self.lsp.sync_tool()
        registry.unpark(["lsp"])
        return registry.dispatch_view("lsp", args)

    def test_definition_through_the_door(self):
        p = self.file(self.SRC)
        out, view = self.call(
            action="definition", path=str(p), line=4, column=2
        )
        self.assertIn("a.py:1:5", out)
        self.assertEqual(view["summary"], "1 definition")

    def test_references_through_the_door(self):
        p = self.file(self.SRC)
        out, view = self.call(
            action="references", path=str(p), line=4, column=2
        )
        self.assertIn("2 references", out)
        self.assertEqual(view["summary"], "2 references")
        self.assertEqual(len(view["items"]), 2)

    def test_hover_through_the_door(self):
        p = self.file(self.SRC)
        out, view = self.call(action="hover", path=str(p), line=4, column=2)
        self.assertIn("thing", out)

    def test_the_row_names_the_place(self):
        from yvsai.tools.lsp_tool import LspTool

        row = LspTool().row(
            {"action": "hover", "path": "/x/a.py", "line": 3, "column": 7}
        )
        self.assertIn("hover", row)
        self.assertIn("a.py:3:7", row)


class Wired(Offered):
    def test_a_plugin_reload_stops_them_and_offers_the_tool(self):
        import types

        from yvsai.store.plugins import loaders

        self.add()
        self.lsp.after_write(str(self.file("x\n")))
        self.assertEqual(self.lsp.running(), ["fake"])
        loaders.reload_all(types.SimpleNamespace())
        self.assertEqual(self.lsp.running(), [])
        self.assertTrue(self.known())

    def test_the_terminal_asks_at_boot_at_the_settle_and_on_esc(self):
        # Pinned by source: a real terminal is the pty tests' to boot.
        import inspect

        from yvsai.app import Repl

        for method in (
            Repl._register_builtin_tools,
            Repl._plugins_settled,
        ):
            with self.subTest(method=method.__name__):
                self.assertIn("sync_tool()", inspect.getsource(method))
        self.assertIn(
            "lsp_servers.abort()", inspect.getsource(Repl._on_interrupt)
        )
