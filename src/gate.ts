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
// - provisional: risky calls are refused without asking; the full request may change them.
// - final: risky calls ask the person, as without the companion.
// A session not named in the file is used by hand and gets the normal flow.

import type { Verdict } from "./risk.ts"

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

export function gate(state: CompanionState | undefined, sessionID: string, verdict: Verdict): Gate {
  const normal: Gate = verdict.risky ? { kind: "ask", summary: verdict.summary } : { kind: "run" }
  if (state === undefined || state.sessionID !== sessionID) return normal
  switch (state.mode) {
    case "stopped":
      return { kind: "refuse", reason: STOPPED_REASON }
    case "provisional":
      return verdict.risky ? { kind: "refuse", reason: PROVISIONAL_REASON } : { kind: "run" }
    case "final":
      return normal
  }
}
