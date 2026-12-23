---
name: workflows
description: "Use before writing a workflow script for workflow_run: the script API (agent, parallel, pipeline, phase, log, workflow, budget, args), what a script may not do, resume, sizes and patterns. Loading it is not permission to run one: run a workflow only when the person asked for one or ultrawork is on."
---

# Writing a workflow for yvsai

A workflow is a short JavaScript program that holds the loop and the
fan-out while subagents do the work. You write the script; yvsai runs it
under Node, fenced, and every `agent()` call becomes a subagent of yours.
The script's return value is the workflow's result.

Run one only when the person asked for a workflow: in their own words, by
a command, by naming one, or with ultrawork on. Wanting to be thorough is
not a request.

## The shape of a script

```js
export const meta = {
  name: "audit-routes",
  description: "Check every route handler for a missing auth check",
  phases: ["Find", "Check", "Report"],
}

phase("Find")
const files = await agent("List every route handler file under src/, one path a line.", {
  label: "find routes",
  schema: {
    type: "object",
    properties: { files: { type: "array", items: { type: "string" } } },
    required: ["files"],
  },
})

phase("Check")
const findings = await parallel(
  files.files.map((f) => () =>
    agent(`Read ${f}. Does every handler check auth? Name each that does not.`, {
      label: f,
      agentType: "reviewer",
    }),
  ),
)

phase("Report")
return findings.filter(Boolean)
```

- `export const meta = {...}` comes first and is a pure literal: plain
  objects, arrays, strings without `${`, numbers, `true`, `false`, `null`.
  No variables, calls or spreads. `name` and `description` are what the
  person sees on the card; `phases` lists the phases in order.
- The body is plain JavaScript with top-level `await` and `return`.
- `args` is what the call passed as `args`, or `undefined`.

## The API

- `agent(prompt, opts)` starts one subagent and resolves to its answer: a
  string, or with `schema` the parsed JSON value. An agent that died is
  `null`. A refusal (plan mode, a reading parent, the depth floor, a
  spent budget) rejects with the reason; catch it if you can go on.
  Options:
  - `label` — the row the person sees.
  - `schema` — a JSON Schema object (`type: "object"` at its root). The
    agent is asked for exactly that and asked again when it misses.
  - `agentType` — a subagent type (`general`, `researcher`, `explorer`,
    `reviewer`, or one installed). A type that reads stays a reader.
  - `model` — a model for this agent.
  - `isolation: "worktree"` — the agent works in a git worktree of its
    own, removed when it ends clean and kept (and said on the log) when it
    holds changes. Use it for parallel writers that would collide.
  - `phase` — which phase the agent belongs to; the current one if left.
- `parallel([() => agent(...), ...])` runs the thunks together and
  resolves when all have; a thunk that throws is `null` in its slot.
  Never rejects. At most `workflow_agents` agents work at once; the rest
  wait for a slot.
- `pipeline(items, stage1, stage2, ...)` runs each item through every
  stage; a stage gets `(previous, item, index)`. An item whose stage
  throws is `null`.
- `phase(title)` starts a phase; `log(text)` (and `console.log`) writes a
  line the person sees.
- `workflow(name, args)` runs another named workflow one level deep and
  resolves to its result. It shares this run's counters, budget and stop.
  A workflow started this way cannot start another.
- `budget.total` is the token target the person typed (`+500k`), or
  `null`; `budget.spent()` and `budget.remaining()` say where the run is.
  Past the target a new `agent()` rejects.

## What a script cannot do

- No `require`, `import`, `process`, `fetch` or file access. The script
  talks to yvsai only through the calls above; agents read, search and
  fetch with their own tools, each behind its own gate.
- A script you write runs with no network and nothing writable but its
  own scratch folder.
- `Date.now()`, `Math.random()` and `new Date()` with no argument throw: a
  run can be resumed, and a resume replays the journal of its agents'
  answers in order, which only works if the script asks the same things
  the second time. Pass a date in `args` if you need one.

## Running, sizes and resume

- `workflow_run(script=..., args=...)` for your own, `name=...` for a
  named one (the person's, the repository's, a plugin's, a shipped one),
  `script_path=...` for one on disk.
- In a terminal the run goes to the background and returns a run id at
  once; its result starts a turn of its own when it ends. End your turn
  or do work that does not need it; do not poll.
- The person's `workflow_size` is advice for how large to make it: light
  is under 15 agents, moderate under 30, heavy under 60. Hard limits sit
  past that and end the run.
- `workflow_run(resume="<run id>")` runs a run again. Every `agent()` call
  whose prompt and options are unchanged is answered from the journal;
  the first one that changed, and everything after it, runs live. Give a
  corrected `script` with `resume` to fix a late phase without paying for
  the early ones again.

## Patterns that work

- Find, then fan out, then gather: one agent lists the work with a
  `schema`, `parallel` or `pipeline` does one item each, the last step
  merges in the script itself.
- Give every agent the whole task in its prompt. It starts cold: it does
  not see the script, the other agents or this conversation.
- Ask for structure where the script reads the answer (`schema`), prose
  where a person will.
- Check before you trust: a second agent with `agentType: "reviewer"`
  reading what the first changed is cheap next to a wrong result.
- Keep the result small. Return what the person needs, not every
  agent's words.
