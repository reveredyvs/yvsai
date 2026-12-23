# Models and providers

## Local models

- **`/model`** lists the GGUF models on this machine and loads one.
  yvsai starts, manages and stops `llama-server` for you.
- **`/server install`** downloads the llama.cpp build that runs best
  here: CUDA 13 or 12, ROCm, Vulkan, or CPU. It checks the build's
  checksum and runs it on your hardware before keeping it, and steps
  down to the next build if one does not run.
- **`/model pull <link>`** reads a Hugging Face link (`hf.co/owner/repo`
  or `owner/repo:Q4_K_M`). It lists every quantisation with its size and
  how it would fit your GPU and memory, then downloads and verifies the
  one you choose. Gated repositories take a token.
- **Every sampler and server option is a parameter**, set with `/set`
  and listed with `/params`:
  - Samplers: temperature, top-k, top-p, min-p, typical-p, top-n-sigma,
    XTC, DRY, mirostat and the rest.
  - Server: context size, GPU layers, MoE offload to the CPU, flash
    attention, KV cache types, speculative decoding with a draft model,
    and a vision projector.
- **`/model flags <line>`** takes a `llama-server` command line you already
  use and keeps it for that model, on top of the settings yvsai works out.
- **`/preset`** applies a tuned group of settings at once: `chat`,
  `coding`, `precise`, `creative` or `anti-loop`.
- **`/bench`** measures decode and prefill speed, and **`/restart`**
  applies server parameters.

## Hosted APIs

- **Twenty-three presets.** `/provider add` takes OpenAI, Anthropic, Google,
  xAI, DeepSeek, Mistral, Moonshot, Qwen, Z.ai, MiniMax, Cohere, Perplexity,
  Nous, OpenRouter, Groq, Cerebras, Together, Fireworks, DeepInfra,
  Hugging Face, Nebius, Ollama and LM Studio.
- **Any other endpoint.** Any endpoint that speaks the OpenAI shape
  works, given its base URL.
- **Keys** are asked for inside the app and kept in the OS keyring.
- **`/provider models`** lists what an endpoint serves, and **`/provider
  test`** checks the wiring before you rely on it.
- **`/provider route`** sets OpenRouter routing: provider order,
  allow-lists, quantisations, data collection and zero data retention.

## Subscription plans

`/subscription` lets you use the models of a plan you already pay for, without
an API key: Claude, ChatGPT, Google, Grok, Kimi, Devin or Meta.

**How it works.** The first sign-in downloads
[CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI), an open-source
program (MIT, about 21 MB), at a pinned version and checked against its
checksum. yvsai runs it on your machine, on `127.0.0.1` only, and talks to it
as it would to any API. You sign in on the vendor's own page in your browser,
so yvsai never sees your password. While a sign-in is open, the program also
listens on your network for the browser's reply. The sign-in is kept in
`~/.yvsai/subscription/`, on this machine.

> [!WARNING]
> This signs in through a client the vendor did not make. The vendor may refuse
> it or act on your account, and its terms are yours to accept. yvsai says so
> on a card before every sign-in, and nothing happens until you agree. An API
> key is the supported way to use a vendor's models from other programs.

| Command | What it does |
|---|---|
| `/subscription login <plan>` | sign in; without a plan, it lists them |
| `/subscription models` | the models your plans offer |
| `/subscription status` | what is running and who is signed in |
| `/subscription logout <plan>` | sign out and delete that sign-in |
| `/subscription stop` | stop the program |
| `/usage` | how much of each plan's limits is used |

Models appear as `subscription · vendor · model`. `/usage` shows the 5-hour and
weekly limits and when each starts again. The status line shows the plan in use
as `5h 52% · wk 71%`, a warning row appears at 80% and 95%, and a limit that is
used up is said in plain words with the time it resets.

## For every model

- **`/think`** changes reasoning effort, from `none` to `max`, with no
  restart.
- **Images.** `/img <path>` or Ctrl-V attaches an image for a vision
  model. Video frames are read with `ffmpeg` from your PATH.
- **`/advisor`** names a second model as a reviewer. The agent consults
  it at the moments that call for one: after repeated failures, and
  before it calls a large change done.
- **Context.** The status line shows how full the context window is, and
  `/context` breaks down what is using it.
- **Compaction.** Older turns are summarised automatically at 80% of the
  window, and the threshold is a setting. `/compact <instructions>`
  compacts by hand and keeps what you name.
