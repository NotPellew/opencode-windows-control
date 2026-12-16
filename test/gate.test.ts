import { describe, expect, test } from "bun:test"
import {
  allowedWhileProvisional,
  gate,
  looksOnly,
  parseCompanionState,
  PROVISIONAL_REASON,
  sameAsApproved,
  stillCurrent,
  STOPPED_REASON,
  type CompanionState,
} from "../src/gate.ts"
import { parseSnapshot } from "../src/risk.ts"

const SAFE = { risky: false } as const
const RISKY = { risky: true, summary: 'Click schaltfläche "Senden"' } as const
const BLOCKED = { risky: true, refuse: "No file is selected" } as const
const at = (mode: CompanionState["mode"]): CompanionState => ({ sessionID: "ses_a", run: 1, mode, updatedAt: 1 })

describe("gate", () => {
  const cases: [string, CompanionState | undefined, string, typeof SAFE | typeof RISKY | typeof BLOCKED, string][] = [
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
    // Calls the rules refuse outright are never put to the person.
    ["no companion: a call the rules refuse is refused", undefined, "ses_a", BLOCKED, "refuse"],
    ["another session: a call the rules refuse is refused", at("stopped"), "ses_b", BLOCKED, "refuse"],
    ["final: a call the rules refuse is refused", at("final"), "ses_a", BLOCKED, "refuse"],
  ]
  // Calls in these cases are on the provisional allow-list; see allowedWhileProvisional below.
  for (const [name, state, sessionID, verdict, expected] of cases) {
    test(name, () => expect(gate(state, sessionID, verdict, true).kind).toBe(expected))
  }

  test("provisional: a call off the allow-list is refused even when it is not risky", () => {
    expect(gate(at("provisional"), "ses_a", SAFE, false).kind).toBe("refuse")
  })

  test("final and unknown sessions ignore the allow-list", () => {
    expect(gate(at("final"), "ses_a", SAFE, false).kind).toBe("run")
    expect(gate(undefined, "ses_a", SAFE, false).kind).toBe("run")
  })

  test("the model is told why", () => {
    expect(gate(at("stopped"), "ses_a", SAFE, true)).toEqual({ kind: "refuse", reason: STOPPED_REASON })
    expect(gate(at("provisional"), "ses_a", RISKY, true)).toEqual({ kind: "refuse", reason: PROVISIONAL_REASON })
    expect(gate(at("final"), "ses_a", RISKY, true)).toEqual({ kind: "ask", summary: RISKY.summary })
    expect(gate(undefined, "ses_a", BLOCKED, true)).toEqual({ kind: "refuse", reason: BLOCKED.refuse })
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

describe("allowedWhileProvisional", () => {
  const screen = parseSnapshot(`window "Neuer Tab - Microsoft Edge"
│   ├── [#1] (600,60) bearbeiten "Adressleiste und Suchleiste"  [action: type]
│   ├── [#2] (700,400) bearbeiten "Nachricht an Max Müller"  [action: type]
│   └── [#3] (900,400) schaltfläche "Weiter"  [action: click]`)
  const cases: [string, string, Record<string, unknown>, boolean][] = [
    ["a Snapshot", "Snapshot", {}, true],
    ["a Snapshot that saves a file", "Snapshot", { save_path: "C:/x.png" }, false],
    ["waiting", "WaitFor", { condition: "window" }, true],
    ["scrolling", "Scroll", { direction: "down" }, true],
    ["moving the pointer", "Move", { loc: [1, 1] }, true],
    ["dragging", "Move", { loc: [1, 1], drag: true }, false],
    ["opening a page", "Open", { target: "https://example.com" }, true],
    ["launching an app", "App", { mode: "launch", name: "Editor" }, true],
    ["switching windows", "App", { mode: "switch", name: "Editor" }, true],
    ["starting an executable", "App", { mode: "launch_executable", executable: "C:/x.exe" }, false],
    ["the address bar shortcut", "Shortcut", { shortcut: "ctrl+l" }, true],
    ["Esc", "Shortcut", { shortcut: "Esc" }, true],
    ["Page down", "Shortcut", { shortcut: "pagedown" }, true],
    ["Ctrl+S saves", "Shortcut", { shortcut: "ctrl+s" }, false],
    ["Ctrl+V pastes", "Shortcut", { shortcut: "ctrl+v" }, false],
    ["Enter", "Shortcut", { shortcut: "enter" }, false],
    ["typing into the address bar", "Type", { label: 1, text: "issues.apache.org" }, true],
    ["typing into the address bar with Enter", "Type", { label: 1, text: "issues.apache.org", press_enter: true }, false],
    ["typing a line break into the address bar", "Type", { label: 1, text: "x\n" }, false],
    ["typing into a message box", "Type", { label: 2, text: "Hallo" }, false],
    ["typing where the Snapshot shows nothing", "Type", { loc: [5, 5], text: "Hallo" }, false],
    ["a click, even on a harmless button", "Click", { label: 3 }, false],
    ["replacing the clipboard", "Clipboard", { mode: "set", text: "x" }, false],
    ["a file write", "FileSystem", { mode: "write", path: "C:/a.txt" }, false],
    ["PowerShell", "PowerShell", { command: "Get-Date" }, false],
    ["a tool it does not know", "Teleport", {}, false],
  ]
  for (const [name, tool, input, expected] of cases) {
    test(`${name}: ${expected ? "runs" : "refused"}`, () => expect(allowedWhileProvisional(tool, input, screen)).toBe(expected))
  }
})

describe("stillCurrent after approval", () => {
  const run = (n: number, mode: CompanionState["mode"] = "final"): CompanionState => ({ sessionID: "ses_a", run: n, mode, updatedAt: 1 })
  const cases: [string, CompanionState | undefined, CompanionState | undefined, boolean][] = [
    ["nothing changed", run(1), run(1), true],
    ["the person said Stop meanwhile", run(1), run(1, "stopped"), false],
    ["a new request started meanwhile", run(1), run(2, "provisional"), false],
    ["the companion went away meanwhile", run(1), undefined, false],
    ["no companion before or after", undefined, undefined, true],
    ["a Stop for this session appeared meanwhile", undefined, run(1, "stopped"), false],
    ["another session changed", run(1), { ...run(5), sessionID: "ses_b" }, false],
  ]
  for (const [name, before, after, expected] of cases) {
    test(name, () => expect(stillCurrent(before, after, "ses_a")).toBe(expected))
  }
})

describe("after a decline only looking runs", () => {
  const cases: [string, string, Record<string, unknown>, boolean][] = [
    ["Snapshot", "Snapshot", {}, true],
    ["Screenshot", "Screenshot", {}, true],
    ["a Screenshot saved to a file", "Screenshot", { save_path: "C:/x.png" }, false],
    ["Wait", "Wait", { duration: 1 }, true],
    ["WaitFor", "WaitFor", {}, true],
    ["ControlStatus", "ControlStatus", { release: true }, true],
    ["Click", "Click", { label: 1 }, false],
    ["Type", "Type", { label: 1, text: "x" }, false],
    ["Shortcut", "Shortcut", { shortcut: "tab" }, false],
    ["Move", "Move", { loc: [1, 1] }, false],
    ["Scroll", "Scroll", {}, false],
    ["Clipboard", "Clipboard", { mode: "get" }, false],
    ["Open", "Open", { target: "notepad" }, false],
    ["an unknown tool", "Teleport", {}, false],
  ]
  for (const [name, tool, input, expected] of cases) {
    test(name, () => expect(looksOnly(tool, input)).toBe(expected))
  }
})

describe("after approval, the screen must still show what was approved", () => {
  const approved = 'Send a message. To: Max Müller. Text: "Hallo". (Click schaltfläche "Senden" in "Chat")'
  const cases: [string, Parameters<typeof sameAsApproved>[1], boolean][] = [
    ["the same confirmation runs", { risky: true, summary: approved }, true],
    ["a changed text is refused", { risky: true, summary: approved.replace("Hallo", "Hallo und Tschüss") }, false],
    ["a changed recipient is refused", { risky: true, summary: approved.replace("Max Müller", "Anna Berger") }, false],
    ["a call that no longer looks risky is refused: the target moved", { risky: false }, false],
    ["a call the rules now refuse is refused", { risky: true, refuse: "No file is selected" }, false],
  ]
  for (const [name, now, expected] of cases) {
    test(name, () => expect(sameAsApproved(approved, now)).toBe(expected))
  }
})
