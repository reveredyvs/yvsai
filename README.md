<div align="center">

# yvsai

**A terminal agent for local models, hosted APIs and subscription plans.**

[![npm](https://img.shields.io/npm/v/yvsagent?label=npm&color=2b7a8c)](https://www.npmjs.com/package/yvsagent)
[![License](https://img.shields.io/badge/license-Apache--2.0-2b7a8c)](LICENSE)
![Platform](https://img.shields.io/badge/platform-Linux%20x86__64-2b7a8c)
![Python](https://img.shields.io/badge/python-3.10%2B-2b7a8c)

[Install](#install) · [Quick start](#quick-start) · [Features](#features) · [Documentation](#documentation) · [Contributing](CONTRIBUTING.md)

</div>

![A finished turn: the bug found, the edit as a diff, the tests run, and a side column with the goal, the changed file and the context window](docs/images/hero.png)

yvsai runs a model on your machine through llama.cpp, or connects to any
OpenAI-compatible API. It gives the model tools to work on your machine under
a permission gate, and shows what it did in an interface made for reading.

It was built for small local models with modest context windows first, so the
prompt is kept short, tools load when they are needed, and long conversations
are compacted rather than cut off.

## Install

```bash
npm install -g yvsagent
yvsai
```

This is a compiled build for Linux x86_64 (glibc 2.28 or newer). It needs
Node.js 18 or newer to start, and no Python. To run from source instead, see
[Getting started](docs/getting-started.md#from-source).

## Quick start

The first start asks how to reach a model: a local one, an API key, or a
subscription plan. After that, type what you want done.

```text
/model                      pick a model
/provider add openrouter    add a hosted API; the key is asked for in the app
/model pull <link>          download a GGUF model from Hugging Face
/mode manual                ask before every command and every write
/help                       every command
```

One prompt from the shell works too, with anything you pipe in:

```bash
git diff | yvsai -p "review this change"
```

> [!IMPORTANT]
> yvsai runs commands as you, and **by default it does not ask first**
> (`yolo` mode). Some acts are refused in every mode, but for anything you care
> about, use `/mode manual`, and turn on the sandbox with
> `/set sandbox workspace`. See [Safety](docs/safety.md).

## Features

### You decide what runs

Three modes: `manual` asks before every command and write, `plan` writes
nothing until you approve a plan, and `yolo` runs without asking. An approval
card shows the exact diff or command. An optional sandbox, enforced by the
Linux kernel, limits what a command can read and write.

![An approval card in manual mode, showing the diff an edit will make and the answers it takes](docs/images/approval.png)

[More about safety →](docs/safety.md)

### A team of agents

The agent can start others, each in its own process with a role, a goal and a
condition for being done. `/agents` shows what each one is doing and what
needs you. Workflows such as `/review-changes` and `/deep-research` run a
whole team from one line.

![The agent board: two agents working, one waiting, with one agent's brief and live calls](docs/images/agents.png)

[More about agents →](docs/agents.md)

### Answers drawn in the terminal

Diagrams, formulas, charts, tables and images are drawn as text, so you can
select and copy them. Edits read as numbered diffs, and test runs as passed
and failed counts.

![A flowchart, a formula and a bar chart, drawn in the terminal](docs/images/drawn.png)

[More about the interface →](docs/interface.md)

### A look that suits your eyes

Sixteen skins, each at four times of day, with contrast checked on every
surface. `/skin` previews them as you move through the list, and you can write
your own.

![The same turn in four skins: fool at night, mulberry at dusk, porcelain by day and clay at dawn](docs/images/themes.png)

### And more

- **Local models.** `/server install` picks and tests the llama.cpp build for
  your GPU. `/model pull` lists a repository's files and how each would fit.
- **Subscription plans.** `/subscription login` uses the models of a plan you
  already pay for, such as Claude, ChatGPT or Grok, with no API key. It runs
  the open-source CLIProxyAPI on your machine. That is not a client the vendor
  made, so read [how it works and the risk](docs/models.md#subscription-plans)
  first.
- **Memory.** Markdown pages about you and each project, found by keyword and
  by meaning. [Memory](docs/memory.md)
- **Work while you are away.** Goal loops, background jobs, scheduled tasks,
  and approvals from your phone through Telegram.
  [Automation](docs/automation.md)
- **A private screen.** The agent can use desktop applications on a display of
  its own, while you watch. [Screen control](docs/screen-control.md)
- **Extensions.** Skills, MCP servers, plugins, language servers and hooks.
  [Extending](docs/extending.md)
- **Voice.** Hold space to talk. Speech is turned to text on your machine.

## Documentation

| Page | What it covers |
|---|---|
| [Getting started](docs/getting-started.md) | Install, updates, first start, one prompt from the shell |
| [Models and providers](docs/models.md) | Local models, hosted APIs, plans, reasoning effort, context |
| [Safety](docs/safety.md) | Modes, what is always refused, the sandbox, the security review |
| [Tools](docs/tools.md) | What the model can call |
| [Agents and workflows](docs/agents.md) | Sub-agents, the board, workflows, several terminals |
| [Memory](docs/memory.md) | Pages, recall, the memory pass, lessons |
| [Planning and automation](docs/automation.md) | Plan mode, goals, loops, schedules, jobs, the phone |
| [Screen control](docs/screen-control.md) | The private display |
| [Extending yvsai](docs/extending.md) | Skills, MCP servers, plugins, hooks, project instructions |
| [The interface](docs/interface.md) | Skins, keys, selecting, dialogs, sessions |
| [Command reference](docs/commands.md) | Every command, by area |
| [Configuration](docs/configuration.md) | Files and environment variables |
| [Telemetry and feedback](docs/telemetry.md) | What is sent, what never is, and how to turn it off |
| [Troubleshooting](docs/troubleshooting.md) | `yvsai doctor` and `/deps` |
| [Development](docs/development.md) | Building, testing and the layout of the code |

## Privacy

Everything yvsai keeps is in `~/.yvsai`, and nothing is written to the folder
you run it in unless you or the agent ask for it. Your prompts go to the model
you chose, and to any second model or server you set up yourself.

yvsai can send its developer a daily count of which features ran, and a report
when it fails, under a random id. It never sends prompts, answers, file names
or keys. The first start asks you, and nothing is sent before that: keep it on,
failures only, or off. `/telemetry off` or `DO_NOT_TRACK=1` turns it off at any
time. [What is sent](docs/telemetry.md)

## Contributing

Bug reports and pull requests are welcome. Start with
[CONTRIBUTING.md](CONTRIBUTING.md), and report a security problem as
[SECURITY.md](SECURITY.md) describes.

## License

[Apache-2.0](LICENSE). Components that ship with the npm package keep their own
licences, listed in [Third-party software](docs/third-party.md).

<sub>The pictures are the real program on an invented project. The model behind
them is a script, so the same turn can be shown each time.</sub>
