// The voice companion's say over desktop calls. Pure functions only.
//
// The companion keeps `%LOCALAPPDATA%\opencode-windows-control\state.json`:
//   { "sessionID": "...", "run": 3, "mode": "provisional" | "final" | "stopped", "updatedAt": <ms epoch> }
// written atomically. While the person is still speaking it sends the start of
// the request early ("provisional") so the desktop can start moving; once the
// request is complete it switches to "final"; Stop switches to "stopped".
//
// For that session's desktop calls:
// - stopped: every call is refused, before it runs.
// - provisional: only calls on an allow-list run (looking, scrolling, opening,
//   navigation keys, typing into an address or search box without Enter); every
//   other call is refused without asking, because the full request may change it.
// - final: risky calls ask the person, as without the companion.
// In every mode, a call the rules refuse outright (a Delete with no file selected) is refused.
// A session not named in the file is used by hand and gets the normal flow.
// After the person approves a call, the state is read again: a Stop or a new
// request in the meantime refuses the call (see `stillCurrent`).

import { asBool, isSearchField, normalizeShortcut, targetElement, typesEnter, type Screen, type Verdict } from "./risk.ts"

export type CompanionMode = "provisional" | "final" | "stopped"

export interface CompanionState {
  readonly sessionID: string
  readonly run: number
  readonly mode: CompanionMode
  readonly updatedAt: number
}

export type Gate =
  | { readonly kind: "run" }
  | { readonly kind: "ask"; readonly summary: string }
  | { readonly kind: "refuse"; readonly reason: string }

export const STOPPED_REASON =
  "The person stopped this request. Do not continue and do not retry; wait for their next request."
export const PROVISIONAL_REASON =
  "The person is still speaking, so this step must wait for the full request. Do not try it another way; continue with safe steps or wait."
export const CHANGED_REASON =
  "The person stopped or changed the request while this step waited for approval, so it did not run. Wait for their next request."

export const SCREEN_CHANGED_REASON =
  "The screen changed while the person read the confirmation, so what they approved is not what would happen now. Take a Snapshot and try again if it is still wanted."
export const DECLINED_REASON =
  "The person declined a step of this request, so nothing more is done on the desktop until they answer. Stop and ask them what to do; do not try another way."

/**
 * Calls that only look. After the person declined a step, only these run until
 * their next message: a decline ends the request, it is not an obstacle to route around.
 */
export function looksOnly(tool: string, input: Record<string, unknown>): boolean {
  switch (tool.toLowerCase()) {
    case "snapshot":
    case "screenshot":
      return !input.save_path
    case "wait":
    case "waitfor":
    case "controlstatus":
      return true
    default:
      return false
  }
}

// Keys that only move focus, scroll or switch windows and tabs.
const NAVIGATION_KEYS = new Set([
  "tab", "shift+tab", "up", "down", "left", "right", "escape", "alt+tab", "alt+shift+tab", "ctrl+l", "ctrl+t",
  "ctrl+tab", "ctrl+shift+tab", "pageup", "pagedown", "home", "end",
])

/**
 * Whether a desktop call may run while the request is provisional. Only calls that
 * look, move, open or navigate; nothing that types into documents, presses Enter,
 * clicks, saves or changes the clipboard.
 */
export function allowedWhileProvisional(tool: string, input: Record<string, unknown>, screen: Screen): boolean {
  switch (tool.toLowerCase()) {
    case "snapshot":
    case "screenshot":
      return !input.save_path
    case "wait":
    case "waitfor":
    case "scroll":
    case "open":
    case "controlstatus":
      return true
    case "move":
      return !asBool(input.drag)
    case "app":
      return ["launch", "switch"].includes(String(input.mode ?? "launch"))
    case "shortcut":
      return NAVIGATION_KEYS.has(normalizeShortcut(String(input.shortcut ?? "")))
    case "type": {
      if (typesEnter(input) || asBool(input.clear)) return false
      const into = targetElement(input, screen)
      // An address bar or search box: typing there without Enter changes nothing.
      return into !== undefined && isSearchField(into)
    }
    default:
      return false
  }
}

const MODES: readonly string[] = ["provisional", "final", "stopped"]

/** Reads the state file's text; anything malformed counts as no companion. */
export function parseCompanionState(text: string): CompanionState | undefined {
  let value: unknown
  try {
    value = JSON.parse(text)
  } catch {
    return undefined
  }
  if (typeof value !== "object" || value === null) return undefined
  const { sessionID, run, mode, updatedAt } = value as Record<string, unknown>
  if (typeof sessionID !== "string" || sessionID === "") return undefined
  if (typeof mode !== "string" || !MODES.includes(mode)) return undefined
  return {
    sessionID,
    run: typeof run === "number" ? run : 0,
    mode: mode as CompanionMode,
    updatedAt: typeof updatedAt === "number" ? updatedAt : 0,
  }
}

/** `provisionalOk`: what `allowedWhileProvisional` says about this call. */
export function gate(state: CompanionState | undefined, sessionID: string, verdict: Verdict, provisionalOk: boolean): Gate {
  const normal: Gate = !verdict.risky
    ? { kind: "run" }
    : "refuse" in verdict
      ? { kind: "refuse", reason: verdict.refuse }
      : { kind: "ask", summary: verdict.summary }
  if (state === undefined || state.sessionID !== sessionID) return normal
  switch (state.mode) {
    case "stopped":
      return { kind: "refuse", reason: STOPPED_REASON }
    case "provisional":
      return provisionalOk && !verdict.risky ? { kind: "run" } : { kind: "refuse", reason: PROVISIONAL_REASON }
    case "final":
      return normal
  }
}

/**
 * After the person approved a call: may it still run? Not if the companion has
 * since stopped this session or moved on to another run of it.
 */
export function stillCurrent(before: CompanionState | undefined, after: CompanionState | undefined, sessionID: string): boolean {
  const mine = (s: CompanionState | undefined) => (s?.sessionID === sessionID ? s : undefined)
  const was = mine(before)
  const now = mine(after)
  if (now?.mode === "stopped") return false
  if (was === undefined) return true
  return now !== undefined && now.run === was.run
}

/**
 * After the person approved a call: does a fresh look at the screen still describe the
 * same action? If the window, selection, recipient or text changed while they read the
 * confirmation, what they approved is not what would happen.
 */
export function sameAsApproved(approved: string, now: Verdict): boolean {
  return now.risky && "summary" in now && now.summary === approved
}
