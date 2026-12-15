import { describe, expect, test } from "bun:test"
import { assess, normalizeShortcut, parseSnapshot } from "../src/risk.ts"

// Shaped like Windows-MCP's Snapshot element list (tree/views.py `_render_tree`).
const SNAPSHOT = `Interactive Elements:
window "Posteingang - max@example.com - Outlook"
├── (812,64) button "Senden"  [action: click]
├── (300,200) edit "An"  [action: type] focused
└── (40,500) button "Postfach"  [action: click]

window "Rechner"
├── (1500,700) button "Gleich"  [action: click]
└── (1400,700) button "Löschen"  [action: click]`

const elements = parseSnapshot(SNAPSHOT)

describe("parseSnapshot", () => {
  test("reads every element with its window, centre, type and name", () => {
    expect(elements).toHaveLength(5)
    expect(elements[0]).toEqual({
      window: "Posteingang - max@example.com - Outlook",
      x: 812,
      y: 64,
      type: "button",
      name: "Senden",
    })
    expect(elements[4]?.window).toBe("Rechner")
  })
})

describe("assess", () => {
  const cases: [string, string, Record<string, unknown>, boolean][] = [
    ["click on a send button asks", "Click", { loc: [812, 64] }, true],
    ["click a few pixels off the centre still matches", "Click", { loc: [815, 60] }, true],
    ["click on a harmless button runs", "Click", { loc: [1500, 700] }, false],
    ["'Postfach' is not 'post'", "Click", { loc: [40, 500] }, false],
    ["German delete button asks", "Click", { loc: "1400,700" }, true],
    ["click on an unknown spot runs", "Click", { loc: [5, 5] }, false],
    ["label is not trusted across windows", "Click", { label: 0 }, false],
    ["typing without Enter runs", "Type", { loc: [300, 200], text: "hallo" }, false],
    ["Enter in a mail app asks", "Type", { loc: [300, 200], text: "hallo", press_enter: true }, true],
    ["Enter in a search box runs", "Type", { loc: [1500, 700], text: "kalender", press_enter: "true" }, false],
    ["risky words with Enter ask anywhere", "Type", { loc: [5, 5], text: "delete all", press_enter: true }, true],
    ["ctrl+enter asks", "Shortcut", { shortcut: "Ctrl+Enter" }, true],
    ["German Strg+Entf modifiers are understood", "Shortcut", { shortcut: "Shift+Entf" }, true],
    ["copy runs", "Shortcut", { shortcut: "ctrl+c" }, false],
    ["PowerShell always asks", "PowerShell", { command: "Get-Date" }, true],
    ["reading a file runs", "FileSystem", { mode: "read", path: "C:/a.txt" }, false],
    ["deleting a file asks", "FileSystem", { mode: "delete", path: "C:/a.txt" }, true],
    ["killing a process asks", "Process", { mode: "kill", name: "notepad.exe" }, true],
    ["listing processes runs", "Process", { mode: "list" }, false],
    ["opening an app by name runs", "App", { mode: "launch", name: "Rechner" }, false],
    ["starting an executable asks", "App", { mode: "launch_executable", executable: "C:/x.exe" }, true],
    ["registry write asks", "Registry", { mode: "set", path: "HKCU:/x" }, true],
    ["screenshots run", "Screenshot", {}, false],
  ]
  for (const [name, tool, input, expected] of cases) {
    test(name, () => expect(assess(tool, input, elements).risky).toBe(expected))
  }

  test("the confirmation names the element and its window", () => {
    expect(assess("Click", { loc: [812, 64] }, elements)).toEqual({
      risky: true,
      summary: 'Click button "Senden" in "Posteingang - max@example.com - Outlook"',
    })
  })
})

describe("normalizeShortcut", () => {
  test("orders modifiers and maps aliases", () => {
    expect(normalizeShortcut("Shift + Strg + Return")).toBe("ctrl+shift+enter")
    expect(normalizeShortcut("Delete+Alt+Control")).toBe("ctrl+alt+delete")
  })
})
