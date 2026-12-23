"""A model from a Hugging Face link: read, chosen, verified, found."""

from __future__ import annotations

import hashlib
import http.server
import io
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import sandbox_home
from yvsai import paths
from yvsai.backend import hub as H
from yvsai.backend import models as M
from yvsai.commands import model as model_cmd

GB = 1024**3
SHA = "23749fefcc72300e3a2ad315e1317431b06b590a"


def lfs(path, size, oid=None):
    return {
        "type": "file",
        "path": path,
        "size": size,
        "lfs": {"oid": oid or hashlib.sha256(path.encode()).hexdigest()},
    }


def repo_answers(repo, files, gated=False, extra_siblings=0):
    siblings = [{"rfilename": f["path"]} for f in files]
    siblings += [{"rfilename": f"x{i}.gguf"} for i in range(extra_siblings)]
    return {
        f"{H.API}/{repo}": {
            "id": repo,
            "sha": SHA,
            "gated": gated,
            "siblings": siblings,
        },
        f"{H.API}/{repo}/tree/{SHA}?recursive=true": files,
    }


def getter(answers):
    def get(url, token=None):
        if url not in answers:
            raise AssertionError(f"unexpected {url}")
        return answers[url]

    return get


class ReadingALink(unittest.TestCase):
    def test_every_form_a_person_pastes(self):
        for text, repo, path, quant in (
            (
                "https://huggingface.co/Qwen/Qwen3-8B-GGUF",
                "Qwen/Qwen3-8B-GGUF",
                "",
                "",
            ),
            (
                "huggingface.co/Qwen/Qwen3-8B-GGUF/",
                "Qwen/Qwen3-8B-GGUF",
                "",
                "",
            ),
            ("https://hf.co/Qwen/Qwen3-8B-GGUF", "Qwen/Qwen3-8B-GGUF", "", ""),
            ("Qwen/Qwen3-8B-GGUF", "Qwen/Qwen3-8B-GGUF", "", ""),
            ("Qwen/Qwen3-8B-GGUF:Q4_K_M", "Qwen/Qwen3-8B-GGUF", "", "Q4_K_M"),
            (
                "hf.co/unsloth/Qwen3-8B-GGUF:q8_0",
                "unsloth/Qwen3-8B-GGUF",
                "",
                "Q8_0",
            ),
            (
                "https://huggingface.co/Qwen/Qwen3-8B-GGUF/blob/main/Qwen3-8B-Q4_K_M.gguf",
                "Qwen/Qwen3-8B-GGUF",
                "Qwen3-8B-Q4_K_M.gguf",
                "",
            ),
            (
                "https://huggingface.co/b/R-GGUF/resolve/main/Q8_0/R-Q8_0-00001-of-00002.gguf?download=true",
                "b/R-GGUF",
                "Q8_0/R-Q8_0-00001-of-00002.gguf",
                "",
            ),
            (
                "https://huggingface.co/Qwen/Qwen3-8B-GGUF/tree/main",
                "Qwen/Qwen3-8B-GGUF",
                "",
                "",
            ),
        ):
            ref = H.parse(text)
            self.assertEqual(
                (ref.repo, ref.path, ref.quant), (repo, path, quant), text
            )

    def test_what_is_not_a_model_link_is_refused_by_what_it_is(self):
        for text, said in (
            ("http://huggingface.co/Qwen/Qwen3-8B-GGUF", "https"),
            ("https://example.com/Qwen/Qwen3-8B-GGUF", "Hugging Face"),
            ("https://huggingface.co.evil.com/a/b", "Hugging Face"),
            ("https://huggingface.co/datasets/a/b", "dataset"),
            ("https://huggingface.co/spaces/a/b", "space"),
            ("https://huggingface.co/Qwen", "owner/repo"),
            ("", "owner/repo"),
            ("Qwen/../etc", "owner/repo"),
        ):
            with self.assertRaises(H.LinkError, msg=text) as e:
                H.parse(text)
            self.assertIn(said, str(e.exception), text)


class TheListing(unittest.TestCase):
    def test_choices_are_the_ggufs_discover_would_show(self):
        files = [
            lfs("Qwen3-8B-Q4_K_M.gguf", 5 * GB),
            lfs("Qwen3-8B-Q8_0.gguf", 9 * GB),
            lfs("mmproj-F16.gguf", 1 * GB),
            lfs("tiny-vocab.gguf", 10 * 1024 * 1024),
            {"type": "file", "path": "README.md", "size": 100},
        ]
        got = H.listing(
            H.parse("Qwen/Qwen3-8B-GGUF"),
            get=getter(repo_answers("Qwen/Qwen3-8B-GGUF", files)),
        )
        self.assertEqual(got.sha, SHA)
        self.assertEqual(
            [c.name for c in got.choices], ["Qwen3-8B-Q4_K_M", "Qwen3-8B-Q8_0"]
        )
        for c in got.choices:
            for f in c.files:
                self.assertTrue(M.is_chat_gguf(Path(f.path).name, f.size))

    def test_split_parts_are_one_choice_and_need_every_part(self):
        d = "R-Q8_0"
        files = [
            lfs(f"{d}/R-Q8_0-00001-of-00002.gguf", 40 * GB),
            lfs(f"{d}/R-Q8_0-00002-of-00002.gguf", 35 * GB),
            lfs("R-Q5_K_M-00001-of-00002.gguf", 30 * GB),
        ]
        got = H.listing(
            H.parse("b/R-GGUF"), get=getter(repo_answers("b/R-GGUF", files))
        )
        self.assertEqual([c.name for c in got.choices], ["R-Q8_0"])
        self.assertEqual(len(got.choices[0].files), 2)
        self.assertEqual(got.choices[0].size, 75 * GB)
        self.assertIn("R-Q5_K_M", " ".join(got.left_out))

    def test_a_file_with_no_sha256_is_left_out_and_said(self):
        files = [
            lfs("A-Q4_K_M.gguf", 5 * GB),
            {"type": "file", "path": "B-Q8_0.gguf", "size": 9 * GB},
        ]
        got = H.listing(
            H.parse("a/A-GGUF"), get=getter(repo_answers("a/A-GGUF", files))
        )
        self.assertEqual([c.name for c in got.choices], ["A-Q4_K_M"])
        self.assertIn("B-Q8_0", " ".join(got.left_out))

    def test_a_link_to_one_file_or_one_quant_offers_only_it(self):
        files = [lfs("Q-Q4_K_M.gguf", 5 * GB), lfs("Q-Q8_0.gguf", 9 * GB)]
        get = getter(repo_answers("q/Q-GGUF", files))
        got = H.listing(
            H.parse("https://huggingface.co/q/Q-GGUF/blob/main/Q-Q8_0.gguf"),
            get=get,
        )
        self.assertEqual([c.name for c in got.choices], ["Q-Q8_0"])
        got = H.listing(H.parse("q/Q-GGUF:Q4_K_M"), get=get)
        self.assertEqual([c.name for c in got.choices], ["Q-Q4_K_M"])
        with self.assertRaises(H.LinkError):
            H.listing(H.parse("q/Q-GGUF:IQ2_XS"), get=get)

    def test_a_repo_of_original_weights_says_so(self):
        files = [lfs("model-00001-of-00004.safetensors", 4 * GB)]
        with self.assertRaises(H.LinkError) as e:
            H.listing(
                H.parse("Qwen/Qwen3-8B"),
                get=getter(repo_answers("Qwen/Qwen3-8B", files)),
            )
        self.assertIn("GGUF", str(e.exception))
        self.assertIn("Qwen3-8B", str(e.exception))

    def test_a_listing_shorter_than_the_repo_is_refused(self):
        files = [lfs("A-Q4_K_M.gguf", 5 * GB)]
        with self.assertRaises(H.HubError) as e:
            H.listing(
                H.parse("a/A-GGUF"),
                get=getter(repo_answers("a/A-GGUF", files, extra_siblings=1)),
            )
        self.assertIn("incomplete", str(e.exception))

    def test_gated_is_read(self):
        files = [lfs("A-Q4_K_M.gguf", 5 * GB)]
        got = H.listing(
            H.parse("a/A-GGUF"),
            get=getter(repo_answers("a/A-GGUF", files, gated="manual")),
        )
        self.assertTrue(got.gated)


class Fitting(unittest.TestCase):
    def test_what_fits_is_said_against_the_gpu_and_the_memory(self):
        self.assertEqual(
            H.fit(3 * GB, vram=4 * GB, ram=16 * GB), "fits the GPU"
        )
        self.assertEqual(
            H.fit(9 * GB, vram=4 * GB, ram=16 * GB),
            "fits in memory, about 40% on the GPU",
        )
        self.assertEqual(H.fit(9 * GB, vram=0, ram=16 * GB), "fits in memory")
        self.assertEqual(
            H.fit(40 * GB, vram=4 * GB, ram=16 * GB),
            "larger than this machine's memory",
        )


class TheOrder(unittest.TestCase):
    """The card leads with the quant llama.cpp's own `-hf` takes when none is
    named, then the common ones in a fixed order; the machine only says what
    fits."""

    def names(self, *stems):
        cs = [H.Choice(n, [], (i + 1) * GB) for i, n in enumerate(stems)]
        return [c.name for c in H.order(cs)]

    def test_q4_k_m_leads_then_the_common_quants(self):
        got = self.names(
            "M-Q2_K",
            "M-Q3_K_S",
            "M-BF16",
            "M-Q8_0",
            "M-Q6_K",
            "M-Q4_K_M",
            "M-UD-Q4_K_XL",
            "M-Q5_K_M",
            "M-IQ1_S",
        )
        self.assertEqual(
            got,
            [
                "M-Q4_K_M",
                "M-Q5_K_M",
                "M-Q6_K",
                "M-Q8_0",
                "M-Q2_K",
                "M-BF16",
                "M-Q3_K_S",
                "M-UD-Q4_K_XL",
                "M-IQ1_S",
            ],
        )

    def test_the_rest_follow_smallest_first(self):
        got = self.names("M-A", "M-B", "M-Q4_K_M")
        self.assertEqual(got, ["M-Q4_K_M", "M-A", "M-B"])

    def test_a_quant_is_read_off_the_end_of_the_name(self):
        self.assertEqual(H.quant_of("Qwen3-8B-UD-Q4_K_XL"), "UD-Q4_K_XL")
        self.assertEqual(
            H.quant_of("Meta-Llama-3.1-70B-Instruct-Q5_K_M"), "Q5_K_M"
        )
        self.assertEqual(H.quant_of("phi-4-q8_0"), "Q8_0")
        self.assertEqual(H.quant_of("model-bf16"), "BF16")
        self.assertEqual(H.quant_of("plain"), "")


class TheHops(unittest.TestCase):
    def test_hops_go_to_hugging_face_over_https_only(self):
        with mock.patch(
            "yvsai.store.skill_install.public_hop", lambda u: True
        ):
            for url, ok in (
                ("https://huggingface.co/a/b/resolve/x/f.gguf", True),
                ("https://us.aws.cdn.hf.co/xet-bridge-us/abc", True),
                ("https://cdn-lfs.huggingface.co/x", True),
                ("http://huggingface.co/a", False),
                ("https://huggingface.co.evil.com/a", False),
                ("https://evilhf.co/a", False),
                ("https://example.com/a", False),
            ):
                self.assertEqual(H.hop(url), ok, url)

    def test_the_token_goes_to_huggingface_co_and_nowhere_else(self):
        extra = H.headers_for("hf_secret")
        self.assertEqual(
            extra("https://huggingface.co/a/b/resolve/x/f.gguf")[
                "Authorization"
            ],
            "Bearer hf_secret",
        )
        for url in (
            "https://us.aws.cdn.hf.co/xet-bridge-us/abc",
            "https://cdn-lfs.huggingface.co/x",
            "https://huggingface.co.evil.com/a",
            "https://hf.co/a",
        ):
            self.assertNotIn("Authorization", extra(url), url)
        for url in ("https://huggingface.co/a", "https://us.aws.cdn.hf.co/x"):
            self.assertEqual(extra(url)["Accept-Encoding"], "identity")
        self.assertNotIn(
            "Authorization", H.headers_for(None)("https://huggingface.co/a")
        )


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


def serve(routes, record):
    """A local server: `routes` maps a path to (status, headers, body or a
    callable writing it); every request's headers are kept in `record`."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            record.append((self.path, dict(self.headers)))
            status, headers, body = routes[self.path.split("?")[0]]
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            if callable(body):
                body(self.wfile)
            elif body:
                self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = _Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class ExtraHeadersPerHop(unittest.TestCase):
    def test_each_hop_is_asked_for_its_own_headers_and_progress_is_told(self):
        from yvsai.core import fetching

        body = os.urandom(3 << 20)
        record = []
        srv, base = serve(
            {
                "/a": (302, {"Location": "/b"}, b""),
                "/b": (200, {"Content-Length": str(len(body))}, body),
            },
            record,
        )
        self.addCleanup(srv.shutdown)
        tmp = Path(tempfile.mkdtemp(prefix="yvsai-hop-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        seen = []
        n = fetching.download_to_file(
            f"{base}/a",
            tmp / "f",
            sha256=hashlib.sha256(body).hexdigest(),
            max_bytes=len(body),
            extra_headers=lambda u: (
                {"X-Hop": "first"} if u.endswith("/a") else {}
            ),
            on_progress=seen.append,
        )
        self.assertEqual(n, len(body))
        self.assertEqual(record[0][1].get("X-Hop"), "first")
        self.assertNotIn("X-Hop", record[1][1])
        self.assertEqual(seen[-1], len(body))
        self.assertGreater(len(seen), 1)


class TheDestination(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-hubdest-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)

    def test_it_is_under_the_home_scanned_and_listed(self):
        d = paths.models_dir()
        self.assertEqual(d.parent, paths.home())
        self.assertNotIn(paths.llama_dir(), [d, *d.parents])
        self.assertIn(d, dict(paths.describe()).values())
        f = d / "q" / "Q-GGUF" / "Q-Q4_K_M.gguf"
        f.parent.mkdir(parents=True)
        with open(f, "wb") as out:
            out.truncate(101 << 20)
        with mock.patch.object(M, "MODEL_DIRS", []):
            names = [m.name for m in M.discover()]
        self.assertEqual(names, ["Q-Q4_K_M"])


class Downloading(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="yvsai-hubdl-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        self.blobs = {
            "P/A-00001-of-00002.gguf": b"one" * 1000,
            "P/A-00002-of-00002.gguf": b"two" * 1000,
        }
        self.choice = H.Choice(
            "A",
            [
                H.File(p, len(b), hashlib.sha256(b).hexdigest())
                for p, b in self.blobs.items()
            ],
            sum(len(b) for b in self.blobs.values()),
        )
        self.listing = H.Listing("o/A-GGUF", SHA, False, [self.choice], [])
        self.calls = []

    def to_file(
        self,
        url,
        dest,
        *,
        sha256,
        max_bytes,
        on_hop=None,
        extra_headers=None,
        on_progress=None,
        **kw,
    ):
        self.calls.append(url)
        path = url.split(f"/resolve/{SHA}/", 1)[1]
        blob = self.blobs[path]
        if hashlib.sha256(blob).hexdigest() != sha256:
            raise OSError("sha256 mismatch")
        Path(dest).write_bytes(blob)
        if on_progress:
            on_progress(len(blob))
        return len(blob)

    def test_every_part_lands_together_and_the_first_is_returned(self):
        from yvsai.core import fetching

        told = []
        with mock.patch.object(fetching, "download_to_file", self.to_file):
            first = H.download(
                self.listing,
                self.choice,
                on_progress=lambda d, t: told.append((d, t)),
            )
        self.assertEqual(
            first,
            paths.models_dir() / "o" / "A-GGUF" / "A-00001-of-00002.gguf",
        )
        self.assertTrue(first.with_name("A-00002-of-00002.gguf").exists())
        self.assertEqual(
            self.calls[0],
            f"{H.BASE}/o/A-GGUF/resolve/{SHA}/P/A-00001-of-00002.gguf",
        )
        self.assertEqual(told[-1], (self.choice.size, self.choice.size))

    def test_a_model_half_downloaded_is_never_listed(self):
        """The staging folder is under the tree `discover()` scans, so a
        finished part 1 must not look like a model while part 2 comes."""
        from yvsai.core import fetching

        self.blobs = {
            "P/A-00001-of-00002.gguf": b"one",
            "P/A-00002-of-00002.gguf": b"two",
        }
        listed = []
        real = self.to_file

        def to_file(url, dest, **kw):
            if url.endswith("00002-of-00002.gguf"):
                with (
                    mock.patch.object(M, "MODEL_DIRS", []),
                    mock.patch.object(M, "MIN_BYTES", 1),
                ):
                    listed.extend(m.name for m in M.discover())
            return real(url, dest, **kw)

        self.choice = H.Choice(
            "A",
            [
                H.File(p, len(b), hashlib.sha256(b).hexdigest())
                for p, b in self.blobs.items()
            ],
            6,
        )
        with mock.patch.object(fetching, "download_to_file", to_file):
            H.download(self.listing, self.choice)
        self.assertEqual(listed, [])

    def test_a_part_that_fails_leaves_nothing(self):
        from yvsai.core import fetching

        self.blobs["P/A-00002-of-00002.gguf"] = b"changed"
        with mock.patch.object(fetching, "download_to_file", self.to_file):
            with self.assertRaises(OSError):
                H.download(self.listing, self.choice)
        root = paths.models_dir()
        left = (
            [p for p in root.rglob("*") if p.is_file()]
            if root.exists()
            else []
        )
        self.assertEqual(left, [])

    def test_too_little_disk_downloads_nothing(self):
        from yvsai.core import fetching

        small = mock.Mock(free=10)
        with (
            mock.patch.object(fetching, "download_to_file", self.to_file),
            mock.patch.object(H.shutil, "disk_usage", lambda p: small),
        ):
            with self.assertRaises(H.HubError) as e:
                H.download(self.listing, self.choice)
        self.assertIn("disk", str(e.exception))
        self.assertEqual(self.calls, [])


class _Screen:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def ask_question(self, q, timeout=600.0):
        self.asked.append(q)
        a = self.answers.pop(0) if self.answers else None
        if a is None:
            return [([], "")]
        if isinstance(a, tuple):
            return [([a[0]] if a[0] else [], a[1])]
        return [([a], "")]


class _App:
    def __init__(self, screen, secret=None):
        from yvsai.ui import theme

        self.t = theme.get(theme.DEFAULT)
        self.screen = screen
        self.models = []
        self.lines = []
        self.secret = secret
        self.secret_asked = []
        self._activity = mock.Mock(label="")
        self.labels = []

    def cmd(self, line):
        self.lines.append(line)
        return True

    def ask_secret(self, prompt, note=""):
        self.secret_asked.append(prompt)
        return self.secret


class _Store(dict):
    def get(self, k):
        return dict.get(self, k)

    def set(self, k, v):
        self[k] = v
        return "the test keyring"


class ThePullCommand(unittest.TestCase):
    def setUp(self):
        from yvsai.backend import builds
        from yvsai.backend import providers as prov
        from yvsai.ui import render

        self.home = Path(tempfile.mkdtemp(prefix="yvsai-pull-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        self.store = _Store()
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        small = H.Choice(
            "Q-Q4_K_M", [H.File("Q-Q4_K_M.gguf", 2 * GB, "a" * 64)], 2 * GB
        )
        big = H.Choice(
            "Q-Q8_0", [H.File("Q-Q8_0.gguf", 9 * GB, "b" * 64)], 9 * GB
        )
        self.listing = H.Listing("q/Q-GGUF", SHA, False, [small, big], [])
        self.downloads = []
        self.refusals = []
        gpu = builds.Gpu("NVIDIA GeForce GTX 1070", "595.84", "7.5", 4096)
        env = {k: v for k, v in os.environ.items() if k != "HF_TOKEN"}
        for target, name, value in (
            (prov, "secrets", self.store),
            (
                builds,
                "probe",
                lambda: builds.Hardware("linux", "x86_64", [gpu]),
            ),
            (H, "ram_bytes", lambda: 16 * GB),
            (H, "listing", lambda ref, get=None, token=None: self.listing),
            (H, "download", self.fake_download),
            (os, "environ", env),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(M, "MODEL_DIRS", [])
        p.start()
        self.addCleanup(p.stop)

    def fake_download(self, listing, choice, token=None, on_progress=None):
        import urllib.error

        self.downloads.append((choice.name, token))
        if self.refusals:
            code = self.refusals.pop(0)
            raise urllib.error.HTTPError(
                "https://huggingface.co/x",
                code,
                "Unauthorized",
                {},
                io.BytesIO(b""),
            )
        if on_progress:
            on_progress(choice.size // 2, choice.size)
        f = H.target(listing) / f"{choice.name}.gguf"
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "wb") as out:
            out.truncate(101 << 20)
        return f

    def pull(self, link, *answers, secret=None):
        import re

        from yvsai.commands import model

        sc = _Screen(*answers)
        app = _App(sc, secret=secret)
        ok = model.pull_model(app, link)
        return ok, app, sc, re.sub(r"\x1b\[[0-9;]*m", "", self.buf.getvalue())

    def test_the_card_leads_with_what_fits_and_the_chosen_one_loads(self):
        ok, app, sc, out = self.pull("q/Q-GGUF", "Q-Q4_K_M")
        self.assertTrue(ok)
        opts = sc.asked[0].options
        self.assertEqual(opts[0].label, "Q-Q4_K_M")
        self.assertTrue(opts[0].suggested)
        self.assertFalse(opts[1].suggested)
        self.assertIn("2.1 GB · fits the GPU", opts[0].description)
        self.assertIn(
            "fits in memory, about 40% on the GPU", opts[1].description
        )
        self.assertEqual(self.downloads, [("Q-Q4_K_M", None)])
        self.assertEqual(app.lines, ["/model 0"])
        self.assertEqual(app.models[0].name, "Q-Q4_K_M")
        self.assertIn(" Model ", out)
        # The line names the model it downloaded, through the real
        # reader of that line, which counts from 0.
        kind, idx, _ = model_cmd.resolve_choice(
            app.lines[0].split()[1], len(app.models), {}
        )
        self.assertEqual((kind, app.models[idx].name), ("local", "Q-Q4_K_M"))

    def test_a_quant_typed_on_the_card_is_taken(self):
        ok, app, sc, out = self.pull("q/Q-GGUF", ("", "q8_0"))
        self.assertEqual(self.downloads, [("Q-Q8_0", None)])

    def test_no_answer_downloads_nothing(self):
        ok, app, sc, out = self.pull("q/Q-GGUF", None)
        self.assertFalse(ok)
        self.assertEqual(self.downloads, [])
        self.assertEqual(app.lines, [])

    def test_a_link_that_is_not_one_says_why(self):
        ok, app, sc, out = self.pull("https://example.com/a/b")
        self.assertFalse(ok)
        self.assertIn("not a Hugging Face address", out)
        self.assertEqual(sc.asked, [])

    def test_a_gated_model_asks_for_a_token_first_and_keeps_it(self):
        self.listing.gated = True
        ok, app, sc, out = self.pull(
            "q/Q-GGUF", "Q-Q4_K_M", secret="hf_abc12345678"
        )
        self.assertTrue(ok)
        self.assertEqual(len(app.secret_asked), 1)
        self.assertEqual(self.store.get(H.SECRET), "hf_abc12345678")
        self.assertEqual(self.downloads, [("Q-Q4_K_M", "hf_abc12345678")])
        self.assertIn("huggingface.co/q/Q-GGUF", out)

    def test_a_refused_file_asks_for_a_token_once(self):
        self.refusals = [401]
        ok, app, sc, out = self.pull(
            "q/Q-GGUF", "Q-Q4_K_M", secret="hf_abc12345678"
        )
        self.assertTrue(ok)
        self.assertEqual(
            self.downloads,
            [("Q-Q4_K_M", None), ("Q-Q4_K_M", "hf_abc12345678")],
        )

    def test_a_refusal_with_a_token_names_the_model_page(self):
        self.store.set(H.SECRET, "hf_old")
        self.refusals = [403]
        ok, app, sc, out = self.pull("q/Q-GGUF", "Q-Q4_K_M")
        self.assertFalse(ok)
        self.assertEqual(app.secret_asked, [])
        self.assertIn("huggingface.co/q/Q-GGUF", out)
        self.assertIn("403", out)


class EscStopsADownload(unittest.TestCase):
    """The stop key reaches a real download started by the command, and a
    stopped download keeps nothing: no file, no staging folder."""

    def setUp(self):
        from yvsai.backend import builds
        from yvsai.ui import render

        self.home = Path(tempfile.mkdtemp(prefix="yvsai-pullesc-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        sandbox_home(self, self.home)
        self.buf = io.StringIO()
        self.addCleanup(render.set_sink, render._sink)
        render.set_sink(self.buf)
        self.stop = threading.Event()

        def trickle(w):
            try:
                while not self.stop.is_set():
                    w.write(b"\0" * 65536)
                    w.flush()
                    time.sleep(0.02)
            except OSError:
                pass

        size = 500 << 20
        path = f"/q/Q-GGUF/resolve/{SHA}/Q-Q4_K_M.gguf"
        srv, base = serve(
            {path: (200, {"Content-Length": str(size)}, trickle)}, []
        )
        self.addCleanup(self.stop.set)
        self.addCleanup(srv.shutdown)
        choice = H.Choice(
            "Q-Q4_K_M", [H.File("Q-Q4_K_M.gguf", size, "c" * 64)], size
        )
        listing = H.Listing("q/Q-GGUF", SHA, False, [choice], [])
        for target, name, value in (
            (H, "BASE", base),
            (H, "hop", lambda u: True),
            (H, "listing", lambda ref, get=None, token=None: listing),
            (builds, "probe", lambda: builds.Hardware("linux", "x86_64")),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_esc_stops_it_and_nothing_is_kept(self):
        from yvsai.commands import model
        from yvsai.core import fetching

        self.addCleanup(fetching.resume)
        app = _App(_Screen("Q-Q4_K_M"))
        done = threading.Event()
        t = threading.Thread(
            target=lambda: (model.pull_model(app, "q/Q-GGUF"), done.set()),
            daemon=True,
        )
        t.start()
        deadline = time.monotonic() + 10
        while "downloading" not in str(app._activity.label):
            self.assertLess(time.monotonic(), deadline, "never started")
            time.sleep(0.02)
        fetching.abort_live()
        self.assertTrue(done.wait(10), "the stop did not reach the download")
        out = self.buf.getvalue()
        self.assertIn("stopped", out)
        self.assertNotIn("failed", out)
        root = paths.models_dir()
        left = [p for p in root.rglob("*")] if root.exists() else []
        self.assertEqual([p for p in left if p.is_file()], [])
        self.assertFalse(any(p.name.endswith(".download") for p in left))
        self.assertEqual(app.lines, [])


if __name__ == "__main__":
    unittest.main()
