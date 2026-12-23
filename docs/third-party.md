# Third-party software

These ship with the npm package, beside the compiled program:

| Component | License |
|---|---|
| bubblewrap (`bwrap`) | LGPL-2.0-or-later |
| ripgrep (`rg`) | MIT or Unlicense |
| pyte, as its own source in `yvsai.dist/pyte/` | LGPL-3.0 (replaceable; see its NOTICE) |
| mdbr-leaf-ir embedding model, converted to GGUF | Apache-2.0 |
| llama.cpp's `llama-server` (CPU build b12631), for the embedder | MIT; its LICENSE in `vendor/llama/` |
| X server bundle: Xvfb, xkbcomp, their libraries, keyboard data | MIT/X11, zlib, libpng, FreeType and BSD-style licences; library notices in `vendor/xserver/licenses/` |

The program itself is compiled together with open-source Python
libraries, among them prompt_toolkit, Rich, keyring, SymPy, Pygments,
lxml, Beautiful Soup and pypdf, each under its own licence. Downloaded on
request and not included: llama.cpp (MIT) through `/server install`, and
CLIProxyAPI (MIT) through `/subscription`. Pygments, SymPy and mpmath ship
as their own files in `yvsai.dist/`, each with its licence.
