# Safety

![An approval card with the exact diff an edit will make](images/approval.png)

yvsai runs commands on your machine as you. Its default mode is `yolo`, which
does not ask. To see each step first, and to limit what a command can reach,
type these once; both are remembered:

```text
/mode manual
/set sandbox workspace
```

## Permission modes

`/mode` or Shift+Tab switches between the three modes:

| Mode | Behaviour |
|---|---|
| `manual` | Every shell command and every write asks first. The card offers: once, this session, always for this target, always for every call of the tool, or deny. |
| `plan` | Nothing writes. The model writes a spec of what it understood; you `/approve` it; then it writes a plan. Reads run freely. |
| `yolo` | Runs without asking. This is the default; a project can pin `manual` for itself. |

A read-only safelist is available in `manual` mode
(`/set trust_read_only on`). It is off by default, because deciding which
commands cannot matter on your machine is your call.

## What no mode can do

- **Unrecoverable acts are refused outright**:
  - `shred`
  - `mkfs`
  - truncating a file to zero
  - `git push --force`
  - `docker system prune --volumes`
- **So is persistence**:
  - writing to `~/.ssh`, shell startup files or your git config
  - writing to yvsai's own permission and configuration files, from any
    tool
- **`sudo` never runs from the model.**
  - `sudo_request` queues the command with a reason.
  - `/sudo` runs it after you enter your password in a graphical prompt.
  - The credential is cleared after that one command.
- **Some acts always ask, even under `yolo`**, and can never be answered
  with "always":
  - installing a system timer, a skill, an MCP server or a plugin
  - signing in to an MCP server

  Each card names every file and every command involved.
- **Handing work to another process still asks under `yolo`**: `docker`,
  `ssh` and similar commands, unless the sandbox has closed delegation.
- **Every tool result records how it was cleared**: approved by you, or
  ran without asking. So the model never tells you that you approved
  something you were never shown.

## What can approve a call for you

Two things you install can answer an ordinary approval card. Neither can lift
anything in the list above, and the call is recorded as allowed by that skill
or plugin, not by you.

- **A skill's `allowed-tools`**, for the turn the skill was loaded in.
- **A plugin's permission hook**, only where `yolo` would not have asked
  either.

An MCP server runs as you, outside the sandbox: its card says so. Install only
the ones you trust.

## Folder trust

The first time you open a folder, yvsai asks whether you trust it. Until you
do, its instruction files, rules and workflows are treated as ordinary files
and never as rules for the agent. `/trust` shows the answer and changes it.

## The sandbox

`/set sandbox workspace` or `readonly` turns on a fence the Linux kernel
enforces: Landlock, seccomp and bubblewrap namespaces. It is off by
default.

- **`workspace`**
  - Writes go only to the working folder, the session's scratch folder
    and folders you add (`sandbox_write`).
  - Reads come only from an allowlist: system programs and libraries,
    DNS and TLS files, yvsai's own logs, memory and skills, and what you
    add (`sandbox_read`).
  - Your home directory, `/etc` at large, and every file that holds a
    key or configuration are out of reach.
  - `/tmp` becomes the session's private scratch, and commands get their
    own process table.
- **`readonly`** — reads anything except keys and configuration, and
  writes only the session's scratch folder.
- **`sandbox_hide`** masks any path you name, in either mode.

## Security review

`/security on` reviews the code each turn changed, when the turn ends. It
is off by default, and a project can turn it on for itself.

- **What is reviewed.** Only code and the configuration that decides
  security: source files, shell scripts, SQL, Dockerfiles, CI workflows,
  Terraform and the like. Documentation, lockfiles, images and data are
  never sent, and anything that could not be reviewed is named on
  screen.
- **Checks that need no model** run first:
  - a secret written into the code
  - a new dependency with no pinned version
  - a new dependency with a known vulnerability
- **The reviewer.** By default it is the session's own model, reading
  the turn it reviews. A model named with `/security model` sees only the
  diff and the changed files, never the conversation. Code from a
  conversation on this machine goes to a hosted reviewer only after you
  agree on a card.
- **Findings are kept per project**, each with a status. The agent is
  told what was found, so it fixes or dismisses each one, and says what
  it did in its reply. Each review is one row on screen with the count,
  and each dismissal is a row with its reason.
- **A commit is reviewed when the agent makes it.** A `git commit` or
  `git push` the agent runs reviews what the turn changed so far, and
  the agent hears of it before its next step.
  - Bare `/security` lists the findings.
  - `/security dismiss` closes one with your reason, and `reopen` opens
    it again.
- **`/security review`** reviews a branch, a path, a commit or a range on
  demand, even with the automatic review off.
- **Pattern notes.** While the review is on, a file write that contains
  a risky call gets a short note beside it. The calls include `eval`,
  `pickle`, `shell=True`, `yaml.load`, SQL built from strings, HTML
  written from values, TLS verification turned off and `chmod 777`.

## Untrusted content

Every text the model reads carries who wrote it and when. Web pages, tool
output, MCP results and messages from other agents are marked as outside
content. yvsai's own notes carry a tag minted for that one message, so a
page cannot forge one.
