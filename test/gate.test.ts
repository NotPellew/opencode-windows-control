import { describe, expect, test } from "bun:test"
import { gate, parseCompanionState, PROVISIONAL_REASON, STOPPED_REASON, type CompanionState } from "../src/gate.ts"

const SAFE = { risky: false } as const
const RISKY = { risky: true, summary: 'Click schaltfläche "Senden"' } as const
const at = (mode: CompanionState["mode"]): CompanionState => ({ sessionID: "ses_a", run: 1, mode, updatedAt: 1 })

describe("gate", () => {
  const cases: [string, CompanionState | undefined, string, typeof SAFE | typeof RISKY, string][] = [
    ["no companion: a safe call runs", undefined, "ses_a", SAFE, "run"],
    ["no companion: a risky call asks", undefined, "ses_a", RISKY, "ask"],
    ["another session: a risky call asks", at("stopped"), "ses_b", RISKY, "ask"],
    ["another session: a safe call runs", at("stopped"), "ses_b", SAFE, "run"],
    ["stopped: a safe call is refused", at("stopped"), "ses_a", SAFE, "refuse"],
    ["stopped: a risky call is refused without asking", at("stopped"), "ses_a", RISKY, "refuse"],
    ["provisional: a safe call runs", at("provisional"), "ses_a", SAFE, "run"],
    ["provisional: a risky call is refused without asking", at("provisional"), "ses_a", RISKY, "refuse"],
    ["final: a safe call runs", at("final"), "ses_a", SAFE, "run"],
    ["final: a risky call asks", at("final"), "ses_a", RISKY, "ask"],
  ]
  for (const [name, state, sessionID, verdict, expected] of cases) {
    test(name, () => expect(gate(state, sessionID, verdict).kind).toBe(expected))
  }

  test("the model is told why", () => {
    expect(gate(at("stopped"), "ses_a", SAFE)).toEqual({ kind: "refuse", reason: STOPPED_REASON })
    expect(gate(at("provisional"), "ses_a", RISKY)).toEqual({ kind: "refuse", reason: PROVISIONAL_REASON })
    expect(gate(at("final"), "ses_a", RISKY)).toEqual({ kind: "ask", summary: RISKY.summary })
  })
})

describe("parseCompanionState", () => {
  test("reads the companion's file", () => {
    expect(parseCompanionState('{"sessionID":"ses_a","run":3,"mode":"final","updatedAt":1700000000000}')).toEqual({
      sessionID: "ses_a",
      run: 3,
      mode: "final",
      updatedAt: 1700000000000,
    })
  })

  const broken: [string, string][] = [
    ["half-written JSON", '{"sessionID":"ses_a","mo'],
    ["an unknown mode", '{"sessionID":"ses_a","mode":"paused"}'],
    ["no session", '{"mode":"stopped"}'],
    ["not an object", '"stopped"'],
  ]
  for (const [name, text] of broken) {
    test(`${name} counts as no companion`, () => expect(parseCompanionState(text)).toBeUndefined())
  }
})
