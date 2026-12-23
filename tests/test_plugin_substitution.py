"""A plugin's variables in the text of its skills, commands and agents."""

from __future__ import annotations

import os

from tests.pluginrig import Rig

MANIFEST = {
    "name": "p",
    "version": "1.0.0",
    "userConfig": {
        "region": {"type": "string", "title": "Region", "description": "d"},
        "token": {
            "type": "string",
            "title": "Token",
            "description": "d",
            "sensitive": True,
        },
    },
}
TEXT = (
    "root=${CLAUDE_PLUGIN_ROOT} data=${PLUGIN_DATA} "
    "here=${CLAUDE_PROJECT_DIR} region=${user_config.region} "
    "token=${user_config.token}"
)


class _Sub(Rig):
    def setUp(self):
        super().setUp()
        from yvsai.store import agent_types

        agent_types.reload()
        self.addCleanup(agent_types.reload)
        self.inst = self.install(
            extra={
                ".claude-plugin/plugin.json": MANIFEST,
                "skills/v/SKILL.md": (
                    f"---\nname: v\ndescription: d\n---\n{TEXT}\n"
                ),
                "commands/vc.md": f"---\ndescription: d\n---\n{TEXT}\n",
                "agents/va.md": f"---\ndescription: d\n---\n{TEXT}\n",
            }
        )
        self.config({"region": "eu", "token": "t0k-SECRET"})

    def check(self, text: str):
        self.assertIn(f"root={self.inst.path}", text)
        self.assertIn(f"data={self.store.data_dir(self.inst)}", text)
        self.assertIn(f"here={os.getcwd()}", text)
        self.assertIn("region=eu", text)
        self.assertNotIn("t0k-SECRET", text)
        self.assertNotIn("${user_config.token}", text)
        self.assertIn("token=[the setting token is a secret", text)


class TheText(_Sub):
    def index(self):
        from yvsai.store import skills

        return skills.SkillIndex(
            self.home / "skills", extra=skills.plugin_entries
        ).refresh(force=True)

    def test_a_skills_text(self):
        self.check(self.index().view("p:v"))

    def test_a_commands_text(self):
        self.check(self.index().view("p:vc"))

    def test_an_agents_text(self):
        from yvsai.store import agent_types

        agent_types.reload()
        self.check(agent_types.get("p:va").body)
