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
  /** Shown with `[focused]`: the element that has keyboard focus. */
  readonly focused: boolean
  /** Shown with `[value:"..."]`: what a text field or address bar holds. */
  readonly value?: string
}

/** What the latest Snapshot showed. */
export interface Screen {
  readonly elements: readonly Element[]
  /** Name of the window with keyboard focus, if the Snapshot listed one. */
  readonly focused?: string
  /** Windows-MCP said elements are missing (capture limit reached, or a window did not answer). */
  readonly partial?: true
}

export const NO_SCREEN: Screen = { elements: [] }

/**
 * Safe calls run. Risky calls ask the person, showing `summary`. Calls that cannot be
 * made safe by asking, because the person could not tell what they would do (a Delete
 * with no file selected), are refused with `refuse`, which tells the model what to do.
 */
export type Verdict =
  | { readonly risky: false }
  | { readonly risky: true; readonly summary: string }
  | { readonly risky: true; readonly refuse: string }

const SAFE: Verdict = { risky: false }

const risky = (summary: string): Verdict => ({ risky: true, summary })
const refused = (reason: string): Verdict => ({ risky: true, refuse: reason })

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

// Terminals, where Enter runs whatever was typed: Windows Terminal shows the tab's title.
const TERMINAL_WINDOW =
  /^(administrator: )?(windows powershell|powershell|developer powershell|developer command prompt|eingabeaufforderung|command prompt|azure cloud shell)(?=$|\s)|\\(cmd|powershell|pwsh)\.exe$|^mingw(32|64):|^(ubuntu|debian|kali|opensuse|wsl)\b|^windows terminal$/i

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
  ["delete", "moves to the Recycle Bin"],
  ["ctrl+d", "moves to the Recycle Bin"],
  ["shift+delete", "deletes permanently, bypassing the Recycle Bin"],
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
// `[value:"..."]` runs to the last `"]` before the next meta or the line end.
const VALUE_META = /\[value:"(.*)"\](?=\s{2}\[|\s*$)/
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
    const metas = row[6] ?? ""
    // The value is page text and may hold anything, so it is cut out before the flags are read.
    const value = VALUE_META.exec(metas)
    const flags = value ? metas.replace(value[0], "") : metas
    elements.push({
      window,
      x: Number(row[2]),
      y: Number(row[3]),
      type: row[4] ?? "",
      name: row[5] ?? "",
      ...(row[1] === undefined ? {} : { label: Number(row[1]) }),
      selected: /\[selected\]/.test(flags),
      focused: /\[focused\]|(?:^|\s)focused(?:\s|$)/.test(flags),
      ...(value ? { value: value[1] ?? "" } : {}),
    })
  }
  // Windows-MCP ends a cut-off capture with "[truncated: ..." or "[incomplete: ...".
  const partial = /\[(truncated|incomplete): /.test(text)
  return { elements, ...(focused === undefined ? {} : { focused }), ...(partial ? { partial: true as const } : {}) }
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

/** Read a flag the way Windows-MCP does: true, or "true" in any case with spaces around. */
export function asBool(value: unknown): boolean {
  return value === true || (typeof value === "string" && value.trim().toLowerCase() === "true")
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
  // Windows-MCP acts on the label when both are given, so the label decides here too.
  if (label !== undefined && label !== null) {
    const index = asLabel(label)
    const hit = index === undefined ? undefined : byLabel(screen.elements, index)
    return hit ? { kind: "element", element: hit } : { kind: "unknown", what: `label ${JSON.stringify(label)}` }
  }
  const point = asLoc(loc)
  if (point) {
    const hit = elementAt(screen.elements, point)
    return hit ? { kind: "element", element: hit } : { kind: "point", loc: point }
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

function nearestRisky(screen: Screen, loc: readonly [number, number]): Element | undefined {
  return screen.elements
    .filter((e) => riskyElement(e) && Math.hypot(e.x - loc[0], e.y - loc[1]) <= NEAR)
    .sort((a, b) => Math.hypot(a.x - loc[0], a.y - loc[1]) - Math.hypot(b.x - loc[0], b.y - loc[1]))[0]
}

function clickRisk(t: Target, screen: Screen, verb: string): string | undefined {
  switch (t.kind) {
    case "element":
      return riskyElement(t.element) ? `${verb} ${describe(t.element)}` : undefined
    case "point": {
      if (screen.elements.length === 0) return `${verb} at (${t.loc[0]},${t.loc[1]}) without a Snapshot to tell what is there`
      const near = nearestRisky(screen, t.loc)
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

function selectedItems(screen: Screen, window: string): Element[] {
  return screen.elements.filter((e) => e.selected && e.window === window && LIST_ITEM.test(e.type))
}

// File deletion acts on whatever is selected, so it runs only on one file the person
// can see named in the confirmation. Several files are deleted one at a time.
const CHECK_SELECTION = "Click the file to select it, take a Snapshot, check that exactly that file shows [selected], then delete it."

function fileDeletion(screen: Screen, window: string | undefined, how: string, effect: string): Verdict {
  if (window === undefined) {
    return refused(`It is not known what is selected: there is no current Snapshot of the file window. ${CHECK_SELECTION}`)
  }
  if (screen.partial) {
    return refused(`The latest Snapshot of "${window}" is incomplete, so more may be selected than it shows. ${CHECK_SELECTION}`)
  }
  const items = selectedItems(screen, window)
  if (items.length === 0) return refused(`No file is selected in "${window}", so this would delete an unknown item. ${CHECK_SELECTION}`)
  const names = items.map((e) => `"${e.name}"`).join(", ")
  if (items.length > 1) {
    return refused(`Several items are selected in "${window}" (${names}). Delete one file at a time. ${CHECK_SELECTION}`)
  }
  return risky(`${how} in "${window}" (${effect}: ${names})`)
}

// Buttons and menu items that delete the selection in File Explorer or on the desktop.
const DELETE_CONTROL = /^(löschen|delete|endgültig löschen|permanently delete|in den papierkorb verschieben|move to recycle bin)\b/i
// Windows that hold a context menu rather than an app.
const MENU_WINDOW = /^(|popuphost|kontextmenü|context ?menu)$/i

// The file window whose selection a click on `e` would delete, or null when it deletes no files.
// undefined: it deletes files, but which window's selection cannot be told.
function deletesFilesIn(e: Element, screen: Screen): string | undefined | null {
  if (!DELETE_CONTROL.test(e.name.trim())) return null
  if (FILE_WINDOW.test(e.window)) return e.window
  if (!MENU_WINDOW.test(e.window)) return null
  const fileWindows = new Set(screen.elements.map((x) => x.window).filter((w) => FILE_WINDOW.test(w)))
  if (fileWindows.size === 0) return null
  return fileWindows.size === 1 ? [...fileWindows][0] : undefined
}

// What a send would send, and to whom, so the person can tell what Allow does.
// Everything here is read from the screen; whatever cannot be read is said to be unknown.

// Fields that hold text the person types, as opposed to the page or a list.
const TEXT_FIELD = /^(bearbeiten|edit|text ?feld|text ?box|eingabefeld|kombinationsfeld|combo ?box)$/i
// Buttons that send what was typed.
const SEND_WORD = /(?<![\p{L}\p{N}])(send|senden|absenden|abschicken|submit|post|posten|reply|antworten)(?![\p{L}\p{N}])/iu
// A message field named after its recipient: "Nachricht an Alex (Du)", "Message @alex".
const ADDRESSED_FIELD = /^(?:nachricht an|nachricht für|antwort an|message to|reply to)\s+(.+)$|^message\s+([@#].+)$/i
// A mail recipient field: An / To.
const RECIPIENT_FIELD = /^(an|to|empfänger|recipients?)$/i
// Chat apps put the chat's name first in the window title: "Alex (Du) | Chat - [InPrivate] – Microsoft Edge".
const CHAT_TITLE = /\bchat\b|teams|slack|whatsapp|signal|telegram|discord/i
const GENERIC_TITLE_PART =
  /^(chats?|microsoft ?teams|teams|slack|discord|whatsapp|signal|telegram|microsoft ?edge|google chrome|mozilla firefox|\[?inprivate\]?|.+ und \d+ weitere seiten?|.+ and \d+ more pages?)$/i
const MESSAGE_PREVIEW = 80

// Search and address boxes: Enter there searches or navigates; it sends nothing.
// Address bars are named as such; "E-Mail-Adresse" is a form field, not an address bar.
const SEARCH_FIELD =
  /(?<![\p{L}])(such|suche|suchen|durchsuchen|search|filter|find|finden|url)|adressleiste|adress- und suchleiste|address bar|address and search bar/iu

/** A search, filter or address box, unless its name addresses someone ("Nachricht an …"). */
export function isSearchField(e: Element): boolean {
  return SEARCH_FIELD.test(e.name) && !ADDRESSED_FIELD.test(e.name)
}

function isMessageField(e: Element): boolean {
  return TEXT_FIELD.test(e.type) && MESSAGE_FIELD.test(e.name)
}

function recipient(screen: Screen, window: string, field: Element | undefined): string | undefined {
  const addressed = field ? ADDRESSED_FIELD.exec(field.name) : null
  const named = addressed?.[1] ?? addressed?.[2]
  if (named) return named.trim()
  const to = screen.elements.find((e) => e.window === window && RECIPIENT_FIELD.test(e.name) && e.value)
  if (to?.value) return to.value
  if (!CHAT_TITLE.test(window)) return undefined
  // Edge appends " - <profile> – Microsoft Edge"; the profile is not the recipient.
  const page = window.replace(/\u200b/g, "").replace(/\s+-\s+[^–|-]*\s+–\s+microsoft edge$/i, "")
  return page.split(/\s+[|–—-]\s+/).map((p) => p.trim()).find((p) => p !== "" && !GENERIC_TITLE_PART.test(p))
}

function preview(text: string): string {
  const flat = text.replace(/\s+/g, " ").trim()
  return flat.length > MESSAGE_PREVIEW ? `${flat.slice(0, MESSAGE_PREVIEW - 1)}…` : flat
}

/** The text a send would send, as far as the screen shows it. */
interface Message {
  readonly text?: string
  readonly note?: string
}

/** "Send a message. To: X. Text: "…"." with each part read from the screen or said to be unknown. */
function outgoing(screen: Screen, window: string, field: Element | undefined, message: Message, how: string): string {
  const to = recipient(screen, window, field)
  const shown = message.text === undefined ? "unknown" : `"${preview(message.text)}"${message.note ?? ""}`
  return `Send a message. To: ${to ?? "recipient unknown"}. Text: ${shown}. (${how})`
}

const held = (field: Element | undefined): Message => (field?.value === undefined ? {} : { text: field.value })

// The message field a send from `window` would send: the focused message field, else the
// only one there. A subject line or search box is not the message.
function messageFieldIn(screen: Screen, window: string): Element | undefined {
  const named = screen.elements.filter((e) => e.window === window && isMessageField(e) && !isSearchField(e))
  return named.find((e) => e.focused) ?? (named.length === 1 ? named[0] : undefined)
}

/** What a send would send after Type: the field's text and the typed text, where the caret puts it. */
function afterTyping(field: Element | undefined, typed: string, input: Record<string, unknown>): Message {
  if (asBool(input.clear)) return { text: typed }
  const held = field?.value
  if (held === undefined) return typed === "" ? {} : { text: typed, note: " (what the field already holds is unknown)" }
  if (held === "" || typed === "") return { text: held + typed }
  if (input.caret_position === "start") return { text: typed + held }
  if (input.caret_position === "end") return { text: held + typed }
  // "idle": the typed text goes where the click put the caret, which the screen does not show.
  return { text: held, note: ` plus "${preview(typed)}" where clicked` }
}

// Whether a click on `e` sends a message: a send button in a chat or mail window, or
// next to a message field.
function sendsMessage(e: Element, screen: Screen): boolean {
  if (!SEND_WORD.test(e.name)) return false
  return MESSAGING_WINDOW.test(e.window) || screen.elements.some((f) => f.window === e.window && isMessageField(f))
}

function clickVerdict(t: Target, screen: Screen, verb: string): Verdict {
  const why = clickRisk(t, screen, verb)
  if (!why) return SAFE
  const button = t.kind === "element" ? t.element : t.kind === "point" ? nearestRisky(screen, t.loc) : undefined
  const files = button && verb !== "Right-click" ? deletesFilesIn(button, screen) : null
  if (files !== null && button) {
    const permanent = /endgültig|permanently/i.test(button.name)
    return fileDeletion(screen, files, `${verb} ${button.type} "${button.name}"`, permanent ? "deletes permanently" : "moves to the Recycle Bin")
  }
  if (!button || !sendsMessage(button, screen)) return risky(why)
  const field = messageFieldIn(screen, button.window)
  return risky(outgoing(screen, button.window, field, held(field), why))
}

// Keys that press the focused button or link, the same as clicking it.
const ACTIVATE_KEYS = new Set(["space", "enter"])
// Controls that Space or Enter activate like a click: if they are not risky, nothing is sent.
const CLICKABLE =
  /^(link|schaltfläche|button|listenobjekt|listenelement|list ?item|menüelement|menu ?item|registerkartenelement|tab ?item|kontrollkästchen|check ?box|optionsfeld|radio ?button)$/i

// Shortcuts that only move, select, copy, paste, undo or open a new tab or window. Any
// other shortcut asks: access keys and app shortcuts can send, submit or delete.
const MOVES = ["up", "down", "left", "right", "home", "end", "pageup", "pagedown"]
const HARMLESS_KEYS = new Set([
  ...MOVES.flatMap((k) => [k, `shift+${k}`, `ctrl+${k}`, `ctrl+shift+${k}`]),
  "tab", "shift+tab", "escape", "alt+tab", "alt+shift+tab", "ctrl+tab", "ctrl+shift+tab", "f6",
  "ctrl+a", "ctrl+c", "ctrl+x", "ctrl+v", "ctrl+z", "ctrl+y", "backspace", "ctrl+backspace", "delete", "ctrl+delete",
  "ctrl+f", "ctrl+l", "ctrl+n", "ctrl+t", "alt+left", "alt+right", "win", "win+d", "win+e",
])

// Browsers: Enter in a page's text field may submit its form.
const BROWSER_WINDOW = /microsoft\u200b? ?edge|google chrome|mozilla firefox|\bbrave\b|\bopera\b/i

// The element with keyboard focus: the focused window's, else the only focused one.
function focusedElement(screen: Screen): Element | undefined {
  const focused = screen.elements.filter((e) => e.focused)
  return focused.find((e) => e.window === screen.focused) ?? (focused.length === 1 ? focused[0] : undefined)
}

// Type and MultiEdit click where they type first: a target that is a risky button,
// or an unlisted spot next to one, is judged as a click there.
function clickBeforeTyping(t: Target, screen: Screen): Verdict {
  return t.kind === "none" ? SAFE : clickVerdict(t, screen, "Click (to type)")
}

// Several clicks in one call: Windows-MCP makes them all, and each may change the screen
// for the next, so one confirmation cannot describe them. Risky ones go one at a time.
function batch(verdicts: readonly Verdict[], tool: string): Verdict {
  const first = verdicts.find((v) => v.risky)
  if (first === undefined) return SAFE
  if ("refuse" in first) return first
  return refused(`${tool} would include this: ${first.summary}. Do that with a single Click on its own, so the person can confirm it.`)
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
      // Beyond moving, copying and pasting, what a key does depends on what has focus.
      const keys = normalizeShortcut(String(input.shortcut ?? ""))
      return !HARMLESS_KEYS.has(keys) || FILE_WINDOW_SHORTCUTS.has(keys) || MESSAGING_SHORTCUTS.has(keys)
    }
    case "type":
      return enters(input) || input.loc !== undefined || input.label !== undefined
    case "multiedit":
      return true
    default:
      return false
  }
}

function enters(input: Record<string, unknown>): boolean {
  return asBool(input.press_enter) || /[\r\n]/.test(String(input.text ?? ""))
}

// Tools that never change anything hard to take back: they wait, read, scroll, show a
// notification, fetch a web page, or open a window from the plugin's allow-list (open.ts).
const HARMLESS_TOOLS = new Set(["wait", "waitfor", "displayinventory", "controlstatus", "scroll", "scrape", "notification"])

/**
 * `tool` is the Windows-MCP tool name without the server prefix (`Click`, `Type`, ...).
 * `screen` is what the session's latest Snapshot showed.
 */
export function assess(tool: string, input: Record<string, unknown>, screen: Screen): Verdict {
  const name = tool.toLowerCase()
  if (HARMLESS_TOOLS.has(name)) return SAFE
  switch (name) {
    case "open": {
      // The plugin's Open (open.ts) opens only pages, folders and a few apps, but a web
      // address can act when loaded (unsubscribe, approve, delete links).
      if (typeof input.query === "string" && input.query.trim() !== "") return SAFE
      const address = String(input.target ?? "")
      // Folders, apps and Settings pages only open a window; web addresses are requests.
      if (!/^(https?:\/\/|file:\/\/)/i.test(address) && !/^(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)+(\/|$)/i.test(address)) return SAFE
      let decoded = address
      try {
        decoded = decodeURIComponent(address)
      } catch {}
      return riskyWord(decoded.replace(/[/?&=#_.+-]/g, " ")) ? risky(`Open ${address} (loading this address may act, not just show)`) : SAFE
    }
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
      if (mode === "launch_executable") {
        const args = asList(input.args).map(String).join(" ")
        const cwd = input.cwd ? ` in ${String(input.cwd)}` : ""
        return risky(`Start program ${String(input.executable ?? "")}${args ? ` ${args}` : ""}${cwd}`)
      }
      return risky(`App ${mode}: ${String(input.name ?? "")}`)
    }
    case "clipboard": {
      const mode = String(input.mode ?? "")
      return mode === "get" || mode === "set" ? SAFE : risky(`Clipboard ${mode}`)
    }
    case "shortcut": {
      const keys = normalizeShortcut(String(input.shortcut ?? ""))
      const deletes = FILE_WINDOW_SHORTCUTS.get(keys)
      // Without a Snapshot the focused window, and so what Delete would hit, is unknown.
      if (deletes && screen.focused === undefined) return fileDeletion(screen, undefined, `Press ${keys}`, deletes)
      const focused = screen.focused ?? ""
      if (deletes && FILE_WINDOW.test(focused)) return fileDeletion(screen, focused, `Press ${keys}`, deletes)
      const why = RISKY_SHORTCUTS.get(keys)
      if (why) return risky(`Press ${keys} (${why})`)
      if (keys === "enter" && TERMINAL_WINDOW.test(focused)) return risky(`Press enter in "${focused}" (runs the typed command)`)
      const inChat = MESSAGING_WINDOW.test(focused) ? MESSAGING_SHORTCUTS.get(keys) : undefined
      if (inChat !== undefined && keys !== "enter") return risky(`Press ${keys} in "${focused}" (${inChat})`)
      if (ACTIVATE_KEYS.has(keys)) {
        const pressed = focusedElement(screen)
        if (pressed === undefined) return risky(`Press ${keys} in "${focused}", where the latest Snapshot shows nothing with focus`)
        if (riskyElement(pressed)) return clickVerdict({ kind: "element", element: pressed }, screen, `Press ${keys} on`)
        if (keys !== "enter" || CLICKABLE.test(pressed.type) || (TEXT_FIELD.test(pressed.type) && isSearchField(pressed))) return SAFE
        if (inChat !== undefined) {
          const field = messageFieldIn(screen, focused)
          return risky(outgoing(screen, focused, field, held(field), `Press enter in "${focused}"`))
        }
        if (TEXT_FIELD.test(pressed.type) && BROWSER_WINDOW.test(focused)) {
          return risky(`Press enter in ${describe(pressed)} (may submit the form)`)
        }
        return SAFE
      }
      if (HARMLESS_KEYS.has(keys)) return SAFE
      return risky(`Press ${keys} in "${focused || "an unknown window"}" (a shortcut these rules do not know)`)
    }
    case "click": {
      const t = target(input.loc, input.label, screen)
      return clickVerdict(t, screen, input.button === "right" ? "Right-click" : "Click")
    }
    case "multiselect": {
      const targets = [
        ...asList(input.locs).map((loc) => target(loc, undefined, screen)),
        ...asList(input.labels).map((label) => target(undefined, label, screen)),
      ]
      return batch(targets.map((t) => clickVerdict(t, screen, "Select")), "MultiSelect")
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
      const t = target(input.loc, input.label, screen)
      const click = clickBeforeTyping(t, screen)
      if (click.risky) return click
      if (!enters(input)) return SAFE
      const into = t.kind === "element" ? t.element.window : (screen.focused ?? "")
      const where = t.kind === "element" ? ` into ${describe(t.element)}` : into ? ` into "${into}"` : ""
      const how = `Type "${text}" and press Enter${where}`
      if (TERMINAL_WINDOW.test(into)) return risky(`Run the command "${text.replace(/[\r\n]+$/, "")}" in "${into}"`)
      // Without a target the text goes to the focused field.
      const focusedField = t.kind === "none" ? focusedElement(screen) : undefined
      const field = t.kind === "element"
        ? t.element
        : focusedField !== undefined && TEXT_FIELD.test(focusedField.type)
          ? focusedField
          : t.kind === "none" ? messageFieldIn(screen, into) : undefined
      const sends = field === undefined
        ? MESSAGING_WINDOW.test(into)
        : !isSearchField(field) && (MESSAGING_WINDOW.test(into) || MESSAGE_FIELD.test(field.name))
      if (sends) {
        const message = afterTyping(field, text.replace(/[\r\n]+$/, ""), input)
        return risky(outgoing(screen, into, field, message, how))
      }
      if (riskyWord(text)) return risky(how)
      if (field !== undefined && TEXT_FIELD.test(field.type) && !isSearchField(field) && BROWSER_WINDOW.test(into)) {
        return risky(`${how} (may submit the form)`)
      }
      return SAFE
    }
    case "multiedit": {
      // Clicks each field, then types without pressing Enter.
      const targets = [
        ...asList(input.locs).map((item) => target(asList(item).slice(0, 2), undefined, screen)),
        ...asList(input.labels).map((item) => target(undefined, asList(item)[0], screen)),
      ]
      return batch(targets.map((t) => clickBeforeTyping(t, screen)), "MultiEdit")
    }
    default:
      return risky(`Run ${tool}, a desktop tool these safety rules do not know`)
  }
}
