"""A tool's `header()` is the key a stored "always" is filed under, not a
caption: `Session._target` asks it, and `/set approve_reads` puts every tool
behind the card.
"""

from __future__ import annotations

import contextlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

L = (
    "/home/sam/projects/some/really/deep/folder/structure/that/goes/on/"
    "and/on/file-"
)

# The two tools whose long-path key is the whole path on rows-files' branch,
# and the cut it replaced.
WHOLE_PATH = {"view_media", "present_file"}
CUT = 60


def value(name: str, spec: dict | None, k: int):
    """The probe's argument for one parameter, set `k` (0 short, 1 long)."""
    spec = spec or {}
    if "enum" in spec:
        return spec["enum"][0]
    kind = spec.get("type")
    if kind == "integer":
        return 3
    if kind == "number":
        return 2.5
    if kind == "boolean":
        return True
    if kind == "array":
        item = (spec.get("items") or {}).get("type")
        if item == "object":
            return [{"name": "alpha"}, {"name": "beta"}]
        return ["alpha", "beta"]
    if kind == "object":
        return {"key": "value"}
    return (L + name + str(k)) if k else ("alpha " + name)


def _tool_classes() -> list[type]:
    """Every class defined in a `yvsai.tools` module, each module imported
    first so that one a Repl would import later is in the list now."""
    import importlib
    import inspect
    import pkgutil

    import yvsai.tools as pkg

    out = []
    for info in pkgutil.iter_modules(pkg.__path__, pkg.__name__ + "."):
        mod = importlib.import_module(info.name)
        out += [
            c
            for _, c in inspect.getmembers(mod, inspect.isclass)
            if c.__module__ == mod.__name__
        ]
    return out


_GONE = object()


def _class_state() -> dict:
    """Every class defined in a `yvsai.tools` module, by its own attributes."""
    return {c: dict(vars(c)) for c in _tool_classes()}


def _put_classes(was: dict) -> None:
    for c, attrs in was.items():
        for a in set(vars(c)) - set(attrs):
            delattr(c, a)
        for a, v in attrs.items():
            if vars(c).get(a, _GONE) is not v:
                setattr(c, a, v)


def _whole_path(name: str, k: int, got: str, want: str) -> bool:
    if name not in WHOLE_PATH or k != 1:
        return False
    whole = L + "path1"
    return want == whole[:CUT] and got == whole


def args_for(tool, k: int) -> dict:
    props = (getattr(tool, "parameters", None) or {}).get("properties")
    return {p: value(p, v, k) for p, v in (props or {}).items()}


@contextlib.contextmanager
def every_tool():
    """Every built-in tool a Repl registers, parked ones loaded, as the
    registry's `tools` while the block runs."""
    from tests import replhooks
    from yvsai.app import Repl
    from yvsai.mcp.manager import ToolSearchTool, manager
    from yvsai.tools import agent as A
    from yvsai.tools import pages_tools
    from yvsai.tools.advisor import AdvisorTool
    from yvsai.tools.project_doc import ProjectDoc
    from yvsai.tools.registry import registry
    from yvsai.tools.remote_message import RemoteMessage
    from yvsai.tools.suggest import SuggestMemory

    hooks, classes = replhooks.now(), _class_state()
    tools, parked = dict(registry.tools), dict(registry.parked)
    sets = {
        n: set(getattr(registry, n)) for n in ("unparked", "held", "denied")
    }
    registry.tools.clear()
    registry.parked.clear()
    registry.denied.clear()
    try:
        Repl()._register_builtin_tools()
        by_hand = [
            RemoteMessage(),
            SuggestMemory(),
            ToolSearchTool(manager),
            ProjectDoc(),
        ]
        for tool in [*A.agent_tools(0), *by_hand]:
            registry.add_tool(tool)
        registry.tools.update(registry.parked)
        if_missing = [
            AdvisorTool(),
            *pages_tools.write_tools(None),
            *pages_tools.read_tools(None),
        ]
        for tool in if_missing:
            registry.tools.setdefault(tool.name, tool)
        yield registry.tools
    finally:
        registry.tools.clear()
        registry.tools.update(tools)
        registry.parked.clear()
        registry.parked.update(parked)
        for n, was in sets.items():
            live = getattr(registry, n)
            live.clear()
            live.update(was)
        replhooks.put(hooks)
        _put_classes(classes)


def measure() -> dict[str, str]:
    """Every built-in tool's key for both argument sets, `name#k`."""
    from yvsai.core import session as S

    key = getattr(S, "_target", None) or S._header
    out: dict[str, str] = {}
    with every_tool() as tools:
        for name, tool in sorted(tools.items()):
            for k in (0, 1):
                try:
                    got = key(name, args_for(tool, k))
                except Exception as e:  # noqa: BLE001
                    got = f"<raise {type(e).__name__}>"
                out[f"{name}#{k}"] = str(got)
    return out


GOLDEN: dict[str, str] = {
    "advisor#0": "advise: alpha focus",
    "advisor#1": "advise: " + L[:52],
    "agents_here#0": "",
    "agents_here#1": "",
    "ask_for_approval#0": "alpha summary",
    "ask_for_approval#1": L[:60] + "…",
    "ask_user#0": "questions=[{'name': 'alpha'}, {'name': 'beta'}] question=alp…",
    "ask_user#1": "questions=[{'name': 'alpha'}, {'name': 'beta'}] question=/ho…",
    "bash#0": "alpha command",
    "bash#1": L + "command1",
    "compute#0": "alpha expression",
    "compute#1": L + "expression1",
    "cron_create#0": "alpha name · alpha schedule · alpha brief",
    "cron_create#1": L + "name1 · " + L + "schedule1 · " + L + "brief1",
    "cron_delete#0": "alpha name",
    "cron_delete#1": L + "name1",
    "cron_list#0": "",
    "cron_list#1": "",
    "edit_file#0": "alpha path",
    "edit_file#1": L + "path1",
    "feedback_send#0": "text=alpha text include_trace=True",
    "feedback_send#1": "text=" + L[:55] + "…",
    "fetch#0": "alpha url  p3",
    "fetch#1": L + "url1  p3",
    "glob#0": "alpha path",
    "glob#1": L + "path1",
    "goal#0": "done",
    "goal#1": "done",
    "grep#0": "alpha path",
    "grep#1": L + "path1",
    "install_timer#0": "name=alpha name kind=systemd",
    "install_timer#1": "name=" + L[:55] + "…",
    "job_kill#0": "3",
    "job_kill#1": "3",
    "job_status#0": "3",
    "job_status#1": "3",
    "job_watch#0": "3",
    "job_watch#1": "3",
    "list_dir#0": "alpha path",
    "list_dir#1": L + "path1",
    "mcp_install#0": "alpha source",
    "mcp_install#1": L + "source1",
    "mcp_login#0": "alpha server",
    "mcp_login#1": L + "server1",
    "memory_feedback#0": "name=alpha name verdict=helpful",
    "memory_feedback#1": "name=" + L[:55] + "…",
    "memory_forget#0": "alpha name",
    "memory_forget#1": L[:60] + "…",
    "memory_list#0": "user",
    "memory_list#1": "user",
    "memory_pin#0": "name=alpha name on=True",
    "memory_pin#1": "name=" + L[:55] + "…",
    "memory_read#0": "alpha name",
    "memory_read#1": L + "name1",
    "memory_search#0": "query=alpha query limit=3",
    "memory_search#1": "query=" + L[:54] + "…",
    "memory_write#0": "kind=user tier=durable description=alpha description body=al…",
    "memory_write#1": "kind=user tier=durable description=" + L[:25] + "…",
    "peer_message#0": "to=alpha to did=alpha did text=alpha text",
    "peer_message#1": "to=" + L[:57] + "…",
    "plan_write#0": "text=alpha text append=True",
    "plan_write#1": "text=" + L[:55] + "…",
    "plugin_install#0": "alpha source",
    "plugin_install#1": L + "source1",
    "present_file#0": "alpha path",
    "present_file#1": L[:60],
    "project_doc#0": "alpha section",
    "project_doc#1": L[:60] + "…",
    "read_file#0": "alpha path",
    "read_file#1": L + "path1",
    "remote_message_user#0": "alpha text",
    "remote_message_user#1": L[:57] + "…",
    "scratch_clear#0": "",
    "scratch_clear#1": "",
    "scratch_read#0": "",
    "scratch_read#1": "",
    "scratch_write#0": "alpha text",
    "scratch_write#1": L[:60] + "…",
    "screen_act#0": "press alpha element",
    "screen_act#1": "press " + L[:20] + "…",
    "screen_look#0": "alpha window",
    "screen_look#1": L[:60] + "…",
    "screen_open#0": "alpha command",
    "screen_open#1": L[:60] + "…",
    "security_dismiss#0": "alpha id",
    "security_dismiss#1": L + "id1",
    "doctor#0": "install",
    "doctor#1": "install",
    "session_search#0": "#3 m3",
    "session_search#1": "#3 m3",
    "skill_draft#0": "alpha name",
    "skill_draft#1": L + "name1",
    "agent_type_draft#0": "alpha name",
    "agent_type_draft#1": L + "name1",
    "skill_install#0": "alpha source",
    "skill_install#1": L + "source1",
    "skill_list#0": "",
    "skill_list#1": "",
    "skill_load#0": "alpha name",
    "skill_load#1": L + "name1",
    "skin_make#0": "alpha name",
    "skin_make#1": L + "name1",
    "spec_write#0": "text=alpha text append=True",
    "spec_write#1": "text=" + L[:55] + "…",
    "subagent_finish#0": "alpha agent_id",
    "subagent_finish#1": L[:60] + "…",
    "subagent_inbox#0": "",
    "subagent_inbox#1": "",
    "subagent_kill#0": "alpha agent_id",
    "subagent_kill#1": L[:60] + "…",
    "subagent_message#0": "to=alpha to text=alpha text kind=agent did=alpha did",
    "subagent_message#1": "to=" + L[:57] + "…",
    "subagent_spawn#0": "type=alpha type role=alpha role goal=alpha goal context=alph…",
    "subagent_spawn#1": "type=" + L[:55] + "…",
    "subagent_status#0": "agent_id=alpha agent_id steps=3",
    "subagent_status#1": "agent_id=" + L[:51] + "…",
    "subagent_wait#0": "names=['alpha', 'beta'] timeout=3 first=True",
    "subagent_wait#1": "names=['alpha', 'beta'] timeout=3 first=True",
    "subagent_who#0": "",
    "subagent_who#1": "",
    "sudo_request#0": "alpha command",
    "sudo_request#1": L + "command1",
    "suggest_memory#0": "alpha text",
    "suggest_memory#1": L[:60] + "…",
    "todo#0": "[{'name': 'alpha'}, {'name': 'beta'}]",
    "todo#1": "[{'name': 'alpha'}, {'name': 'beta'}]",
    "tool_search#0": "alpha, beta",
    "tool_search#1": "alpha, beta",
    "view_media#0": "alpha path",
    "view_media#1": L[:60],
    "web_search#0": "alpha query",
    "workflow_run#0": "alpha name",
    "workflow_run#1": L + "name1",
    "workflow_stop#0": "alpha run",
    "workflow_stop#1": L[:60] + "…",
    "workflow_status#0": "alpha run",
    "workflow_status#1": L[:60] + "…",
    "web_search#1": L[:70],
    "write_file#0": "alpha path",
    "write_file#1": L + "path1",
}


class TheApprovalKeysAreMains(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.got = measure()

    def test_every_tool_that_had_a_key_still_has_it(self):
        gone = sorted(set(GOLDEN) - set(self.got))
        self.assertEqual(gone, [], f"no longer registered here: {gone}")

    def test_every_key_is_byte_for_byte_mains(self):
        moved = []
        for slot, want in GOLDEN.items():
            if slot not in self.got:
                continue
            got = self.got[slot]
            name, k = slot.split("#")
            if got != want and not _whole_path(name, int(k), got, want):
                moved.append(f"{slot}: {want!r} -> {got!r}")
        self.assertEqual(
            moved, [], "approval keys moved:\n" + "\n".join(moved)
        )

    def test_a_tool_added_since_has_its_key_pinned_here(self):
        # A tool with no golden is a key nobody has decided to keep.
        new = sorted({s.split("#")[0] for s in set(self.got) - set(GOLDEN)})
        self.assertEqual(new, [], f"pin these tools' keys here: {new}")


class ASettingDoesNotDecideWhatIsHeld(unittest.TestCase):
    def test_the_keys_are_mains_with_both_left_out(self):
        from unittest import mock

        from yvsai.app import Repl
        from yvsai.core import memory_boot

        with (
            mock.patch.object(Repl, "_advisor_on", lambda self: False),
            mock.patch.object(
                memory_boot, "open_memory", side_effect=OSError("no store")
            ),
        ):
            got = measure()
        self.assertEqual(
            sorted(set(GOLDEN) - set(got)), [], "a tool went missing"
        )
        for slot in ("advisor#0", "memory_list#0", "memory_write#1"):
            self.assertEqual(got[slot], GOLDEN[slot], slot)


class ItLeavesTheProcessAsItFoundIt(unittest.TestCase):
    """A Repl points tool classes at itself as it is made, not only in the
    registration pass: `SkillDraft.on_draft`, `PageWrite.on_write`,
    `AskUser.answered_before` and their kind, in `Session.__init__`."""

    def test_every_tool_class_is_put_back(self):
        from tests import replhooks

        self.addCleanup(replhooks.put, replhooks.now())
        before = _class_state()
        measure()
        after = _class_state()
        moved = sorted(
            f"{c.__name__}.{a}"
            for c in set(before) | set(after)
            for a in set(before.get(c, {})) | set(after.get(c, {}))
            if before.get(c, {}).get(a, _GONE)
            is not after.get(c, {}).get(a, _GONE)
        )
        self.assertEqual(moved, [], "left changed by measure()")


class TheExceptionIsNarrow(unittest.TestCase):
    """The allowance for the two whole-path keys, and nothing wider."""

    def test_the_whole_path_passes_for_the_two_tools(self):
        whole = L + "path1"
        self.assertTrue(_whole_path("view_media", 1, whole, whole[:CUT]))
        self.assertTrue(_whole_path("present_file", 1, whole, whole[:CUT]))

    def test_nothing_else_is_excused(self):
        whole = L + "path1"
        self.assertFalse(_whole_path("read_file", 1, whole, whole[:CUT]))
        self.assertFalse(_whole_path("view_media", 0, whole, whole[:CUT]))
        self.assertFalse(_whole_path("view_media", 1, "other", whole[:CUT]))


if __name__ == "__main__":
    unittest.main()
