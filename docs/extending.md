# Extending yvsai

A skill, an MCP server or a plugin is picked up by the terminal that is
already running, with no restart, whether you added it there, in another
terminal or by editing its file by hand. yvsai checks before each message
you send and starts, stops or reloads only what changed, then shows one
row: `↻ Reload  +1 server notes · +1 skill greet`. `/reload` checks now.

## Skills

A skill is a folder with a `SKILL.md`, in the open Agent Skills format.
The prompt carries one line per skill, and the body loads on demand.

- **Bundled.** Fourteen skills of the Superpowers development workflow
  ship with yvsai: brainstorming, writing and executing plans,
  test-driven development, systematic debugging, code review, git
  worktrees and more. Two more are its own: `yvsai`, the program's manual,
  and `workflows`, how to write one.
- **`/skills install`** takes `owner/repo`, a GitHub link, a folder or an
  archive. The skill's scripts are flagged, and they run only through
  the permission gate.
- **Drafts.** The model may draft a skill; `/skills accept` is what makes
  it live.
- **Type one by name.** A slash and the skill's name (a plugin's too,
  with or without its prefix) sends your line to the model with that
  skill loaded, and the `/` list offers every skill beside the commands.
  A built-in command keeps its name.

## MCP servers

- **`/mcp install`** installs from the official MCP registry, npm, PyPI,
  Docker or a remote URL. The launch command is pinned, and the card
  shows exactly what will run before anything is saved.
- **Other routes in.** `/mcp add` adds a server by hand, and `/mcp paste`
  takes another client's configuration as it is.
- **Sign-in.** Servers that sign in use OAuth 2.1 with PKCE (`/mcp
  login`), and yvsai says when a sign-in has expired.
- **Tokens and keys** are kept in the OS keyring.
- **Two are set up on first start**: `context7` (library documentation) and
  `sequential-thinking`, both started with `npx` at a pinned version.
  `/mcp rm` removes one.
- **They run outside the sandbox**, as you. The install card says so.
- **Large tool sets** are loaded on demand rather than sent with every
  request.

## Plugins

- **`/plugin install`** takes plugins in the Claude Code, Codex and Agent
  Plugins layouts: skills, commands, agent types, workflows, themes,
  output styles, monitors, MCP servers, language servers, hooks and programs.
- **Monitors.** A plugin's monitor runs fenced beside the conversation,
  and what it writes is passed to the model once, at its next step.
- **Sources.** A marketplace entry, a GitHub repository, a git URL, a
  folder, an archive, or an npm package (`npm:name@1.2.3`). The
  package's own install scripts do not run.
- **Dependencies.** Where a plugin declares Node dependencies, `npm install`
  runs inside the plugin's fence and writes only to its data folder. Their
  install scripts do run there, and the card says so.
- **Marketplaces.** Anthropic's and OpenAI's marketplaces are built in.
- **Pinned and fenced.** Every source is pinned to a commit or a
  checksum, and a plugin's programs run fenced.
- **Updates ask when what runs changes.** An update that changes what
  runs shows every change and waits for your approval.
- **`/plugin new`** and **`/plugin pack`** create and package your own.

## Hooks

`~/.yvsai/hooks.json` runs your own programs on five events: `ask`,
`approval`, `turn_end`, `session_start` and `session_end`.

- **Your hook can refuse an act, and can never approve one.** They run as
  you, outside the sandbox.
- **Three chimes** (a question, a decision owed, and done) are off by
  default. `/set sounds on` turns them on, and each can be replaced.
- **`/hooks test <event>`** fires one by hand.

## Personality and project instructions

- **`~/.yvsai/soul.md`** is who the assistant is. Edit it freely, or use
  `/soul`.
- **Project instructions.** A repository's `AGENTS.md`, `CLAUDE.md`,
  `GEMINI.md` or another agent's instruction file is read as its
  conventions once you trust the folder, and a nested one is noticed when
  the agent works under it.
- **`/init`** writes one for a repository that has none.
