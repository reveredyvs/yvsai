// The harness a workflow runs in, as `node -e` with the script last.
//
// agent(), parallel() and pipeline() call back over a pipe, one JSON object
// a line, both ways:
//
//   yvsai -> node   {"t":"start","args":...,"source":"...",
//                    "budget":N,"spent":N}               once, first
//                   {"t":"reply","id":N,"value":...,"spent":N}
//                   {"t":"reply","id":N,"error":"..."}  a refusal
//   node -> yvsai   {"t":"agent","id":N,"prompt":"...","opts":{...}}
//                   {"t":"workflow","id":N,"name":"...","args":...}
//                   {"t":"phase","title":"..."}
//                   {"t":"log","text":"..."}
//                   {"t":"done","value":...}            the return value
//                   {"t":"fail","error":"..."}          the run failed
//
// The context holds the workflow API and nothing else. node:vm is not a
// security boundary: Node itself runs inside a fence.

import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";
import vm from "node:vm";

const MAX_ITEMS = 4096;
const ERROR_CHARS = 4000;

let finished = false;
function send(msg) {
  process.stdout.write(JSON.stringify(msg) + "\n");
}
function end(msg) {
  if (finished) return;
  finished = true;
  process.stdout.write(JSON.stringify(msg) + "\n", () => process.exit(0));
}

// A promise rejected and never awaited is the script's business, not a crash of
// the harness
process.on("unhandledRejection", () => {});

// Run as `node --input-type=module -e <this file's text> <script>`, so the
// script is the last word (`core/workflow.py` says why).
const scriptPath = process.argv[process.argv.length - 1];
const pending = new Map();
let nextId = 0;
let currentPhase;
// The token budget, as the start says it and every reply moves it.
let budgetTotal = null;
let spent = 0;

const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
let started = false;
rl.on("line", (line) => {
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    return;
  }
  if (msg && msg.t === "start" && !started) {
    started = true;
    if (typeof msg.budget === "number") budgetTotal = msg.budget;
    if (typeof msg.spent === "number") spent = msg.spent;
    begin(msg);
  } else if (msg && msg.t === "reply") {
    if (typeof msg.spent === "number") spent = msg.spent;
    const p = pending.get(msg.id);
    if (!p) return;
    pending.delete(msg.id);
    if (typeof msg.error === "string") p.reject(new Error(msg.error));
    else p.resolve(msg.value === undefined ? null : msg.value);
  }
});
rl.on("close", () => process.exit(0));

const OPTS = [
  "label",
  "phase",
  "schema",
  "model",
  "effort",
  "agentType",
  "isolation",
  "stallMs",
];

function ask(msg) {
  const id = ++nextId;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    send({ ...msg, id });
  });
}

function items(list, what) {
  if (!Array.isArray(list)) throw new TypeError(`${what} takes an array`);
  if (list.length > MAX_ITEMS) {
    throw new RangeError(
      `${what} takes at most ${MAX_ITEMS} items, not ${list.length}`,
    );
  }
  return list;
}

function phase(title) {
  currentPhase = String(title);
  send({ t: "phase", title: currentPhase });
}

function log(message) {
  send({ t: "log", text: String(message) });
}

const say = (...parts) => log(parts.map((p) => String(p)).join(" "));

const budget = Object.freeze({
  get total() {
    return budgetTotal;
  },
  spent: () => spent,
  remaining: () =>
    budgetTotal === null ? Infinity : Math.max(0, budgetTotal - spent),
});

// Laid into every context before the script
const GUARD = `(() => {
  const why = (what) => new Error(
    what + " is not available in a workflow: a run can be resumed, " +
    "which replays its agents' answers in order, and this reads " +
    "differently every time. Pass what you need in args instead.");
  const D = Date;
  globalThis.Date = new Proxy(D, {
    apply() { throw why("Date()"); },
    construct(target, list, newTarget) {
      if (list.length === 0) throw why("new Date() with no argument");
      return Reflect.construct(target, list, newTarget);
    },
    get(target, key, recv) {
      if (key === "now") return () => { throw why("Date.now()"); };
      return Reflect.get(target, key, recv);
    },
  });
  Math.random = () => { throw why("Math.random()"); };
})()`;

// Each script has a context of its own its API handing values over as objects
// of that context's realm.
function makeContext(depth) {
  const ctx = vm.createContext({});
  vm.runInContext(GUARD, ctx);
  const fromJSON = vm.runInContext("(s) => JSON.parse(s)", ctx);
  const own = (v) => fromJSON(JSON.stringify(v === undefined ? null : v));

  function agent(prompt, opts) {
    if (typeof prompt !== "string") {
      return Promise.reject(
        new TypeError("agent(prompt, opts): prompt must be a string"),
      );
    }
    if (budgetTotal !== null && spent >= budgetTotal) {
      return Promise.reject(
        new Error(
          `the run's token budget of ${budgetTotal} is spent ` +
            `(${spent} so far), so no new agent starts`,
        ),
      );
    }
    const given = opts && typeof opts === "object" ? opts : {};
    const clean = {};
    for (const k of OPTS) {
      if (given[k] !== undefined) clean[k] = given[k];
    }
    if (clean.phase === undefined && currentPhase !== undefined) {
      clean.phase = currentPhase;
    }
    let wire;
    try {
      wire = JSON.parse(JSON.stringify(clean));
    } catch (e) {
      return Promise.reject(new TypeError("agent() options must be JSON"));
    }
    return ask({ t: "agent", prompt, opts: wire }).then(own);
  }

  async function parallel(thunks) {
    items(thunks, "parallel()");
    return Promise.all(
      thunks.map(async (th) => {
        try {
          return await th();
        } catch {
          return null;
        }
      }),
    );
  }

  async function pipeline(list, ...stages) {
    items(list, "pipeline()");
    return Promise.all(
      list.map(async (item, index) => {
        let prev = item;
        for (const stage of stages) {
          try {
            prev = await stage(prev, item, index);
          } catch {
            return null;
          }
        }
        return prev;
      }),
    );
  }

  async function workflow(name, args) {
    if (depth >= 1) {
      throw new Error(
        "workflow() runs one level deep: a workflow started by " +
          "workflow() cannot start another",
      );
    }
    if (typeof name !== "string" || !name) {
      throw new TypeError("workflow(name, args): name must be a string");
    }
    let wire;
    try {
      wire = args === undefined ? undefined : JSON.parse(JSON.stringify(args));
    } catch {
      throw new TypeError("workflow() args must be JSON");
    }
    const msg = { t: "workflow", name };
    if (wire !== undefined) msg.args = wire;
    const got = await ask(msg);
    if (!got || typeof got.source !== "string") {
      throw new Error(`the workflow ${name} could not be read`);
    }
    const value = await runBody(
      got.source,
      wire,
      String(got.name || name),
      depth + 1,
    );
    return own(value);
  }

  const console = Object.freeze({
    log: say,
    info: say,
    warn: say,
    error: say,
  });
  Object.assign(ctx, {
    agent,
    parallel,
    pipeline,
    phase,
    log,
    budget,
    workflow,
    console,
  });
  return { ctx, own };
}

function fail(e) {
  let text = e && e.stack ? String(e.stack) : String(e);
  if (e && e.name && !text.startsWith(e.name)) text = `${e.name}: ${text}`;
  end({ t: "fail", error: text.slice(0, ERROR_CHARS) });
}

async function runBody(source, args, filename, depth) {
  if (source.startsWith("#!")) source = "//" + source.slice(2);
  source = source.replace(
    /^((?:\s|\/\/[^\n]*\n|\/\*[\s\S]*?\*\/|["']use strict["'];?)*)export\s+const\s+meta\b/,
    "$1const meta",
  );
  const { ctx, own } = makeContext(depth);
  ctx.args = args === undefined ? undefined : own(args);
  const script = new vm.Script(`(async function () {\n${source}\n})`, {
    filename,
    lineOffset: -1,
  });
  const fn = script.runInContext(ctx);
  return await fn();
}

async function begin(start) {
  let source = start.source;
  if (typeof source !== "string") {
    try {
      source = readFileSync(scriptPath, "utf8");
    } catch (e) {
      fail(new Error(`the script could not be read (${e.code || e})`));
      return;
    }
  }
  const name = typeof start.name === "string" ? start.name : scriptPath;
  let value;
  try {
    value = await runBody(source, start.args, name, 0);
  } catch (e) {
    fail(e);
    return;
  }
  let text;
  try {
    text = JSON.stringify(value === undefined ? null : value);
  } catch (e) {
    fail(new TypeError(`the workflow's return value is not JSON (${e})`));
    return;
  }
  end({ t: "done", value: JSON.parse(text === undefined ? "null" : text) });
}
