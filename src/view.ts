// A short view of a Windows-MCP Snapshot for the model: the focused window's
// elements and the names of the other open windows, without the header tables,
// the taskbar or other windows' trees. Pure, so it is testable offline.
//
// A full Snapshot of a typical desktop is about 6,000 characters; the model
// mostly needs the window it works in. It switches windows with App, and the
// view after that action shows the new window.
import { snapshotText } from "./risk.ts"

const TREE_LINE = /^([│├└─ ]*)(.*)$/
const TOP_WINDOW = /^[├└]── window "(.*)"\s*$/

export interface WindowInfo {
  readonly name: string
  readonly handle: number
}

function tableRows(lines: readonly string[], heading: string): WindowInfo[] {
  const start = lines.findIndex((l) => l.trim() === heading)
  if (start < 0) return []
  const rows: WindowInfo[] = []
  // Heading, column names, dashes, then one row per window until a blank line.
  for (const row of lines.slice(start + 3)) {
    const m = /^\s*(.*?)\s{2,}\d+\s+\S+\s+\d+\s+\d+\s+(\d+)\s*$/.exec(row)
    if (!m) break
    rows.push({ name: m[1] ?? "", handle: Number(m[2]) })
  }
  return rows
}

const tableNames = (lines: readonly string[], heading: string) => tableRows(lines, heading).map((r) => r.name)

/** The focused window first, then the other open windows, with their handles. */
export function windowList(output: unknown): WindowInfo[] {
  const lines = snapshotText(output).split(/\r?\n/)
  return [...tableRows(lines, "Focused Window:"), ...tableRows(lines, "Opened Windows:")]
}

/**
 * The window an open call produced: a window that was not there before, or one
 * whose title changed (a new tab in a browser window that was already open).
 */
export function openedWindow(before: readonly WindowInfo[], after: readonly WindowInfo[]): WindowInfo | undefined {
  const old = new Map(before.map((w) => [w.handle, w.name]))
  return after.find((w) => w.name !== "" && !old.has(w.handle)) ?? after.find((w) => w.name !== "" && old.has(w.handle) && old.get(w.handle) !== w.name)
}

export function compactView(output: unknown): string {
  const text = snapshotText(output)
  const lines = text.split(/\r?\n/)
  const focused = tableNames(lines, "Focused Window:")[0]
  const open = tableNames(lines, "Opened Windows:").filter((name) => name !== focused)

  const treeStart = lines.findIndex((l) => l.trim() === "UI Tree:")
  if (treeStart < 0) return text.trim()
  const elements: string[] = []
  const notes: string[] = []
  let inFocused = false
  let afterTree = false
  for (const line of lines.slice(treeStart + 1)) {
    if (line.trim() === "desktop") continue
    if (afterTree) {
      if (line.trim()) notes.push(line.trim())
      continue
    }
    const window = TOP_WINDOW.exec(line)
    if (window) {
      inFocused = window[1] === focused
      continue
    }
    if (line.trim() === "") {
      afterTree = true
      continue
    }
    if (!inFocused) continue
    const [, prefix = "", rest = ""] = TREE_LINE.exec(line) ?? []
    // Each tree level is four characters; the window's children are level 2.
    const depth = Math.max(0, Math.round(prefix.length / 4) - 2)
    elements.push("  ".repeat(depth) + rest)
  }

  const out = [`Focused window: ${focused ?? "(none)"}`]
  if (open.length > 0) out.push(`Other windows: ${open.join(" | ")}`)
  if (focused !== undefined) {
    out.push(elements.length > 0 ? `Elements of "${focused}":` : `No elements listed for "${focused}".`)
    out.push(...elements)
  }
  out.push(...notes)
  return out.join("\n")
}
