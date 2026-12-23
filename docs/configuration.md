# Configuration and files

Everything yvsai keeps is under one folder:

```text
~/.yvsai/
├── settings.json      every parameter; edit by hand or with /set
├── providers.json     hosted endpoints (never an API key)
├── allowlist.json     what you approved with "always"
├── mcp.json           MCP servers
├── hooks.json         your hooks (absent until you write one)
├── soul.md            who the assistant is
├── yvsai.db           conversations
├── memory/            pages about you
├── projects/          per-project memory, sessions, schedules and traces
├── skills/            bundled skills and yours
├── agents/            your own sub-agent types
├── themes/            your own themes
├── plugins/           installed plugins, each pinned
├── bin/               the llama.cpp build and other helpers yvsai installed
├── logs/              server and tool logs
├── telemetry/         the random id, today's counts and a copy of what was sent
└── cache/             safe to delete
```

- **Config is JSON**, and every value is checked against its declared
  type when it is loaded. A value that cannot be read falls back to its
  default and says so. Values equal to a default are not written, so a
  better default reaches you on upgrade.

## Settings worth knowing

`/set` opens every setting in a dialog, and `/set <name> <value>` changes one.

| Setting | Default | What it does |
|---|---|---|
| `permission_mode` | `yolo` | `manual`, `plan` or `yolo` |
| `sandbox` | `off` | `off`, `workspace` or `readonly` |
| `trust_read_only` | `off` | in manual mode, run commands that only read without asking |
| `security_review` | `off` | review the code each turn changes |
| `compact_at` | `80` | the share of the window, in percent, at which older turns are summarised |
| `think` | `none` | reasoning effort, for models that have it |
| `workflow_agents` | `4` | how many agents a workflow runs at once |
| `dream` | `on` | the daily pass that reads conversations into memory |
| `updates` | `auto` | `auto`, `notify` or `off` |
| `telemetry` | `all` | `all`, `failures` or `off` |
| `sounds` | `off` | chimes for a question, a decision and a finished turn |
| `motion` | `on` | light that moves on what is working |

## Environment variables

- `YVSAI_HOME` moves the whole folder.
- `YVSAI_NO_SETUP` skips the first-start choices.
- `DO_NOT_TRACK=1` or `YVSAI_TELEMETRY=off` sends no telemetry.
- `YVSAI_NO_LINKS` turns clickable links off.
- `YVSAI_USER_AGENT` sets what `fetch` sends.
- `HF_TOKEN` is read for gated Hugging Face models.
- `NO_COLOR` is honoured.
