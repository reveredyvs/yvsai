#!/usr/bin/env python3
"""Convert the embedding model to the GGUF this program pins."""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

REPO = "MongoDB/mdbr-leaf-ir"
# A commit, not "main": the pin below is a hash of what this script produces,
# and it can only be reproduced from fixed inputs.
REVISION = "4262131b32c3182bd06e67e92ae69d7bd66e0c5c"
FILES = [
    "config.json",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocab.txt",
    "modules.json",
    "sentence_bert_config.json",
    "config_sentence_transformers.json",
    "1_Pooling/config.json",
]
OUT_NAME = "mdbr-leaf-ir-q8_0.gguf"


def fetch(rel: str, into: Path) -> Path:
    url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{rel}"
    dest = into / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "yvsai"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    print(f"  {rel}: {dest.stat().st_size:,} bytes", file=sys.stderr)
    return dest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--llama", default=os.path.expanduser("~/llama.cpp"))
    ap.add_argument("--out", default=".")
    ap.add_argument("--python", default=sys.executable)
    a = ap.parse_args(argv)
    llama = Path(a.llama).expanduser()
    converter = llama / "convert_hf_to_gguf.py"
    if not converter.exists():
        print(f"no converter at {converter}", file=sys.stderr)
        return 2
    work = Path(tempfile.mkdtemp(prefix="leaf-ir-")) / REPO.split("/")[-1]
    work.mkdir()
    print(f"fetching {REPO}@{REVISION} into {work}", file=sys.stderr)
    for rel in FILES:
        fetch(rel, work)
    out = Path(a.out).expanduser() / OUT_NAME
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{llama / 'gguf-py'}:{env.get('PYTHONPATH', '')}"
    cmd = [
        a.python,
        str(converter),
        str(work),
        "--outtype",
        "q8_0",
        "--outfile",
        str(out),
    ]
    print(" ".join(cmd), file=sys.stderr)
    r = subprocess.run(cmd, env=env)
    if r.returncode != 0:
        return r.returncode
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    print(f"{out}\n{sha}  {out.name}  {out.stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
