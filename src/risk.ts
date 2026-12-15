// Decides which Windows-MCP calls need the person's confirmation before they run.
// Pure functions only, so every rule is testable without Windows or OpenCode.
//
// The rule for every call, in order:
// 1. Tools and modes that only read (Snapshot, Wait, FileSystem read, ...) run.
// 2. Tools and modes that are hard to take back (PowerShell, file and registry writes,
//    ending processes, starting executables, drag and drop) always ask.
// 3. Pointer and keyboard input asks when its target or the focused window makes it
//    risky: a button named Send/Löschen, Enter in a chat app, Delete in File Explorer.
//    A click whose target is not on the latest Snapshot asks when a risky element is
//    close by, or when the session has no Snapshot at all.
// 4. Any tool or mode not listed here asks, so a newer Windows-MCP cannot add an
//    unchecked way to change the computer.

export interface Element {
  readonly window: string
  readonly x: number
  readonly y: number
  readonly type: string
  readonly name: string
  /** The `[#N]` label Windows-MCP shows; `Click(label=N)` acts on this element. */
  readonly label?: number
  /** Shown with `[selected]`: the chosen list item, tab or radio button. */
  readonly selected: boolean
}

/** What the latest Snapshot showed. */
export interface Screen {
  readonly elements: readonly Element[]
  /** Name of the window with keyboard focus, if the Snapshot listed one. */
  readonly focused?: string
}

export const NO_SCREEN: Screen = { elements: [] }

export type Verdict = { readonly risky: false } | { readonly risky: true; readonly summary: string }

const SAFE: Verdict = { risky: false }

const risky = (summary: string): Verdict => ({ risky: true, summary })

// Words on a button or in typed text that mean an action is hard to take back.
// English and German, because work machines often run a German Windows.
const RISKY_WORDS = [
  "send", "sending", "submit", "delete", "deleting", "remove", "erase", "trash", "buy", "purchase",
  "pay", "checkout", "check out", "place order", "order now", "transfer", "publish", "post", "tweet",
  "confirm", "unsubscribe", "uninstall", "format", "sign out", "log out", "reset", "empty",
  "permanently", "reply all", "forward", "approve", "reject", "merge", "deploy", "share",
  "senden", "absenden", "abschicken", "löschen", "entfernen", "kaufen", "bestellen", "bezahlen",
  "zahlungspflichtig", "überweisen", "veröffentlichen", "bestätigen", "abmelden", "deinstallieren",
  "zurücksetzen", "leeren", "endgültig", "allen antworten", "weiterleiten", "freigeben", "teilen",
  "genehmigen", "ablehnen", "papierkorb", "recycle bin",
]

const RISKY_PATTERN = new RegExp(
  `(?<![\\p{L}\\p{N}])(${RISKY_WORDS.map((w) => w.replace(/\s+/g, "\\s+")).join("|")})(?![\\p{L}\\p{N}])`,
  "iu",
)

// Controls whose names contain a risky word but only clear an input field or formatting.
const HARMLESS_PHRASES =
  /\b(eingabe löschen|formatierung löschen|suche löschen|suchfeld leeren|clear entry|clear formatting|clear search|clear all formatting)\b/giu

export function riskyWord(text: string): string | undefined {
  return RISKY_PATTERN.exec(text.replace(HARMLESS_PHRASES, ""))?.[1]
}

// Windows where no click is hard to take back.
const HARMLESS_WINDOW = /^(rechner|calculator)$/i

function riskyElement(e: Element): boolean {
  return !HARMLESS_WINDOW.test(e.window) && riskyWord(e.name) !== undefined
}

// Apps where pressing Enter usually sends a message, or Delete deletes one.
const MESSAGING_WINDOW = /teams|outlook|slack|whatsapp|signal|telegram|discord|thunderbird|\bmail\b|e-mail|posteingang|inbox|\bchat\b/i

// Fields where Enter usually sends what was typed, in any app or web page.
const MESSAGE_FIELD = /nachricht|message|compose|antwort|reply|\bchat\b|kommentar|comment/i

// Windows where Delete deletes files: File Explorer and the desktop itself.
const FILE_WINDOW = /datei-explorer|file explorer|program manager/i

// Shortcuts that send, close without saving, delete past the recycle bin, run
// arbitrary commands or lock the machine, wherever they are pressed.
// Modifiers are sorted, see `normalizeShortcut`.
const RISKY_SHORTCUTS = new Map<string, string>([
  ["alt+f4", "closes the window, possibly without saving"],
  ["ctrl+enter", "sends in many mail and chat apps"],
  ["ctrl+shift+enter", "sends or submits in many apps"],
  ["alt+s", "sends in Outlook"],
  ["shift+delete", "deletes permanently, bypassing the recycle bin"],
  ["ctrl+shift+delete", "clears browser data"],
  ["win+r", "opens the Run dialog for arbitrary commands"],
  ["win+x", "opens the power user menu"],
  ["win+l", "locks the computer"],
  ["ctrl+alt+delete", "opens the security screen"],
])

// Shortcuts that are risky only in some windows.
const FILE_WINDOW_SHORTCUTS = new Map<string, string>([
  ["delete", "deletes the selected files"],
  ["ctrl+d", "deletes the selected files"],
])
const MESSAGING_SHORTCUTS = new Map<string, string>([
  ["enter", "may send the message"],
  ["delete", "may delete the message"],
  ["ctrl+d", "may delete the message"],
])

const MODIFIER_ORDER = ["ctrl", "alt", "shift", "win"]
const ALIASES: Record<string, string> = {
  control: "ctrl",
  strg: "ctrl",
  windows: "win",
  super: "win",
  meta: "win",
  cmd: "win",
  return: "enter",
  eingabe: "enter",
  del: "delete",
  entf: "delete",
  esc: "escape",
  pgup: "pageup",
  pgdn: "pagedown",
  "page up": "pageup",
  "page down": "pagedown",
  umschalt: "shift",
}

export function normalizeShortcut(shortcut: string): string {
  const keys = shortcut
    .toLowerCase()
    .split("+")
    .map((k) => k.trim())
    .filter((k) => k.length > 0)
    .map((k) => ALIASES[k] ?? k)
  const modifiers = MODIFIER_ORDER.filter((m) => keys.includes(m))
  const rest = keys.filter((k) => !MODIFIER_ORDER.includes(k))
  return [...modifiers, ...rest].join("+")
}

// Windows-MCP 0.9 prints the UI tree as
//   desktop
//   ├── window "Downloads – Datei-Explorer"
//   │   ├── [#22] (800,472) listenelement "report.txt"  [action: click]  [selected]
//   │   ├── menüleiste "Systemmenü"
//   │   │   └── [#3] (103,103) menüelement "Systemmenü"  [action: click]
// and older versions as
//   window "Inbox - Outlook"
//   ├── (812,64) button "Send"  [action: click] focused
// Line breaks inside names are escaped, so every element is one line.
const WINDOW_LINE = /^[│├└─\s]*window "(.*)"\s*$/
// Control types are localized and may have spaces ("list item", "menu item").
const ELEMENT_LINE = /^[│├└─\s]*(?:\[#(\d+)\] )?\((-?\d+),(-?\d+)\) ([^"]+?) "(.*)"  \[action: \w+\](.*)$/

// Windows-MCP returns the Snapshot as a list of text blocks, which reaches OpenCode
// as JSON text (`["\n    Cursor Position: ..."]`) or already decoded.
export function snapshotText(output: unknown): string {
  if (Array.isArray(output)) return output.filter((part) => typeof part === "string").join("\n")
  if (typeof output !== "string") return ""
  if (!output.trimStart().startsWith("[")) return output
  try {
    return snapshotText(JSON.parse(output))
  } catch {
    return output
  }
}

export function parseSnapshot(output: unknown): Screen {
  const text = snapshotText(output)
  const elements: Element[] = []
  let window = ""
  let focused: string | undefined
  const lines = text.split(/\r?\n/)
  for (const [i, line] of lines.entries()) {
    if (focused === undefined && /^\s*Focused Window:\s*$/.test(line)) {
      // A table: header, dashes, then the window's row. Columns after the name are numbers.
      const row = lines[i + 3] ?? ""
      const m = /^\s*(.*?)\s{2,}\d+\s+\S+\s+\d+\s+\d+\s+\d+\s*$/.exec(row)
      if (m) focused = m[1]
      continue
    }
    const header = WINDOW_LINE.exec(line)
    if (header) {
      window = header[1] ?? ""
      continue
    }
    const row = ELEMENT_LINE.exec(line)
    if (!row) continue
    elements.push({
      window,
      x: Number(row[2]),
      y: Number(row[3]),
      type: row[4] ?? "",
      name: row[5] ?? "",
      ...(row[1] === undefined ? {} : { label: Number(row[1]) }),
      selected: /\[selected\]/.test(row[6] ?? ""),
    })
  }
  return focused === undefined ? { elements } : { elements, focused }
}

// The element a click at `loc` hits: the one whose listed centre is nearest,
// within `tolerance` pixels. Models click listed centres, so this is usually exact.
export function elementAt(elements: readonly Element[], loc: readonly [number, number], tolerance = 8): Element | undefined {
  let best: Element | undefined
  let bestDistance = Infinity
  for (const e of elements) {
    const distance = Math.hypot(e.x - loc[0], e.y - loc[1])
    if (distance <= tolerance && distance < bestDistance) {
      best = e
      bestDistance = distance
    }
  }
  return best
}

// How close to a risky element an unlisted click must land to ask. Buttons are
// rarely more than 60 pixels from their centre to their edge.
const NEAR = 60

function asLoc(value: unknown): [number, number] | undefined {
  if (Array.isArray(value) && value.length === 2 && value.every((v) => typeof v === "number")) {
    return [value[0], value[1]]
  }
  // Windows-MCP also accepts "[x, y]" or "x,y" strings.
  if (typeof value === "string") {
    const m = /^\s*\[?\s*(-?\d+)\s*,\s*(-?\d+)\s*\]?\s*$/.exec(value)
    if (m) return [Number(m[1]), Number(m[2])]
  }
  return undefined
}

function asLabel(value: unknown): number | undefined {
  if (typeof value === "number" && Number.isInteger(value)) return value
  if (typeof value === "string" && /^\s*\d+\s*$/.test(value)) return Number(value)
  return undefined
}

// Windows-MCP accepts lists as JSON arrays or as JSON text.
function asList(value: unknown): unknown[] {
  if (Array.isArray(value)) return value
  if (typeof value === "string") {
    try {
      const parsed: unknown = JSON.parse(value)
      return Array.isArray(parsed) ? parsed : [value]
    } catch {
      return [value]
    }
  }
  return []
}

function asBool(value: unknown): boolean {
  return value === true || (typeof value === "string" && value.toLowerCase() === "true")
}

function byLabel(elements: readonly Element[], label: number): Element | undefined {
  // Windows-MCP 0.9 shows each element's label. Older versions numbered the
  // element list, which they render grouped by window; that grouping can reorder
  // elements, so a bare index is only trusted when every element is in one window.
  if (elements.some((e) => e.label !== undefined)) return elements.find((e) => e.label === label)
  return new Set(elements.map((e) => e.window)).size === 1 ? elements[label] : undefined
}

function describe(e: Element): string {
  return `${e.type} "${e.name}"${e.window ? ` in "${e.window}"` : ""}`
}

/** A pointer target: what Windows-MCP will act on, if it can be told from the Snapshot. */
type Target =
  | { readonly kind: "element"; readonly element: Element }
  | { readonly kind: "point"; readonly loc: [number, number] }
  | { readonly kind: "unknown"; readonly what: string }
  | { readonly kind: "none" }

function target(loc: unknown, label: unknown, screen: Screen): Target {
  const point = asLoc(loc)
  if (point) {
    const hit = elementAt(screen.elements, point)
    return hit ? { kind: "element", element: hit } : { kind: "point", loc: point }
  }
  const index = asLabel(label)
  if (index !== undefined) {
    const hit = byLabel(screen.elements, index)
    return hit ? { kind: "element", element: hit } : { kind: "unknown", what: `label ${index}` }
  }
  if (loc !== undefined && loc !== null) return { kind: "unknown", what: `location ${JSON.stringify(loc)}` }
  return { kind: "none" }
}

/** Why a click on `t` needs confirmation, or undefined when it may run. */
/** The listed element a Click or Type would act on, if the Snapshot shows it. */
export function targetElement(input: Record<string, unknown>, screen: Screen): Element | undefined {
  const t = target(input.loc, input.label, screen)
  return t.kind === "element" ? t.element : undefined
}

/** Whether a Type call presses Enter, by flag or with a line break in the text. */
export function typesEnter(input: Record<string, unknown>): boolean {
  return enters(input)
}

function clickRisk(t: Target, screen: Screen, verb: string): string | undefined {
  switch (t.kind) {
    case "element":
      return riskyElement(t.element) ? `${verb} ${describe(t.element)}` : undefined
    case "point": {
      if (screen.elements.length === 0) return `${verb} at (${t.loc[0]},${t.loc[1]}) without a Snapshot to tell what is there`
      const near = screen.elements
        .filter((e) => riskyElement(e) && Math.hypot(e.x - t.loc[0], e.y - t.loc[1]) <= NEAR)
        .sort((a, b) => Math.hypot(a.x - t.loc[0], a.y - t.loc[1]) - Math.hypot(b.x - t.loc[0], b.y - t.loc[1]))[0]
      return near ? `${verb} at (${t.loc[0]},${t.loc[1]}), next to ${describe(near)}` : undefined
    }
    case "unknown":
      return `${verb} ${t.what}, which the latest Snapshot does not show`
    case "none":
      return undefined
  }
}

// Files and other items in a list; not the selected view button, tab or folder in the tree.
const LIST_ITEM = /^(list ?item|listenobjekt|listenelement)$/i

function selection(screen: Screen, window: string): string {
  const names = screen.elements
    .filter((e) => e.selected && e.window === window && LIST_ITEM.test(e.type))
    .map((e) => `"${e.name}"`)
  return names.length > 0 ? `; selected: ${names.join(", ")}` : ""
}

/**
 * Whether the verdict on this call depends on what is on screen now, so the caller
 * should take a fresh Snapshot first when the screen may have changed since the last.
 */
export function dependsOnScreen(tool: string, input: Record<string, unknown>): boolean {
  switch (tool.toLowerCase()) {
    case "click":
    case "multiselect":
      return true
    case "shortcut": {
      const keys = normalizeShortcut(String(input.shortcut ?? ""))
      return FILE_WINDOW_SHORTCUTS.has(keys) || MESSAGING_SHORTCUTS.has(keys)
    }
    case "type":
      return enters(input)
    default:
      return false
  }
}

function enters(input: Record<string, unknown>): boolean {
  return asBool(input.press_enter) || /[\r\n]/.test(String(input.text ?? ""))
}

// Tools that never change anything hard to take back: they wait, read, scroll, show a
// notification, fetch a web page, or open a window from the plugin's allow-list (open.ts).
const HARMLESS_TOOLS = new Set(["wait", "waitfor", "displayinventory", "controlstatus", "scroll", "scrape", "notification", "open"])

/**
 * `tool` is the Windows-MCP tool name without the server prefix (`Click`, `Type`, ...).
 * `screen` is what the session's latest Snapshot showed.
 */
export function assess(tool: string, input: Record<string, unknown>, screen: Screen): Verdict {
  const name = tool.toLowerCase()
  if (HARMLESS_TOOLS.has(name)) return SAFE
  switch (name) {
    case "snapshot":
    case "screenshot":
      return input.save_path ? risky(`Save a screenshot to ${String(input.save_path)}`) : SAFE
    case "powershell":
      return risky(`Run PowerShell: ${String(input.command ?? "")}`)
    case "filesystem": {
      const mode = String(input.mode ?? "")
      if (["read", "list", "search", "info"].includes(mode)) return SAFE
      const to = input.destination ? ` to ${String(input.destination)}` : ""
      return risky(`File ${mode}: ${String(input.path ?? "")}${to}`)
    }
    case "registry": {
      const mode = String(input.mode ?? "")
      return mode === "get" || mode === "list" ? SAFE : risky(`Registry ${mode}: ${String(input.path ?? "")}`)
    }
    case "process": {
      const mode = String(input.mode ?? "")
      return mode === "list" ? SAFE : risky(`Process ${mode}: ${String(input.name ?? input.pid ?? "")}`)
    }
    case "app": {
      const mode = String(input.mode ?? "launch")
      if (["launch", "switch", "resize"].includes(mode)) return SAFE
      if (mode === "launch_executable") return risky(`Start program ${String(input.executable ?? "")}`)
      return risky(`App ${mode}: ${String(input.name ?? "")}`)
    }
    case "clipboard": {
      const mode = String(input.mode ?? "")
      return mode === "get" || mode === "set" ? SAFE : risky(`Clipboard ${mode}`)
    }
    case "shortcut": {
      const keys = normalizeShortcut(String(input.shortcut ?? ""))
      const why = RISKY_SHORTCUTS.get(keys)
      if (why) return risky(`Press ${keys} (${why})`)
      const focused = screen.focused ?? ""
      const inFiles = FILE_WINDOW.test(focused) ? FILE_WINDOW_SHORTCUTS.get(keys) : undefined
      if (inFiles) return risky(`Press ${keys} in "${focused}" (${inFiles}${selection(screen, focused)})`)
      const inChat = MESSAGING_WINDOW.test(focused) ? MESSAGING_SHORTCUTS.get(keys) : undefined
      if (inChat) return risky(`Press ${keys} in "${focused}" (${inChat})`)
      return SAFE
    }
    case "click": {
      const t = target(input.loc, input.label, screen)
      const verb = input.button === "right" ? "Right-click" : "Click"
      const why = clickRisk(t, screen, verb)
      return why ? risky(why) : SAFE
    }
    case "multiselect": {
      const targets = [
        ...asList(input.locs).map((loc) => target(loc, undefined, screen)),
        ...asList(input.labels).map((label) => target(undefined, label, screen)),
      ]
      for (const t of targets) {
        const why = clickRisk(t, screen, "Select")
        if (why) return risky(why)
      }
      return SAFE
    }
    case "move": {
      if (!asBool(input.drag)) return SAFE
      // Drag and drop moves, copies or deletes things depending on the drop target,
      // which the element list cannot tell reliably.
      const from = target(input.from_loc, undefined, screen)
      const to = target(input.loc, input.label, screen)
      const show = (t: Target) =>
        t.kind === "element" ? describe(t.element) : t.kind === "point" ? `(${t.loc[0]},${t.loc[1]})` : "the cursor"
      return risky(`Drag from ${show(from)} to ${show(to)}`)
    }
    case "type": {
      const text = String(input.text ?? "")
      if (!enters(input)) return SAFE
      const t = target(input.loc, input.label, screen)
      const into = t.kind === "element" ? t.element.window : (screen.focused ?? "")
      const where = t.kind === "element" ? ` into ${describe(t.element)}` : into ? ` into "${into}"` : ""
      if (riskyWord(text)) return risky(`Type "${text}" and press Enter${where}`)
      if (MESSAGING_WINDOW.test(into)) return risky(`Type "${text}" and press Enter${where} (may send it)`)
      if (t.kind === "element" && MESSAGE_FIELD.test(t.element.name)) return risky(`Type "${text}" and press Enter${where} (may send it)`)
      return SAFE
    }
    case "multiedit":
      // Types into several fields without pressing Enter.
      return SAFE
    default:
      return risky(`Run ${tool}, a desktop tool these safety rules do not know`)
  }
}
