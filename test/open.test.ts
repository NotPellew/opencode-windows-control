import { describe, expect, test } from "bun:test"
import { planOpen } from "../src/open.ts"

const EDGE = "C:/Edge/msedge.exe"
const folders = new Set(["C:\\Temp\\eval"])
const plan = (target: string, inprivate = false) => planOpen(target, inprivate, EDGE, (p) => folders.has(p))

describe("planOpen", () => {
  const cases: [string, boolean, string | undefined, readonly string[] | undefined][] = [
    ["https://issues.apache.org/jira", true, EDGE, ["--inprivate", "https://issues.apache.org/jira"]],
    ["https://example.com/a?b=1&c=2", false, EDGE, ["https://example.com/a?b=1&c=2"]],
    ["play2048.co", true, EDGE, ["--inprivate", "https://play2048.co"]],
    ["file:///C:/eval/fixtures/jira.html?q=excel", false, EDGE, ["file:///C:/eval/fixtures/jira.html?q=excel"]],
    ["Edge", true, EDGE, ["--inprivate"]],
    ["ms-settings:personalization-colors", false, "explorer.exe", ["ms-settings:personalization-colors"]],
    ["Einstellungen", false, "explorer.exe", ["ms-settings:"]],
    ["shell:Downloads", false, "explorer.exe", ["shell:Downloads"]],
    ["Editor", false, "notepad.exe", []],
    ["Rechner", false, "calc.exe", []],
    ["C:\\Temp\\eval", false, "explorer.exe", ["C:\\Temp\\eval"]],
    // Not on the list: left to App, which the safety rules check.
    ["C:\\Temp\\missing", false, undefined, undefined],
    ["C:\\Windows\\System32\\cmd.exe", false, undefined, undefined],
    ["file:///C:/Users/x/run.bat", false, undefined, undefined],
    ["javascript:alert(1)", false, undefined, undefined],
    ["shell:startup", false, undefined, undefined],
    ["powershell", false, undefined, undefined],
  ]
  for (const [target, inprivate, program, args] of cases) {
    test(`${target}${inprivate ? " (InPrivate)" : ""}`, () => {
      const p = plan(target, inprivate)
      if (program === undefined) expect(p.ok).toBe(false)
      else expect(p).toMatchObject({ ok: true, program, args })
    })
  }
})
