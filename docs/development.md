# Development

From a source checkout (Python 3.10 or newer):

```bash
make dev      # a virtualenv with the package, ruff and pyte
.venv/bin/yvsai
```

A source checkout does not carry the helpers the npm package ships (`bwrap`,
`rg`, the embedding model, an X server). `/deps` lists what is missing.

```bash
make test     # the test suite (unittest); T=tests.test_x runs one module
make test PART=3/12   # the third of twelve parts, to run them side by side
make lint     # ruff check
make fmt      # ruff format
make check    # lint, format check and tests: what pre-push runs
make hooks    # install the git hooks, once per clone
```

The tests drive the real entry points: a fake MCP server, an in-process
HTTP stub, and the real program under a pseudo-terminal with a screen
that can be read back.

```text
src/yvsai/
├── app.py         the terminal application
├── paths.py       every path the program touches, resolved in one place
├── core/          the turn loop, the model client, compaction, memory,
│                  agents, the sandbox, the private screen, scheduling
├── tools/         what the model can call, and the permission gate
├── commands/      slash commands, one module per family
├── ui/            the screen, rendering, themes, palette and dialogs
├── mcp/           the MCP client and its transports
├── backend/       llama-server, models, providers, the hub download
├── store/         settings, sessions, memory pages, skills, plugins
└── data/          soul.md, the bundled skills, themes and agent types
```
