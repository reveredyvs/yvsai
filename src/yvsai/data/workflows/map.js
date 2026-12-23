export const meta = {
  name: "map",
  description:
    "Map a codebase: a scan, its subsystems named, each read in parallel with every claim cited, the citations checked, and one map assembled with where to start for three tasks.",
  phases: ["Scan", "Subsystems", "Read", "Check", "Assemble"],
}


const given = typeof args === "string" ? { focus: args } : args || {}
const focus = String(given.focus || "").trim()
const SUBSYSTEMS = 8
const FILES_EACH = 10
// Under this many source files one reader maps it all.
const SMALL = 30

const cited = { type: "object", properties: { claim: { type: "string" }, cite: { type: "string" } }, required: ["claim", "cite"] }

const DETAIL = {
  type: "object",
  properties: {
    name: { type: "string" },
    files: {
      type: "array",
      maxItems: FILES_EACH,
      items: {
        type: "object",
        properties: { path: { type: "string" }, role: { type: "string" } },
        required: ["path", "role"],
      },
    },
    interfaces: { type: "array", items: cited },
    depends_on: { type: "array", items: { type: "string" } },
    invariants: { type: "array", items: cited },
    gotchas: { type: "array", items: cited },
    how_to_test: { type: "string" },
  },
  required: ["name", "files", "depends_on"],
}

const TASKS = {
  type: "array",
  maxItems: 3,
  items: {
    type: "object",
    properties: { task: { type: "string" }, start: { type: "array", items: { type: "string" } } },
    required: ["task", "start"],
  },
}

const CITE_RULE =
  "Every claim carries a citation, path:line, to the code that shows it; a " +
  "claim you cannot cite is left out. Change nothing."

// ---------------------------------------------------------------------
phase("Scan")
const scan = await agent(
  `Scan this repository from its root${focus ? `, with the focus: ${focus}` : ""}. ` +
    `List its top-level folders with how many source files each holds, the ` +
    `languages, the manifests (package.json, pyproject.toml, Cargo.toml, a ` +
    `Makefile and their kind), the entry points, the files changed most in ` +
    `the recent git history, and the commands that build, test and run it ` +
    `as the repository itself says. Count source files, not data. Change ` +
    `nothing.`,
  {
    label: "scan",
    agentType: "explorer",
    schema: {
      type: "object",
      properties: {
        source_files: { type: "integer", minimum: 0 },
        languages: { type: "array", items: { type: "string" } },
        folders: {
          type: "array",
          items: {
            type: "object",
            properties: { path: { type: "string" }, files: { type: "integer", minimum: 0 } },
            required: ["path"],
          },
        },
        manifests: { type: "array", items: { type: "string" } },
        entry_points: { type: "array", items: { type: "string" } },
        churn: { type: "array", items: { type: "string" } },
        commands: {
          type: "object",
          properties: { build: { type: "string" }, test: { type: "string" }, run: { type: "string" } },
        },
      },
      required: ["source_files", "languages", "folders", "entry_points"],
    },
  },
)
if (!scan) throw new Error("the scan gave no answer, so there is nothing to map")

const scanText =
  `Languages: ${scan.languages.join(", ") || "-"}\n` +
  `Folders: ${scan.folders.map((f) => `${f.path}${f.files != null ? ` (${f.files})` : ""}`).join(", ") || "-"}\n` +
  `Entry points: ${scan.entry_points.join(", ") || "-"}\n` +
  `Most changed: ${(scan.churn || []).join(", ") || "-"}`

let subsystems = []
let tasks = []
let details = []

if (scan.source_files < SMALL) {
  // ---------------------------------------------------------------------
  phase("Read")
  const one = await agent(
    `Map this small repository whole.\n\n${scanText}\n\nName its parts ` +
      `(at most ${SUBSYSTEMS}) and for each its key files with their roles, ` +
      `its interfaces, which other parts it depends on, its invariants, its ` +
      `gotchas and how to test it; and name three tasks somebody new would ` +
      `likely do here with the files to start each from. ${CITE_RULE}`,
    {
      label: "map it whole",
      agentType: "explorer",
      schema: {
        type: "object",
        properties: { parts: { type: "array", maxItems: SUBSYSTEMS, items: DETAIL }, tasks: TASKS },
        required: ["parts", "tasks"],
      },
    },
  )
  details = (one && one.parts) || []
  tasks = (one && one.tasks) || []
  subsystems = details.map((d) => ({ name: d.name, purpose: "" }))
} else {
  // ---------------------------------------------------------------------
  phase("Subsystems")
  const named = await agent(
    `Divide this repository into at most ${SUBSYSTEMS} subsystems, along the ` +
      `boundaries its own code draws (packages, folders, layers), each with ` +
      `the paths it covers and one sentence of purpose. Then name three tasks ` +
      `somebody new would likely do here, with the files to start each from.` +
      `\n\n${scanText}\n\nRead only what you need to draw the lines. Change ` +
      `nothing.`,
    {
      label: "name the subsystems",
      agentType: "explorer",
      schema: {
        type: "object",
        properties: {
          subsystems: {
            type: "array",
            minItems: 1,
            maxItems: SUBSYSTEMS,
            items: {
              type: "object",
              properties: {
                name: { type: "string" },
                paths: { type: "array", items: { type: "string" } },
                purpose: { type: "string" },
              },
              required: ["name", "paths", "purpose"],
            },
          },
          tasks: TASKS,
        },
        required: ["subsystems", "tasks"],
      },
    },
  )
  if (!named) throw new Error("naming the subsystems gave no answer")
  subsystems = named.subsystems
  tasks = named.tasks || []
  const names = subsystems.map((s) => s.name).join(", ")

  // ---------------------------------------------------------------------
  phase("Read")
  details = await parallel(
    subsystems.map((s) => () =>
      agent(
        `Read one subsystem of this repository closely: ${s.name} — ` +
          `${s.purpose}\nIt covers: ${s.paths.join(", ")}\nThe other ` +
          `subsystems: ${names}\n\nName its key files (at most ${FILES_EACH}) ` +
          `with each one's role, its interfaces to the rest, which of the ` +
          `other subsystems it depends on (by their names above), the ` +
          `invariants it keeps, the gotchas a newcomer would hit, and how to ` +
          `test it. ${CITE_RULE}`,
        { label: `read ${s.name}`, agentType: "explorer", schema: DETAIL },
      ),
    ),
  )
}
details = details.filter(Boolean)
if (details.length === 0) throw new Error("no subsystem could be read, so there is no map")

// ---------------------------------------------------------------------
phase("Check")
const known = new Set(details.map((d) => d.name))
const paths = new Set()
for (const d of details) {
  for (const f of d.files) paths.add(f.path)
  for (const c of [...(d.interfaces || []), ...(d.invariants || []), ...(d.gotchas || [])]) {
    paths.add(String(c.cite).replace(/:\d+(-\d+)?$/, ""))
  }
}
for (const t of tasks) for (const p of t.start) paths.add(p)
const edges = []
for (const d of details) for (const to of d.depends_on) if (known.has(to) && to !== d.name) edges.push([d.name, to])

const check = await agent(
  `Check a map of this repository against the disk. Say which of these ` +
    `paths do not exist:\n${[...paths].join("\n")}\n\nand which of these ` +
    `dependencies are not real — nothing in the first imports, calls or ` +
    `reads the second:\n${edges.map(([a, b]) => `${a} -> ${b}`).join("\n") || "(none)"}` +
    `\n\nChange nothing.`,
  {
    label: "check the citations",
    agentType: "reviewer",
    schema: {
      type: "object",
      properties: {
        missing_paths: { type: "array", items: { type: "string" } },
        false_edges: {
          type: "array",
          items: {
            type: "object",
            properties: { from: { type: "string" }, to: { type: "string" } },
            required: ["from", "to"],
          },
        },
      },
      required: ["missing_paths", "false_edges"],
    },
  },
)
const missing = new Set((check && check.missing_paths) || [])
const falseEdge = new Set(((check && check.false_edges) || []).map((e) => `${e.from}\u0000${e.to}`))
const real = (cite) => !missing.has(String(cite).replace(/:\d+(-\d+)?$/, ""))
const kept = edges.filter(([a, b]) => !falseEdge.has(`${a}\u0000${b}`))
const dropped = { paths: 0, edges: edges.length - kept.length }
for (const d of details) {
  const before = d.files.length + [d.interfaces, d.invariants, d.gotchas].reduce((n, l) => n + (l || []).length, 0)
  d.files = d.files.filter((f) => !missing.has(f.path))
  d.interfaces = (d.interfaces || []).filter((c) => real(c.cite))
  d.invariants = (d.invariants || []).filter((c) => real(c.cite))
  d.gotchas = (d.gotchas || []).filter((c) => real(c.cite))
  const after = d.files.length + d.interfaces.length + d.invariants.length + d.gotchas.length
  dropped.paths += before - after
}

// ---------------------------------------------------------------------
phase("Assemble")
const purpose = new Map(subsystems.map((s) => [s.name, s.purpose || ""]))
const out = [`# Map${focus ? ` — ${focus}` : ""}`, "", scanText, ""]
out.push("## How the parts depend on each other", "")
const fromOf = new Map()
for (const [a, b] of kept) {
  if (!fromOf.has(a)) fromOf.set(a, [])
  fromOf.get(a).push(b)
}
for (const d of details) {
  const to = fromOf.get(d.name) || []
  out.push(`  [${d.name}]${to.length ? ` --> ${to.map((t) => `[${t}]`).join(" ")}` : ""}`)
}
out.push("", "## Subsystems", "", "| subsystem | purpose | key files |", "|---|---|---|")
for (const d of details) {
  const files = d.files.slice(0, 4).map((f) => f.path).join(", ")
  out.push(`| ${d.name} | ${(purpose.get(d.name) || "").replace(/\|/g, "/")} | ${files} |`)
}
for (const d of details) {
  out.push("", `### ${d.name}`, "")
  for (const f of d.files) out.push(`- ${f.path} — ${f.role}`)
  const said = [
    ["Interfaces", d.interfaces],
    ["Invariants", d.invariants],
    ["Gotchas", d.gotchas],
  ]
  for (const [head, list] of said) {
    if (list.length) {
      out.push(`${head}:`)
      for (const c of list) out.push(`- ${c.claim} (${c.cite})`)
    }
  }
  if (d.how_to_test) out.push(`Testing: ${d.how_to_test}`)
}
const goodTasks = tasks.map((t) => ({ ...t, start: t.start.filter((p) => !missing.has(p)) })).filter((t) => t.start.length)
if (goodTasks.length) {
  out.push("", "## Start here", "")
  for (const t of goodTasks) out.push(`- ${t.task}: ${t.start.join(", ")}`)
}
const cmds = scan.commands || {}
const ran = ["build", "test", "run"].filter((k) => cmds[k])
if (ran.length) {
  out.push("", "## Commands", "")
  for (const k of ran) out.push(`- ${k}: ${cmds[k]}`)
}
if (dropped.paths || dropped.edges) {
  out.push("", `(${dropped.paths} citations and ${dropped.edges} dependencies were dropped: the check could not find them.)`)
}
return out.join("\n")
