"""Where a plugin comes from, and the pin that says which bytes it is."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote

from yvsai.store import skill_install as si
from yvsai.store.plugins import fetch as pf

SHA_HEAD = "a" * 40
SHA_V1 = "b" * 40
SHA_OLD = "c" * 40
# A commit GitHub answers for under o/r that is not on o/r's own line: a
# fork's, served through the network's shared objects.
SHA_FORK = "f" * 40


class GitHubStub:
    """api.github.com and codeload.github.com on one loopback port."""

    def __init__(self):
        self.refs: dict[tuple[str, str], str] = {}
        self.heads: dict[tuple[str, str], str] = {}
        self.tags: dict[tuple[str, str], str] = {}
        self.tag_objects: dict[str, tuple[str, str]] = {}
        self.tarballs: dict[tuple[str, str], bytes] = {}
        self.redirects: dict[str, str] = {}
        self.answers: dict[str, object] = {}
        self.files: dict[str, bytes] = {}
        self.history: dict[str, list[str]] = {}
        self.forks: set[str] = set()
        self.seen: list[tuple[str, dict]] = []
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="text/plain", gz=False):
                if gz and "gzip" in (
                    self.headers.get("Accept-Encoding") or ""
                ):
                    body = gzip.compress(body)
                    self.send_response(code)
                    self.send_header("Content-Encoding", "gzip")
                else:
                    self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _compare(self, repo, base, head):
                line = stub.history.get(repo, [])
                if base == head:
                    status = "identical"
                elif base in line and head in line:
                    ahead = line.index(head) > line.index(base)
                    status = "ahead" if ahead else "behind"
                elif head in stub.forks or head in line:
                    status = "diverged"
                else:
                    return self._send(404, b'{"message":"Not Found"}')
                body = json.dumps({"status": status, "commits": []}).encode()
                return self._send(200, body, "application/json", True)

            def do_GET(self):
                stub.seen.append((self.path, dict(self.headers)))
                if self.path in stub.redirects:
                    self.send_response(302)
                    self.send_header("Location", stub.redirects[self.path])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path in stub.answers:
                    body = json.dumps(stub.answers[self.path]).encode()
                    return self._send(200, body, "application/json", True)
                m = re.match(
                    r"^/repos/([^/]+/[^/]+)/git/ref/(heads|tags)/(.+)$",
                    self.path,
                )
                if m:
                    repo, space = m.group(1), m.group(2)
                    name = unquote(m.group(3))
                    table = stub.heads if space == "heads" else stub.tags
                    sha = table.get((repo, name))
                    if sha is None:
                        return self._send(404, b'{"message":"Not Found"}')
                    kind = "tag" if sha in stub.tag_objects else "commit"
                    body = json.dumps(
                        {
                            "ref": f"refs/{space}/{name}",
                            "object": {"sha": sha, "type": kind},
                        }
                    ).encode()
                    return self._send(200, body, "application/json", True)
                m = re.match(
                    r"^/repos/([^/]+/[^/]+)/git/tags/([0-9a-f]{40})$",
                    self.path,
                )
                if m:
                    obj = stub.tag_objects.get(m.group(2))
                    if obj is None:
                        return self._send(404, b'{"message":"Not Found"}')
                    body = json.dumps(
                        {
                            "sha": m.group(2),
                            "object": {"sha": obj[1], "type": obj[0]},
                        }
                    ).encode()
                    return self._send(200, body, "application/json", True)
                m = re.match(r"^/repos/([^/]+/[^/]+)/commits/(.+)$", self.path)
                if m:
                    sha = stub.commit(m.group(1), unquote(m.group(2)))
                    if sha is None:
                        return self._send(422, b'{"message":"No commit"}')
                    if "vnd.github.sha" in (self.headers.get("Accept") or ""):
                        return self._send(200, sha.encode(), gz=True)
                    body = json.dumps({"sha": sha}).encode()
                    return self._send(200, body, "application/json", True)
                m = re.match(
                    r"^/repos/([^/]+/[^/]+)/compare/([0-9a-f]{40})"
                    r"\.\.\.([0-9a-f]{40})(\?.*)?$",
                    self.path,
                )
                if m:
                    return self._compare(m.group(1), m.group(2), m.group(3))
                if self.path in stub.files:
                    return self._send(200, stub.files[self.path])
                m = re.match(
                    r"^/([^/]+/[^/]+)/tar.gz/([0-9a-f]{40})$", self.path
                )
                if m and (m.group(1), m.group(2)) in stub.tarballs:
                    data = stub.tarballs[(m.group(1), m.group(2))]
                    return self._send(200, data, "application/x-gzip")
                self._send(404, b"Not Found")

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(
            target=self.srv.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        ).start()

    def commit(self, repo: str, ref: str) -> str | None:
        """What the commit endpoint finds for `ref`."""
        for table in (self.refs, self.heads, self.tags):
            if (repo, ref) in table:
                sha = table[(repo, ref)]
                while sha in self.tag_objects:
                    kind, sha = self.tag_objects[sha]
                    if kind not in ("tag", "commit"):
                        return None
                return sha
        if re.fullmatch(r"[0-9a-fA-F]{4,40}", ref):
            known = self.history.get(repo, []) + sorted(self.forks)
            hits = {c for c in known if c.startswith(ref.lower())}
            if len(hits) == 1:
                return hits.pop()
        return None

    @property
    def port(self) -> int:
        return self.srv.server_address[1]

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def paths(self) -> list[str]:
        return [p for p, _ in self.seen]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class Link(NamedTuple):
    """A tar member that is not a regular file: one of tarfile's type flags
    and, for a link, where it points."""

    kind: bytes
    target: str = ""


def tarball(entries, top: str = "") -> bytes:
    """A gzipped tar of `entries`: (name, data) for a file at 0o644, (name,
    data, mode), or (name, Link(...))."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for e in entries:
            name = (top + "/" if top else "") + e[0]
            info = tarfile.TarInfo(name)
            if isinstance(e[1], Link):
                info.type, info.linkname = e[1].kind, e[1].target
                tf.addfile(info)
                continue
            data = e[1]
            info.size = len(data)
            info.mode = e[2] if len(e) == 3 else 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


PLUGIN = [
    (".claude-plugin/plugin.json", b'{"name": "p"}'),
    ("skills/a/SKILL.md", b"---\nname: a\ndescription: A.\n---\nbody"),
    ("skills/a/scripts/run.py", b"print(1)", 0o755),
    ("bin/tool", b"#!/bin/sh\necho hi\n", 0o755),
    ("hooks/hooks.json", b"{}", 0o755),
    ("README.md", b"# p", 0o755),
    ("notes.txt", b"n", 0o755),
]


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _exec(p: Path) -> bool:
    return bool(p.stat().st_mode & 0o111)


class _Stubbed(unittest.TestCase):
    """A GitHub stub, the module pointed at it, and the hop gate replaced by a
    recorder that lets the loopback stub through."""

    def setUp(self):
        self.gh = GitHubStub()
        self.addCleanup(self.gh.close)
        for name in ("API", "CODELOAD", "hop"):
            self.addCleanup(setattr, pf, name, getattr(pf, name))
        pf.API = pf.CODELOAD = self.gh.base
        self.hops: list[str] = []

        def hop(url):
            self.hops.append(url)
            return True

        pf.hop = hop
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.staging = self.tmp / "staging"
        self.gh.refs[("o/r", "HEAD")] = SHA_HEAD
        self.gh.heads[("o/r", "main")] = SHA_HEAD
        self.gh.tags[("o/r", "v1")] = SHA_V1
        self.gh.history["o/r"] = [SHA_OLD, SHA_V1, SHA_HEAD]
        self.gh.forks.add(SHA_FORK)

    def serve(self, entries, sha=SHA_HEAD, repo="o/r"):
        top = f"{repo.split('/')[1]}-{sha}"
        self.gh.tarballs[(repo, sha)] = tarball(entries, top=top)


class TheSpellings(_Stubbed):
    """Each way a source is written becomes the right pin, and a GitHub ref
    becomes a full sha before anything is read."""

    def test_owner_repo_is_the_default_branch_at_its_sha(self):
        p = pf.resolve("o/r")
        self.assertEqual(
            (p.kind, p.url, p.ref, p.subdir), ("github", "o/r", "", "")
        )
        self.assertEqual(p.sha, SHA_HEAD)
        self.assertFalse(p.explicit)
        self.assertIn("/repos/o/r/commits/HEAD", self.gh.paths())

    def test_a_tag_resolves_through_the_repositorys_own_refs(self):
        """A branch is asked first and then a tag, each by its exact name."""
        p = pf.resolve("o/r@v1")
        self.assertEqual((p.ref, p.sha), ("v1", SHA_V1))
        self.assertEqual(
            self.gh.paths(),
            ["/repos/o/r/git/ref/heads/v1", "/repos/o/r/git/ref/tags/v1"],
        )

    def test_a_branch_is_its_own_first_answer(self):
        p = pf.resolve("o/r@main")
        self.assertEqual((p.ref, p.sha), ("main", SHA_HEAD))
        self.assertEqual(self.gh.paths(), ["/repos/o/r/git/ref/heads/main"])

    def test_a_path_in_the_repo_is_the_subdir(self):
        p = pf.resolve("o/r/sub/dir")
        self.assertEqual(
            (p.kind, p.subdir, p.sha), ("github", "sub/dir", SHA_HEAD)
        )

    def test_a_tree_link_carries_its_ref_and_folder(self):
        p = pf.resolve("github.com/o/r/tree/main/x")
        self.assertEqual((p.url, p.ref, p.subdir), ("o/r", "main", "x"))
        self.assertEqual(p.sha, SHA_HEAD)

    def test_a_github_git_url_is_read_as_github(self):
        """No git binary for GitHub: the codeload tarball at the sha is the
        same bytes, through the download door's gate."""
        p = pf.resolve("https://github.com/o/r.git#v1::sub")
        self.assertEqual(
            (p.kind, p.url, p.ref, p.subdir), ("github", "o/r", "v1", "sub")
        )
        self.assertEqual(p.sha, SHA_V1)

    def test_a_full_sha_is_explicit_and_on_the_repos_own_line(self):
        p = pf.resolve("o/r@" + SHA_OLD)
        self.assertEqual((p.sha, p.ref), (SHA_OLD, SHA_OLD))
        self.assertTrue(p.explicit)
        self.assertEqual(
            self.gh.paths()[:2],
            [
                "/repos/o/r/commits/HEAD",
                f"/repos/o/r/compare/{SHA_HEAD}...{SHA_OLD}?per_page=1",
            ],
        )


class AForksCommitIsNotTheRepositorys(_Stubbed):
    """GitHub serves a commit pushed to any fork under the parent's name,
    codeload included, so `o/r@<sha>` alone could put o/r on the card over a
    stranger's bytes."""

    def test_a_typed_sha_off_the_repos_line_is_refused(self):
        with self.assertRaises(ValueError) as e:
            pf.resolve("o/r@" + SHA_FORK)
        self.assertIn("not on o/r's own history", str(e.exception))

    def test_a_sha_github_does_not_know_is_refused(self):
        with self.assertRaises(ValueError) as e:
            pf.resolve("o/r@" + "9" * 40)
        self.assertIn("not on o/r's own history", str(e.exception))

    def test_a_sha_with_its_ref_is_held_to_that_ref(self):
        p = pf.pin(pf.Pinned("github", "o/r", "v1", SHA_OLD))
        self.assertEqual(p.sha, SHA_OLD)
        self.assertIn(
            f"/repos/o/r/compare/{SHA_V1}...{SHA_OLD}?per_page=1",
            self.gh.paths(),
        )
        with self.assertRaises(ValueError):
            pf.pin(pf.Pinned("github", "o/r", "v1", SHA_FORK))
        with self.assertRaises(ValueError):
            # Ahead of v1 is not on v1.
            pf.pin(pf.Pinned("github", "o/r", "v1", SHA_HEAD))

    def test_a_short_hex_ref_is_checked_too(self):
        """`commits/<short sha>` finds a fork's commit as readily as a full
        one, so a ref that could be a sha is held to the default branch."""
        with self.assertRaises(ValueError):
            pf.resolve("o/r@fffffff")
        self.assertEqual(pf.resolve("o/r@ccccccc").sha, SHA_OLD)

    def test_a_named_branch_is_its_own_answer(self):
        pf.resolve("o/r@v1")
        self.assertFalse(any("/compare/" in x for x in self.gh.paths()))


# A tag object's sha, and one's that tags it in turn.
TAG = "e" * 40
TAG_OF_TAG = "d" * 40


class ARefAnchorsOnlyAsABranchOrATag(_Stubbed):
    """The commit a check measures from is the tip of one of the repository's
    own branches or tags, read off the git-data endpoint."""

    def test_a_forks_sha_cannot_be_its_own_ref(self):
        for ref in (SHA_FORK[:7], SHA_FORK[:12], SHA_FORK[:7].upper()):
            with self.subTest(ref):
                with self.assertRaises(ValueError) as e:
                    pf.pin(pf.Pinned("github", "o/r", ref, SHA_FORK))
                self.assertIn("not on o/r's own history", str(e.exception))

    def test_a_sha_named_by_its_start_is_held_to_the_default_branch(self):
        p = pf.pin(pf.Pinned("github", "o/r", SHA_OLD[:7], SHA_OLD))
        self.assertEqual(p.sha, SHA_OLD)
        self.assertIn(
            f"/repos/o/r/compare/{SHA_HEAD}...{SHA_OLD}?per_page=1",
            self.gh.paths(),
        )

    def test_a_short_sha_and_a_sha_that_disagree_are_refused(self):
        with self.assertRaises(ValueError) as e:
            pf.pin(pf.Pinned("github", "o/r", SHA_V1[:7], SHA_OLD))
        self.assertIn(SHA_V1[:7], str(e.exception))

    def test_a_branch_whose_name_could_be_a_sha_is_that_branch(self):
        self.gh.heads[("o/r", "cafe")] = SHA_V1
        self.assertEqual(pf.resolve("o/r@cafe").sha, SHA_V1)
        self.assertFalse(any("/compare/" in x for x in self.gh.paths()))

    def test_an_annotated_tag_is_peeled_to_its_commit(self):
        self.gh.tags[("o/r", "v2")] = TAG
        self.gh.tag_objects[TAG] = ("commit", SHA_OLD)
        self.gh.tags[("o/r", "v3")] = TAG_OF_TAG
        self.gh.tag_objects[TAG_OF_TAG] = ("tag", TAG)
        self.assertEqual(pf.resolve("o/r@v2").sha, SHA_OLD)
        self.assertIn(f"/repos/o/r/git/tags/{TAG}", self.gh.paths())
        self.assertEqual(pf.resolve("o/r@v3").sha, SHA_OLD)
        self.assertEqual(
            pf.pin(pf.Pinned("github", "o/r", "v2", SHA_OLD)).sha, SHA_OLD
        )
        with self.assertRaises(ValueError):
            pf.pin(pf.Pinned("github", "o/r", "v2", SHA_FORK))

    def test_the_update_check_holds_a_short_sha_too(self):
        """`head_sha` is the question an update asks: it answers nothing a
        settled pin would not have been allowed to be."""
        with self.assertRaises(ValueError):
            pf.head_sha(pf.Pinned("github", "o/r", SHA_FORK[:7], ""))
        p = pf.Pinned("github", "o/r", SHA_OLD[:7], "")
        self.assertEqual(pf.head_sha(p), SHA_OLD)

    def test_an_answer_for_another_ref_is_not_this_one(self):
        """The plural endpoint once answered a list of every ref starting with
        the name; a list, or one exact ref that is not this one, is not taken
        for it."""
        head = {"sha": SHA_OLD, "type": "commit"}
        self.gh.answers["/repos/o/r/git/ref/heads/v"] = [
            {"ref": "refs/heads/v1", "object": head}
        ]
        self.gh.answers["/repos/o/r/git/ref/tags/v"] = {
            "ref": "refs/tags/v1",
            "object": head,
        }
        with self.assertRaises(ValueError) as e:
            pf.resolve("o/r@v")
        self.assertIn("no branch or tag", str(e.exception))

    def test_a_tag_object_answered_for_another_is_refused(self):
        self.gh.tags[("o/r", "v2")] = TAG
        self.gh.tag_objects[TAG] = ("commit", SHA_OLD)
        self.gh.answers[f"/repos/o/r/git/tags/{TAG}"] = {
            "sha": TAG_OF_TAG,
            "object": {"sha": SHA_FORK, "type": "commit"},
        }
        with self.assertRaises(ValueError):
            pf.resolve("o/r@v2")

    def test_head_is_the_default_branch_at_every_door(self):
        """`HEAD` is the default branch whether it comes typed, from a
        marketplace entry or from a pin made elsewhere."""
        self.assertEqual(pf.resolve("https://github.com/o/r#HEAD").ref, "")
        for p in (
            pf.Pinned("github", "o/r", "HEAD", ""),
            pf.Pinned("github", "o/r", "HEAD", SHA_OLD),
        ):
            with self.subTest(p.sha):
                self.assertIn(pf.pin(p).sha, (SHA_HEAD, SHA_OLD))
        self.assertEqual(
            pf.head_sha(pf.Pinned("github", "o/r", "HEAD", "")), SHA_HEAD
        )

    def test_a_tag_of_something_that_is_not_a_commit_is_refused(self):
        self.gh.tags[("o/r", "tree")] = TAG
        self.gh.tag_objects[TAG] = ("tree", SHA_OLD)
        with self.assertRaises(ValueError) as e:
            pf.resolve("o/r@tree")
        self.assertIn("not a commit", str(e.exception))


class ARefOutsideBranchesAndTags(_Stubbed):
    """A pull request's ref lives under the parent's name and holds a fork's
    commits, and the commit endpoint answers it."""

    def setUp(self):
        super().setUp()
        for name in ("pull/1/head", "refs/pull/1/head", "pull/1/merge"):
            self.gh.refs[("o/r", name)] = SHA_FORK

    def test_a_pull_requests_ref_is_refused(self):
        for spec in (
            "https://github.com/o/r#pull/1/head",
            "https://github.com/o/r#pull/1/merge",
        ):
            with self.subTest(spec):
                with self.assertRaises(ValueError) as e:
                    pf.resolve(spec)
                self.assertIn("no branch or tag", str(e.exception))
        with self.assertRaises(ValueError):
            pf.pin(pf.Pinned("github", "o/r", "pull/1/head", ""))
        self.assertFalse(any("/commits/pull" in x for x in self.gh.paths()))

    def test_a_full_ref_name_is_refused_unasked(self):
        for ref in (
            "refs/pull/1/head",
            "refs/heads/main",
            "refs/tags/v1",
            "refs/remotes/origin/main",
            "refs/notes/commits",
        ):
            for spec in (
                f"https://github.com/o/r#{ref}",
                f"https://github.com/o/r.git#{ref}::sub",
                f"https://git.example.org/x.git#{ref}",
            ):
                with self.subTest(spec):
                    with self.assertRaises(ValueError) as e:
                        pf.parse(spec)
                    self.assertIn("by its own name", str(e.exception))
        self.assertEqual(self.gh.seen, [])

    def test_a_git_url_with_a_full_sha_and_a_subdir(self):
        p = pf.resolve(f"https://git.example.org/x.git#{SHA_OLD}::plugins/p")
        self.assertEqual(
            (p.kind, p.url, p.ref, p.sha, p.subdir),
            (
                "git",
                "https://git.example.org/x.git",
                SHA_OLD,
                SHA_OLD,
                "plugins/p",
            ),
        )
        self.assertTrue(p.explicit)

    def test_the_label_names_the_source_and_the_pin(self):
        p = pf.resolve("o/r@v1/sub")
        self.assertIn("o/r", p.label)
        self.assertIn("v1", p.label)
        self.assertIn(SHA_V1[:12], p.label)

    def test_a_folder_is_pinned_by_a_sha256(self):
        d = self.tmp / "plug"
        (d / "skills/a").mkdir(parents=True)
        (d / "skills/a/SKILL.md").write_text("x")
        p = pf.resolve(str(d))
        self.assertEqual((p.kind, p.url), ("folder", str(d.resolve())))
        self.assertRegex(p.sha, r"^[0-9a-f]{64}$")
        self.assertEqual(self.gh.seen, [])

    def test_an_archive_file_is_pinned_by_its_sha256(self):
        for name in ("a.zip", "a.tar.gz"):
            f = self.tmp / name
            f.write_bytes(b"not really " + name.encode())
            p = pf.resolve(str(f))
            self.assertEqual((p.kind, p.url), ("archive", str(f.resolve())))
            self.assertEqual(p.sha, hashlib.sha256(f.read_bytes()).hexdigest())

    def test_an_archive_at_an_address_needs_its_sha256(self):
        h = "d" * 64
        p = pf.resolve(f"https://example.org/a.tar.gz#sha256={h}")
        self.assertEqual(
            (p.kind, p.url, p.sha),
            ("archive", "https://example.org/a.tar.gz", h),
        )
        with self.assertRaises(ValueError) as e:
            pf.resolve("https://example.org/a.tar.gz")
        self.assertIn("sha256", str(e.exception))

    def test_npm_is_read_as_npm_and_never_as_github(self):
        for spec in (
            "npm:left-pad",
            "@scope/pkg",
            "https://www.npmjs.com/package/x",
        ):
            self.assertEqual(pf.parse(spec).kind, "npm", spec)
        self.assertEqual(self.gh.seen, [])

    def test_a_marketplace_entry_is_not_a_repository(self):
        with self.assertRaises(ValueError) as e:
            pf.resolve("superpowers@claude-plugins-official")
        self.assertIn("marketplace", str(e.exception))

    def test_a_ref_github_does_not_know_is_named(self):
        with self.assertRaises(ValueError) as e:
            pf.resolve("o/r@nope")
        self.assertIn("nope", str(e.exception))

    def test_a_control_character_or_an_option_is_refused(self):
        for spec in ("o/r\n@v1", "o/r@-v1", "https://h/x.git#--upload-pack=x"):
            with self.assertRaises(ValueError):
                pf.resolve(spec)

    def test_the_answer_is_read_when_it_arrives_gzipped(self):
        """The program's headers ask for gzip and the door returns the bytes as
        sent: npm and PyPI failed live as "not JSON" for this."""
        pf.resolve("o/r@v1")
        _path, headers = self.gh.seen[0]
        self.assertIn("gzip", headers.get("Accept-Encoding", ""))


class AGitHubFetch(_Stubbed):
    def test_the_files_land_with_their_paths_rebuilt(self):
        self.serve(PLUGIN)
        p = pf.resolve("o/r")
        root = pf.fetch(p, self.staging)
        self.assertEqual(root, self.staging)
        got = _files(root)
        self.assertEqual(sorted(got), sorted(e[0] for e in PLUGIN))
        self.assertEqual(got["bin/tool"], b"#!/bin/sh\necho hi\n")

    def test_the_execute_bit_is_kept_on_scripts_bin_and_hooks_only(self):
        self.serve(PLUGIN)
        root = pf.fetch(pf.resolve("o/r"), self.staging)
        self.assertTrue(_exec(root / "bin/tool"))
        self.assertTrue(_exec(root / "skills/a/scripts/run.py"))
        self.assertTrue(_exec(root / "hooks/hooks.json"))
        self.assertFalse(_exec(root / "README.md"))
        self.assertFalse(_exec(root / "notes.txt"))
        self.assertFalse(_exec(root / ".claude-plugin/plugin.json"))

    def test_every_hop_is_asked_of_the_gate(self):
        self.serve(PLUGIN)
        pf.fetch(pf.resolve("o/r"), self.staging)
        self.assertEqual(
            self.hops,
            [
                f"{self.gh.base}/repos/o/r/commits/HEAD",
                f"{self.gh.base}/o/r/tar.gz/{SHA_HEAD}",
            ],
        )

    def test_a_refused_hop_writes_nothing(self):
        self.serve(PLUGIN)
        p = pf.resolve("o/r")
        pf.hop = lambda url: False
        with self.assertRaises(ValueError):
            pf.fetch(p, self.staging)
        self.assertEqual(
            _files(self.staging) if self.staging.exists() else {}, {}
        )

    def test_a_redirect_off_githubs_hosts_is_refused(self):
        """The gate lets a github pin reach the API and codeload and no other
        host, whatever the hop says about public addresses."""
        self.serve(PLUGIN)
        p = pf.resolve("o/r")
        path = f"/o/r/tar.gz/{SHA_HEAD}"
        self.gh.redirects[path] = f"http://localhost:{self.gh.port}{path}x"
        with self.assertRaises(ValueError):
            pf.fetch(p, self.staging)
        self.assertNotIn(path + "x", self.gh.paths())

    def test_the_subdir_is_the_plugin_root(self):
        self.serve(
            [("README.md", b"repo")]
            + [("plugins/p/" + e[0],) + e[1:] for e in PLUGIN]
        )
        p = pf.resolve("o/r/plugins/p")
        root = pf.fetch(p, self.staging)
        self.assertEqual(sorted(_files(root)), sorted(e[0] for e in PLUGIN))
        # The plugin's own README, not the repository's beside its
        # folder.
        self.assertEqual(_files(root)["README.md"], b"# p")

    def test_a_subdir_that_is_not_there_is_named(self):
        self.serve(PLUGIN)
        with self.assertRaises(ValueError) as e:
            pf.fetch(pf.resolve("o/r/nowhere"), self.staging)
        self.assertIn("nowhere", str(e.exception))

    def test_links_and_devices_are_refused_and_nothing_is_written(self):
        cases = {
            "a symlink": ("evil", Link(tarfile.SYMTYPE, "/etc/passwd")),
            "a hard link": ("evil", Link(tarfile.LNKTYPE, "README.md")),
            "a device": ("evil", Link(tarfile.CHRTYPE)),
            "a fifo": ("evil", Link(tarfile.FIFOTYPE)),
        }
        for what, member in cases.items():
            with self.subTest(what):
                shutil.rmtree(self.staging, ignore_errors=True)
                self.serve(PLUGIN + [member])
                with self.assertRaises(ValueError) as e:
                    pf.fetch(pf.resolve("o/r"), self.staging)
                self.assertIn("evil", str(e.exception))
                left = _files(self.staging) if self.staging.exists() else {}
                self.assertEqual(left, {})

    def test_a_link_outside_the_subdir_refuses_nothing(self):
        """One link anywhere in a marketplace repository must not refuse every
        plugin in it."""
        self.serve(
            [("docs/evil", Link(tarfile.SYMTYPE, "/etc/passwd"))]
            + [("plugins/p/" + e[0],) + e[1:] for e in PLUGIN]
        )
        root = pf.fetch(pf.resolve("o/r/plugins/p"), self.staging)
        self.assertIn("bin/tool", _files(root))

    def test_a_path_that_climbs_out_is_refused(self):
        for bad in ("../../escape", "/abs/escape"):
            with self.subTest(bad):
                shutil.rmtree(self.staging, ignore_errors=True)
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                    for name, data in ((f"r-{SHA_HEAD}/a", b"a"), (bad, b"x")):
                        info = tarfile.TarInfo(name)
                        info.size = len(data)
                        tf.addfile(info, io.BytesIO(data))
                self.gh.tarballs[("o/r", SHA_HEAD)] = buf.getvalue()
                with self.assertRaises(ValueError):
                    pf.fetch(pf.resolve("o/r"), self.staging)
                self.assertFalse((self.tmp / "escape").exists())
                self.assertFalse(Path("/abs/escape").exists())

    def test_a_name_with_a_control_character_is_refused(self):
        self.serve(PLUGIN + [("skills/a/bad\nname.md", b"x")])
        with self.assertRaises(ValueError) as e:
            pf.fetch(pf.resolve("o/r"), self.staging)
        self.assertIn("\\n", str(e.exception))

    def test_the_skill_install_budget_holds(self):
        self.serve(PLUGIN)
        p = pf.resolve("o/r")
        self.addCleanup(setattr, pf, "MAX_ENTRIES", pf.MAX_ENTRIES)
        pf.MAX_ENTRIES = 3
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("3", str(e.exception))
        pf.MAX_ENTRIES = 20_000
        self.addCleanup(setattr, pf, "MAX_UNPACKED", pf.MAX_UNPACKED)
        pf.MAX_UNPACKED = 20
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("20", str(e.exception))

    def test_an_unpinned_source_is_not_fetched(self):
        p = pf.Pinned(kind="github", url="o/r", ref="", sha="")
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("not pinned", str(e.exception))
        self.assertEqual(self.gh.seen, [])

    def test_a_staging_folder_that_holds_something_is_refused(self):
        self.serve(PLUGIN)
        self.staging.mkdir()
        (self.staging / "old").write_text("x")
        with self.assertRaises(ValueError):
            pf.fetch(pf.resolve("o/r"), self.staging)


class TheRealGate(unittest.TestCase):
    """The seam the other tests replace, held to its refusals: https and a
    public address only."""

    def test_http_and_this_machine_are_refused(self):
        self.assertFalse(pf.hop("http://example.org/x.tar.gz"))
        self.assertFalse(pf.hop("https://127.0.0.1/x.tar.gz"))
        self.assertFalse(pf.hop("https://192.168.1.4/x.tar.gz"))
        self.assertFalse(pf.hop("file:///etc/passwd"))

    def test_the_constants_name_github(self):
        self.assertEqual(pf.API, "https://api.github.com")
        self.assertEqual(pf.CODELOAD, "https://codeload.github.com")


class AFolder(_Stubbed):
    def make(self, name="plug", files=None):
        d = self.tmp / name
        for rel, data in (
            files or {"plugin.json": b"{}", "bin/tool": b"t"}
        ).items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_bytes(data)
        return d

    def test_it_is_copied_and_dot_git_is_left_behind(self):
        d = self.make()
        (d / "bin/tool").chmod(0o755)
        (d / ".git").mkdir()
        (d / ".git/config").write_text("[core]")
        root = pf.fetch(pf.resolve(str(d)), self.staging)
        self.assertEqual(sorted(_files(root)), ["bin/tool", "plugin.json"])
        self.assertTrue(_exec(root / "bin/tool"))

    def test_the_digest_is_the_content_and_only_the_content(self):
        a = pf.resolve(str(self.make("a"))).sha
        b = pf.resolve(str(self.make("b"))).sha
        self.assertEqual(a, b)
        c = pf.resolve(
            str(self.make("c", {"plugin.json": b"{}", "bin/tool": b"T"}))
        ).sha
        self.assertNotEqual(a, c)
        d = pf.resolve(
            str(self.make("d", {"plugin.json": b"{}", "bin/tool2": b"t"}))
        ).sha
        self.assertNotEqual(a, d)
        # Framed: a path and its bytes cannot trade a character.
        e = pf.resolve(
            str(self.make("e", {"plugin.json": b"{}", "bin/too": b"lt"}))
        ).sha
        self.assertNotEqual(a, e)

    def test_a_folder_that_changed_since_its_pin_is_refused(self):
        d = self.make()
        p = pf.resolve(str(d))
        (d / "bin/tool").write_bytes(b"changed")
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("changed", str(e.exception))
        self.assertEqual(
            _files(self.staging) if self.staging.exists() else {}, {}
        )

    def test_a_link_in_the_folder_is_refused_with_its_name(self):
        d = self.make()
        (d / "out").symlink_to("/etc/passwd")
        with self.assertRaises(ValueError) as e:
            pf.resolve(str(d))
        self.assertIn("out", str(e.exception))

    def test_head_sha_of_a_folder_is_its_digest_now(self):
        d = self.make()
        p = pf.resolve(str(d))
        self.assertEqual(pf.head_sha(p), p.sha)
        (d / "bin/tool").write_bytes(b"changed")
        self.assertNotEqual(pf.head_sha(p), p.sha)


class AnArchive(_Stubbed):
    def test_a_zip_with_one_top_folder_is_its_contents(self):
        f = self.tmp / "p.zip"
        with zipfile.ZipFile(f, "w") as zf:
            zf.writestr("p/plugin.json", "{}")
            info = zipfile.ZipInfo("p/bin/tool")
            info.external_attr = (stat.S_IFREG | 0o755) << 16
            zf.writestr(info, "t")
        root = pf.fetch(pf.resolve(str(f)), self.staging)
        self.assertEqual(sorted(_files(root)), ["bin/tool", "plugin.json"])
        self.assertTrue(_exec(root / "bin/tool"))

    def test_a_tarball_with_files_at_its_root(self):
        f = self.tmp / "p.tar.gz"
        f.write_bytes(
            tarball([("plugin.json", b"{}"), ("skills/a/SKILL.md", b"s")])
        )
        root = pf.fetch(pf.resolve(str(f)), self.staging)
        self.assertEqual(
            sorted(_files(root)), ["plugin.json", "skills/a/SKILL.md"]
        )

    def test_a_sha256_that_does_not_match_is_refused(self):
        f = self.tmp / "p.tar.gz"
        f.write_bytes(tarball([("plugin.json", b"{}")]))
        p = pf.resolve(str(f))
        p.sha = "e" * 64
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("sha256", str(e.exception))
        self.assertEqual(
            _files(self.staging) if self.staging.exists() else {}, {}
        )

    def test_a_link_in_a_zip_is_refused(self):
        f = self.tmp / "p.zip"
        with zipfile.ZipFile(f, "w") as zf:
            zf.writestr("plugin.json", "{}")
            info = zipfile.ZipInfo("evil")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/etc/passwd")
        with self.assertRaises(ValueError) as e:
            pf.fetch(pf.resolve(str(f)), self.staging)
        self.assertIn("evil", str(e.exception))


def _regular_only(root: Path) -> None:
    """Raise unless everything under `root` is a regular file or a folder: what
    a plugin's installed folder holds."""
    for p in root.rglob("*"):
        mode = p.lstat().st_mode
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
            raise AssertionError(f"{p} is not a regular file or a folder")


def _sym(target: str) -> Link:
    return Link(tarfile.SYMTYPE, target)


class ALinkIsCopied(_Stubbed):
    """The installed folder still holds regular files and folders only, and
    `fetch` says which paths came from a link, for the card."""

    def refused(self, entries, spec="o/r", kind="files") -> pf.Refusal:
        shutil.rmtree(self.staging, ignore_errors=True)
        self.serve(entries)
        with self.assertRaises(pf.Refusal) as e:
            pf.fetch(pf.resolve(spec), self.staging)
        self.assertEqual(e.exception.kind, kind, str(e.exception))
        left = _files(self.staging) if self.staging.exists() else {}
        self.assertEqual(left, {})
        return e.exception

    def test_a_link_to_a_file_beside_it_is_a_copy_of_that_file(self):
        self.serve(
            PLUGIN
            + [("AGENTS.md", b"# agents"), ("CLAUDE.md", _sym("AGENTS.md"))]
        )
        root = pf.fetch(pf.resolve("o/r"), self.staging)
        self.assertEqual(_files(root)["CLAUDE.md"], b"# agents")
        self.assertEqual(_files(root)["AGENTS.md"], b"# agents")
        _regular_only(root)
        self.assertEqual(root, self.staging)
        self.assertEqual(root.links, (("CLAUDE.md", "AGENTS.md"),))

    def test_no_link_is_no_list(self):
        self.serve(PLUGIN)
        self.assertEqual(pf.fetch(pf.resolve("o/r"), self.staging).links, ())

    def test_the_copy_takes_its_targets_mode_where_the_link_lands(self):
        self.serve(
            PLUGIN
            + [
                ("bin/again", _sym("tool")),
                ("docs/tool.txt", _sym("../bin/tool")),
            ]
        )
        root = pf.fetch(pf.resolve("o/r"), self.staging)
        self.assertEqual(
            (root / "bin/again").read_bytes(), b"#!/bin/sh\necho hi\n"
        )
        self.assertTrue(_exec(root / "bin/again"))
        self.assertFalse(_exec(root / "docs/tool.txt"))

    def test_a_link_out_of_the_plugins_folder_into_its_repository(self):
        self.serve(
            [("LICENSE", b"MIT, the repository's")]
            + [("plugins/p/" + e[0],) + e[1:] for e in PLUGIN]
            + [("plugins/p/LICENSE", _sym("../../LICENSE"))]
        )
        root = pf.fetch(pf.resolve("o/r/plugins/p"), self.staging)
        self.assertEqual(_files(root)["LICENSE"], b"MIT, the repository's")
        self.assertEqual(root.links, (("LICENSE", "../../LICENSE"),))
        _regular_only(root)

    def test_a_link_to_a_folder_copies_what_it_holds(self):
        """Links inside the folder are read by the same rule, from where they
        are, and each lands under the link's path."""
        self.serve(
            [
                ("shared/docs/a.md", b"A"),
                ("shared/docs/sub/b.md", b"B"),
                ("shared/docs/c.md", _sym("a.md")),
            ]
            + [("plugins/p/" + e[0],) + e[1:] for e in PLUGIN]
            + [("plugins/p/docs", _sym("../../shared/docs"))]
        )
        root = pf.fetch(pf.resolve("o/r/plugins/p"), self.staging)
        got = _files(root)
        self.assertEqual(got["docs/a.md"], b"A")
        self.assertEqual(got["docs/sub/b.md"], b"B")
        self.assertEqual(got["docs/c.md"], b"A")
        self.assertEqual(
            root.links,
            (("docs", "../../shared/docs"), ("docs/c.md", "a.md")),
        )
        _regular_only(root)

    def test_a_chain_of_links_is_followed_inside_and_out(self):
        self.serve(
            [("notes/real.md", b"the notes"), ("notes/hop", _sym("real.md"))]
            + [("plugins/p/" + e[0],) + e[1:] for e in PLUGIN]
            + [
                ("plugins/p/AGENTS.md", b"agents"),
                ("plugins/p/GEMINI.md", _sym("AGENTS.md")),
                ("plugins/p/CLAUDE.md", _sym("GEMINI.md")),
                ("plugins/p/NOTES.md", _sym("../../notes/hop")),
            ]
        )
        root = pf.fetch(pf.resolve("o/r/plugins/p"), self.staging)
        got = _files(root)
        self.assertEqual(got["CLAUDE.md"], b"agents")
        self.assertEqual(got["GEMINI.md"], b"agents")
        self.assertEqual(got["NOTES.md"], b"the notes")

    def test_a_hard_link_is_a_copy_of_the_member_it_names(self):
        """A tar hard link names another member by its path in the archive, not
        from the link's folder."""
        self.serve(
            PLUGIN
            + [
                ("AGENTS.md", b"agents"),
                (
                    "docs/CLAUDE.md",
                    Link(tarfile.LNKTYPE, f"r-{SHA_HEAD}/AGENTS.md"),
                ),
            ]
        )
        root = pf.fetch(pf.resolve("o/r"), self.staging)
        self.assertEqual(_files(root)["docs/CLAUDE.md"], b"agents")
        self.assertEqual(
            root.links, (("docs/CLAUDE.md", f"r-{SHA_HEAD}/AGENTS.md"),)
        )
        _regular_only(root)

    def test_an_absolute_target_is_refused_naming_the_link_and_it(self):
        e = self.refused(PLUGIN + [("key", _sym("/home/u/.ssh/id_rsa"))])
        said = str(e)
        self.assertIn("'key'", said)
        self.assertIn("'/home/u/.ssh/id_rsa'", said)
        self.assertIn("leaves the plugin's repository", said)

    def test_a_target_that_climbs_out_is_refused(self):
        e = self.refused(
            [("plugins/p/" + e[0],) + e[1:] for e in PLUGIN]
            + [("plugins/p/up", _sym("../../../etc/passwd"))],
            spec="o/r/plugins/p",
        )
        self.assertIn("'up'", str(e))
        self.assertIn("'../../../etc/passwd'", str(e))
        self.assertIn("leaves", str(e))

    def test_a_target_that_names_nothing_is_refused(self):
        for target in ("AGENTS.md", "bin/tool/more", "nowhere/x"):
            with self.subTest(target):
                e = self.refused(PLUGIN + [("CLAUDE.md", _sym(target))])
                self.assertIn("'CLAUDE.md'", str(e))
                self.assertIn(repr(target), str(e))
                self.assertIn("names nothing", str(e))

    def test_a_circle_is_refused(self):
        cases = {
            "two links": [("a", _sym("b")), ("b", _sym("a"))],
            "a folder into itself": [("loop", _sym("."))],
            "a folder into its parent": [("bin/up", _sym(".."))],
        }
        for what, links in cases.items():
            with self.subTest(what):
                e = self.refused(PLUGIN + links)
                self.assertIn("circle", str(e))

    def test_a_link_through_a_link_that_leaves_is_refused(self):
        """Named by the link in the plugin and by where the walk gave up, and
        nothing outside is read to find out."""
        e = self.refused(
            [("plugins/p/" + x[0],) + x[1:] for x in PLUGIN]
            + [
                ("etc", _sym("/etc")),
                ("plugins/p/pw", _sym("../../etc/passwd")),
            ],
            spec="o/r/plugins/p",
        )
        said = str(e)
        self.assertIn("'pw'", said)
        self.assertIn("'../../etc/passwd'", said)
        self.assertIn("on through '/etc'", said)
        self.assertIn("leaves", said)

    def test_a_link_to_a_fifo_outside_the_plugin_is_refused(self):
        """A fifo outside the plugin's folder is passed by until a link in it
        names one."""
        e = self.refused(
            [("plugins/p/" + x[0],) + x[1:] for x in PLUGIN]
            + [
                ("pipe", Link(tarfile.FIFOTYPE)),
                ("plugins/p/pipe", _sym("../../pipe")),
            ],
            spec="o/r/plugins/p",
        )
        self.assertIn("'pipe'", str(e))
        self.assertIn("fifo", str(e))

    def test_a_target_with_a_control_character_is_refused(self):
        e = self.refused(PLUGIN + [("x", _sym("bin/to\nol"))])
        self.assertIn("control character", str(e))

    def test_a_copy_counts_against_the_budget(self):
        body = b"x" * 600
        entries = PLUGIN + [
            ("AGENTS.md", body),
            ("CLAUDE.md", _sym("AGENTS.md")),
            ("GEMINI.md", _sym("AGENTS.md")),
        ]
        size = sum(len(e[1]) for e in PLUGIN) + len(body)
        for name in ("MAX_UNPACKED", "MAX_ENTRIES"):
            self.addCleanup(setattr, pf, name, getattr(pf, name))
        # Room for the stream's own headers, which the entry count
        # buys.
        pf.MAX_ENTRIES = 1000
        pf.MAX_UNPACKED = size + len(body)  # room for one copy, not two
        self.refused(entries, kind="too-large")
        pf.MAX_UNPACKED = size + 2 * len(body)
        shutil.rmtree(self.staging, ignore_errors=True)
        root = pf.fetch(pf.resolve("o/r"), self.staging)
        self.assertEqual(_files(root)["GEMINI.md"], body)

    def test_a_copy_counts_as_an_entry(self):
        entries = [
            ("plugin.json", b"{}"),
            ("AGENTS.md", b"a"),
            ("CLAUDE.md", _sym("AGENTS.md")),
        ]
        self.addCleanup(setattr, pf, "MAX_ENTRIES", pf.MAX_ENTRIES)
        # Three members, and the copy a fourth.
        pf.MAX_ENTRIES = 3
        self.refused(entries, kind="too-many-files")
        pf.MAX_ENTRIES = 4
        shutil.rmtree(self.staging, ignore_errors=True)
        root = pf.fetch(pf.resolve("o/r"), self.staging)
        self.assertEqual(_files(root)["CLAUDE.md"], b"a")

    def test_a_folder_linked_into_itself_many_ways_is_refused(self):
        """A few KB of links that fan out a level at a time copy one folder
        thousands of times."""
        fan = [("d0/f", b"x")]
        for level in (1, 2, 3, 4):
            fan += [
                (f"d{level}/l{i}", _sym(f"../d{level - 1}")) for i in range(4)
            ]
        e = self.refused(
            [("plugins/p/" + x[0],) + x[1:] for x in PLUGIN]
            + fan
            + [("plugins/p/all", _sym("../../d4"))],
            spec="o/r/plugins/p",
        )
        self.assertIn("'all/", str(e))
        self.assertIn(f"'d0' more than {pf.LINK_COPIES} times", str(e))

    def test_a_deep_folder_and_a_long_chain_of_folder_links(self):
        """Copied without recursing a frame a level: a folder nested past the
        interpreter's own recursion limit, and a chain of folder links as long,
        each installs."""
        n = 1100
        # Python 3.10's `shutil.rmtree` recurses a frame a level, so the folder
        # this makes is taken away by something that does not.
        self.addCleanup(
            subprocess.run, ["rm", "-rf", "--", str(self.staging)], check=True
        )
        deep = "/".join(["d"] * n)
        chain = [(f"c{i}/n", _sym(f"../c{i + 1}")) for i in range(n)]
        self.serve(
            [(f"{deep}/f", b"deep"), (f"c{n}/end", b"end")]
            + chain
            + [("plugins/p/" + x[0],) + x[1:] for x in PLUGIN]
            + [
                ("plugins/p/deep", _sym("../../d")),
                ("plugins/p/chain", _sym("../../c0")),
            ]
        )
        root = pf.fetch(pf.resolve("o/r/plugins/p"), self.staging)
        self.assertEqual(
            (root / "deep" / "/".join(["d"] * (n - 1)) / "f").read_bytes(),
            b"deep",
        )
        self.assertEqual(
            (root / "chain" / "/".join(["n"] * n) / "end").read_bytes(),
            b"end",
        )

    def test_a_folder_linked_a_few_ways_installs(self):
        """The control: four skills sharing one folder of references."""
        entries = [("shared/ref.md", b"ref")] + [
            ("plugins/p/" + x[0],) + x[1:] for x in PLUGIN
        ]
        entries += [
            (f"plugins/p/skills/s{i}/refs", _sym("../../../../shared"))
            for i in range(4)
        ]
        self.serve(entries)
        root = pf.fetch(pf.resolve("o/r/plugins/p"), self.staging)
        for i in range(4):
            self.assertEqual(
                (root / f"skills/s{i}/refs/ref.md").read_bytes(), b"ref"
            )

    def test_a_link_in_a_zip_is_a_copy(self):
        f = self.tmp / "p.zip"
        with zipfile.ZipFile(f, "w") as zf:
            zf.writestr("p/plugin.json", "{}")
            zf.writestr("p/AGENTS.md", "agents")
            info = zipfile.ZipInfo("p/CLAUDE.md")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "AGENTS.md")
        root = pf.fetch(pf.resolve(str(f)), self.staging)
        self.assertEqual(_files(root)["CLAUDE.md"], b"agents")
        self.assertEqual(root.links, (("CLAUDE.md", "AGENTS.md"),))
        _regular_only(root)

    def test_a_zip_link_that_cannot_be_read_is_a_refusal(self):
        # A member zipfile cannot read raises RuntimeError,
        # NotImplementedError or zlib.error, and the install ended as
        # an unhandled error.
        import zlib
        from unittest import mock

        f = self.tmp / "p.zip"
        with zipfile.ZipFile(f, "w") as zf:
            zf.writestr("p/plugin.json", "{}")
            info = zipfile.ZipInfo("p/CLAUDE.md")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "AGENTS.md")
        real = zipfile.ZipFile.open
        for exc in (RuntimeError, NotImplementedError, zlib.error):

            def opener(zf, name, *a, exc=exc, **kw):
                if getattr(name, "filename", name) == "p/CLAUDE.md":
                    raise exc("cannot read it")
                return real(zf, name, *a, **kw)

            with mock.patch.object(zipfile.ZipFile, "open", opener):
                with self.assertRaises(pf.Refusal) as e:
                    pf.fetch(pf.resolve(str(f)), self.staging)
            self.assertEqual(e.exception.kind, "not-archive", exc)

    def test_a_zip_link_that_leaves_is_refused(self):
        f = self.tmp / "p.zip"
        with zipfile.ZipFile(f, "w") as zf:
            zf.writestr("plugin.json", "{}")
            info = zipfile.ZipInfo("up")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "../../secret")
        with self.assertRaises(pf.Refusal) as e:
            pf.fetch(pf.resolve(str(f)), self.staging)
        self.assertIn("'../../secret'", str(e.exception))
        self.assertIn("leaves the plugin's archive", str(e.exception))


class ALinkInAFolderIsCopied(_Stubbed):
    """The same rule on a folder on this machine: a link is resolved against
    the folder as pinned, one component at a time, so nothing outside it is
    opened to find out where a link goes."""

    def make(self, files=None) -> Path:
        d = self.tmp / "plug"
        for rel, data in (
            files or {"plugin.json": b"{}", "AGENTS.md": b"agents"}
        ).items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_bytes(data)
        return d

    def test_a_link_beside_its_target_is_a_copy_and_the_pin_holds_it(self):
        d = self.make()
        (d / "CLAUDE.md").symlink_to("AGENTS.md")
        p = pf.resolve(str(d))
        root = pf.fetch(p, self.staging)
        self.assertEqual(_files(root)["CLAUDE.md"], b"agents")
        self.assertEqual(root.links, (("CLAUDE.md", "AGENTS.md"),))
        _regular_only(root)
        # The pin is over what installs, the copy included: the target
        # changing changes it.
        (d / "AGENTS.md").write_bytes(b"other")
        self.assertNotEqual(pf.head_sha(p), p.sha)

    def test_links_to_one_file_read_it_once(self):
        from unittest import mock

        d = self.make()
        for i in range(5):
            (d / f"L{i}.md").symlink_to("AGENTS.md")
        reads = []
        real = pf._Disk.read

        def counted(tree, path, what):
            reads.append(path)
            return real(tree, path, what)

        with mock.patch.object(pf._Disk, "read", counted):
            root = pf.fetch(pf.resolve(str(d)), self.staging)
        self.assertEqual(len(reads), 2, reads)
        self.assertEqual(_files(root)["L4.md"], b"agents")

    def test_a_read_never_follows_a_folder_swapped_for_a_link(self):
        d = self.make({"plugin.json": b"{}", "docs/a.md": b"A"})
        away = self.tmp / "away"
        away.mkdir()
        (away / "a.md").write_bytes(b"secret")
        tree = pf._Disk(d.resolve(), "folder")
        self.assertEqual(tree.read("docs/a.md", "x"), b"A")
        (d / "docs" / "a.md").unlink()
        (d / "docs").rmdir()
        (d / "docs").symlink_to(away)
        with self.assertRaises(pf.Refusal) as e:
            tree.read("docs/a.md", "x")
        self.assertEqual(e.exception.kind, "unreadable")

    def test_a_folder_link_is_copied(self):
        d = self.make({"plugin.json": b"{}", "shared/a.md": b"A"})
        (d / "docs").symlink_to("shared")
        root = pf.fetch(pf.resolve(str(d)), self.staging)
        self.assertEqual(_files(root)["docs/a.md"], b"A")
        _regular_only(root)

    def test_a_link_out_of_the_folder_is_refused_and_not_read(self):
        secret = self.tmp / "secret"
        secret.write_bytes(b"do not copy me")
        d = self.make()
        (d / "out").symlink_to("../secret")
        with self.assertRaises(pf.Refusal) as e:
            pf.resolve(str(d))
        self.assertIn("'out'", str(e.exception))
        self.assertIn("'../secret'", str(e.exception))
        self.assertIn("leaves the plugin's folder", str(e.exception))

    def test_a_link_through_a_folder_link_that_leaves_is_refused(self):
        outside = self.tmp / "elsewhere"
        outside.mkdir()
        (outside / "f").write_bytes(b"outside")
        d = self.make()
        (d / "inner").symlink_to(outside)
        (d / "x").symlink_to("inner/f")
        with self.assertRaises(pf.Refusal) as e:
            pf.resolve(str(d))
        self.assertIn("leaves", str(e.exception))

    def test_a_link_into_dot_git_names_nothing(self):
        """`.git` is not part of what is pinned, here as in the walk."""
        d = self.make()
        (d / ".git").mkdir()
        (d / ".git/config").write_text("[remote] url = https://x:tok@h/")
        (d / "cfg").symlink_to(".git/config")
        with self.assertRaises(pf.Refusal) as e:
            pf.resolve(str(d))
        self.assertIn("names nothing", str(e.exception))

    def test_a_folder_link_in_a_marketplace_subdir(self):
        """The source is the folder as pinned, not the plugin's subdir."""
        d = self.make(
            {
                "LICENSE": b"MIT",
                "plugins/p/plugin.json": b"{}",
            }
        )
        (d / "plugins/p/LICENSE").symlink_to("../../LICENSE")
        p = pf.pin(pf.Pinned("folder", str(d), "", "", subdir="plugins/p"))
        root = pf.fetch(p, self.staging)
        self.assertEqual(_files(root)["LICENSE"], b"MIT")


def _git(*args, cwd=None, env=None):
    base = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(cwd or "/nonexistent"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.org",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.org",
    }
    base.update(env or {})
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=base,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class GitHost:
    """A git host on https at a name no resolver knows, `git.test`."""

    NAME = "git.test"

    def __init__(self, root: Path, cert: Path, key: Path):
        import functools
        import ssl
        from http.server import SimpleHTTPRequestHandler

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

        self.root = root
        handler = functools.partial(Quiet, directory=str(root))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
        self.srv.socket = ctx.wrap_socket(self.srv.socket, server_side=True)
        threading.Thread(
            target=self.srv.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        ).start()

    def url(self, repo: str) -> str:
        return f"https://{self.NAME}:{self.srv.server_address[1]}/{repo}"

    def publish(self, bare: Path) -> None:
        """What a push to a dumb http host needs before a reader sees it."""
        _git("update-server-info", cwd=bare)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@unittest.skipUnless(
    shutil.which("git") and shutil.which("openssl"), "needs git and openssl"
)
class AGitClone(_Stubbed):
    @classmethod
    def setUpClass(cls):
        cls._certs = tempfile.TemporaryDirectory()
        d = Path(cls._certs.name)
        cls.cert, cls.key = d / "cert.pem", d / "key.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(cls.key),
                "-out",
                str(cls.cert),
                "-days",
                "1",
                "-subj",
                f"/CN={GitHost.NAME}",
                "-addext",
                f"subjectAltName=DNS:{GitHost.NAME}",
            ],
            check=True,
            capture_output=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls._certs.cleanup()

    def setUp(self):
        super().setUp()
        srv = self.tmp / "srv"
        srv.mkdir()
        self.host = GitHost(srv, self.cert, self.key)
        self.addCleanup(self.host.close)
        work = self.tmp / "work"
        work.mkdir()
        _git("init", "-q", "-b", "main", cwd=work)
        (work / "plugin.json").write_text('{"name": "g"}')
        (work / "bin").mkdir()
        (work / "bin/tool").write_text("#!/bin/sh\n")
        (work / "bin/tool").chmod(0o755)
        (work / "README.md").write_text("one")
        _git("add", "-A", cwd=work)
        _git("commit", "-q", "-m", "one", cwd=work)
        _git("tag", "v1", cwd=work)
        self.sha_v1 = _git("rev-parse", "HEAD", cwd=work)
        (work / "README.md").write_text("two")
        _git("commit", "-q", "-am", "two", cwd=work)
        self.sha_head = _git("rev-parse", "HEAD", cwd=work)
        self.work = work
        self.bare = srv / "bare.git"
        _git("clone", "-q", "--bare", str(work), str(self.bare), cwd=self.tmp)
        self.host.publish(self.bare)
        self.url = self.host.url("bare.git")
        # git.test is this machine to the test and a public address to
        # the module, through the one seam that answers both questions.
        self.resolved: list[tuple[str, int]] = []
        for name in ("_resolve_public", "_git_config", "_git_env"):
            self.addCleanup(setattr, pf, name, getattr(pf, name))

        def resolve(host, port):
            self.resolved.append((host, port))
            if host != GitHost.NAME:
                raise ValueError(f"{host} is not the test's host")
            return ["127.0.0.1"]

        pf._resolve_public = resolve
        config = pf._git_config
        cert = str(self.cert)
        pf._git_config = lambda: config() + ["-c", f"http.sslCAInfo={cert}"]

    def push(self, message: str) -> str:
        (self.work / "README.md").write_text(message)
        _git("commit", "-q", "-am", message, cwd=self.work)
        _git("push", "-q", str(self.bare), "main", cwd=self.work)
        self.host.publish(self.bare)
        return _git("rev-parse", "HEAD", cwd=self.work)

    def test_the_default_branch_resolves_to_its_sha(self):
        p = pf.resolve(self.url)
        self.assertEqual((p.kind, p.url, p.ref), ("git", self.url, ""))
        self.assertEqual(p.sha, self.sha_head)

    def test_a_tag_resolves_and_the_files_are_that_commits(self):
        p = pf.resolve(self.url + "#v1")
        self.assertEqual(p.sha, self.sha_v1)
        root = pf.fetch(p, self.staging)
        files = _files(root)
        self.assertEqual(files["README.md"], b"one")
        self.assertNotIn(".git", {k.split("/")[0] for k in files})
        self.assertTrue(_exec(root / "bin/tool"))

    def test_an_explicit_sha_is_checked_out(self):
        p = pf.resolve(f"{self.url}#{self.sha_v1}")
        self.assertTrue(p.explicit)
        root = pf.fetch(p, self.staging)
        self.assertEqual(_files(root)["README.md"], b"one")

    def test_the_host_is_resolved_once_and_that_answer_is_used(self):
        """Checked and then resolved again by git is a check a DNS answer can
        change between; one lookup, handed to git, is not."""
        p = pf.resolve(f"{self.url}#{self.sha_v1}")
        pf.fetch(p, self.staging)
        port = int(self.url.split(":")[2].split("/")[0])
        self.assertEqual(self.resolved, [(GitHost.NAME, port)])

    def test_a_host_that_fails_the_check_is_not_cloned(self):
        p = pf.resolve(f"{self.url}#{self.sha_v1}")

        def refuse(host, port):
            raise ValueError(f"{host} resolves to 10.0.0.1, a private address")

        pf._resolve_public = refuse
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("private", str(e.exception))
        self.assertFalse(self.staging.exists())

    def test_the_callers_hop_can_refuse(self):
        p = pf.resolve(f"{self.url}#{self.sha_v1}")
        with self.assertRaises(ValueError):
            pf.fetch(p, self.staging, on_hop=lambda url: False)
        self.assertFalse(self.staging.exists())

    def test_only_https_is_cloned(self):
        for scheme_url in (
            f"file://{self.bare}",
            "git://git.test/bare.git",
            "ssh://git.test/bare.git",
            "http://git.test/bare.git",
        ):
            with self.subTest(scheme_url):
                with self.assertRaises(ValueError) as e:
                    pf.resolve(f"{scheme_url}#{self.sha_v1}")
                self.assertIn("https", str(e.exception))
                p = pf.Pinned("git", scheme_url, "", self.sha_v1)
                with self.assertRaises(ValueError) as e:
                    pf.fetch(p, self.staging)
                self.assertIn("https", str(e.exception))
                self.assertFalse(self.staging.exists())

    def test_an_old_git_is_refused_by_name(self):
        """`http.curloptResolve` is 2.37's; older, the pin cannot be given, so
        a git source is refused rather than cloned unpinned."""
        self.addCleanup(setattr, pf, "_git_version", pf._git_version)
        pf._git_version = lambda: (2, 36)
        p = pf.resolve(f"{self.url}#{self.sha_v1}")
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("2.37", str(e.exception))

    def test_a_sha_on_no_branch_or_tag_is_refused(self):
        lone = _git(
            "commit-tree",
            "-m",
            "lone",
            f"{self.sha_v1}^{{tree}}",
            cwd=self.work,
        )
        _git(
            "push",
            "-q",
            str(self.bare),
            f"{lone}:refs/heads/tmp",
            cwd=self.work,
        )
        _git("update-ref", "-d", "refs/heads/tmp", cwd=self.bare)
        self.host.publish(self.bare)
        p = pf.resolve(f"{self.url}#{lone}")
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("branches or tags", str(e.exception))

    def test_the_clone_works_beside_staging_and_not_in_the_temp_dir(self):
        p = pf.resolve(f"{self.url}#{self.sha_v1}")
        self.addCleanup(setattr, tempfile, "tempdir", tempfile.tempdir)
        tempfile.tempdir = str(self.tmp / "no-such-dir")
        root = pf.fetch(p, self.staging)
        self.assertIn("plugin.json", _files(root))

    def test_head_is_the_servers_head(self):
        p = pf.Pinned("git", self.url, "HEAD", "")
        self.assertEqual(pf.head_sha(p), self.sha_head)

    def test_head_sha_follows_the_branch(self):
        p = pf.resolve(self.url + "#main")
        new = self.push("three")
        self.assertEqual(pf.head_sha(p), new)
        self.assertNotEqual(new, p.sha)

    def test_the_persons_git_config_steers_nothing(self):
        """An `insteadOf` in the user's own config would point the clone at
        another repository; the clone reads no config of theirs."""
        decoy = self.tmp / "decoy"
        decoy.mkdir()
        _git("init", "-q", "-b", "main", cwd=decoy)
        (decoy / "plugin.json").write_text('{"name": "decoy"}')
        _git("add", "-A", cwd=decoy)
        _git("commit", "-q", "-m", "d", cwd=decoy)
        dbare = self.host.root / "decoy.git"
        _git("clone", "-q", "--bare", str(decoy), str(dbare), cwd=self.tmp)
        self.host.publish(dbare)
        cfg = self.tmp / "gitconfig"
        cfg.write_text(
            f'[url "{self.host.url("decoy.git")}"]\n\tinsteadOf = {self.url}\n'
        )
        self.addCleanup(
            _put_env, "GIT_CONFIG_GLOBAL", os.environ.get("GIT_CONFIG_GLOBAL")
        )
        os.environ["GIT_CONFIG_GLOBAL"] = str(cfg)
        root = pf.fetch(pf.resolve(self.url + "#main"), self.staging)
        self.assertEqual(_files(root)["plugin.json"], b'{"name": "g"}')

    def _template(self) -> tuple[Path, Path]:
        tpl = self.tmp / "tpl"
        (tpl / "hooks").mkdir(parents=True)
        marker = self.tmp / "hook-ran"
        hook = tpl / "hooks/post-checkout"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        # The control: the template's hook does run under a plain
        # clone, so its absence below is the module's doing.
        _git(
            "clone",
            "-q",
            str(self.bare),
            str(self.tmp / "ctl"),
            env={"GIT_TEMPLATE_DIR": str(tpl)},
            cwd=self.tmp,
        )
        self.assertTrue(marker.exists())
        marker.unlink()
        return tpl, marker

    def test_no_template_of_the_persons_reaches_the_clone(self):
        tpl, marker = self._template()
        self.addCleanup(
            _put_env, "GIT_TEMPLATE_DIR", os.environ.get("GIT_TEMPLATE_DIR")
        )
        os.environ["GIT_TEMPLATE_DIR"] = str(tpl)
        pf.fetch(pf.resolve(self.url + "#main"), self.staging)
        self.assertFalse(marker.exists())

    def test_no_hook_runs_even_when_the_clone_holds_one(self):
        """The environment keeps the user's templates out; the `core.hooksPath`
        flag is what holds when a hook is there anyway."""
        tpl, marker = self._template()
        env = pf._git_env
        pf._git_env = lambda home: {**env(home), "GIT_TEMPLATE_DIR": str(tpl)}
        pf.fetch(pf.resolve(self.url + "#main"), self.staging)
        self.assertFalse(marker.exists())

    def test_a_ref_outside_branches_and_tags_is_not_read(self):
        """`ls-remote` answers whatever ref is named, a pull request's among
        them; only a branch or a tag is read off its answer."""
        _git("update-ref", "refs/pull/1/head", self.sha_v1, cwd=self.bare)
        self.host.publish(self.bare)
        for ref, said in (
            # Refused unasked, as typed or from a pin made
            # elsewhere.
            ("refs/pull/1/head", "by its own name"),
            # Asked, and not read off the answer.
            ("pull/1/head", "no branch or tag"),
        ):
            with self.subTest(ref):
                with self.assertRaises(ValueError) as e:
                    pf.head_sha(pf.Pinned("git", self.url, ref, ""))
                self.assertIn(said, str(e.exception))

    def test_the_host_is_spelled_the_one_way_curl_looks_it_up(self):
        """Case and one trailing dot are no part of a host's name to curl."""
        port = self.host.srv.server_address[1]
        typed = f"https://GIT.Test.:{port}/bare.git"
        url, flags = pf._git_pin(typed)
        self.assertEqual(url, self.url)
        self.assertEqual(
            flags,
            ["-c", f"http.curloptResolve={GitHost.NAME}:{port}:127.0.0.1"],
        )
        p = pf.resolve(typed + "#main")
        self.assertEqual(p.url, self.url)
        loose = pf.Pinned("git", typed, "main", self.sha_head)
        root = pf.fetch(loose, self.staging)
        self.assertIn("plugin.json", _files(root))
        self.assertEqual({h for h, _ in self.resolved}, {GitHost.NAME})

    def test_a_proxy_in_gits_environment_carries_nothing(self):
        """An empty `http.proxy` is git's "no proxy at all", ahead of every
        proxy variable git or curl reads; through a proxy the connection goes
        where the proxy takes it, and the pinned address is moot."""
        import socket

        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead = f"http://127.0.0.1:{s.getsockname()[1]}"
        s.close()
        names = ("http_proxy", "https_proxy", "HTTPS_PROXY", "ALL_PROXY")
        env = pf._git_env
        pf._git_env = lambda home: {**env(home), **dict.fromkeys(names, dead)}
        root = pf.fetch(pf.resolve(self.url + "#main"), self.staging)
        self.assertIn("plugin.json", _files(root))

    def test_a_committed_link_is_refused(self):
        (self.work / "out").symlink_to("/etc/passwd")
        _git("add", "-A", cwd=self.work)
        _git("commit", "-q", "-m", "link", cwd=self.work)
        _git("push", "-q", str(self.bare), "main", cwd=self.work)
        self.host.publish(self.bare)
        with self.assertRaises(ValueError) as e:
            pf.fetch(pf.resolve(self.url + "#main"), self.staging)
        self.assertIn("out", str(e.exception))

    def test_a_committed_link_to_a_file_beside_it_is_a_copy(self):
        """Supabase's shape, cloned: git checks the link out as a link, and the
        plugin gets the file it names."""
        (self.work / "AGENTS.md").write_text("agents")
        (self.work / "CLAUDE.md").symlink_to("AGENTS.md")
        _git("add", "-A", cwd=self.work)
        _git("commit", "-q", "-m", "link", cwd=self.work)
        _git("push", "-q", str(self.bare), "main", cwd=self.work)
        self.host.publish(self.bare)
        root = pf.fetch(pf.resolve(self.url + "#main"), self.staging)
        self.assertEqual(_files(root)["CLAUDE.md"], b"agents")
        self.assertEqual(root.links, (("CLAUDE.md", "AGENTS.md"),))
        _regular_only(root)


class TheRealHostCheck(unittest.TestCase):
    """The seam the git tests replace, held to its refusals."""

    def test_this_machine_and_the_lan_are_refused(self):
        for host in ("localhost", "127.0.0.1", "10.0.0.1", "169.254.169.254"):
            with self.subTest(host):
                with self.assertRaises(ValueError):
                    pf._resolve_public(host, 443)

    def test_a_public_address_is_its_own_answer(self):
        self.assertEqual(pf._resolve_public("8.8.8.8", 443), ["8.8.8.8"])


class WhatGitIsHanded(unittest.TestCase):
    """The environment, the flags and the host a git run gets, asked of the
    module with no git run and nothing resolved."""

    def setUp(self):
        self.addCleanup(setattr, pf, "_resolve_public", pf._resolve_public)

        def resolve(host, port):
            raise AssertionError(f"{host} was resolved")

        pf._resolve_public = resolve

    def test_no_proxy_of_the_persons_reaches_git(self):
        names = (
            "http_proxy",
            "https_proxy",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "all_proxy",
        )
        for n in names:
            self.addCleanup(_put_env, n, os.environ.get(n))
            os.environ[n] = "http://127.0.0.1:1"
        env = pf._git_env("/nowhere")
        self.assertEqual([n for n in names if n in env], [])
        flags = pf._git_config()
        given = [flags[i + 1] for i, f in enumerate(flags) if f == "-c"]
        self.assertIn("http.proxy=", given)

    def test_a_host_that_is_not_plain_ascii_is_refused_unresolved(self):
        """Python's IDNA is 2003's and curl's libidn2 is 2008's: the two spell
        some names differently (ß is one), so a name not given in ASCII is
        refused rather than pinned under a spelling curl may not look up."""
        for url, said in (
            ("https://gít.example/x.git", "ASCII"),
            ("https://\uff47it.example/x.git", "ASCII"),
            ("https://stra\u00dfe.example/x.git", "ASCII"),
            ("https://git%2eexample/x.git", "pinned to"),
            ("https://git.example../x.git", "pinned to"),
            ("https://-git.example/x.git", "pinned to"),
            ("https://git.example:99999/x.git", "port"),
            # The entry would be for 443 and the URL for 0.
            ("https://git.example:0/x.git", "port"),
            # Numbers curl reads as an address and writes out again
            # as a dotted quad, so an entry under the typed name is
            # never read.
            ("https://0x08080808/x.git", "dotted quad"),
            ("https://134744072/x.git", "dotted quad"),
            ("https://010.8.8.8/x.git", "dotted quad"),
            ("https://8.8.8/x.git", "dotted quad"),
            ("https://git.example.0x1/x.git", "dotted quad"),
            ("https://git.123/x.git", "dotted quad"),
        ):
            with self.subTest(url):
                with self.assertRaises(ValueError) as e:
                    pf.resolve(url)
                self.assertIn(said, str(e.exception))
                with self.assertRaises(ValueError):
                    pf._git_pin(url)

    def test_a_host_is_respelled_and_nothing_else_is(self):
        for typed, spelled in (
            ("https://GIT.Example./a/b.git", "https://git.example/a/b.git"),
            (
                "https://git.example:8443/x.git",
                "https://git.example:8443/x.git",
            ),
            ("https://8.8.8.8./x.git", "https://8.8.8.8/x.git"),
            ("https://[2001:DB8::1]/x.git", "https://[2001:db8::1]/x.git"),
            ("https://xn--strae-oqa.example/x.git", None),
        ):
            with self.subTest(typed):
                self.assertEqual(pf._git_url(typed), spelled or typed)


def _put_env(name: str, value: str | None) -> None:
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


class HeadSha(_Stubbed):
    def test_a_github_ref_that_moved_is_seen(self):
        p = pf.resolve("o/r@main")
        self.gh.heads[("o/r", "main")] = SHA_OLD
        self.assertEqual(pf.head_sha(p), SHA_OLD)

    def test_an_explicit_pin_asks_nothing(self):
        p = pf.resolve("o/r@" + SHA_OLD)
        self.gh.seen.clear()
        self.assertEqual(pf.head_sha(p), SHA_OLD)
        self.assertEqual(self.gh.seen, [])


class AnArchiveAtAnAddress(_Stubbed):
    def setUp(self):
        super().setUp()
        self.data = tarball(
            [("plugin.json", b"{}"), ("bin/tool", b"t", 0o755)]
        )
        self.gh.files["/files/p.tar.gz"] = self.data
        self.url = f"{self.gh.base}/files/p.tar.gz"
        self.sha = hashlib.sha256(self.data).hexdigest()

    def test_it_lands_and_its_hop_was_asked(self):
        p = pf.pin(pf.Pinned("archive", self.url, "", self.sha))
        root = pf.fetch(p, self.staging)
        self.assertEqual(sorted(_files(root)), ["bin/tool", "plugin.json"])
        self.assertEqual(self.hops, [self.url])

    def test_another_sha256_is_refused_and_nothing_is_written(self):
        p = pf.Pinned("archive", self.url, "", "e" * 64)
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("sha256", str(e.exception))
        self.assertFalse(self.staging.exists())


class ABomb(_Stubbed):
    """What an archive costs is counted on the decompressed stream, not on what
    its members declare: a GNU long-name header is read whole by tarfile and
    yielded as no member at all."""

    def _bomb(self) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(
            fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT
        ) as tf:
            info = tarfile.TarInfo("a" * 2_000_000)
            tf.addfile(info, io.BytesIO(b""))
        return buf.getvalue()

    def test_a_small_gzip_that_expands_past_the_cap_is_refused(self):
        bomb = self._bomb()
        self.assertLess(len(bomb), 50_000)
        f = self.tmp / "bomb.tar.gz"
        f.write_bytes(bomb)
        p = pf.resolve(str(f))
        for name, value in (("MAX_UNPACKED", 100_000), ("MAX_ENTRIES", 10)):
            self.addCleanup(setattr, pf, name, getattr(pf, name))
            setattr(pf, name, value)
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("decompresses to more than", str(e.exception))
        self.assertFalse(self.staging.exists())

    def test_a_link_is_refused_as_it_is_read(self):
        buf = io.BytesIO()
        with tarfile.open(
            fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT
        ) as tf:
            link = tarfile.TarInfo("evil")
            link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tf.addfile(link)
            tf.addfile(tarfile.TarInfo("a" * 2_000_000), io.BytesIO(b""))
        f = self.tmp / "p.tar.gz"
        f.write_bytes(buf.getvalue())
        p = pf.resolve(str(f))
        for name, value in (("MAX_UNPACKED", 100_000), ("MAX_ENTRIES", 10)):
            self.addCleanup(setattr, pf, name, getattr(pf, name))
            setattr(pf, name, value)
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("evil", str(e.exception))
        self.assertIn("symbolic link", str(e.exception))

    def test_a_zip_member_is_held_to_its_declared_size(self):
        f = self.tmp / "p.zip"
        with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("plugin.json", "{}")
            zf.writestr("big", b"x" * 300_000)
        p = pf.resolve(str(f))
        self.addCleanup(setattr, pf, "MAX_UNPACKED", pf.MAX_UNPACKED)
        pf.MAX_UNPACKED = 100_000
        with self.assertRaises(ValueError) as e:
            pf.fetch(p, self.staging)
        self.assertIn("100,000", str(e.exception))

    def test_a_member_of_no_known_kind_is_refused(self):
        self.serve(PLUGIN + [("odd", Link(b"Z"))])
        with self.assertRaises(ValueError) as e:
            pf.fetch(pf.resolve("o/r"), self.staging)
        self.assertIn("odd", str(e.exception))


class EveryRefusalHasAKind(_Stubbed):
    def kind(self, call):
        with self.assertRaises(pf.Refusal) as e:
            call()
        return e.exception.kind

    def archive(self, entries, name="p.tar.gz"):
        f = self.tmp / name
        f.write_bytes(tarball(entries))
        return f

    def test_the_unpack_budget(self):
        f = self.archive([("plugin.json", b"{}"), ("big", b"x" * 5000)])
        p = pf.resolve(str(f))
        self.addCleanup(setattr, pf, "MAX_UNPACKED", pf.MAX_UNPACKED)
        pf.MAX_UNPACKED = 1000
        self.assertEqual(
            self.kind(lambda: pf.fetch(p, self.staging)), "too-large"
        )

    def test_the_entry_count(self):
        f = self.archive([(f"f{i}", b"x") for i in range(6)])
        p = pf.resolve(str(f))
        self.addCleanup(setattr, pf, "MAX_ENTRIES", pf.MAX_ENTRIES)
        pf.MAX_ENTRIES = 3
        self.assertEqual(
            self.kind(lambda: pf.fetch(p, self.staging)), "too-many-files"
        )

    def test_a_download_over_its_cap(self):
        from yvsai.core import fetching

        def big(url, **kw):
            raise fetching.TooLarge(f"{url}: larger than 5 bytes")

        self.addCleanup(setattr, fetching, "download", fetching.download)
        fetching.download = big
        self.assertEqual(
            self.kind(
                lambda: pf._download(
                    "https://x.example/a", github=False, cap=5
                )
            ),
            "too-large",
        )

    def test_an_api_answer_over_its_cap_is_githubs_not_the_archives(self):
        # The same download door caps GitHub's answers at MAX_ANSWER;
        # one over it is not a plugin too large to install (the
        # advisor's review of the kinds).
        self.addCleanup(setattr, pf, "MAX_ANSWER", pf.MAX_ANSWER)
        pf.MAX_ANSWER = 4
        with self.assertRaises(pf.Refusal) as e:
            pf.resolve("o/r")
        self.assertEqual(e.exception.kind, "github-answer")
        self.assertNotIn("archive", str(e.exception))

    def test_a_file_that_is_no_archive(self):
        f = self.tmp / "p.tar.gz"
        f.write_bytes(b"this is not an archive at all")
        p = pf.resolve(str(f))
        self.assertEqual(
            self.kind(lambda: pf.fetch(p, self.staging)), "not-archive"
        )

    def test_a_pin_that_names_no_commit(self):
        unpinned = pf.Pinned(kind="github", url="o/r", ref="", sha="")
        self.assertEqual(
            self.kind(lambda: pf.fetch(unpinned, self.staging)), "not-pinned"
        )
        bad = pf.Pinned(kind="github", url="o/r;x", ref="", sha="a" * 40)
        self.assertEqual(
            self.kind(lambda: pf.fetch(bad, self.staging)), "bad-pin"
        )

    def test_a_spec_nothing_can_read_is_the_source(self):
        self.assertEqual(
            self.kind(lambda: pf.resolve("not a source!")), "source"
        )

    def test_no_bare_refusal_is_left_in_the_module(self):
        # Every `raise` of a sentence in fetch.py carries its kind; a
        # ValueError raised bare is the doctor's "source" again.
        src = Path(pf.__file__).read_text()
        self.assertNotIn("raise ValueError(", src)
        kinds = set(re.findall(r'kind="([a-z-]+)"', src)) | set(
            re.findall(r'Refusal\([^)]*?,\s*"([a-z-]+)"\)', src, re.S)
        )
        from yvsai.core.doctor.extensions import INSTALL_SAID

        for k in kinds:
            with self.subTest(kind=k):
                self.assertIn(k, INSTALL_SAID)


if __name__ == "__main__":
    unittest.main()


class TheModelIsToldWhyAnInstallFailed(unittest.TestCase):
    """Every refusal the install path raises carries one now, with a sentence
    of this program's."""

    def test_a_marketplace_not_added_is_said(self):
        from yvsai.store.plugins import install

        with self.assertRaises(ValueError) as e:
            install.prepare("rea@rea", who="model")
        said = install.told(e.exception, "rea@rea")
        self.assertNotIn("not repeated here", said)
        self.assertIn("no marketplace of that name", said)
        self.assertIn("/plugin marketplace add", said)

    def test_no_refusal_in_the_install_path_is_left_without_a_kind(self):
        import inspect

        from yvsai.core.doctor import extensions
        from yvsai.store.plugins import install, market

        for mod in (install, market):
            src = inspect.getsource(mod)
            if mod is market:
                # The entry readers' own ValueErrors become an
                # entry's `why`; only the door that raises one
                # again counts.
                src = inspect.getsource(market.entry_pinned)
            self.assertNotIn("raise ValueError(", src, mod.__name__)
        for kind in re.findall(
            r'(?:Failed|Refusal)\([^)]*?,\s*"([a-z-]+)"\)',
            inspect.getsource(install),
        ):
            self.assertIn(kind, extensions.INSTALL_SAID, kind)


class APluginHasNoCaps(_Stubbed):
    """A plugin installs at any size and any count of files; skill_install
    keeps its own numbers for a skill."""

    def test_the_plugin_numbers_are_none(self):
        self.assertIsNone(pf.MAX_UNPACKED)
        self.assertIsNone(pf.MAX_ENTRIES)
        self.assertIsNone(pf.MAX_DOWNLOAD)

    def test_an_archive_past_skill_installs_numbers_installs(self):
        f = self.tmp / "big.tar.gz"
        f.write_bytes(
            tarball(
                [("plugin.json", b"{}")]
                + [(f"f{i}", b"x" * 400) for i in range(8)]
            )
        )
        p = pf.resolve(str(f))
        for name, value in (("MAX_UNPACKED", 100), ("MAX_ENTRIES", 3)):
            self.addCleanup(setattr, si, name, getattr(si, name))
            setattr(si, name, value)
        out = pf.fetch(p, self.staging)
        self.assertEqual(len(list(Path(out).glob("f*"))), 8)
