import { describe, expect, test } from "bun:test"
import { compactView, openedWindow, windowList } from "../src/view.ts"

// Shaped like a real Windows-MCP 0.9.1 Snapshot (names replaced).
const SNAPSHOT = `
    Cursor Position: (904, 572)
Visible Displays: 0:\\\\.\\DISPLAY1 (0,0,1920,1080) primary

    Active Desktop:
    Name
---------
Desktop 1

    Focused Window:
    Name                             Depth  Status      Width    Height    Handle
-------------------------------  -------  --------  -------  --------  --------
Rechner                              3  Normal       1440       740    788438

    Opened Windows:
    Name                                   Depth  Status       Width    Height    Handle
-------------------------------------  -------  ---------  -------  --------  --------
Rechner                                      3  Normal        1298      1010   5834066
Downloads – Datei-Explorer                  12  Normal        1918      1018   3932406


UI Tree:
desktop
├── window "Rechner"
│   ├── [#35] (1246,21) schaltfläche ""Rechner" minimieren"  [action: click]
│   ├── gruppe "Zehnertastatur"
│   │   ├── [#16] (440,944) schaltfläche "Null"  [action: click]
│   │   └── [#15] (221,838) schaltfläche "Eins"  [action: click]
│   └── [#4] (1189,149) listenelement "37 × 48= 1.776"  [action: click]
├── window "Taskleiste"
│   └── bereich "Taskleiste"
│       └── [#0] (1912,1050) schaltfläche "Desktop anzeigen"  [action: click]
└── window ""

[UI tree truncated at 500 elements. Set WINDOWS_MCP_MAX_TREE_ELEMENTS for a complete tree.]`

describe("compactView", () => {
  const view = compactView(JSON.stringify([SNAPSHOT]))

  test("shows the focused window's elements, indented by depth, and the other windows by name", () => {
    expect(view).toBe(`Focused window: Rechner
Other windows: Downloads – Datei-Explorer
Elements of "Rechner":
[#35] (1246,21) schaltfläche ""Rechner" minimieren"  [action: click]
gruppe "Zehnertastatur"
  [#16] (440,944) schaltfläche "Null"  [action: click]
  [#15] (221,838) schaltfläche "Eins"  [action: click]
[#4] (1189,149) listenelement "37 × 48= 1.776"  [action: click]
[UI tree truncated at 500 elements. Set WINDOWS_MCP_MAX_TREE_ELEMENTS for a complete tree.]`)
  })

  test("is much shorter than the Snapshot", () => {
    expect(view.length).toBeLessThan(SNAPSHOT.length / 2)
  })

  test("text without a UI tree passes through", () => {
    expect(compactView("No elements")).toBe("No elements")
  })
})

describe("windowList and openedWindow", () => {
  const before = windowList(SNAPSHOT)

  test("lists the focused window first, then the others, with handles", () => {
    expect(before).toEqual([
      { name: "Rechner", handle: 788438 },
      { name: "Rechner", handle: 5834066 },
      { name: "Downloads – Datei-Explorer", handle: 3932406 },
    ])
  })

  const cases: [string, { name: string; handle: number }[], { name: string; handle: number } | undefined][] = [
    ["a new window", [...before, { name: "Unbenannt – Editor", handle: 42 }], { name: "Unbenannt – Editor", handle: 42 }],
    [
      "a window whose title changed",
      [before[0]!, before[1]!, { name: "Jira – Microsoft Edge", handle: 3932406 }],
      { name: "Jira – Microsoft Edge", handle: 3932406 },
    ],
    ["nothing new", before, undefined],
  ]
  for (const [name, after, expected] of cases) {
    test(name, () => expect(openedWindow(before, after)).toEqual(expected))
  }
})
