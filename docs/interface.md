# The interface

![The same turn in four skins: fool at night, mulberry at dusk, porcelain by day and clay at dawn](images/themes.png)

## Skins

- Sixteen skins, each at four times of day, fitted for contrast on every
  surface they are drawn on (measured in both WCAG and APCA).
- `/skin` previews them live.
- By default the time of day follows your terminal's background
  (`/skin auto`).
- `/skin new` starts one of your own. Yours are kept in `~/.yvsai/themes/`.

`/output-style` picks how replies read: one of yours from
`~/.yvsai/output-styles/`, or a plugin's. It applies from your next message.

## Reading a turn

- A turn is one compact band of rows. Reads, searches and commands that belong
  together fold into one step.
- Every row says what was done in words, and each thought has a row where it
  was thought.
- Tool output folds; Ctrl-O or a click opens it.
- An edit is a diff, numbered as the file is, with the changed words
  highlighted.
- A test run reads as passed and failed counts, with the failures first.
- Web answers end with their sources, grouped by site.
- A changed setting is a single row:
  `⚙ Set  ctx  32,768 tokens → 16,384 tokens`.

## Rich answers

![A flowchart, a formula and a bar chart, drawn in the terminal](images/drawn.png)

- Code blocks are framed and numbered, and tables are aligned.
- Math is drawn in Unicode, charts as bars, and series of numbers as
  sparklines.
- Mermaid flowcharts are drawn as box drawing, loops and returns included.
- Images are drawn in the terminal: charts and screenshots sharp, photographs
  smooth.
- Links are clickable.

## Commands and dialogs

![The settings dialog, with the safety tab open](images/settings.png)

- **The command palette** opens on `/` and filters as you type.
- **Dialogs.** Bare commands such as `/set`, `/model`, `/mcp` and `/cron` open
  an interactive dialog. Every change in one is the same line you could type.
- **Find.** Ctrl-F finds text across the conversation, inside folded tool
  output too.
- **Rewind.** Esc Esc lists your earlier prompts, each with how many files
  were written since.

## Selecting, copying and opening

- A drag selects text in the transcript, and the release copies it to the
  desktop clipboard.
- Code blocks copy as code, without their line numbers, and tables copy
  aligned.
- Ctrl-C copies a selection, and Ctrl-V pastes the desktop's text or an image.
- A plain click opens a link or an existing file path. A notice names the
  address first, host included, so a disguised link cannot pass as another.

## Beside the conversation

- **The side column** (Ctrl-\\) shows the goal, the todos, the agents, the
  context meter, background jobs and MCP servers.
- **Notices** rise in the corner for finished jobs, scheduled runs and messages
  from other terminals. Ctrl-G replies to one.
- **A shell of your own.** `/shell` opens one under the conversation, in the
  same folder; Ctrl-` moves the keyboard between the two. Nothing it prints
  reaches the model.
- **Hold space to talk.** `/voice` turns speech to text on and installs it:
  Parakeet (25 European languages, found by itself) or Moonshine (smaller,
  words as you speak, one language at a time). It runs on this machine, and
  the phone's voice notes are transcribed with it.

## Accessibility

Nothing means something by colour alone. `NO_COLOR` is honoured, an ASCII
fallback is available, and `/set motion off` turns off moving light.

## Keys

| Key | Action |
|---|---|
| Enter · Esc Enter | send · new line |
| Esc | stop the agent, or close what is open |
| Esc Esc | rewind to an earlier prompt |
| Ctrl-C · Ctrl-D | stop, then quit (copies a selection) · quit |
| Drag · Click | select and copy · open a link, a file or a fold |
| Shift+Tab | cycle the permission mode |
| Ctrl-B | send the running command to the background |
| Ctrl-O · Ctrl-R | expand tool output · show reasoning |
| Ctrl-F | find in the conversation |
| Ctrl-T | show the whole plan |
| Ctrl-V | paste text or an image |
| Ctrl-\\ | show or hide the side column |
| Ctrl-` | move between the conversation and the shell |
| Space (held) | talk, while `/voice` is on |
| Ctrl-P | parameters |
| `!` · `!!` | run a shell command and let the model reply · run it quietly |
| `/` · `?` | command palette · every key that applies now |

## Sessions

Conversations are stored in SQLite.

| | |
|---|---|
| `/resume` | reopen a past conversation |
| `/search <text>` | search across every past conversation |
| `/rewind` | go back to an earlier message; files can be restored too |
| `/compact` | summarise older turns, keeping what you name |
| `/qq <question>` | a side question that does not interrupt the turn or join the conversation |
| `/edit` | put your last message back in the composer |
| `/diff`, `/undo` | what the session changed on disk, and put the last file back |
| `/save`, `/export` | name a conversation, or write it to a file |
| `/rename` | have the model name the conversation now, from where it has got to |
| `/new` | start fresh in this folder |

The terminal's title follows the conversation.
