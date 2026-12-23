# Agents and workflows

![The agent board: what each agent is doing, and one agent's brief and live calls](images/agents.png)

## Sub-agents

`subagent_spawn` starts a child: this same program without a terminal,
in its own process. You can ask for one yourself with
`/agent <type> <what to do>`: your words go to the model, which writes
the brief and starts it, so it knows the agent and reads its report.

- **Types.** Five ship with yvsai: `general` and `researcher` write;
  `explorer`, `reviewer` and `security-reviewer` read only. Add your own in
  `~/.yvsai/agents/`, with a model, a reasoning effort and tools to
  withhold.
- **Briefs are structured**: a role, a goal, conditions for done, and
  the shape of the report are required; dos and don'ts are optional.
- **Access is enforced.** A read-only agent is refused writes at the
  tool level. Nesting stops at depth two.
- **Reports carry facts the runtime observed**, beside the agent's own
  account: status, call count, elapsed time and the files it wrote.
- **Agents persist.** One that has reported saves its state and wakes
  when it is messaged, until it is told to finish.
- **Approvals are named.** An approval a child needs is asked of you
  with that child's name on it.
- **The machine's load is shown.** The model sees cores, memory, GPU and
  the local server's state, and judges how many agents to run.

## The agent board

`/agents` shows every agent and terminal in the folder, grouped by what
each needs from you: needs you, working, waiting, done. The selected
one's brief and live calls are shown beside it, and Enter steps into its
conversation.

## Workflows

A workflow is a short script that fans work out to sub-agents and
gathers one result. Four ship with yvsai: `/review-changes` reviews what
changed and keeps only findings a second agent confirms in the code,
`/deep-research` answers a question from claims re-checked at their
source, `/fix-tests` makes a failing suite pass without weakening a
test, and `/map` maps a codebase with every claim cited. Your own go in
`~/.yvsai/workflows/`; a repository's `.yvsai/workflows/` is shown to you
on a card before it first runs.

- **Type it by name.** `/<name> [what to work on]` runs one, and the `/`
  list offers every one. A `+500k` in the line caps its tokens.
- **The model runs one when you ask**, in the background; its result
  starts a turn of its own.
- **`/workflows`** lists every run, live and past, with stop, resume and
  save; what can be run; the size the model is told to aim for; and the
  switch, off, on or ultrawork, where the model plans every task as one.
- **Watched as it goes.** The side column lists each run with its phase
  and its agents, and the line under the composer counts runs.

## Terminals in the same folder

Two terminals in one folder get names, such as `alpha-polaris` and
`bravo-vega`.

- **They see each other**: each one's goal, and each one's file edits as
  they happen.
- **They talk.** `peer_message` carries a message from one to the other,
  and `/peers` lists who is there.
- **They avoid collisions.** Before both edit one checkout, they are
  offered a branch, a worktree or a split of files.
