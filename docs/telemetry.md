# Telemetry and feedback

In short: a daily count and failure reports, under a random id. Never a prompt,
an answer, a file name or a key. The first start asks you, and nothing is sent
before that. `/telemetry off` or `DO_NOT_TRACK=1` turns it off at any time.

## Telemetry

yvsai tells its developer what is used and when it breaks, under a random
id that is not tied to you. The first start shows a card that says so and asks:
keep it on, failures only, or turn it off. Nothing is sent before that card has
been shown. Closing the card without choosing leaves it on.

- **What is sent.** Once a day, a count of each finished day: which
  commands and tools ran, how many succeeded or failed and the error's
  class; the provider by name where it is a built-in preset, and the
  model where it is a public model on a hosted preset — a model on a
  server on your own machine or network is `local`, never its name;
  plugins, MCP servers and skills by name
  where they ship with yvsai or come from a built-in marketplace; and the
  names of the settings you changed (the value only for fixed choices and
  switches). When yvsai fails — a crash, a turn that ended with nothing
  but a warning, or a provider error that may be its own (a request the
  provider could not read, a model it does not have, its server or the
  stream failing; never a refused key, a quota or a rate limit) — a
  report: the error's class, the places in yvsai's own code it went
  through, for a system error its code (`ENOENT 2`), and the provider
  and model named as above. The same
  failure is sent once a day at most, under "failures only" too. Once a
  day yvsai asks whether a failure it sent is known and fixed, sending
  only those failures' signatures, so it can tell you which version
  fixes it.
- **What is never sent.** A prompt, an answer, a file name, a path, a
  command's arguments, a key, an error's message, or the name of anything
  you made yourself — those are counted as `custom`.
- **What you can see.** `/telemetry` shows the level, today's counts and
  the first characters of the id; `/telemetry sent` lists every copy that
  left this machine and opens each one.
- **How to turn it off.** `/telemetry off` (or `/telemetry failures`),
  `DO_NOT_TRACK=1`, or `YVSAI_TELEMETRY=off`. Turning it off deletes the
  counts not yet sent, and reaches every terminal already open. Anything
  typed on the first start's card turns it off too. `/telemetry forget`
  asks the server to delete everything this id sent, feedback included
  (its replies can then no longer be read), deletes the copies kept here,
  then starts a new id.

Sub-agents, `yvsai -p` and scheduled runs count and send nothing.

## Other requests yvsai makes

These carry nothing about you or your work.

| Request | When | Turn it off |
|---|---|---|
| npm, for a newer release | every ten minutes while open, npm installs only | `/set updates off` |
| models.dev and OpenRouter, for the public lists of models and prices | once a day | `YVSAI_NO_SCOUT=1` |
| OSV, with the name and version of a new dependency | during a security review | `/security off` |

## Feedback

`/feedback <what happened>` sends a report to yvsai's developer, and you
see all of it first. The report is your words, the version, OS and
architecture, the provider and model (by name for a known provider and a
public model, `custom` otherwise), the first eight characters of the
session's id, the names of the settings you changed (a value only for a
setting with a fixed list of choices), a quick health check, the
failures this install reported in the last week (each by its kind and
where in yvsai's code it happened), and the tail of this session's
trace. The trace records event kinds, tool names
and outcomes; arguments and results pass through redaction, which
writes your home folder as `~`, puts placeholders for your login and
host name, and takes out emails, IP addresses, the query of a web
address and keys. It works by shape, so read the card. The whole report is shown on the approval
card before anything leaves. One answer on the card sends it without the
trace. Bare `/feedback` asks for the words.

A report gets a ticket number, and a ticket is a conversation.
`/feedback status` lists your tickets, each with its state (open, waiting
for more from you, fixed in a version, or won't fix) and its messages, and
`/feedback reply <number> <words>` answers on one of yours; answering on a
fixed ticket opens it again. A terminal checks once a day and tells you at
your next message when a ticket has a new answer or is fixed, with
`/update` where the fix is newer than your copy. When a failure this
install reported is fixed, you are told that too. The same words sent
twice in a day keep their first ticket.

The model can offer to send a report when you ask, or when it meets what
looks like a bug in yvsai. It always shows you the same card, even under
`/yolo`, and nothing is ever sent without it.
