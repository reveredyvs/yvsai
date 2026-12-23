"""An MCP bundle inside a plugin's folder, unpacked where its server runs."""

from __future__ import annotations

import io
import json
import stat
import unittest
import zipfile

from tests.pluginrig import Rig
from tests.test_plugin_parity_read import BUNDLE_MANIFEST, bundle


def evil_bundle(name: str, link: bool = False) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("manifest.json", json.dumps(BUNDLE_MANIFEST))
        info = zipfile.ZipInfo(name)
        if link:
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(info, "/etc/passwd" if link else "x")
    return out.getvalue()


class _Bundle(Rig):
    def put(self, archive: bytes):
        return self.install(
            {
                ".claude-plugin/plugin.json": {
                    "name": "p",
                    "version": "1.0.0",
                    "mcpServers": "./notes.mcpb",
                },
                "notes.mcpb": archive,
            }
        )

    def specs(self):
        from yvsai.store.plugins import loaders

        return loaders.servers(self.scope)

    def good(self):
        return self.put(
            bundle(
                {
                    "manifest.json": BUNDLE_MANIFEST,
                    "server/index.js": "// server\n",
                }
            )
        )


class Unpacking(_Bundle):
    def test_its_server_starts_from_the_unpacked_folder(self):
        self.good()
        spec = self.specs()["plugin_p_notes"]
        (entry,) = spec.args
        self.assertTrue(entry.endswith("/server/index.js"))
        self.assertIn("/data/m/p/mcpb/notes-", entry)
        with open(entry) as fh:
            self.assertEqual(fh.read(), "// server\n")

    def test_a_changed_file_is_unpacked_again(self):
        self.good()
        (entry,) = self.specs()["plugin_p_notes"].args
        with open(entry, "w") as fh:
            fh.write("// planted\n")
        (entry,) = self.specs()["plugin_p_notes"].args
        with open(entry) as fh:
            self.assertEqual(fh.read(), "// server\n")

    def test_an_added_file_goes(self):
        from pathlib import Path

        self.good()
        (entry,) = self.specs()["plugin_p_notes"].args
        planted = Path(entry).parent / "extra.js"
        planted.write_text("x")
        self.specs()
        self.assertFalse(planted.exists())

    def test_a_member_that_climbs_out_unpacks_nothing(self):
        from yvsai.store.plugins import loaders

        for archive in (
            evil_bundle("../escape.js"),
            evil_bundle("/abs.js"),
            evil_bundle("server/link", link=True),
        ):
            with self.subTest():
                self.store._plans.clear()
                self.put(archive)
                self.assertNotIn("plugin_p_notes", self.specs())
                self.assertTrue(
                    any("bundle" in c for c in loaders.clashes(self.scope))
                )
                self.assertFalse((self.tmp / "escape.js").exists())

    def test_the_card_names_the_bundle(self):
        from yvsai.store.plugins import card, install

        inst = self.good()
        plan = self.store._read_plan(inst.path, inst.name)
        prep = install.Prepared(
            pinned=install._pinned_of(inst.source),
            market=inst.market,
            staged=inst.path,
            plan=plan,
            runs=("", []),
        )
        self.assertIn("unpacked from notes.mcpb", card.card(prep, True, 0))


if __name__ == "__main__":
    unittest.main()
