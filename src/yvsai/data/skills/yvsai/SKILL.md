---
name: yvsai
description: "Use when the user asks about yvsai itself, the program you are running in: how a feature works, which command does something, why something is missing or broken, or to fix the install. Run the doctor tool first when anything fails."
---

# yvsai, the program you are running in

yvsai is a terminal chat client for local models and hosted APIs. You are
its agent. This skill is what you need to answer questions about yvsai and
to repair it without guessing.

## Start with the doctor

When something in yvsai fails, a provider refuses, a server will not start
or the user asks why something does not work, call the `doctor` tool before
anything else. It checks four areas:

- **install**: the program, the helpers it ships with (ripgrep,
  bubblewrap, the local model server, the embedding model, the X server)
  and the optional ones it can install, and whether an update went through
- **providers**: each hosted provider's key and whether its endpoint
  answers, the local model server, the subscription proxy, and whether
  memory is recalled by meaning or by words only
- **extensions**: MCP servers that failed to start or need a sign-in, a
  key or a token; plugins waiting on an approval or that did not install;
  skills the index refuses
- **system**: the sandbox and what this machine supports, the private
  screen, and failures of yvsai's own code in the last three days

Every problem comes with its fix. The doctor only reads; it changes nothing.

## Who fixes what

The fixes come in three kinds. Say which kind each one is.

- **A slash command** (`/provider key <name>`, `/server install`,
  `/mcp login <name>`, `/deps install`). Only the user types these. Name the
  exact command and what it will do. Most of them ask for a key, a
  password or a sign-in, which must never pass through you.
- **Something you can do** with your own tools, through the permission
  gate like any other change: a file the user owns, a program on PATH, a
  project setting.
- **A bug in yvsai.** This needs an update. `/doctor save` writes the
  redacted report to a file the user can attach to a bug report, and
  nothing is sent by itself. Do not try to patch the installed program.

The user sees the same checks with `/doctor` in the app, where Enter on a
row runs its fix, and with `yvsai doctor` from the shell, which works when
the app will not start (`-v` for detail, `--json` for a bug report).

## What you cannot change

Some files are refused to every tool, in every mode, whatever a report
says. This is deliberate. Do not try another route to them:

- yvsai's permission and configuration files: `settings.json`,
  `allowlist.json`, `mcp.json`, `hooks.json`, `providers.json`, the keys
  and the personality file
- the folders yvsai runs code from: scheduled tasks, skills, memory pages,
  plugins and `~/.yvsai/bin`
- `~/.ssh`, shell startup files and the git config

When a fix needs one of these, give the user the command that makes the
change (`/set <name> <value>`, `/mcp`, `/provider`) or tell them which file
to edit by hand.

## Where things are

Everything yvsai keeps is under `~/.yvsai` (`YVSAI_HOME` moves it):

| Path | What it holds |
|---|---|
| `settings.json` | every parameter, also set with `/set` |
| `providers.json` | hosted endpoints, never a key |
| `mcp.json` | MCP servers |
| `hooks.json` | the user's hooks, absent until written |
| `skills/` | the bundled skills and the user's own |
| `plugins/` | installed plugins, each pinned to a version |
| `bin/` | the local model server and other helpers yvsai installed |
| `logs/` | server, tool and update logs |
| `doctor/` | saved doctor reports |

A value in a config file that cannot be read falls back to its default and
is announced when yvsai starts. Keys live in the system keyring, or in a
file only the user can read where there is none, never in a config file.

## Commands worth knowing

| Need | Command |
|---|---|
| choose how to reach a model | `/setup`, `/model`, `/provider`, `/subscription` |
| the local model server | `/server install`, `/server`, `/restart` |
| a missing helper | `/deps`, `/deps install` |
| MCP servers | `/mcp`, `/mcp install`, `/mcp login`, `/mcp token` |
| plugins and skills | `/plugin`, `/skills` |
| permission mode and the sandbox | `/mode`, `/set sandbox`, `/perms` |
| what is wrong here | `/doctor`, `/doctor save` |
| every command | `/help` |

## How to answer

- Check before you claim. A setting's value is in `/set` and the
  settings file, a provider's state in the doctor, a server's in its log.
- Give the exact command, not a description of one.
- Say what you changed and what is left for the user.
