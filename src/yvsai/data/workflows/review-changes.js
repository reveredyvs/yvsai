export const meta = {
  name: "review-changes",
  description:
    "Review what changed for real defects: reviewers by dimension in parallel, findings merged, each checked by a skeptic, only the confirmed ones kept. Never edits.",
  phases: ["Scope", "Review", "Merge", "Verify", "Report"],
}


const given = typeof args === "string" ? { target: args } : args || {}
const target =
  String(given.target || "").trim() ||
  "the uncommitted changes (staged and not) and the commits on this branch that its upstream does not have"
// The most findings each reviewer may raise, and how many of the merged ones go
// to a skeptic.
const PER_REVIEWER = 8
const VERIFY_TOP = 12
// Under this many changed lines one reviewer and one skeptic do it all.
const SMALL = 20

const SEVERITY = ["high", "medium", "low"]
const CONFIDENCE = ["high", "medium", "low"]

const FINDINGS = {
  type: "object",
  properties: {
    findings: {
      type: "array",
      maxItems: PER_REVIEWER,
      items: {
        type: "object",
        properties: {
          id: { type: "string" },
          file: { type: "string" },
          line: { type: "integer", minimum: 0 },
          claim: { type: "string" },
          evidence: { type: "string" },
          severity: { enum: SEVERITY },
          confidence: { enum: CONFIDENCE },
          why_wrong: { type: "string" },
          repro_hint: { type: "string" },
        },
        required: ["file", "line", "claim", "evidence", "severity", "confidence", "why_wrong"],
      },
    },
  },
  required: ["findings"],
}

const VERDICT = {
  type: "object",
  properties: {
    verdict: { enum: ["confirmed", "refuted", "unsure"] },
    file: { type: "string" },
    line: { type: "integer", minimum: 0 },
    evidence: { type: "string" },
  },
  required: ["verdict", "evidence"],
}

const VERDICTS = {
  type: "object",
  properties: {
    verdicts: {
      type: "array",
      items: {
        type: "object",
        properties: {
          id: { type: "string" },
          verdict: { enum: ["confirmed", "refuted", "unsure"] },
          file: { type: "string" },
          line: { type: "integer", minimum: 0 },
          evidence: { type: "string" },
        },
        required: ["id", "verdict", "evidence"],
      },
    },
  },
  required: ["verdicts"],
}

const DIMENSIONS = [
  {
    key: "correctness",
    type: "reviewer",
    brief:
      "correctness and logic: wrong results, off-by-one errors, broken control flow, state that goes stale, a change that does not do what its code around it assumes",
  },
  {
    key: "errors",
    type: "reviewer",
    brief:
      "error handling and edge cases: empty, missing, huge or malformed input, a failure path that swallows or misreports an error, a resource left open, a race",
  },
  {
    key: "contract",
    type: "reviewer",
    brief:
      "API contracts and tests: a caller this change breaks, a signature or return shape that moved, a behaviour change with no test, a test that no longer checks what it claims",
  },
  {
    key: "security",
    type: "security-reviewer",
    brief:
      "security: injection, a path or a command built from input, a secret written or logged, a check that can be bypassed, a permission widened",
  },
]

// ---------------------------------------------------------------------
phase("Scope")
const scope = await agent(
  `Find exactly what is to be reviewed: ${target}. Use git (git status, ` +
    `git diff, git diff --stat, git log against the upstream) and read ` +
    `nothing else yet. Answer with every changed file's path, the number ` +
    `of changed lines (added plus removed) and two or three sentences ` +
    `saying what the change does. Change nothing.`,
  {
    label: "scope the changes",
    agentType: "explorer",
    schema: {
      type: "object",
      properties: {
        files: { type: "array", items: { type: "string" } },
        changed_lines: { type: "integer", minimum: 0 },
        summary: { type: "string" },
      },
      required: ["files", "changed_lines", "summary"],
    },
  },
)

if (!scope || !scope.files || scope.files.length === 0) {
  return `Nothing to review: no changed files were found for ${target}.`
}

const small = scope.changed_lines < SMALL
const files = scope.files.join("\n")
const dims = small ? [{ ...DIMENSIONS[0], brief: DIMENSIONS.map((d) => d.brief).join("; ") }] : DIMENSIONS

// ---------------------------------------------------------------------
phase("Review")
const raised = await parallel(
  dims.map((d) => () =>
    agent(
      `You are reviewing a code change for real defects in one dimension: ` +
        `${d.brief}.\n\nWhat changed: ${target}.\n${scope.summary}\n\nThe ` +
        `changed files:\n${files}\n\nRead the diff and the code round it. ` +
        `Raise at most ${PER_REVIEWER} findings, the most serious first, ` +
        `and only ones you can point at: the file, the line, the claim, ` +
        `the evidence in the code, how severe and how sure you are, and ` +
        `in why_wrong the strongest reason this finding might be wrong. ` +
        `Style, naming and taste are not findings. No finding is a fine ` +
        `answer. Never edit a file.`,
      { label: `review: ${d.key}`, agentType: d.type, schema: FINDINGS },
    ).then((got) =>
      (got && Array.isArray(got.findings) ? got.findings : []).map((f) => ({ ...f, dimension: d.key })),
    ),
  ),
)

// ---------------------------------------------------------------------
phase("Merge")
// One finding per file and five-line window; one raised by two dimensions is
// the same defect seen twice, which counts for it.
const merged = []
for (const f of raised.flat().filter(Boolean)) {
  const same = merged.find((m) => m.file === f.file && Math.abs((m.line || 0) - (f.line || 0)) <= 5)
  if (same === undefined) {
    merged.push({ ...f, dimensions: [f.dimension] })
    continue
  }
  if (!same.dimensions.includes(f.dimension)) same.dimensions.push(f.dimension)
  if (SEVERITY.indexOf(f.severity) < SEVERITY.indexOf(same.severity)) {
    Object.assign(same, { severity: f.severity, claim: f.claim, evidence: f.evidence, line: f.line })
  }
  if (CONFIDENCE.indexOf(f.confidence) < CONFIDENCE.indexOf(same.confidence)) same.confidence = f.confidence
}

function rank(f) {
  return (
    (3 - SEVERITY.indexOf(f.severity)) * 100 + f.dimensions.length * 10 + (3 - CONFIDENCE.indexOf(f.confidence))
  )
}
merged.sort((a, b) => rank(b) - rank(a))
merged.forEach((f, i) => {
  f.id = `F${i + 1}`
})
log(`${merged.length} findings after merging ${raised.flat().filter(Boolean).length}`)

if (merged.length === 0) {
  return `No findings in ${target} (${scope.files.length} files, ${scope.changed_lines} changed lines).`
}

const checked = merged.slice(0, VERIFY_TOP)
const unchecked = merged.length - checked.length

function shown(f) {
  return `${f.id} ${f.file}:${f.line} [${f.severity}] ${f.claim}\n  evidence: ${f.evidence}\n  might be wrong because: ${f.why_wrong || "-"}`
}

const SKEPTIC =
  `You are a skeptic checking a reviewer's finding against the code. Read ` +
  `the file at the line and what calls it. Refute it if the code shows it ` +
  `is not a defect, confirm it if the code shows it is, and say unsure ` +
  `otherwise. Either way give the evidence: the file, the line and what ` +
  `the code says. A verdict with no evidence counts for nothing. Never ` +
  `edit a file.`

// A verdict counts only with evidence in it.
const grounded = (v) => v && typeof v.evidence === "string" && v.evidence.trim() !== ""

// ---------------------------------------------------------------------
phase("Verify")
const verdicts = new Map()
if (small) {
  const got = await agent(`${SKEPTIC}\n\nThe findings, each by its id:\n${checked.map(shown).join("\n")}`, {
    label: "verify the findings",
    agentType: "explorer",
    schema: VERDICTS,
  })
  for (const v of (got && got.verdicts) || []) {
    if (!verdicts.has(v.id)) verdicts.set(v.id, [])
    verdicts.get(v.id).push(v)
  }
} else {
  const ask = (f, n) =>
    agent(`${SKEPTIC}\n\nThe finding:\n${shown(f)}`, {
      label: `verify ${f.id}${n > 1 ? " again" : ""}`,
      agentType: "explorer",
      schema: VERDICT,
    })
  await pipeline(
    checked,
    async (_, f) => {
      const first = await ask(f, 1)
      verdicts.set(f.id, [first])
      return first
    },
    async (first, f) => {
      // A second skeptic only where it matters or the first could not
      // say.
      if (f.severity !== "high" && !(first && first.verdict === "unsure")) return first
      const second = await ask(f, 2)
      verdicts.get(f.id).push(second)
      return second
    },
  )
}

const kept = []
let refuted = 0
let unsettled = 0
for (const f of checked) {
  const said = (verdicts.get(f.id) || []).filter(grounded)
  if (said.some((v) => v.verdict === "refuted")) refuted += 1
  else if (said.some((v) => v.verdict === "confirmed")) kept.push(f)
  else unsettled += 1
}

// ---------------------------------------------------------------------
phase("Report")
const lines = [
  `Review of ${target}: ${scope.files.length} files, ${scope.changed_lines} changed lines.`,
  `${kept.length} confirmed of ${merged.length} findings; ${refuted} refuted by a skeptic, ` +
    `${unsettled} not settled either way` +
    (unchecked ? `, ${unchecked} past the top ${VERIFY_TOP} not checked` : "") +
    ".",
]
if (kept.length === 0) {
  lines.push("", "No finding survived verification.")
}
for (const f of kept) {
  lines.push(
    "",
    `- [${f.severity}] ${f.file}:${f.line} — ${f.claim}`,
    `  raised by: ${f.dimensions.join(", ")}; confidence ${f.confidence}`,
    `  evidence: ${f.evidence}`,
  )
  if (f.repro_hint) lines.push(`  to see it: ${f.repro_hint}`)
}
lines.push("", "Nothing was edited.")
return lines.join("\n")
