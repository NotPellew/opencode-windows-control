// Decides which Windows-MCP calls need the person's confirmation before they run.
// Pure functions only, so every rule is testable without Windows or OpenCode.

export interface Element {
  readonly window: string
  readonly x: number
  readonly y: number
  readonly type: string
  readonly name: string
}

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
  "genehmigen", "ablehnen",
]

const RISKY_PATTERN = new RegExp(
  `(?<![\\p{L}\\p{N}])(${RISKY_WORDS.map((w) => w.replace(/\s+/g, "\\s+")).join("|")})(?![\\p{L}\\p{N}])`,
  "iu",
)

export function riskyWord(text: string): string | undefined {
  return RISKY_PATTERN.exec(text)?.[1]
}

// Apps where pressing Enter usually sends a message.
const MESSAGING_WINDOW = /teams|outlook|slack|whatsapp|signal|telegram|discord|thunderbird|\bmail\b|e-mail/i

// Shortcuts that send, close without saving, delete past the recycle bin, run
// arbitrary commands or lock the machine. Modifiers are sorted, see `normalizeShortcut`.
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

const MODIFIER_ORDER = ["ctrl", "alt", "shift", "win"]
const ALIASES: Record<string, string> = {
  control: "ctrl",
  strg: "ctrl",
  windows: "win",
  super: "win",
  meta: "win",
  cmd: "win",
  return: "enter",
  del: "delete",
  entf: "delete",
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

// Windows-MCP lists interactive elements as
//   window "Inbox - Outlook"
//   ├── (812,64) button "Send"  [action: click] focused
export function parseSnapshot(text: string): Element[] {
  const elements: Element[] = []
  let window = ""
  for (const line of text.split(/\r?\n/)) {
    const header = /^window "(.*)"\s*$/.exec(line)
    if (header) {
      window = header[1] ?? ""
      continue
    }
    const row = /^[├└]── \((-?\d+),(-?\d+)\) (\S+) "(.*)"  \[action:/.exec(line)
    if (!row) continue
    elements.push({ window, x: Number(row[1]), y: Number(row[2]), type: row[3] ?? "", name: row[4] ?? "" })
  }
  return elements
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

function asBool(value: unknown): boolean {
  return value === true || (typeof value === "string" && value.toLowerCase() === "true")
}

function target(input: Record<string, unknown>, elements: readonly Element[]): Element | undefined {
  const loc = asLoc(input.loc)
  if (loc) return elementAt(elements, loc)
  // Labels index Windows-MCP's element list, which it renders grouped by window.
  // That grouping can reorder elements, so a label is only trusted when every
  // listed element belongs to one window.
  if (typeof input.label === "number" && new Set(elements.map((e) => e.window)).size === 1) {
    return elements[input.label]
  }
  return undefined
}

function describe(e: Element): string {
  return `${e.type} "${e.name}"${e.window ? ` in "${e.window}"` : ""}`
}

/**
 * `tool` is the Windows-MCP tool name without the server prefix (`Click`, `Type`, ...).
 * `elements` are those from the session's latest Snapshot.
 */
export function assess(tool: string, input: Record<string, unknown>, elements: readonly Element[]): Verdict {
  switch (tool.toLowerCase()) {
    case "powershell":
      return risky(`Run PowerShell: ${String(input.command ?? "")}`)
    case "filesystem": {
      const mode = String(input.mode ?? "")
      if (["write", "copy", "move", "delete"].includes(mode)) {
        const to = input.destination ? ` to ${String(input.destination)}` : ""
        return risky(`File ${mode}: ${String(input.path ?? "")}${to}`)
      }
      return SAFE
    }
    case "registry": {
      const mode = String(input.mode ?? "")
      return mode === "set" || mode === "delete" ? risky(`Registry ${mode}: ${String(input.path ?? "")}`) : SAFE
    }
    case "process":
      return input.mode === "kill" ? risky(`End process ${String(input.name ?? input.pid ?? "")}`) : SAFE
    case "app":
      return input.mode === "launch_executable" ? risky(`Start program ${String(input.executable ?? "")}`) : SAFE
    case "shortcut": {
      const keys = normalizeShortcut(String(input.shortcut ?? ""))
      const why = RISKY_SHORTCUTS.get(keys)
      return why ? risky(`Press ${keys} (${why})`) : SAFE
    }
    case "click": {
      const hit = target(input, elements)
      const word = hit && riskyWord(hit.name)
      return word ? risky(`Click ${describe(hit)}`) : SAFE
    }
    case "type": {
      const text = String(input.text ?? "")
      const hit = target(input, elements)
      if (!asBool(input.press_enter)) return SAFE
      const where = hit ? ` into ${describe(hit)}` : ""
      if (riskyWord(text)) return risky(`Type "${text}" and press Enter${where}`)
      if (hit && MESSAGING_WINDOW.test(hit.window)) return risky(`Type "${text}" and press Enter${where} (may send it)`)
      return SAFE
    }
    default:
      return SAFE
  }
}
