export const meta = {
  name: "deep-research",
  description:
    "Research a question across sources: a plan from several perspectives, researchers in parallel, every kept claim re-fetched by a verifier, an answer written from verified claims alone with citations.",
  phases: ["Plan", "Search", "Gaps", "Merge", "Verify", "Write"],
}


const given = typeof args === "string" ? { question: args } : args || {}
const question = String(given.question || "").trim()
if (!question) {
  throw new Error(
    "deep-research needs a question: pass it as args, a string, or as {question: '...'}",
  )
}
// How many researchers each kind of question gets, how many claims are
// re-fetched, and how many of those get a second verifier.
const SPREAD = { fact: 1, comparison: 3, complex: 5 }
const VERIFY = Math.max(1, Math.min(15, Number(given.verify) || 10))
const SECOND = 3
const GAP_AGENTS = 2
const CLAIMS_EACH = 8

const SOURCES =
  "Prefer primary sources: the official documentation, the standard, the " +
  "paper, the maintainer's own words, the dataset. Avoid content farms, " +
  "SEO listicles and pages that copy other pages; when a page cites a " +
  "source, go to the source."

const CLAIMS = {
  type: "object",
  properties: {
    claims: {
      type: "array",
      maxItems: CLAIMS_EACH,
      items: {
        type: "object",
        properties: {
          claim: { type: "string" },
          quote: { type: "string" },
          url: { type: "string" },
          source_type: { enum: ["primary", "secondary", "other"] },
          date: { type: "string" },
        },
        required: ["claim", "quote", "url", "source_type"],
      },
    },
    gaps: { type: "array", items: { type: "string" } },
  },
  required: ["claims"],
}

const CHECK = {
  type: "object",
  properties: {
    found: { type: "boolean" },
    supports: { type: "boolean" },
    note: { type: "string" },
  },
  required: ["found", "supports"],
}

// ---------------------------------------------------------------------
phase("Plan")
const plan = await agent(
  `Plan research into this question, without researching it yet:\n\n` +
    `${question}\n\nSay how complex it is: fact (one thing to look up), ` +
    `comparison (a few things side by side) or complex (many parts). ` +
    `Then break it into subquestions, each from a different perspective ` +
    `(a practitioner, a critic, the history, the numbers, the people who ` +
    `would disagree) so that together they cover it, and for each say ` +
    `which kinds of source would answer it.`,
  {
    label: "plan",
    agentType: "researcher",
    schema: {
      type: "object",
      properties: {
        complexity: { enum: ["fact", "comparison", "complex"] },
        subquestions: {
          type: "array",
          minItems: 1,
          maxItems: 5,
          items: {
            type: "object",
            properties: {
              question: { type: "string" },
              perspective: { type: "string" },
              sources: { type: "string" },
            },
            required: ["question"],
          },
        },
      },
      required: ["complexity", "subquestions"],
    },
  },
)

const subs = (plan.subquestions || []).slice(0, SPREAD[plan.complexity] || 3)
log(`${plan.complexity}: ${subs.length} subquestion${subs.length === 1 ? "" : "s"}`)

function brief(sub) {
  return (
    `Research one part of a larger question.\n\nThe whole question: ` +
    `${question}\nYour part: ${sub.question}` +
    (sub.perspective ? `\nFrom the perspective of: ${sub.perspective}` : "") +
    (sub.sources ? `\nWhere answers are likely: ${sub.sources}` : "") +
    `\n\n${SOURCES}\n\nAnswer with at most ${CLAIMS_EACH} claims, each ` +
    `with a quote copied word for word from the page, the page's URL, ` +
    `whether it is a primary source, and its date where it has one. A ` +
    `claim with no quote you can copy is not a claim. Stay inside your ` +
    `part; other researchers cover the rest. In gaps, name what you could ` +
    `not find that the whole question needs.`
  )
}

const research = (sub, label) =>
  agent(brief(sub), { label, agentType: "researcher", schema: CLAIMS })

// ---------------------------------------------------------------------
phase("Search")
const found = await parallel(subs.map((s, i) => () => research(s, `search ${i + 1}: ${s.question}`)))

// ---------------------------------------------------------------------
phase("Gaps")
// One gap round at most, of at most two researchers: two rounds in all.
const gaps = [...new Set(found.filter(Boolean).flatMap((r) => r.gaps || []))]
  .map((g) => String(g).trim())
  .filter(Boolean)
  .slice(0, GAP_AGENTS)
const filled = gaps.length
  ? await parallel(gaps.map((g, i) => () => research({ question: g }, `gap ${i + 1}: ${g}`)))
  : []
if (gaps.length) log(`${gaps.length} gap${gaps.length === 1 ? "" : "s"} researched`)

// ---------------------------------------------------------------------
phase("Merge")
const norm = (s) =>
  String(s || "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim()
const claims = []
for (const c of [...found, ...filled].filter(Boolean).flatMap((r) => r.claims || [])) {
  if (!c || !c.claim || !c.url) continue
  const key = norm(c.claim)
  const same = claims.find((k) => k.key === key)
  if (same === undefined) {
    claims.push({ ...c, key, urls: [c.url] })
  } else if (!same.urls.includes(c.url)) {
    same.urls.push(c.url)
    if (same.source_type !== "primary" && c.source_type === "primary") {
      Object.assign(same, { quote: c.quote, url: c.url, source_type: "primary" })
    }
  }
}
// Primary and corroborated first: those are worth a verifier's fetch.
const weight = (c) => (c.source_type === "primary" ? 2 : 0) + Math.min(c.urls.length, 3)
claims.sort((a, b) => weight(b) - weight(a))
log(`${claims.length} distinct claims`)

if (claims.length === 0) {
  return `No claim with a quotable source was found for: ${question}`
}

const checked = claims.slice(0, VERIFY)
const unchecked = claims.slice(VERIFY)

const verify = (c, n) =>
  agent(
    `Check one claim against its source, independently: you have not seen ` +
      `the research that produced it. Fetch ${c.url} yourself and look for ` +
      `this quote, word for word:\n\n"${c.quote}"\n\nThe claim it is said ` +
      `to support: ${c.claim}\n\nfound is whether the quote is on the page; ` +
      `supports is whether the page, read in context, supports the claim. ` +
      `Change nothing.`,
    { label: `verify${n > 1 ? " again" : ""}: ${c.claim.slice(0, 60)}`, agentType: "researcher", schema: CHECK },
  )

// ---------------------------------------------------------------------
phase("Verify")
const passes = (v) => v && v.found === true && v.supports === true
const twice = new Set(checked.filter((c) => c.urls.length === 1).slice(0, SECOND))
const results = await pipeline(
  checked,
  async (_, c) => [await verify(c, 1)],
  async (said, c) => (passes(said[0]) && twice.has(c) ? [...said, await verify(c, 2)] : said),
)
const verified = []
const dropped = []
checked.forEach((c, i) => {
  const said = results[i]
  if (Array.isArray(said) && said.length && said.every(passes)) verified.push(c)
  else dropped.push(c)
})
log(`${verified.length} of ${checked.length} claims verified`)

// ---------------------------------------------------------------------
phase("Write")
const numbered = verified.map((c, i) => `[${i + 1}] ${c.claim} (quote: "${c.quote}")`).join("\n")
const answer = verified.length
  ? await agent(
      `Answer this question from the verified claims below and nothing ` +
        `else: add no fact they do not hold, and say plainly where they do ` +
        `not answer part of it.\n\nThe question: ${question}\n\nThe ` +
        `verified claims, numbered:\n${numbered}\n\nCite every sentence ` +
        `that uses a claim with its number in brackets, like [2]. Write ` +
        `prose a person will read; do not use any tool.`,
      { label: "write the answer", agentType: "general" },
    )
  : null

const out = [answer || `No claim survived verification, so there is no answer to give for: ${question}`, "", "Sources:"]
verified.forEach((c, i) => out.push(`[${i + 1}] ${c.url}${c.date ? ` (${c.date})` : ""}`))
if (dropped.length) {
  out.push("", `Dropped, not verified at their source (${dropped.length}):`)
  for (const c of dropped) out.push(`- ${c.claim} — ${c.url}`)
}
if (unchecked.length) {
  out.push("", `Not checked, past the top ${VERIFY} (${unchecked.length}); none was used.`)
}
return out.join("\n")
