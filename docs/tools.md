# Tools

The model works through more than seventy tools. A core kit of about
thirty rides in every request; the rest are loaded by name when they are needed. That keeps the
prompt small, because tool choice degrades as the list grows.

| Area | Tools |
|---|---|
| Shell and files | `bash`, `read_file`, `write_file`, `edit_file`, `grep`, `glob`, `list_dir`, `view_media` |
| Research | `web_search`, `fetch`, `session_search`, `project_doc` |
| Thinking and planning | `compute`, `todo`, `goal`, scratch pad, `spec_write`, `plan_write` |
| Working with you | `ask_user`, `present_file`, `remote_message_user` |
| Memory | `memory_read`, `memory_write`, `memory_search` and the rest |
| Agents and peers | `subagent_spawn`, `subagent_wait`, `subagent_message`, `peer_message` and the rest |
| Scheduling and jobs | `cron_create`, `install_timer`, `job_status`, `job_watch`, `job_kill` |
| Extending | `skill_load`, `skill_install`, `mcp_install`, `mcp_login`, `plugin_install` |
| Code intelligence | `lsp`, through a plugin's language server |
| Workflows | `workflow_run`, `workflow_status`, `workflow_stop` |
| Desktop | `screen_open`, `screen_look`, `screen_act` |
| Privilege | `sudo_request` |

A few in detail:

- **`bash`** — a command that outlives its timeout moves to a background
  job instead of being killed, and Ctrl-B does the same by hand.
- **`edit_file`** — the approval card shows the exact diff the edit will
  make, and asks again if the file changes while you decide.
- **`fetch`** — turns HTML and PDFs into text and pages long documents.
  It checks every redirect, flags local and private addresses, and reads
  a GitHub file page as the raw file.
- **`web_search`** — searches the web, and an answer built on the results
  ends with its sources.
- **`compute`** — exact arithmetic, symbolic maths and physical
  constants.

Every tool describes its own result, so the transcript says what a
search found, or how a build ended, instead of dumping output. `/tools
off` turns tools off for a session, and `/rag <folder>` adds retrieval
over a folder.
