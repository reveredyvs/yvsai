# Getting started

![The opening screen, with a turn in progress](images/working.png)

## Install

```bash
npm install -g yvsagent      # installs the `yvsai` command
yvsai --version
```

| Requirement | |
|---|---|
| System | Linux x86_64 with glibc 2.28 or newer (any mainstream distribution since 2019) |
| Launcher | Node.js 18 or newer |
| Optional | a Secret Service keyring for API keys (without one, keys go to a file only you can read) |
| Optional | a kernel with Landlock (5.13+) and user namespaces, for the sandbox |

The package is a compiled build. It carries `bwrap`, `rg`, an X server for
the private screen, and the embedding model used for memory recall with the
`llama-server` that runs it. `/deps` lists anything else a feature on this machine would need, and
`/deps install` offers to install it.

### From source

Python 3.10 or newer:

```bash
git clone https://github.com/reveredyvs/yvsai && cd yvsai
make dev
.venv/bin/yvsai
```

A source checkout does not carry the helpers the npm package ships (`bwrap`,
`rg`, the embedding model, an X server). `/deps` lists what is missing and
`/deps install` offers to install it. A source checkout does not update
itself; use `git pull`.

## Updates

While yvsai is open it asks npm for the newest release every ten minutes,
installs it in the background and says to restart. Several open terminals
share one check. Where npm's folder needs sudo it says the command instead. `/set updates notify` only tells you; `/set updates off`
never asks.

To upgrade by hand, run `yvsai update` from the shell, with the app open
or not, or `/update` inside it; `yvsai update --check` and `/update check`
only look. `npm install -g yvsagent` works too.

Versions below 0.4.0 were published as `yvsaicode`, which is deprecated and
does not update itself. Switch with
`npm uninstall -g yvsaicode && npm i -g yvsagent` (with `sudo` before each
where npm's global folder belongs to root). `~/.yvsai` is untouched.

To uninstall, run `npm uninstall -g yvsagent`. Your state in `~/.yvsai`
stays where it is. An upgrade never overwrites your settings, your memory,
your skills or your personality file.

## First start

On first start, yvsai asks how it should reach a model: a **subscription**
you already pay for, an **API key**, a **local model**, or **later**. Each
path ends with a model to pick, and `/setup` brings the same choices back
at any time.

```text
/model                        pick a model: a local one, or provider:model
/provider add openai          add a hosted preset; the key is asked for in-app
/subscription login           sign in with a plan you already pay for
/model pull <huggingface>     download a GGUF model from Hugging Face
/help                         every command, in one panel
```

Then type to chat:

- **Esc** stops the agent.
- **Shift+Tab** cycles the permission mode.
- **`/`** opens the command palette.
- **`?`** shows every key that applies right now.

## One prompt from the shell

```bash
yvsai -p "what does src/server.py do?"
git diff | yvsai -p "review this change"
yvsai -p - < prompt.txt
```

- **Output.** The answer goes to stdout and everything else to stderr.
- **Exit status.** `0` means an answer came back, `1` means none did,
  `2` means bad usage, and `130` means Ctrl-C.
- **Saved.** Every run is saved like any conversation and can be resumed
  later.
- **Piped input is data.** Input piped alongside a prompt is passed to
  the model as data, not as your instructions.
- **Nobody is there to approve.** The saved permission mode still
  applies, and any approval a command would ask for counts as
  unanswered.
