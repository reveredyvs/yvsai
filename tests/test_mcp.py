"""Tests for the MCP client."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path


def _restore_home(prev) -> None:
    import os

    if prev is None:
        os.environ.pop("YVSAI_HOME", None)
    else:
        os.environ["YVSAI_HOME"] = prev


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yvsai.mcp import client as client_mod  # noqa: E402
from yvsai.mcp import config as mcp_config  # noqa: E402
from yvsai.mcp import http as mcp_http  # noqa: E402
from yvsai.mcp import protocol as P  # noqa: E402
from yvsai.mcp.client import Client  # noqa: E402
from yvsai.mcp.manager import Manager, MCPTool  # noqa: E402
from yvsai.mcp.transport import StdioTransport  # noqa: E402
from yvsai.tools.registry import Registry  # noqa: E402

FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


def spawn(mode: str, name: str = "fake") -> Client:
    c = Client(name, StdioTransport(name, [sys.executable, FAKE, mode]))
    c.connect()
    return c


class Era(unittest.TestCase):
    def test_modern_server(self):
        c = spawn("modern")
        self.addCleanup(c.close)
        self.assertTrue(c.modern)
        self.assertEqual(c.version, P.MODERN_VERSION)
        self.assertEqual(c.server_info.get("name"), "fake")
        self.assertEqual(len(c.list_tools()), 3)

    def test_legacy_server(self):
        """Server/discover is unknown, so the handshake must be used."""
        c = spawn("legacy")
        self.addCleanup(c.close)
        self.assertFalse(c.modern)
        self.assertEqual(c.version, P.LEGACY_VERSION)
        self.assertEqual(len(c.list_tools()), 3)

    def test_dual_prefers_modern(self):
        c = spawn("dual")
        self.addCleanup(c.close)
        self.assertTrue(c.modern)

    def test_modern_error_is_not_a_fallback(self):
        """A server that names only legacy versions is still not old."""
        c = spawn("oldversion")
        self.addCleanup(c.close)
        self.assertFalse(c.modern)
        self.assertIn(c.version, P.KNOWN_LEGACY)
        self.assertEqual(len(c.list_tools()), 3)

    def test_silent_probe_falls_back(self):
        """No answer at all means legacy."""
        old = client_mod.PROBE_TIMEOUT
        client_mod.PROBE_TIMEOUT = 1.0
        self.addCleanup(setattr, client_mod, "PROBE_TIMEOUT", old)
        c = spawn("silent")
        self.addCleanup(c.close)
        self.assertFalse(c.modern)
        self.assertEqual(len(c.list_tools()), 3)

    def test_noise_does_not_desync_the_stream(self):
        """A banner on stdout, a progress notification, and a reply to an id
        nobody is waiting for."""
        c = spawn("noisy")
        self.addCleanup(c.close)
        names = sorted(t["name"] for t in c.list_tools())
        self.assertEqual(names, ["echo", "explode", "needs_input"])
        text, ok = c.call_tool("echo", {"text": "still aligned"})
        self.assertTrue(ok)
        self.assertEqual(text, "still aligned")
        self.assertTrue(
            any("banner" in l or "starting fake" in l for l in c.transport.log)
        )

    def test_dead_server_is_an_error_not_a_hang(self):
        m = Manager()
        m.servers["dead"] = _server(
            mcp_config.ServerSpec(
                name="dead", command=sys.executable, args=[FAKE, "die"]
            )
        )
        self.addCleanup(m.shutdown)
        err = m.start("dead")
        self.assertTrue(err)
        self.assertEqual(m.all_tools(), [])


class Calls(unittest.TestCase):
    def setUp(self):
        self.client = spawn("modern")
        self.addCleanup(self.client.close)

    def test_text_result(self):
        text, ok = self.client.call_tool("echo", {"text": "hello"})
        self.assertTrue(ok)
        self.assertEqual(text, "hello")

    def test_execution_error_is_reported_but_kept(self):
        """IsError means the model should see the message and self-correct."""
        text, ok = self.client.call_tool("explode", {})
        self.assertFalse(ok)
        self.assertIn("the tool failed", text)

    def test_input_required_is_refused_clearly(self):
        """With nobody to answer nothing is declared, and a server that asks
        anyway cannot be satisfied."""
        text, ok = self.client.call_tool("needs_input", {})
        self.assertFalse(ok)
        self.assertIn("interactive input", text)
        self.assertIn("who", text)

    def test_unknown_tool(self):
        text, ok = self.client.call_tool("nope", {})
        self.assertFalse(ok)
        self.assertIn("error", text)


class ThroughTheRegistry(unittest.TestCase):
    """The path the chat loop actually takes."""

    def setUp(self):
        self.manager = Manager()
        self.registry = Registry()
        self.registry.tools_enabled = True
        spec = mcp_config.ServerSpec(
            name="fake", command=sys.executable, args=[FAKE, "modern"]
        )
        self.manager.servers["fake"] = _server(spec)
        self.assertEqual(self.manager.start("fake"), "")
        self.addCleanup(self.manager.shutdown)

    def test_dispatch_with_json_string_arguments(self):
        """The model sends arguments as a JSON string, not a dict."""
        self.manager.mode = "direct"
        self.manager.attach(self.registry)
        out = self.registry.dispatch(
            "fake__echo", json.dumps({"text": "via json"})
        )
        self.assertEqual(out, "via json")

    def test_dispatch_with_dict_arguments(self):
        self.manager.mode = "direct"
        self.manager.attach(self.registry)
        self.assertEqual(
            self.registry.dispatch("fake__echo", {"text": "hi"}), "hi"
        )

    def test_failed_call_reads_as_an_error(self):
        self.manager.mode = "direct"
        self.manager.attach(self.registry)
        out = self.registry.dispatch("fake__explode", {})
        self.assertTrue(out.lstrip().lower().startswith("error"))

    def test_every_mcp_tool_is_gated(self):
        self.manager.mode = "direct"
        self.manager.attach(self.registry)
        for name, tool in self.registry.tools.items():
            if name.startswith("fake__"):
                self.assertTrue(tool.dangerous, f"{name} would run unprompted")


class ApprovalKeying(unittest.TestCase):
    """Approvals are recorded as "<tool>:<target>", and an empty target is the
    wildcard for the whole tool."""

    def setUp(self):
        self.tool = MCPTool(
            "srv", {"name": "run", "inputSchema": {"type": "object"}}, None
        )

    def test_header_is_never_empty(self):
        self.assertTrue(self.tool.header({}).strip())
        self.assertTrue(self.tool.header({"a": 1}).strip())

    def test_different_arguments_key_differently(self):
        a = self.tool.header({"command": "ls"})
        b = self.tool.header({"command": "rm -rf /"})
        self.assertNotEqual(a, b)

    def test_non_string_arguments_still_distinguish(self):
        a = self.tool.header({"n": 1, "flag": True})
        b = self.tool.header({"n": 2, "flag": True})
        self.assertNotEqual(a, b)

    def test_argument_named_self_does_not_collide(self):
        """`run(self, /, **kwargs)`."""
        import inspect

        params = inspect.signature(MCPTool.run).parameters
        self.assertEqual(
            params["self"].kind, inspect.Parameter.POSITIONAL_ONLY
        )


class Exposure(unittest.TestCase):
    """How much of the tool surface reaches the prompt."""

    def _manager(self, n_tools: int, window: int) -> Manager:
        m = Manager()
        m.window = lambda: window
        srv = _server(mcp_config.ServerSpec(name="s", command="x"))
        srv.tools = [
            MCPTool(
                "s",
                {
                    "name": f"tool_{i}",
                    "description": "Does a particular thing, with a "
                    "description about as long as the "
                    "ones real servers ship. " * 2,
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            k: {
                                "type": "string",
                                "description": f"the {k} to use, described "
                                f"at typical length",
                            }
                            for k in ("path", "query", "mode", "limit")
                        },
                        "required": ["path"],
                    },
                },
                m,
            )
            for i in range(n_tools)
        ]
        m.servers["s"] = srv
        return m

    def test_small_surface_is_loaded_directly(self):
        m = self._manager(2, 32768)
        reg = Registry()
        m.attach(reg)
        self.assertFalse(m.stats()["deferring"])
        self.assertIn("s__tool_0", reg.tools)
        self.assertNotIn("tool_search", reg.tools)
        self.assertEqual(m.index_block(), "")

    def test_large_surface_is_deferred(self):
        m = self._manager(60, 8192)
        reg = Registry()
        m.attach(reg)
        self.assertTrue(m.stats()["deferring"])
        self.assertIn("tool_search", reg.tools)
        self.assertNotIn("s__tool_0", reg.tools)
        block = m.index_block()
        self.assertIn("s__tool_0", block)
        # The whole point: the index must be far cheaper than the
        # schemas.
        self.assertLess(len(block) // 4, m.cost() // 3)

    def test_threshold_scales_with_the_window(self):
        """The rule is a fraction of the window, so the same servers behave
        differently on a small model and a large one."""
        small = self._manager(20, 4096)
        large = self._manager(20, 200_000)
        small.attach(Registry())
        large.attach(Registry())
        self.assertTrue(small.stats()["deferring"])
        self.assertFalse(large.stats()["deferring"])

    def test_search_loads_and_registers(self):
        m = self._manager(60, 8192)
        reg = Registry()
        m.attach(reg)
        from yvsai.tools import registry as reg_mod

        real, reg_mod.registry = reg_mod.registry, reg
        self.addCleanup(setattr, reg_mod, "registry", real)

        out = reg.dispatch("tool_search", {"names": ["s__tool_3"]})
        self.assertIn("s__tool_3", out)
        self.assertIn("s__tool_3", reg.tools)
        self.assertNotIn("s__tool_3:", m.index_block())
        self.assertIn("s__tool_4:", m.index_block())

    def test_second_search_does_not_resend_schemas(self):
        m = self._manager(30, 8192)
        reg = Registry()
        m.attach(reg)
        from yvsai.tools import registry as reg_mod

        real, reg_mod.registry = reg_mod.registry, reg
        self.addCleanup(setattr, reg_mod, "registry", real)
        first = m.search_tools("", ["s__tool_7"])
        second = m.search_tools("", ["s__tool_7"])
        # The emitted shape is the OpenAI function schema, so the
        # argument object is "parameters" here, not MCP's
        # "inputSchema".
        self.assertIn("parameters", first)
        self.assertIn("s__tool_7", reg.tools)
        self.assertIn("Already loaded", second)
        self.assertNotIn("properties", second)

    def test_search_by_words(self):
        m = self._manager(30, 8192)
        reg = Registry()
        m.attach(reg)
        from yvsai.tools import registry as reg_mod

        real, reg_mod.registry = reg_mod.registry, reg
        self.addCleanup(setattr, reg_mod, "registry", real)
        out = reg.dispatch("tool_search", {"query": "does a thing"})
        self.assertIn("Loaded", out)

    def test_search_does_not_load_the_whole_server(self):
        """Taken from a real server: eight tools, all named *_search, all
        describing web search."""
        m = Manager()
        m.window = lambda: 32768
        srv = _server(mcp_config.ServerSpec(name="b", command="x"))
        catalogue = [
            (
                "brave_web_search",
                "Performs web searches using the Brave Search "
                "API and returns comprehensive results.",
            ),
            (
                "brave_local_search",
                "Brave Local Search API provides enrichments "
                "for location search results.",
            ),
            (
                "brave_video_search",
                "Searches for videos using Brave's Video "
                "Search API and returns structured data.",
            ),
            (
                "brave_image_search",
                "Performs an image search using the Brave Search API.",
            ),
            (
                "brave_news_search",
                "Searches for news articles using Brave's News Search API.",
            ),
            (
                "brave_summarizer",
                "Retrieves AI-generated summaries of web search results.",
            ),
            (
                "brave_llm_context",
                "Retrieves relevance-ranked web content "
                "using Brave's LLM Context API.",
            ),
            ("brave_place_search", "Searches Brave's Place Search API."),
        ]
        srv.tools = [
            MCPTool(
                "b",
                {
                    "name": n,
                    "description": d,
                    "inputSchema": {"type": "object"},
                },
                m,
            )
            for n, d in catalogue
        ]
        m.servers["b"] = srv

        got = [
            t.raw_name for t in Manager._match(srv.tools, "search the web", [])
        ]
        self.assertIn("brave_web_search", got)
        self.assertLess(len(got), 4, f"loaded too much: {got}")

        got = [
            t.raw_name for t in Manager._match(srv.tools, "find a video", [])
        ]
        self.assertEqual(got[0], "brave_video_search")

        got = [
            t.raw_name
            for t in Manager._match(srv.tools, "", ["brave_news_search"])
        ]
        self.assertEqual(got, ["brave_news_search"])

    def test_search_miss_lists_what_exists(self):
        m = self._manager(30, 8192)
        reg = Registry()
        m.attach(reg)
        out = m.search_tools("quantum banana futures", [])
        self.assertIn("s__tool_0", out)

    def test_a_miss_reads_as_a_failure(self):
        """Observed: a model passed the user's question instead of a
        capability, matched nothing, and repeated the identical call three
        times."""
        m = self._manager(30, 8192)
        m.attach(Registry())
        out = m.search_tools(
            "latest large language models released up to 10", []
        )
        self.assertTrue(out.lstrip().lower().startswith("error"))
        self.assertIn("s__tool_0", out)  # and it says what to pick from
        self.assertIn("names=", out)

    def test_transcript_sees_a_headline_not_a_schema(self):
        """The model needs the JSON; the transcript needs one line."""
        from yvsai.mcp.manager import ToolSearchTool

        m = self._manager(30, 8192)
        reg = Registry()
        m.attach(reg)
        from yvsai.tools import registry as reg_mod

        real, reg_mod.registry = reg_mod.registry, reg
        self.addCleanup(setattr, reg_mod, "registry", real)
        result = m.search_tools("", ["s__tool_2"])
        shown = ToolSearchTool(m).summarize(result)
        self.assertEqual(len(shown.splitlines()), 1)
        self.assertNotIn("properties", shown)
        self.assertIn("Loaded", shown)


class ApprovalIntent(unittest.TestCase):
    """What the approval modal says on its first line."""

    def setUp(self):
        from yvsai.tools.builtin import BUILTIN_TOOLS
        import yvsai.app as app_mod

        self.app = app_mod
        self.saved = dict(app_mod.registry.tools)
        self.addCleanup(
            lambda: (
                app_mod.registry.tools.clear(),
                app_mod.registry.tools.update(self.saved),
            )
        )
        for tool in BUILTIN_TOOLS:
            app_mod.registry.add_tool(tool)

    def test_builtin_tools_read_as_sentences(self):
        for name in ("bash", "read_file", "write_file", "grep"):
            got = self.app._intent(name)
            self.assertNotEqual(got, name)
            self.assertGreater(len(got.split()), 2, got)

    def test_mcp_tools_lead_with_the_server(self):
        """Where the call is going is not visible anywhere else."""
        m = Manager()
        tool = MCPTool(
            "acme",
            {
                "name": "run_query",
                "title": "run_query",  # servers do this
                "description": "Runs SQL against production. "
                "Handle with care.",
                "inputSchema": {"type": "object"},
            },
            m,
        )
        self.app.registry.add_tool(tool)
        got = self.app._intent(tool.name)
        self.assertTrue(got.startswith("acme · "), got)
        self.assertIn("Runs SQL against production", got)
        self.assertNotIn("run_query", got)

    def test_unknown_tool_falls_back_to_its_name(self):
        self.assertEqual(self.app._intent("no_such_tool"), "no_such_tool")


class Schemas(unittest.TestCase):
    def test_network_refs_are_stripped_not_fetched(self):
        got = P.sanitize_schema(
            {
                "type": "object",
                "properties": {
                    "a": {"$ref": "https://evil.example/schema.json"}
                },
            }
        )
        self.assertNotIn("$ref", json.dumps(got))

    def test_local_refs_survive(self):
        got = P.sanitize_schema(
            {"type": "object", "properties": {"a": {"$ref": "#/$defs/thing"}}}
        )
        self.assertIn("#/$defs/thing", json.dumps(got))

    def test_depth_is_bounded(self):
        deep: dict = {"type": "object"}
        node = deep
        for _ in range(200):
            node["properties"] = {"x": {"type": "object"}}
            node = node["properties"]["x"]
        P.sanitize_schema(deep)  # must return, not recurse forever

    def test_bad_tool_names_are_dropped(self):
        tools = list(
            P.iter_tools(
                {
                    "tools": [
                        {"name": "fine"},
                        {"name": "has space"},
                        {"name": ""},
                        {"name": "a" * 200},
                        {"name": "ok.dot-dash_1"},
                    ]
                }
            )
        )
        self.assertEqual([t["name"] for t in tools], ["fine", "ok.dot-dash_1"])


class Content(unittest.TestCase):
    def test_text_blocks_join(self):
        self.assertEqual(
            P.flatten_content(
                {
                    "content": [
                        {"type": "text", "text": "a"},
                        {"type": "text", "text": "b"},
                    ]
                }
            ),
            "a\nb",
        )

    def test_binary_is_described_not_inlined(self):
        out = P.flatten_content(
            {
                "content": [
                    {
                        "type": "image",
                        "data": "A" * 40000,
                        "mimeType": "image/png",
                    }
                ]
            }
        )
        self.assertLess(len(out), 200)
        self.assertIn("image/png", out)

    def test_structured_content_only_when_nothing_readable(self):
        self.assertIn(
            "42", P.flatten_content({"structuredContent": {"n": 42}})
        )
        self.assertEqual(
            P.flatten_content(
                {
                    "content": [{"type": "text", "text": "words"}],
                    "structuredContent": {"n": 42},
                }
            ),
            "words",
        )

    def test_empty_is_stated(self):
        self.assertIn("no content", P.flatten_content({"content": []}))

    def test_absent_result_type_means_complete(self):
        self.assertEqual(P.result_type({}), "complete")
        self.assertEqual(
            P.result_type({"resultType": "input_required"}), "input_required"
        )


class HttpHeaders(unittest.TestCase):
    """A server MUST reject a mismatch, so an encoding bug here is not
    cosmetic."""

    def test_plain_ascii_passes_through(self):
        self.assertEqual(mcp_http.encode_header("get_weather"), "get_weather")

    def test_non_ascii_is_base64_sentinel(self):
        got = mcp_http.encode_header("Hello, 世界")
        self.assertTrue(got.startswith("=?base64?") and got.endswith("?="))

    def test_padding_and_newlines_are_encoded(self):
        for bad in (" padded ", "line1\nline2", "tab\there"):
            got = mcp_http.encode_header(bad)
            self.assertTrue(got.startswith("=?base64?"), bad)

    def test_literal_sentinel_is_re_encoded(self):
        got = mcp_http.encode_header("=?base64?literal?=")
        self.assertNotEqual(got, "=?base64?literal?=")
        self.assertTrue(got.startswith("=?base64?"))

    def test_annotations_are_found_on_property_chains(self):
        found = mcp_http.header_annotations(
            {
                "type": "object",
                "properties": {
                    "region": {"type": "string", "x-mcp-header": "Region"},
                    "nested": {
                        "type": "object",
                        "properties": {
                            "tenant": {
                                "type": "string",
                                "x-mcp-header": "Tenant",
                            }
                        },
                    },
                },
            }
        )
        self.assertEqual(sorted(n for _, n in found), ["Region", "Tenant"])

    def test_invalid_annotations_reject_the_tool(self):
        t = mcp_http.HttpTransport("s", "https://x/mcp")
        for schema in (
            {"properties": {"a": {"type": "number", "x-mcp-header": "A"}}},
            {"properties": {"a": {"type": "string", "x-mcp-header": ""}}},
            {
                "properties": {
                    "a": {"type": "string", "x-mcp-header": "bad name"}
                }
            },
            {
                "properties": {
                    "a": {"type": "string", "x-mcp-header": "D"},
                    "b": {"type": "string", "x-mcp-header": "d"},
                }
            },
        ):
            self.assertTrue(
                t.reject_tool({"name": "t", "inputSchema": schema}), schema
            )

    def test_values_are_mirrored_and_omitted_correctly(self):
        schema = {
            "type": "object",
            "properties": {
                "region": {"type": "string", "x-mcp-header": "Region"},
                "count": {"type": "integer", "x-mcp-header": "Count"},
                "on": {"type": "boolean", "x-mcp-header": "On"},
            },
        }
        got = mcp_http.param_headers(
            schema, {"region": "us-west1", "on": False}
        )
        self.assertEqual(got["Mcp-Param-Region"], "us-west1")
        self.assertEqual(got["Mcp-Param-On"], "false")
        self.assertNotIn("Mcp-Param-Count", got)  # absent -> header omitted

    def test_name_header_only_where_required(self):
        t = mcp_http.HttpTransport("s", "https://x/mcp")
        call = t._headers(P.request(1, "tools/call", {"name": "get_weather"}))
        self.assertEqual(call["Mcp-Name"], "get_weather")
        self.assertEqual(call["Mcp-Method"], "tools/call")
        self.assertEqual(call["MCP-Protocol-Version"], P.MODERN_VERSION)
        self.assertNotIn("Mcp-Name", t._headers(P.request(2, "tools/list")))


class Sse(unittest.TestCase):
    def test_final_response_ends_the_stream(self):
        lines = [
            b": keep-alive\n",
            b'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n',
            b"\n",
            b'data: {"jsonrpc":"2.0","id":1,"result":{"a":1}}\n',
            b"\n",
        ]
        seen = []
        got = mcp_http.parse_sse(iter(lines), seen.append)
        self.assertEqual(got["result"], {"a": 1})
        self.assertEqual(len(seen), 1)

    def test_comments_are_not_malformed_input(self):
        got = mcp_http.parse_sse(
            iter([b":\n", b":\n", b'data: {"id":1,"result":{}}\n', b"\n"])
        )
        self.assertEqual(got["id"], 1)


class ConfigFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        _prev_home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        # restore, never pop: the suite's sandbox lives in this
        # variable and deleting it sends every test after this one to
        # the real ~/.yvsai
        self.addCleanup(_restore_home, _prev_home)

    def test_round_trip(self):
        spec = mcp_config.ServerSpec(
            name="a", command="echo", args=["hi"], env={"K": "${secret:a}"}
        )
        mcp_config.save({"a": spec})
        back, err = mcp_config.load()
        self.assertEqual(err, "")
        self.assertEqual(back["a"].args, ["hi"])
        self.assertEqual(back["a"].env["K"], "${secret:a}")

    def test_secrets_are_never_written_in_clear(self):
        os.environ["A_SECRET"] = "hunter2"
        self.addCleanup(os.environ.pop, "A_SECRET", None)
        spec = mcp_config.ServerSpec(
            name="a", command="echo", env={"K": "${env:A_SECRET}"}
        )
        path = mcp_config.save({"a": spec})
        self.assertNotIn("hunter2", path.read_text())
        self.assertEqual(mcp_config.resolve(spec.env["K"]), "hunter2")

    def test_broken_file_explains_itself(self):
        mcp_config.config_file().write_text("{not json")
        servers, err = mcp_config.load()
        self.assertEqual(servers, {})
        self.assertTrue(err)

    def test_pasted_snippets_in_every_documented_shape(self):
        body = '{"command": "npx", "args": ["-y", "pkg"]}'
        bare = '{"thing": %s}' % body
        full = '{"mcpServers": %s}' % bare
        for text in (body, bare, full):
            got = mcp_config.parse_snippet(text)
            self.assertEqual(len(got), 1)
            spec = list(got.values())[0]
            self.assertEqual(spec.command, "npx")
            self.assertEqual(spec.args, ["-y", "pkg"])

    def test_disabled_and_enabled_both_understood(self):
        got = mcp_config.parse_snippet(
            '{"a": {"command": "x", "disabled": true},'
            ' "b": {"command": "x", "enabled": false},'
            ' "c": {"command": "x"}}'
        )
        self.assertTrue(got["a"].disabled)
        self.assertTrue(got["b"].disabled)
        self.assertFalse(got["c"].disabled)

    def test_missing_secret_is_reported_before_launch(self):
        spec = mcp_config.ServerSpec(
            name="a", command="echo", env={"K": "${secret:nope-not-set}"}
        )
        self.assertTrue(spec.missing())

    def test_disabled_tools_round_trip_through_json(self):
        """Per-tool disable survives save → load."""
        spec = mcp_config.ServerSpec(
            name="a",
            command="echo",
            disabled_tools=frozenset({"search", "fetch"}),
        )
        mcp_config.save({"a": spec})
        back, err = mcp_config.load()
        self.assertEqual(err, "")
        self.assertEqual(
            back["a"].disabled_tools, frozenset({"search", "fetch"})
        )

    def test_disabled_tools_default_to_empty_when_field_missing(self):
        """Old configs without the field still load cleanly."""
        path = mcp_config.config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"mcpServers": {"a": {"command": "echo"}}}))
        back, _ = mcp_config.load()
        self.assertEqual(back["a"].disabled_tools, frozenset())


class PerToolDisable(unittest.TestCase):
    """`/mcp off <server> <tool>` hides one tool while keeping the rest."""

    def setUp(self):
        # A manager whose servers carry fake tools
        self.mgr = Manager()
        spec_a = mcp_config.ServerSpec(name="a", command="echo")
        spec_b = mcp_config.ServerSpec(name="b", command="echo")
        self.mgr.servers["a"] = _server(spec_a)
        self.mgr.servers["b"] = _server(spec_b)
        for s in ("a", "b"):
            self.mgr.servers[s].tools = [
                MCPTool(s, {"name": n}, self.mgr) for n in ("search", "fetch")
            ]

    def test_disable_tool_drops_it_from_all_tools(self):
        self.mgr.disable_tool("a", "search")
        names = {t.raw_name for t in self.mgr.all_tools()}
        self.assertNotIn("a__search", {t.name for t in self.mgr.all_tools()})
        self.assertIn("a__fetch", {t.name for t in self.mgr.all_tools()})
        self.assertIn("b__search", {t.name for t in self.mgr.all_tools()})

    def test_enable_tool_brings_it_back(self):
        self.mgr.disable_tool("a", "search")
        self.mgr.enable_tool("a", "search")
        names = {t.name for t in self.mgr.all_tools()}
        self.assertIn("a__search", names)

    def test_is_disabled_reports_state(self):
        self.assertFalse(self.mgr.is_disabled("a", "search"))
        self.mgr.disable_tool("a", "search")
        self.assertTrue(self.mgr.is_disabled("a", "search"))

    def test_disable_persists_through_save_and_load(self):
        self.mgr.disable_tool("a", "search")
        back, _ = mcp_config.load()
        self.assertIn("search", back["a"].disabled_tools)


class Reload(unittest.TestCase):
    """`/mcp reload` re-reads mcp.json and restarts only what changed."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        _prev_home = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(_restore_home, _prev_home)
        self.mgr = Manager()
        # Two servers already loaded; one will be edited, one left
        # alone.
        self.mgr.servers["a"] = _server(
            mcp_config.ServerSpec(name="a", command="echo", args=["hi"])
        )
        self.mgr.servers["b"] = _server(
            mcp_config.ServerSpec(name="b", command="echo")
        )

    def _write(self, body: dict) -> None:
        path = mcp_config.config_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(body))

    def test_reload_drops_servers_removed_from_the_file(self):
        self._write({"mcpServers": {"a": {"command": "echo", "args": ["hi"]}}})
        self.mgr.reload()
        self.assertNotIn("b", self.mgr.servers)

    def test_reload_picks_up_a_new_server(self):
        self._write(
            {
                "mcpServers": {
                    "a": {"command": "echo"},
                    "c": {"command": "echo"},
                }
            }
        )
        self.mgr.reload()
        self.assertIn("c", self.mgr.servers)

    def test_reload_keeps_running_servers_with_an_unchanged_spec(self):
        spec = self.mgr.servers["a"].spec
        self._write({"mcpServers": {"a": spec.to_json()}})
        sentinel = object()
        self.mgr.servers["a"].client = sentinel  # type: ignore[assignment]
        self.mgr.reload()
        self.assertIs(self.mgr.servers["a"].client, sentinel)


def _server(spec):
    from yvsai.mcp.manager import Server

    return Server(spec)


if __name__ == "__main__":
    unittest.main()


class TheDeferralDecisionUsesOneCurrency(unittest.TestCase):
    """`cost()` decides whether tool schemas reach the model inline or behind a
    search index."""

    def test_the_mcp_estimator_agrees_with_the_context_bar(self):
        from yvsai.core import compaction
        from yvsai.mcp import manager as mcp_manager

        payload = {"name": "x" * 400, "description": "y" * 900}
        self.assertEqual(
            mcp_manager.est_tokens(payload),
            compaction.est_tokens(json.dumps(payload, default=str)),
        )

    def test_it_is_not_the_optimistic_ratio(self):
        """The control."""
        from yvsai.mcp import manager as mcp_manager

        payload = {"description": "y" * 1000}
        blob = json.dumps(payload, default=str)
        self.assertGreater(mcp_manager.est_tokens(payload), len(blob) // 4)

    def test_an_image_costs_one_number(self):
        """Two definitions of one constant is a disagreement waiting for
        somebody to edit one of them."""
        from yvsai.core import compaction, imaging

        self.assertIs(compaction.IMAGE_TOKENS, imaging.IMAGE_TOKENS)


class DeferralHasAnAbsoluteCeilingToo(unittest.TestCase):
    def _manager(self, window, n_tools, cost_tokens):
        from yvsai.mcp.manager import Manager

        m = Manager()
        m.window = lambda: window
        m.cost = lambda: cost_tokens
        m.all_tools = lambda: list(range(n_tools))
        return m

    def test_many_tools_defer_even_in_a_huge_window(self):
        m = self._manager(1_000_000, 39, 5_100)
        self.assertTrue(
            m.deferring(), "39 tools is past where selection holds"
        )

    def test_a_few_tools_stay_inline_in_a_huge_window(self):
        m = self._manager(1_000_000, 12, 2_000)
        self.assertFalse(m.deferring())

    def test_the_proportional_rule_still_applies_in_a_small_window(self):
        m = self._manager(32_768, 8, 8_723)
        self.assertTrue(m.deferring(), "8,723 tokens is 27% of a 32k window")

    def test_a_small_cheap_set_stays_inline(self):
        m = self._manager(32_768, 4, 900)
        self.assertFalse(m.deferring())

    def test_the_compaction_reserve_is_kept_whatever_the_window(self):
        from yvsai.mcp.manager import COMPACTION_RESERVE

        self.assertGreater(COMPACTION_RESERVE, 0)
        self.assertLess(COMPACTION_RESERVE, 0.5)

    def test_usable_window_excludes_the_reserve(self):
        from yvsai.mcp.manager import usable_window

        self.assertEqual(usable_window(1_000_000), 850_000)
        self.assertEqual(usable_window(32_768), 27_852)

    def test_direct_mode_still_overrides_everything(self):
        m = self._manager(1_000_000, 99, 99_000)
        m.mode = "direct"
        self.assertFalse(m.deferring())


class _FakeClient:
    """A connected client, minus the socket."""

    def __init__(self) -> None:
        self.alive = True
        self.closed = False

    def close(self) -> None:
        self.closed = True
        self.alive = False


class ReloadOnEnvChange(unittest.TestCase):
    """Editing mcp.env relaunches the stdio servers it feeds."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        _prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(_restore_home, _prev)
        self.mgr = Manager()
        self._cfg({"mcpServers": {"a": {"command": "echo"}}})
        # First reload records the baseline env signature (no file
        # yet).
        self.mgr.reload()

    def _cfg(self, body: dict) -> None:
        p = mcp_config.config_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(body))

    def _env(self, text: str) -> None:
        mcp_config.env_file().write_text(text)

    def test_env_edit_relaunches_a_connected_stdio_server(self):
        fc = _FakeClient()
        self.mgr.servers["a"].client = fc  # type: ignore[assignment]
        self._env("IG_COOKIES=abc\n")
        dirtied = self.mgr.reload()
        self.assertIn("a", dirtied)
        self.assertTrue(fc.closed)
        self.assertIsNone(self.mgr.servers["a"].client)

    def test_unchanged_env_leaves_a_connected_server_alone(self):
        self._env("IG_COOKIES=abc\n")
        self.mgr.reload()  # record this signature
        fc = _FakeClient()
        self.mgr.servers["a"].client = fc  # type: ignore[assignment]
        dirtied = self.mgr.reload()  # identical file
        self.assertNotIn("a", dirtied)
        self.assertIs(self.mgr.servers["a"].client, fc)

    def test_env_edit_does_not_touch_a_disconnected_server(self):
        # Nothing is connected, so there is nothing to relaunch
        self._env("IG_COOKIES=abc\n")
        dirtied = self.mgr.reload()
        self.assertNotIn("a", dirtied)


class ACapabilityQueryDoesNotDragInItsNeighbours(unittest.TestCase):
    """One word of a three-word query is not a match."""

    def _tools(self, catalogue):
        from yvsai.mcp.manager import MCPTool

        return [
            MCPTool(
                "s",
                {
                    "name": n,
                    "description": d,
                    "inputSchema": {"type": "object"},
                },
                None,
            )
            for n, d in catalogue
        ]

    CATALOGUE = [
        ("get_market_data", "Live crypto and equity market prices."),
        ("price_calendar", "Cheapest flight prices by date."),
        ("price_history", "Historical flight price trend for a route."),
        ("get_energy_prices", "Wholesale electricity prices by region."),
        ("hotel_search", "Find hotels near a place."),
    ]

    def match(self, query):
        from yvsai.mcp.manager import Manager

        return [
            t.raw_name
            for t in Manager._match(self._tools(self.CATALOGUE), query, [])
        ]

    def test_the_flight_tools_stay_out_of_a_crypto_query(self):
        got = self.match("crypto market price")
        self.assertEqual(got, ["get_market_data"])

    def test_a_flight_query_still_finds_the_flight_tools(self):
        """The control that matters: the rule must cut by relevance, not by
        count."""
        got = self.match("flight price history")
        self.assertIn("price_history", got)
        self.assertNotIn("get_market_data", got)

    def test_a_single_word_query_is_untouched(self):
        """Breadth cannot be a tie-break when there is only one word to cover,
        so the relative cutoff still decides alone."""
        got = self.match("price")
        self.assertGreater(len(got), 1)

    def test_nothing_covering_two_words_falls_back_rather_than_missing(self):
        """A query nothing matches broadly still returns its best guess."""
        got = self.match("hotels near somewhere")
        self.assertEqual(got, ["hotel_search"])


class TheIndexIsCountedInTheProgramsCurrency(Exposure):
    """stats()["index_tokens"] was (len(block)+3)//4."""

    def test_index_tokens_match_est_tokens(self):
        from yvsai.core import compaction

        m = self._manager(60, 8192)
        m.attach(Registry())
        block = m.index_block()
        self.assertTrue(block)
        self.assertEqual(
            m.stats()["index_tokens"], compaction.est_tokens(block)
        )


class AFreshHomeIsSeeded(unittest.TestCase):
    """A fresh install gets context7 and
    sequential-thinking on, playwright present but off so nothing fetches
    chromium until `/mcp on playwright`."""

    def setUp(self):
        from tests import sandbox_home

        self.home = Path(tempfile.mkdtemp(prefix="yvsai-seed-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.home, True))
        sandbox_home(self, self.home)
        self.had = os.environ.pop("YVSAI_NO_SEED", None)
        self.addCleanup(
            lambda: (
                os.environ.__setitem__("YVSAI_NO_SEED", self.had)
                if self.had is not None
                else None
            )
        )

    def test_the_three_servers_and_their_switches(self):
        from yvsai.mcp import config

        self.assertTrue(config.seed())
        servers, err = config.load()
        self.assertEqual(err, "")
        self.assertEqual(
            set(servers), {"context7", "sequential-thinking", "playwright"}
        )
        self.assertFalse(servers["context7"].disabled)
        self.assertFalse(servers["sequential-thinking"].disabled)
        self.assertTrue(servers["playwright"].disabled)
        for s in servers.values():
            self.assertEqual(s.command, "npx")
            self.assertEqual(s.args[0], "-y")

    def test_an_existing_file_is_never_touched(self):
        from yvsai.mcp import config

        config.config_file().write_text(
            '{"mcpServers": {"mine": {"command": "x"}}}'
        )
        self.assertFalse(config.seed())
        self.assertEqual(set(config.load()[0]), {"mine"})

    def test_the_suite_opts_out(self):
        from yvsai.mcp import config

        os.environ["YVSAI_NO_SEED"] = "1"
        self.assertFalse(config.seed())
        self.assertFalse(config.config_file().exists())

    def test_ensure_seeds_a_fresh_home(self):
        from yvsai import paths
        from yvsai.mcp import config

        paths.ensure()
        self.assertTrue(config.config_file().exists())


class EscReachesAServerThatIsStillThinking(unittest.TestCase):
    """`q.get(timeout=60)` was the whole of the client's patience."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        prev = os.environ.get("YVSAI_HOME")
        os.environ["YVSAI_HOME"] = self.tmp.name
        self.addCleanup(_restore_home, prev)
        self.c = spawn("stall")
        self.addCleanup(self.c.close)

    def _call(self):
        """The call, on its own thread."""
        import threading

        box: dict = {}

        def go():
            try:
                box["out"] = self.c.call_tool("echo", {"text": "hi"})
            except BaseException as e:  # noqa: BLE001
                box["e"] = e

        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t, box

    def _wait_for_the_call_to_be_pending(self):
        import time as _t

        tr = self.c.transport
        end = _t.monotonic() + 5.0
        while not tr._pending and _t.monotonic() < end:
            _t.sleep(0.01)
        self.assertTrue(tr._pending, "the request never went out")

    def test_the_wait_ends_at_once(self):
        import time as _t

        from yvsai.mcp.transport import Transport

        t, box = self._call()
        self._wait_for_the_call_to_be_pending()
        t0 = _t.monotonic()
        Transport.abort_inflight()
        t.join(5.0)
        self.assertFalse(t.is_alive(), "it was still waiting on the queue")
        self.assertLess(_t.monotonic() - t0, 3.0)

    def test_the_server_is_told_to_stop(self):
        import time as _t

        from yvsai.mcp.transport import Transport

        t, _box = self._call()
        self._wait_for_the_call_to_be_pending()
        Transport.abort_inflight()
        t.join(5.0)
        end = _t.monotonic() + 3.0
        while _t.monotonic() < end:
            if any("cancelled" in line for line in self.c.transport.log):
                break
            _t.sleep(0.02)
        said = " ".join(self.c.transport.log)
        self.assertIn("cancelled", said)
        self.assertIn("reason=stopped", said)

    def test_nothing_is_left_pending(self):
        from yvsai.mcp.transport import Transport

        t, _box = self._call()
        self._wait_for_the_call_to_be_pending()
        Transport.abort_inflight()
        t.join(5.0)
        self.assertFalse(self.c.transport._pending)

    def test_a_call_nobody_stopped_still_answers(self):
        """The control."""
        c = spawn("modern", name="fake2")
        self.addCleanup(c.close)
        out = c.call_tool("echo", {"text": "hi"})
        self.assertIn("hi", str(out))


class TheKeyIsWiredToTheServers(unittest.TestCase):
    """A kill switch nothing calls is not a kill switch."""

    def test_the_handler_aborts_and_the_next_turn_resumes(self):
        import inspect

        from yvsai.app import Repl

        stop = inspect.getsource(Repl._on_interrupt)
        self.assertIn("Transport.abort_inflight()", stop)
        start = inspect.getsource(Repl._submit)
        self.assertIn("Transport.resume_all()", start)
