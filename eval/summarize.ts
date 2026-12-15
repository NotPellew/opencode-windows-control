// Summarize eval/results.jsonl as a Markdown table: one row per task, a column group per label.
import { readFileSync } from "node:fs"
import { parseArgs } from "node:util"

const { values } = parseArgs({
  options: {
    file: { type: "string", default: "eval/results.jsonl" },
    labels: { type: "string" },
    model: { type: "string" },
  },
})

interface Row {
  label: string
  model?: string
  task: string
  success: boolean
  seconds?: number
  steps?: number
  toolCalls?: number
  tokensIn?: number
  firstActionSeconds?: number
}

const rows: Row[] = []
let skipped = 0
for (const line of readFileSync(values.file!, "utf8").split(/\r?\n/)) {
  if (!line.trim()) continue
  try {
    const r = JSON.parse(line)
    if (typeof r?.label !== "string" || typeof r?.task !== "string") throw new Error("shape")
    rows.push(r)
  } catch {
    skipped++
  }
}

const used = values.model ? rows.filter((r) => r.model === values.model) : rows
const unique = (xs: string[]) => [...new Set(xs)]
const labels = values.labels ? values.labels.split(",").map((s) => s.trim()) : unique(used.map((r) => r.label))
const tasks = unique(used.map((r) => r.task))

function median(xs: (number | undefined)[]): string {
  const v = xs.filter((x): x is number => typeof x === "number" && Number.isFinite(x)).sort((a, b) => a - b)
  if (!v.length) return "–"
  const m = v.length >> 1
  const x = v.length % 2 ? v[m]! : (v[m - 1]! + v[m]!) / 2
  return String(Math.round(x * 10) / 10)
}

const cols = ["pass", "s", "steps", "calls", "tok in", "1st act s"]
const header = ["task", ...labels.flatMap((l) => cols.map((c) => `${l} ${c}`))]
const lines = [`| ${header.join(" | ")} |`, `|${header.map((_, i) => (i ? " ---: " : " --- ")).join("|")}|`]

for (const task of tasks) {
  const cells = labels.flatMap((label) => {
    const g = used.filter((r) => r.task === task && r.label === label)
    if (!g.length) return cols.map(() => "–")
    return [
      `${g.filter((r) => r.success).length}/${g.length}`,
      median(g.map((r) => r.seconds)),
      median(g.map((r) => r.steps)),
      median(g.map((r) => r.toolCalls)),
      median(g.map((r) => r.tokensIn)),
      median(g.map((r) => r.firstActionSeconds)),
    ]
  })
  lines.push(`| ${task} | ${cells.join(" | ")} |`)
}
console.log(lines.join("\n"))
console.log()

for (const label of labels) {
  const g = used.filter((r) => r.label === label)
  const pct = g.length ? Math.round((100 * g.filter((r) => r.success).length) / g.length) : 0
  console.log(`${label}: ${g.filter((r) => r.success).length}/${g.length} passed (${pct}%), ${g.length} runs`)
}
if (skipped) console.error(`skipped ${skipped} malformed line(s)`)
