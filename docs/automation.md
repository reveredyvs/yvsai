# Planning and automation

- **Plan mode.** The agent writes a spec, then a plan, and nothing is
  written until you approve.
- **`/goal`** sets what a conversation is working towards, with checks
  the harness verifies before a goal counts as met. The todo list and
  the goal appear in the side column.
- **`/loop :<want>`** keeps the agent working toward a goal while you
  are away. `smart`, `endless`, a time limit and `yolo` are options. In
  a smart loop, a separate checker has to agree the work is done before
  the loop stops.
- **`/cron`** schedules tasks.
  - Each task carries its own permission mode and sandbox.
  - A task can be installed as a `systemd --user` timer or a launchd
    agent, so it runs with yvsai closed.
  - Results are told once, to the next terminal you type in.
- **Background jobs.** `bash` with `background=true`, or Ctrl-B on a
  running command. `/jobs` lists them, and each is announced exactly
  once when it finishes.
- **`/telegram`** pairs your phone by QR code. Approve commands, answer
  questions and chat from it; the phone and the terminal share one
  conversation.
