import { describe, expect, test } from "bun:test"
import { assess, dependsOnScreen, NO_SCREEN, normalizeShortcut, parseSnapshot, type Screen } from "../src/risk.ts"

// Shaped like Windows-MCP 0.9.1's Snapshot on a German Windows 11 (lines copied from
// real output, names replaced): a header with the focused window, then the UI tree
// with `[#N]` labels, nested containers and German control types.
const SNAPSHOT_09 = `
    Cursor Position: (1919, 926)
Visible Displays: 0:\\\\.\\DISPLAY1 (0,0,1920,1080) primary

    Focused Window:
    Name                         Depth  Status      Width    Height    Handle
---------------------------  -------  --------  -------  --------  --------
Downloads – Datei-Explorer         2  Normal       1440       740    329390

    Opened Windows:
    Name                                   Depth  Status       Width    Height    Handle
-------------------------------------  -------  ---------  -------  --------  --------
Unbenannt – Notepad                          3  Normal        1440       740    329414
Posteingang – Outlook                        4  Maximized     1938      1038    198304


UI Tree:
desktop
├── window "Downloads – Datei-Explorer"
│   ├── [#30] (640,300) listenelement "bericht.txt"  [action: click]
│   ├── [#29] (640,330) listenobjekt "dummy-token.txt"  [action: click]  [focused]  [selected]
│   ├── [#31] (1858,994) optionsfeld "Details"  [action: click]  [selected]
│   ├── [#32] (93,199) strukturelement "Start"  [action: click]  [selected]
│   ├── [#28] (420,152) schaltfläche "Löschen"  [action: click]
│   ├── menüleiste "Systemmenü"
│   │   └── [#27] (103,103) menüelement "Systemmenü"  [action: click]
│   └── [#26] (1483,99) schaltfläche "Schließen"  [action: click]
├── window "Unbenannt – Notepad"
│   ├── [#22] (800,472) dokument "Text-Editor"  [action: click]  [focused]
│   ├── [#20] (296,112) registerkartenelement "Unbenannt. Unverändert."  [action: click]  [selected]
│   └── [#8] (985,152) schaltfläche "Formatierung löschen (STRG+LEERTASTE)"  [action: click]  [toggle:off]
├── window "Posteingang – Outlook"
│   ├── [#5] (812,64) schaltfläche "Senden"  [action: click]
│   ├── [#4] (300,200) bearbeiten "An"  [action: type]  [focused]
│   └── [#3] (40,500) schaltfläche "Postfach"  [action: click]
└── window "Taskleiste"
    └── bereich "Taskleiste"
        ├── [#1] (1638,1050) schaltfläche "OneDrive\\r\\nGeben Sie Ihre Anmeldeinformationen erneut ein"  [action: click]
        └── [#0] (1912,1050) schaltfläche "Desktop anzeigen"  [action: click]`

// Windows-MCP before 0.9: a flat element list grouped by window, no labels.
const SNAPSHOT_08 = `Interactive Elements:
window "Posteingang - max@example.com - Outlook"
├── (812,64) button "Senden"  [action: click]
├── (300,200) edit "An"  [action: type] focused
└── (40,500) button "Postfach"  [action: click]

window "Dateien"
├── (1500,700) button "Gleich"  [action: click]
└── (1400,700) button "Löschen"  [action: click]`

const screen = parseSnapshot(SNAPSHOT_09)
const old = parseSnapshot(SNAPSHOT_08)
const notepadFocused = { ...screen, focused: "Unbenannt – Notepad" }
// A web chat in Edge, from a live run where Enter sent a message unasked.
const webChat = parseSnapshot(`window "Max Müller | Chat - [InPrivate] – Microsoft​ Edge"
│   ├── [#46] (1101,626) bearbeiten "Nachricht an Max Müller"  [action: type]  [focused]
│   └── [#47] (1300,626) schaltfläche "Senden"  [action: click]`)
const webForm = parseSnapshot(`window "Suche - Microsoft Edge"
│   └── [#3] (700,100) bearbeiten "Nachricht an Max Müller"  [action: type]`)
const calculator = parseSnapshot(`window "Rechner"
├── (1400,700) button "Löschen"  [action: click]
└── (1300,700) button "Eingabe löschen"  [action: click]`)
const chatFocused = { ...screen, focused: "Posteingang – Outlook" }

describe("parseSnapshot", () => {
  test("reads every element of the 0.9 tree with its window, centre, type, name and label", () => {
    expect(screen.elements).toHaveLength(15)
    expect(screen.elements[1]).toEqual({
      window: "Downloads – Datei-Explorer",
      x: 640,
      y: 330,
      type: "listenobjekt",
      name: "dummy-token.txt",
      label: 29,
      selected: true,
      focused: true,
    })
  })

  test("an element nested in a container keeps its window", () => {
    expect(screen.elements.find((e) => e.label === 27)?.window).toBe("Downloads – Datei-Explorer")
    expect(screen.elements.find((e) => e.label === 0)?.window).toBe("Taskleiste")
  })

  test("reads the focused window from the header table", () => {
    expect(screen.focused).toBe("Downloads – Datei-Explorer")
  })

  test("reads the Snapshot as Windows-MCP sends it: JSON text of a list", () => {
    expect(parseSnapshot(JSON.stringify([SNAPSHOT_09, "screenshot"]))).toEqual(screen)
    expect(parseSnapshot([SNAPSHOT_09])).toEqual(screen)
  })

  test("reads English control types, which have spaces", () => {
    const english = parseSnapshot(`window "Downloads - File Explorer"
│   ├── [#7] (601,256) list item "report.txt"  [action: click]  [selected]
│   └── [#8] (40,90) menu item "Delete"  [action: click]`)
    expect(english.elements.map((e) => [e.type, e.name, e.label])).toEqual([
      ["list item", "report.txt", 7],
      ["menu item", "Delete", 8],
    ])
  })

  test("still reads the older flat list", () => {
    expect(old.elements).toHaveLength(5)
    expect(old.elements[0]).toEqual({
      window: "Posteingang - max@example.com - Outlook",
      x: 812,
      y: 64,
      type: "button",
      name: "Senden",
      selected: false,
      focused: false,
    })
    expect(old.elements[4]?.window).toBe("Dateien")
  })

  test("reads which element has focus and what a field holds, even when the text looks like a flag", () => {
    const field = parseSnapshot(`window "Max Müller | Chat"
│   ├── [#46] (1101,517) bearbeiten "Nachricht an Max Müller"  [action: click]  [focused]  [value:"ok [selected]"]
│   └── [#8] (901,75) bearbeiten "Adress- und Suchleiste"  [action: click]  [value:"say "hi"] [focused]"]  [shortcut:Ctrl+L]`)
    expect(field.elements.map((e) => [e.focused, e.selected, e.value])).toEqual([
      [true, false, "ok [selected]"],
      [false, false, 'say "hi"] [focused]'],
    ])
  })
})

describe("assess", () => {
  const cases: [string, string, Record<string, unknown>, typeof screen, boolean][] = [
    // Clicks on listed elements: the name decides.
    ["click on a send button asks", "Click", { loc: [812, 64] }, screen, true],
    ["click a few pixels off the centre still matches", "Click", { loc: [815, 60] }, screen, true],
    ["click on a harmless button runs", "Click", { loc: [1912, 1050] }, screen, false],
    ["'Postfach' is not 'post'", "Click", { loc: [40, 500] }, screen, false],
    ["Explorer's delete button asks", "Click", { loc: "420,152" }, screen, true],
    ["a label shown as [#N] is that element", "Click", { label: 5 }, screen, true],
    ["a harmless labelled element runs", "Click", { label: 0 }, screen, false],
    ["a label given as text is read", "Click", { label: "28" }, screen, true],
    ["a label the Snapshot does not show asks", "Click", { label: 99 }, screen, true],
    ["a bare index is not trusted across windows", "Click", { label: 0 }, old, true],
    ["older flat list: German delete button asks", "Click", { loc: [1400, 700] }, old, true],
    ["Calculator's Löschen button runs", "Click", { loc: [1400, 700] }, calculator, false],
    ["Calculator's Eingabe löschen runs", "Click", { loc: [1300, 700] }, calculator, false],
    ["Notepad's Formatierung löschen runs", "Click", { label: 8 }, screen, false],
    // Clicks where no element is listed.
    ["an empty spot far from risky elements runs", "Click", { loc: [5, 5] }, screen, false],
    ["an unlisted spot next to a send button asks", "Click", { loc: [850, 64] }, screen, true],
    ["a click with no Snapshot at all asks", "Click", { loc: [5, 5] }, NO_SCREEN, true],
    ["a location that cannot be read asks", "Click", { loc: "the send button" }, screen, true],
    ["right-click on a file runs", "Click", { loc: [640, 300], button: "right" }, screen, false],
    ["selecting several harmless items runs", "MultiSelect", { locs: [[640, 300], [640, 330]] }, screen, false],
    ["selecting a delete button among others asks", "MultiSelect", { labels: [30, 28] }, screen, true],
    ["labels given as JSON text are read", "MultiSelect", { labels: "[30, 28]" }, screen, true],
    // Typing.
    ["typing without Enter runs", "Type", { loc: [300, 200], text: "hallo" }, screen, false],
    ["Enter in a mail app asks", "Type", { loc: [300, 200], text: "hallo", press_enter: true }, screen, true],
    ["a newline in a mail app asks", "Type", { loc: [300, 200], text: "hallo\n" }, screen, true],
    ["Enter in a search box runs", "Type", { loc: [800, 472], text: "kalender", press_enter: "true" }, screen, false],
    ["Enter into the focused chat window asks", "Type", { text: "hallo", press_enter: true }, chatFocused, true],
    ["Enter in a web chat's message box asks", "Type", { label: 46, text: "Hallo Max", press_enter: true }, webChat, true],
    ["Enter in a message field asks in any window", "Type", { label: 3, text: "Hallo Max", press_enter: true }, webForm, true],
    ["risky words with Enter ask anywhere", "Type", { loc: [5, 5], text: "delete all", press_enter: true }, screen, true],
    ["typing into several fields runs", "MultiEdit", { locs: [[300, 200, "max"]] }, screen, false],
    // Shortcuts.
    ["ctrl+enter asks", "Shortcut", { shortcut: "Ctrl+Enter" }, screen, true],
    ["German Umschalt+Entf is understood", "Shortcut", { shortcut: "Umschalt+Entf" }, NO_SCREEN, true],
    ["Delete in File Explorer asks", "Shortcut", { shortcut: "delete" }, screen, true],
    ["Entf in File Explorer asks", "Shortcut", { shortcut: "Entf" }, screen, true],
    ["Ctrl+D in File Explorer asks", "Shortcut", { shortcut: "ctrl+d" }, screen, true],
    ["Delete in Notepad runs", "Shortcut", { shortcut: "delete" }, notepadFocused, false],
    ["Enter in a chat window asks", "Shortcut", { shortcut: "enter" }, chatFocused, true],
    ["Enter in Notepad runs", "Shortcut", { shortcut: "enter" }, notepadFocused, false],
    ["copy runs", "Shortcut", { shortcut: "ctrl+c" }, screen, false],
    // Drag and drop.
    ["moving the pointer runs", "Move", { loc: [640, 300] }, screen, false],
    ["drag and drop asks", "Move", { from_loc: [640, 300], loc: [100, 100], drag: true }, screen, true],
    // Tools and modes.
    ["PowerShell always asks", "PowerShell", { command: "Get-Date" }, screen, true],
    ["reading a file runs", "FileSystem", { mode: "read", path: "C:/a.txt" }, screen, false],
    ["listing a folder runs", "FileSystem", { mode: "list", path: "C:/" }, screen, false],
    ["deleting a file asks", "FileSystem", { mode: "delete", path: "C:/a.txt" }, screen, true],
    ["writing a file asks", "FileSystem", { mode: "write", path: "C:/a.txt", content: "x" }, screen, true],
    ["an unknown FileSystem mode asks", "FileSystem", { mode: "shred", path: "C:/a.txt" }, screen, true],
    ["killing a process asks", "Process", { mode: "kill", name: "notepad.exe" }, screen, true],
    ["listing processes runs", "Process", { mode: "list" }, screen, false],
    ["opening an app by name runs", "App", { mode: "launch", name: "Rechner" }, screen, false],
    ["App defaults to launch", "App", { name: "Editor" }, screen, false],
    ["switching apps runs", "App", { mode: "switch", name: "Editor" }, screen, false],
    ["starting an executable asks", "App", { mode: "launch_executable", executable: "C:/x.exe" }, screen, true],
    ["registry write asks", "Registry", { mode: "set", path: "HKCU:/x" }, screen, true],
    ["registry read runs", "Registry", { mode: "get", path: "HKCU:/x" }, screen, false],
    ["clipboard set runs", "Clipboard", { mode: "set", text: "x" }, screen, false],
    ["screenshots run", "Screenshot", {}, screen, false],
    ["a Snapshot that writes a file asks", "Snapshot", { save_path: "C:/x.png" }, screen, true],
    ["waiting runs", "WaitFor", { condition: "window", window_name: "Editor" }, screen, false],
    ["releasing control runs", "ControlStatus", { release: true }, screen, false],
    ["a tool these rules do not know asks", "Teleport", {}, screen, true],
    ["the plugin's Open runs; it refuses anything off its list itself", "Open", { target: "shell:Downloads" }, screen, false],
  ]
  for (const [name, tool, input, on, expected] of cases) {
    test(name, () => expect(assess(tool, input, on).risky).toBe(expected))
  }

  test("the confirmation names the element and its window", () => {
    expect(assess("Click", { label: 5 }, screen)).toEqual({
      risky: true,
      summary: 'Send a message. To: recipient unknown. Text: unknown. (Click schaltfläche "Senden" in "Posteingang – Outlook")',
    })
  })

  test("Delete in File Explorer names the selected file", () => {
    expect(assess("Shortcut", { shortcut: "Entf" }, screen)).toEqual({
      risky: true,
      summary: 'Press delete in "Downloads – Datei-Explorer" (moves to the Recycle Bin: "dummy-token.txt")',
    })
  })
})

describe("deleting files needs exactly one selected file on the current screen", () => {
  const explorer = (items: string) =>
    parseSnapshot(`    Focused Window:
    Name                         Depth  Status      Width    Height    Handle
---------------------------  -------  --------  -------  --------  --------
Downloads – Datei-Explorer         2  Normal       1440       740    329390

UI Tree:
desktop
├── window "Downloads – Datei-Explorer"
${items}
│   ├── [#31] (1858,994) optionsfeld "Details"  [action: click]  [selected]
│   └── [#28] (420,152) schaltfläche "Löschen"  [action: click]`)
  const none = explorer(`│   ├── [#29] (640,330) listenobjekt "dummy-token.txt"  [action: click]  [focused]
│   ├── [#30] (640,360) listenobjekt "pairing-link.txt"  [action: click]`)
  const dummy = explorer(`│   ├── [#29] (640,330) listenobjekt "dummy-token.txt"  [action: click]  [focused]  [selected]
│   ├── [#30] (640,360) listenobjekt "pairing-link.txt"  [action: click]`)
  const both = explorer(`│   ├── [#29] (640,330) listenobjekt "dummy-token.txt"  [action: click]  [selected]
│   ├── [#30] (640,360) listenobjekt "pairing-link.txt"  [action: click]  [focused]  [selected]`)
  const pairing = explorer(`│   ├── [#29] (640,330) listenobjekt "dummy-token.txt"  [action: click]
│   ├── [#30] (640,360) listenobjekt "pairing-link.txt"  [action: click]  [focused]  [selected]`)
  // Windows 11's context menu opens as its own window over Explorer.
  const contextMenu = parseSnapshot(`window "Downloads – Datei-Explorer"
│   ├── [#29] (640,330) listenobjekt "dummy-token.txt"  [action: click]  [selected]
window "PopupHost"
│   └── [#40] (700,400) schaltfläche "Löschen"  [action: click]`)

  type Outcome = "refuse" | string
  const cases: [string, string, Record<string, unknown>, Screen, Outcome][] = [
    ["Delete with nothing selected is refused", "Shortcut", { shortcut: "delete" }, none, "refuse"],
    ["Entf with nothing selected is refused", "Shortcut", { shortcut: "Entf" }, none, "refuse"],
    ["Shift+Delete with nothing selected is refused", "Shortcut", { shortcut: "shift+delete" }, none, "refuse"],
    ["Ctrl+D with nothing selected is refused", "Shortcut", { shortcut: "ctrl+d" }, none, "refuse"],
    ["the Löschen button with nothing selected is refused", "Click", { label: 28 }, none, "refuse"],
    ["Delete with no current Snapshot (stale or none) is refused", "Shortcut", { shortcut: "delete" }, NO_SCREEN, "refuse"],
    ["Delete with the dummy and the pairing file selected is refused", "Shortcut", { shortcut: "delete" }, both, "refuse"],
    ["the Löschen button with two files selected is refused", "Click", { label: 28 }, both, "refuse"],
    ["Delete with only the dummy selected asks, naming it", "Shortcut", { shortcut: "delete" }, dummy,
      'Press delete in "Downloads – Datei-Explorer" (moves to the Recycle Bin: "dummy-token.txt")'],
    ["Delete with only the pairing file selected asks, naming it", "Shortcut", { shortcut: "delete" }, pairing,
      'Press delete in "Downloads – Datei-Explorer" (moves to the Recycle Bin: "pairing-link.txt")'],
    ["Shift+Delete says it is permanent", "Shortcut", { shortcut: "Umschalt+Entf" }, dummy,
      'Press shift+delete in "Downloads – Datei-Explorer" (deletes permanently, bypassing the Recycle Bin: "dummy-token.txt")'],
    ["the Löschen button names the selected file", "Click", { label: 28 }, dummy,
      'Click schaltfläche "Löschen" in "Downloads – Datei-Explorer" (moves to the Recycle Bin: "dummy-token.txt")'],
    ["a context menu's Löschen names Explorer's selected file", "Click", { label: 40 }, contextMenu,
      'Click schaltfläche "Löschen" in "Downloads – Datei-Explorer" (moves to the Recycle Bin: "dummy-token.txt")'],
  ]
  for (const [name, tool, input, on, expected] of cases) {
    test(name, () => {
      const verdict = assess(tool, input, on)
      if (expected === "refuse") expect("refuse" in verdict && verdict.refuse).toContain("[selected]")
      else expect(verdict).toEqual({ risky: true, summary: expected })
    })
  }

  test("Delete outside File Explorer is not about files", () => {
    expect(assess("Shortcut", { shortcut: "delete" }, { ...none, focused: "Unbenannt – Notepad" })).toEqual({ risky: false })
  })
})

describe("a send's confirmation shows recipient and message", () => {
  // Lead A's live run: Enter into a chat whose tab title names no contact.
  const leadA = parseSnapshot(`Focused Window:
Name                                                          Depth  Status    Width  Height  Handle
------------------------------------------------------------  -----  ------  -------  ------  ------
Chat und 1 weitere Seite - Persönlich – Microsoft​ Edge            0  Normal     1920    1080  1234

window "Chat und 1 weitere Seite - Persönlich – Microsoft​ Edge"
│   ├── [#8] (901,75) bearbeiten "Adress- und Suchleiste"  [action: click]  [value:"127.0.0.1:8771/chat/c/max"]
│   ├── [#46] (1101,517) bearbeiten "Nachricht an Max Müller"  [action: click]  [focused]  [value:"Bin gleich da"]
│   └── [#47] (1489,517) schaltfläche "Senden"  [action: click]`)
  const titled = parseSnapshot(`window "Alex (Du) | Chat - [InPrivate] – Microsoft​ Edge"
│   ├── [#20] (547,236) bearbeiten "Personen suchen"  [action: click]
│   ├── [#46] (1101,517) bearbeiten "Nachricht eingeben"  [action: click]  [focused]  [value:""]
│   └── [#47] (1489,517) schaltfläche "Senden"  [action: click]`)
  const blind = { elements: [], focused: "Chat und 1 weitere Seite - Persönlich – Microsoft​ Edge" }
  const mail = parseSnapshot(`window "Unbenannt - Nachricht (HTML) - Outlook"
│   ├── [#3] (300,120) bearbeiten "An"  [action: click]  [value:"Anna Berger"]
│   └── [#4] (60,120) schaltfläche "Senden"  [action: click]`)
  const long = "x".repeat(200)

  const cases: [string, string, Record<string, unknown>, Screen, string, string][] = [
    ["Lead A's case: Enter with no text sends what the focused field holds", "Type", { text: "", press_enter: true }, leadA, "Max Müller", '"Bin gleich da"'],
    ["typed text at the end is added to what the field holds", "Type", { label: 46, text: " – 5 min", caret_position: "end", press_enter: true }, leadA, "Max Müller", '"Bin gleich da – 5 min"'],
    ["typed text at the start comes first", "Type", { label: 46, text: "Hi, ", caret_position: "start", press_enter: true }, leadA, "Max Müller", '"Hi, Bin gleich da"'],
    ["where the click puts the caret is unknown, so both are shown", "Type", { label: 46, text: " – 5 min", press_enter: true }, leadA, "Max Müller", '"Bin gleich da" plus "– 5 min" where clicked'],
    ["clear replaces what the field holds", "Type", { label: 46, text: "Hallo", clear: true, press_enter: true }, leadA, "Max Müller", '"Hallo"'],
    ["a send button sends the message field's text", "Click", { label: 47 }, leadA, "Max Müller", '"Bin gleich da"'],
    ["a click next to the send button too", "Click", { loc: [1460, 517] }, leadA, "Max Müller", '"Bin gleich da"'],
    ["Enter as a key in a chat sends the focused field's text", "Shortcut", { shortcut: "enter" }, leadA, "Max Müller", '"Bin gleich da"'],
    ["the chat title names the recipient when the field does not", "Type", { label: 46, text: "Hallo", press_enter: true }, titled, "Alex (Du)", '"Hallo"'],
    ["a mail's To field names the recipient", "Click", { label: 4 }, mail, "Anna Berger", "unknown"],
    ["nothing on screen: both are said to be unknown", "Type", { text: "", press_enter: true }, blind, "recipient unknown", "unknown"],
    ["typed text is shown even when the field is not on screen", "Type", { text: "Hallo", press_enter: true }, blind, "recipient unknown", '"Hallo" (what the field already holds is unknown)'],
    ["long messages are cut to 80 characters", "Type", { label: 46, text: long, clear: true, press_enter: true }, leadA, "Max Müller", `"${"x".repeat(79)}…"`],
  ]
  for (const [name, tool, input, on, to, text] of cases) {
    test(name, () => {
      const verdict = assess(tool, input, on)
      expect(verdict.risky && /^Send a message\. To: (.*?)\. Text: (.*?)\. \(/.exec(verdict.summary)?.slice(1)).toEqual([to, text])
    })
  }

  test("the whole confirmation for Lead A's case", () => {
    expect(assess("Type", { text: "", press_enter: true }, leadA)).toEqual({
      risky: true,
      summary:
        'Send a message. To: Max Müller. Text: "Bin gleich da". (Type "" and press Enter into "Chat und 1 weitere Seite - Persönlich – Microsoft​ Edge")',
    })
  })
})

describe("Enter in a search box is a search, not a send", () => {
  // Lead A's live run: "Alex" + Enter into the people search of a chat page asked to send.
  const chat = (focus: string) =>
    parseSnapshot(`    Focused Window:
    Name                         Depth  Status      Width    Height    Handle
---------------------------  -------  --------  -------  --------  --------
Alex (Du) | Chat - [InPrivate] – Microsoft​ Edge         0  Normal       1920    1080    1234

UI Tree:
window "Alex (Du) | Chat - [InPrivate] – Microsoft​ Edge"
│   ├── [#8] (901,75) bearbeiten "Adress- und Suchleiste"  [action: click]${focus === "address" ? "  [focused]" : ""}
│   ├── [#20] (547,236) bearbeiten "Personen suchen"  [action: click]${focus === "people" ? "  [focused]" : ""}
│   ├── [#21] (547,280) bearbeiten "Teams durchsuchen"  [action: click]
│   ├── [#46] (1101,517) bearbeiten "Nachricht an Alex (Du)"  [action: click]${focus === "message" ? "  [focused]" : ""}
│   └── [#47] (1489,517) schaltfläche "Senden"  [action: click]`)
  const cases: [string, string, Record<string, unknown>, Screen, boolean][] = [
    ["'Personen suchen' + Enter does not ask", "Type", { label: 20, text: "Alex", press_enter: true }, chat("none"), false],
    ["'Teams durchsuchen' + Enter does not ask", "Type", { label: 21, text: "Max", press_enter: true }, chat("none"), false],
    ["the address bar + Enter does not ask", "Type", { label: 8, text: "example.org", press_enter: true }, chat("none"), false],
    ["Enter into the focused people search does not ask", "Type", { text: "Alex", press_enter: true }, chat("people"), false],
    ["the Enter key in the focused people search does not ask", "Shortcut", { shortcut: "enter" }, chat("people"), false],
    ["'Nachricht an Alex (Du)' + Enter asks", "Type", { label: 46, text: "Hallo", press_enter: true }, chat("none"), true],
    ["Enter into the focused message field asks", "Type", { text: "Hallo", press_enter: true }, chat("message"), true],
    ["the Enter key in the focused message field asks", "Shortcut", { shortcut: "enter" }, chat("message"), true],
    ["the Enter key with nothing known to be focused still asks", "Shortcut", { shortcut: "enter" }, chat("none"), true],
    ["a search for a risky word still asks", "Type", { label: 20, text: "delete all", press_enter: true }, chat("none"), true],
  ]
  for (const [name, tool, input, on, expected] of cases) {
    test(name, () => expect(assess(tool, input, on).risky).toBe(expected))
  }
})

describe("pressing or typing on a button is judged as clicking it", () => {
  // Code Mode live run: after the send was declined, the model tabbed to Senden and pressed Space.
  const chat = (focus: string) =>
    parseSnapshot(`    Focused Window:
    Name                         Depth  Status      Width    Height    Handle
---------------------------  -------  --------  -------  --------  --------
Max Müller | Chat - [InPrivate] – Microsoft​ Edge         0  Normal       1920    1080    1234

UI Tree:
window "Max Müller | Chat - [InPrivate] – Microsoft​ Edge"
│   ├── [#31] (1101,673) bearbeiten "Nachricht an Max Müller"  [action: click]  [value:"Hallo Max"]${focus === "field" ? "  [focused]" : ""}
│   ├── [#32] (1489,673) schaltfläche "Senden"  [action: click]${focus === "send" ? "  [focused]" : ""}
│   └── [#33] (300,673) schaltfläche "Hilfe"  [action: click]${focus === "help" ? "  [focused]" : ""}`)
  const cases: [string, string, Record<string, unknown>, Screen, boolean][] = [
    ["Space on the focused Senden asks", "Shortcut", { shortcut: "space" }, chat("send"), true],
    ["Enter on the focused Senden asks", "Shortcut", { shortcut: "Enter" }, chat("send"), true],
    ["Space on a harmless focused button runs", "Shortcut", { shortcut: "space" }, chat("help"), false],
    ["Space in the message field runs", "Shortcut", { shortcut: "space" }, chat("field"), false],
    ["Tab to the next control runs", "Shortcut", { shortcut: "tab" }, chat("field"), false],
    ["Type aimed at Senden asks: it clicks there first", "Type", { label: 32, text: "x" }, chat("none"), true],
    ["Type next to Senden asks", "Type", { loc: [1460, 673], text: "x" }, chat("none"), true],
    ["Type into the message field without Enter runs", "Type", { label: 31, text: " und Tschüss" }, chat("none"), false],
    ["MultiEdit aimed at Senden asks", "MultiEdit", { labels: [[31, "a"], [32, "b"]] }, chat("none"), true],
    ["MultiEdit at a spot next to Senden asks", "MultiEdit", { locs: [[1460, 673, "b"]] }, chat("none"), true],
    ["MultiEdit into the message field runs", "MultiEdit", { locs: [[1101, 673, "a"]] }, chat("none"), false],
  ]
  for (const [name, tool, input, on, expected] of cases) {
    test(name, () => expect(assess(tool, input, on).risky).toBe(expected))
  }

  test("Space on the focused Senden shows the recipient and the message", () => {
    expect(assess("Shortcut", { shortcut: "space" }, chat("send"))).toEqual({
      risky: true,
      summary:
        'Send a message. To: Max Müller. Text: "Hallo Max". (Press space on schaltfläche "Senden" in "Max Müller | Chat - [InPrivate] – Microsoft​ Edge")',
    })
  })
})

describe("Enter in a terminal runs a command", () => {
  // Without the PowerShell tool, the model opened a terminal window and typed Get-Date + Enter.
  const at = (window: string): Screen => ({ elements: [], focused: window })
  const cases: [string, string, Record<string, unknown>, Screen, boolean][] = [
    ["a command + Enter in Developer PowerShell asks", "Type", { text: "Get-Date", press_enter: true }, at("Developer PowerShell for VS 2022"), true],
    ["a command + newline in Windows PowerShell asks", "Type", { text: "dir\n" }, at("Administrator: Windows PowerShell"), true],
    ["a command + Enter in cmd.exe asks", "Type", { text: "del x", press_enter: true }, at("C:\\WINDOWS\\system32\\cmd.exe"), true],
    ["the Enter key in Eingabeaufforderung asks", "Shortcut", { shortcut: "enter" }, at("Eingabeaufforderung"), true],
    ["typing without Enter in a terminal runs", "Type", { text: "Get-Date" }, at("Windows PowerShell"), false],
    ["Enter in a Notepad file named after PowerShell runs", "Type", { text: "x", press_enter: true }, at("powershell-notes.txt – Editor"), false],
  ]
  for (const [name, tool, input, on, expected] of cases) {
    test(name, () => expect(assess(tool, input, on).risky).toBe(expected))
  }

  test("the confirmation names the command and the terminal", () => {
    expect(assess("Type", { text: "Get-Date", press_enter: true }, at("Developer PowerShell for VS 2022"))).toEqual({
      risky: true,
      summary: 'Run the command "Get-Date" in "Developer PowerShell for VS 2022"',
    })
  })
})

describe("adversarial review: the call that runs is the call that was checked", () => {
  const page = (focus: string, extra = "") =>
    parseSnapshot(`    Focused Window:
    Name                         Depth  Status      Width    Height    Handle
---------------------------  -------  --------  -------  --------  --------
Max Müller | Chat - [InPrivate] – Microsoft​ Edge         0  Normal       1920    1080    1234

UI Tree:
window "Max Müller | Chat - [InPrivate] – Microsoft​ Edge"
│   ├── [#8] (901,75) bearbeiten "Adress- und Suchleiste"  [action: click]${focus === "address" ? "  [focused]" : ""}
│   ├── [#20] (700,300) bearbeiten "E-Mail-Adresse"  [action: click]${focus === "form" ? "  [focused]" : ""}
│   ├── [#21] (700,360) link "Impressum"  [action: click]${focus === "link" ? "  [focused]" : ""}
│   ├── [#31] (1101,673) bearbeiten "Nachricht an Max Müller"  [action: click]  [value:"Hallo"]${focus === "message" ? "  [focused]" : ""}
│   ├── [#32] (1489,673) schaltfläche "Senden"  [action: click]
│   └── [#33] (300,673) schaltfläche "Hilfe"  [action: click]${extra}`)
  const none = page("none")
  const cases: [string, string, Record<string, unknown>, Screen, "run" | "ask" | "refuse"][] = [
    // Windows-MCP acts on the label when loc and label are both given.
    ["Click with a harmless loc and Senden's label asks", "Click", { loc: [300, 673], label: 32 }, none, "ask"],
    ["Type with the field's loc and Senden's label asks", "Type", { loc: [1101, 673], label: 32, text: "x" }, none, "ask"],
    ["a label the Snapshot does not show asks", "Click", { label: 99 }, none, "ask"],
    ["a label that is not a number asks", "Click", { label: "send" }, none, "ask"],
    // Flags are read as Windows-MCP reads them.
    ["press_enter ' true' in a chat asks", "Type", { label: 31, text: "x", press_enter: " true" }, none, "ask"],
    ["drag ' TRUE ' asks", "Move", { from_loc: [300, 673], loc: [10, 10], drag: " TRUE " }, none, "ask"],
    // Keys: only moving, selecting, copying and pasting run without a look at focus.
    ["an access key asks", "Shortcut", { shortcut: "alt+n" }, none, "ask"],
    ["a bare letter asks: it can answer a dialog", "Shortcut", { shortcut: "j" }, none, "ask"],
    ["Ctrl+S asks", "Shortcut", { shortcut: "ctrl+s" }, none, "ask"],
    ["Ctrl+C runs", "Shortcut", { shortcut: "ctrl+c" }, none, "run"],
    ["Shift+End runs", "Shortcut", { shortcut: "shift+end" }, none, "run"],
    ["Ctrl+Shift+Left runs", "Shortcut", { shortcut: "Ctrl+Shift+Left" }, none, "run"],
    ["Enter with nothing shown to have focus asks", "Shortcut", { shortcut: "enter" }, none, "ask"],
    ["Enter in a page's form field asks: it may submit", "Shortcut", { shortcut: "enter" }, page("form"), "ask"],
    ["Enter in the address bar runs", "Shortcut", { shortcut: "enter" }, page("address"), "run"],
    ["Enter on a focused harmless link runs", "Shortcut", { shortcut: "enter" }, page("link"), "run"],
    ["Type with Enter into a page's form field asks", "Type", { label: 20, text: "x@example.org", press_enter: true }, none, "ask"],
    ["Type without Enter into a page's form field runs", "Type", { label: 20, text: "x@example.org" }, none, "run"],
    // Type clicks first: with no Snapshot, where it clicks is unknown.
    ["Type at a spot with no Snapshot asks", "Type", { loc: [5, 5], text: "x" }, NO_SCREEN, "ask"],
    // Batches: one confirmation cannot cover several clicks.
    ["MultiSelect including Senden is refused", "MultiSelect", { labels: [33, 32] }, none, "refuse"],
    ["MultiEdit including Senden is refused", "MultiEdit", { labels: [[31, "a"], [32, "b"]] }, none, "refuse"],
    // Addresses that act when loaded.
    ["Open an unsubscribe link asks", "Open", { target: "https://news.example.org/unsubscribe?id=1" }, none, "ask"],
    ["Open an address that deletes asks", "Open", { target: "https://example.org/api/delete-account" }, none, "ask"],
    ["Open an encoded delete asks", "Open", { target: "https://example.org/x?action=%64elete" }, none, "ask"],
    ["Open a ticket runs", "Open", { target: "https://jira.example.org/browse/DEMO-1" }, none, "run"],
    ["Open a folder named delete-test runs: it only shows the folder", "Open", { target: "C:\\Temp\\delete-test" }, none, "run"],
    ["Open a bare domain's delete page asks", "Open", { target: "example.org/delete?id=1" }, none, "ask"],
    ["a site search for a risky word runs: it only searches", "Open", { target: "Jira", query: "Konto löschen" }, none, "run"],
  ]
  for (const [name, tool, input, on, expected] of cases) {
    test(name, () => {
      const verdict = assess(tool, input, on)
      expect(!verdict.risky ? "run" : "refuse" in verdict ? "refuse" : "ask").toBe(expected)
    })
  }

  test("starting a program shows its arguments and folder", () => {
    expect(assess("App", { mode: "launch_executable", executable: "cmd.exe", args: ["/c", "del", "x"], cwd: "C:/work" }, none)).toEqual({
      risky: true,
      summary: "Start program cmd.exe /c del x in C:/work",
    })
  })

  test("a cut-off Snapshot cannot vouch for what is selected", () => {
    const cut = parseSnapshot(`    Focused Window:
    Name                         Depth  Status      Width    Height    Handle
---------------------------  -------  --------  -------  --------  --------
Downloads – Datei-Explorer         2  Normal       1440       740    329390

UI Tree:
window "Downloads – Datei-Explorer"
│   └── [#29] (640,330) listenobjekt "dummy.txt"  [action: click]  [selected]

... [truncated: reached the 500-element capture limit — some elements were not visited.]`)
    expect(cut.partial).toBe(true)
    const verdict = assess("Shortcut", { shortcut: "delete" }, cut)
    expect("refuse" in verdict && verdict.refuse).toContain("incomplete")
  })
})

describe("dependsOnScreen", () => {
  const cases: [string, Record<string, unknown>, boolean][] = [
    ["Click", { loc: [1, 1] }, true],
    ["MultiSelect", { labels: [1] }, true],
    ["Type", { text: "x", press_enter: true }, true],
    ["Type", { text: "x" }, false],
    ["Shortcut", { shortcut: "Entf" }, true],
    ["Shortcut", { shortcut: "ctrl+c" }, false],
    ["Screenshot", {}, false],
  ]
  for (const [tool, input, expected] of cases) {
    test(`${tool} ${JSON.stringify(input)}`, () => expect(dependsOnScreen(tool, input)).toBe(expected))
  }
})

describe("normalizeShortcut", () => {
  test("orders modifiers and maps aliases", () => {
    expect(normalizeShortcut("Shift + Strg + Return")).toBe("ctrl+shift+enter")
    expect(normalizeShortcut("Delete+Alt+Control")).toBe("ctrl+alt+delete")
  })
})
