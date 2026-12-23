# Memory

- **Pages.** Memory is markdown pages: some about you, shared across
  projects, and some about each project. A page says what is true, why,
  and how to apply it. The prompt lists every page with a one-line
  description, and the model opens a page when it bears on the task.
- **Recall by keyword and by meaning.** A full-text index, plus a small
  local embedding model that runs on the CPU, bring a relevant page into
  the turn without being asked.
  - The model and the CPU `llama-server` that runs it ship with yvsai
    (the server needs glibc 2.35; on an older system recall reads
    words alone until `/server install`).
- **Corrections stick.** A correction or preference you type is saved in
  your words as you type it. `/remember <text>` records anything in one
  line, and every write is announced on screen.
- **The memory pass.** `/dream` reads past conversations in two stages:
  1. A reader extracts candidates. A claim that you said something has
     to quote your actual words.
  2. A consolidator writes, edits, renames or forgets pages, within
     guards: pinned pages are never touched, an edit cannot gut a page,
     and a page about you needs your own words behind it.

  Every page records the conversations it came from, and any of them can
  be opened. Once a typed `/dream` has caught a project up, the pass
  runs daily there. `/dream model` picks the model it uses, and
  `/dream undo` reverts a pass.
- **Lessons.** Lessons are learned mechanically from commands that failed
  and were then fixed (`/lessons`). The model never writes a lesson, and
  a refused command teaches nothing.
- **Changes while you were away.** When you come back after a while,
  yvsai tells the agent what changed in the folder: the branch, and the
  files edited, added or deleted.
