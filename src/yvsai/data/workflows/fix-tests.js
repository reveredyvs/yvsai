export const meta = {
  name: "fix-tests",
  description:
    "Make a failing test suite pass: failures grouped by root cause, a minimal fix for each in its own worktree, patches gated and applied in turn, the whole suite run again, and a review for weakened tests.",
  phases: ["Run", "Cluster", "Fix", "Apply", "Review"],
}


const given = typeof args === "string" ? { command: args } : args || {}
const command = String(given.command || "").trim()
const MAX_CLUSTERS = Math.max(1, Math.min(5, Number(given.max_clusters) || 5))
const ATTEMPTS = 2
const FAILURES = 50

const SUITE = {
  type: "object",
  properties: {
    command: { type: "string" },
    passed: { type: "boolean" },
    failures: {
      type: "array",
      maxItems: FAILURES,
      items: {
        type: "object",
        properties: {
          test: { type: "string" },
          file: { type: "string" },
          error: { type: "string" },
        },
        required: ["test", "error"],
      },
    },
  },
  required: ["command", "passed", "failures"],
}

const PATCH = {
  type: "object",
  properties: {
    fixed: { type: "boolean" },
    cause: { type: "string" },
    files_changed: { type: "array", items: { type: "string" } },
    touched_tests: { type: "boolean" },
    test_explanation: { type: "string" },
    rerun_passed: { type: "boolean" },
    diff: { type: "string" },
  },
  required: ["fixed", "files_changed", "touched_tests", "rerun_passed", "diff"],
}

const APPLIED = {
  type: "object",
  properties: {
    applied: { type: "array", items: { type: "string" } },
    not_applied: { type: "array", items: { type: "string" } },
    suite: SUITE,
  },
  required: ["applied", "suite"],
}

const runSuite = (label, extra) =>
  agent(
    (command
      ? `Run the test suite with: ${command}`
      : `Find how this repository runs its tests (a Makefile, package.json, ` +
        `pyproject.toml, the README) and run the whole suite`) +
      `. Change nothing. Answer with the command you ran, whether it ` +
      `passed, and each failing test: its name, its file and the first ` +
      `lines of its error.` +
      (extra || ""),
    { label, agentType: "general", schema: SUITE },
  )

// ---------------------------------------------------------------------
phase("Run")
const first = await runSuite("run the suite")
if (!first) throw new Error("the agent running the suite gave no answer, so nothing was fixed")
if (first.passed || first.failures.length === 0) {
  return `The suite passes (${first.command}); nothing to fix.`
}
log(`${first.failures.length} failing tests`)

// ---------------------------------------------------------------------
phase("Cluster")
// By the error's first line with its numbers, paths and quoted values taken out
const signature = (f) =>
  String(f.error || "")
    .split("\n")[0]
    .replace(/(["'`]).*?\1/g, "…")
    .replace(/\S*\/\S*/g, "…")
    .replace(/\d+/g, "N")
    .trim()
const clusters = []
for (const f of first.failures) {
  const key = signature(f) || f.file || f.test
  let c = clusters.find((k) => k.key === key)
  if (c === undefined) {
    c = { key, tests: [], errors: [], attempts: 0 }
    clusters.push(c)
  }
  c.tests.push(f.test)
  if (c.errors.length < 3) c.errors.push(`${f.test}: ${f.error}`)
}
clusters.sort((a, b) => b.tests.length - a.tests.length)
const tried = clusters.slice(0, MAX_CLUSTERS)
const skipped = clusters.slice(MAX_CLUSTERS)
tried.forEach((c, i) => {
  c.id = `C${i + 1}`
})
log(`${clusters.length} cause${clusters.length === 1 ? "" : "s"}; fixing ${tried.length}`)

function fixBrief(c, why) {
  return (
    `Fix one cause of failing tests, minimally.\n\nThe tests that fail ` +
    `this way:\n${c.tests.join("\n")}\n\nTheir errors:\n${c.errors.join("\n\n")}` +
    (why ? `\n\nAn earlier fix did not hold: ${why}` : "") +
    `\n\nFind the root cause in the code under test and change as little ` +
    `as you can, in as few files as you can. Never weaken, skip, delete or ` +
    `loosen a test to make it pass; if a test itself is wrong, change it ` +
    `only with a test_explanation saying why it was wrong. Run these tests ` +
    `again after your change. Answer with whether they pass now, the files ` +
    `you changed, whether you touched a test, and the whole change as a ` +
    `unified diff (git diff) in diff.`
  )
}

const fix = (c, why) => {
  c.attempts += 1
  return agent(fixBrief(c, why), {
    label: `fix ${c.id}${c.attempts > 1 ? ` (attempt ${c.attempts})` : ""}`,
    agentType: "general",
    isolation: "worktree",
    schema: PATCH,
  })
}

function gate(p) {
  if (!p) return "the agent gave no patch"
  if (!p.fixed || !p.rerun_passed) return "its tests did not pass after it"
  if (!String(p.diff || "").trim()) return "it carried no diff"
  if (p.touched_tests && !String(p.test_explanation || "").trim()) {
    return "it changed a test without saying why the test was wrong"
  }
  return ""
}

// ---------------------------------------------------------------------
phase("Fix")
const patches = await parallel(tried.map((c) => () => fix(c)))
const accepted = []
const rejected = []
tried.forEach((c, i) => {
  const why = gate(patches[i])
  if (why) rejected.push({ c, why })
  else accepted.push({ c, patch: patches[i] })
})

const applyBrief = (list) =>
  `Apply these patches to the working tree, one after another, in order, ` +
  `each with git apply (and a three-way apply where it does not apply ` +
  `cleanly). Skip one that will not apply and say so. Change nothing ` +
  `else. Then run the whole test suite` +
  (command ? ` with: ${command}` : "") +
  `, and answer with the ids applied, the ids not applied and the suite's ` +
  `result.\n\n` +
  list.map(({ c, patch }) => `=== ${c.id}\n${patch.diff}`).join("\n\n")

// ---------------------------------------------------------------------
phase("Apply")
let last = first
let applied = []
let notApplied = []
if (accepted.length) {
  const got = await agent(applyBrief(accepted), {
    label: "apply and run the suite",
    agentType: "general",
    schema: APPLIED,
  })
  if (!got) throw new Error("the agent applying the patches gave no answer; the working tree may hold some of them")
  applied = got.applied || []
  notApplied = got.not_applied || []
  last = got.suite
  const failing = new Set((last.failures || []).map((f) => f.test))
  const regressed = accepted.filter(({ c }) => applied.includes(c.id) && c.tests.some((t) => failing.has(t)))
  const again = regressed.filter(({ c }) => c.attempts < ATTEMPTS)
  if (again.length) {
    log(`${again.length} cause${again.length === 1 ? "" : "s"} still failing; one more attempt each`)
    const retries = await parallel(
      again.map(({ c }) => () => fix(c, "with every patch applied, its tests still fail in the whole suite")),
    )
    const second = []
    again.forEach(({ c }, i) => {
      const why = gate(retries[i])
      if (why) rejected.push({ c, why: `attempt ${c.attempts}: ${why}` })
      else second.push({ c, patch: retries[i] })
    })
    if (second.length) {
      const undo =
        `First take out each of these earlier patches with git apply -R:\n\n` +
        regressed
          .filter(({ c }) => second.some((s) => s.c === c))
          .map(({ c, patch }) => `=== ${c.id} (earlier)\n${patch.diff}`)
          .join("\n\n") +
        "\n\nThen: "
      const got2 = await agent(undo + applyBrief(second), {
        label: "apply the second attempts and run the suite",
        agentType: "general",
        schema: APPLIED,
      })
      if (!got2) throw new Error("the agent applying the second attempts gave no answer; the working tree may hold some of them")
      applied = [...new Set([...applied, ...(got2.applied || [])])]
      last = got2.suite
    }
  }
}

// ---------------------------------------------------------------------
phase("Review")
const review = applied.length
  ? await agent(
      `Review the working tree's uncommitted diff (git diff) for one thing: ` +
        `a test made weaker to pass — an assertion removed or loosened, a ` +
        `test skipped, deleted or marked expected to fail, an exception ` +
        `swallowed, a tolerance widened, a fixture changed to dodge the ` +
        `failure. Name each with its file and line. Change nothing.`,
      {
        label: "review for weakened tests",
        agentType: "reviewer",
        schema: {
          type: "object",
          properties: {
            weakened: { type: "boolean" },
            findings: {
              type: "array",
              items: {
                type: "object",
                properties: {
                  file: { type: "string" },
                  line: { type: "integer", minimum: 0 },
                  claim: { type: "string" },
                },
                required: ["file", "claim"],
              },
            },
          },
          required: ["weakened", "findings"],
        },
      },
    )
  : null

const still = (last.failures || []).length
const out = [
  last.passed || still === 0
    ? `The suite passes now (${last.command}).`
    : `${still} test${still === 1 ? "" : "s"} still fail (${last.command}).`,
  `${first.failures.length} failed at first, in ${clusters.length} cause${clusters.length === 1 ? "" : "s"}; ` +
    `${applied.length} patch${applied.length === 1 ? "" : "es"} applied.`,
]
for (const { c, why } of rejected) out.push(`- ${c.id} not applied: ${why} (${c.tests.length} tests)`)
for (const id of notApplied) out.push(`- ${id} would not apply to the working tree`)
if (skipped.length) {
  out.push(`- ${skipped.length} more cause${skipped.length === 1 ? "" : "s"} not attempted, past ${MAX_CLUSTERS}`)
}
if (review && review.weakened) {
  out.push("", "A test may have been weakened — read these before keeping the change:")
  for (const f of review.findings) out.push(`- ${f.file}${f.line ? `:${f.line}` : ""} — ${f.claim}`)
} else if (review) {
  out.push("", "The review found no weakened test.")
}
if (still) {
  out.push("", "Still failing:")
  for (const f of last.failures.slice(0, 20)) out.push(`- ${f.test}`)
}
out.push("", "The changes are uncommitted in the working tree.")
return out.join("\n")
