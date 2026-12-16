import { describe, expect, test } from "bun:test"
import { planOpen, resolveOpen, searchUrl } from "../src/open.ts"
import { desktopPrompt } from "../src/prompt.ts"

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

describe("searchUrl", () => {
  const searches = { Jira: "https://jira.example.org/issues/?jql=text~%22{query}%22", Wiki: "ftp://wiki.example.org/{query}" }
  test("opens a configured site's results with the words encoded", () => {
    expect(searchUrl("jira", "Drucker leere Seiten", searches)).toEqual({
      ok: true,
      url: "https://jira.example.org/issues/?jql=text~%22Drucker%20leere%20Seiten%22",
    })
  })
  test("characters that would change the address are encoded", () => {
    expect(searchUrl("Jira", "a&b=c#d", searches)).toEqual({ ok: true, url: "https://jira.example.org/issues/?jql=text~%22a%26b%3Dc%23d%22" })
  })
  test("an unknown site is refused, naming the configured ones", () => {
    const result = searchUrl("Confluence", "x", searches)
    expect(result.ok).toBe(false)
    expect(!result.ok && result.reason).toContain("Jira, Wiki")
  })
  test("a search that is not an http(s) address is refused", () => {
    expect(searchUrl("Wiki", "x", searches).ok).toBe(false)
  })
  test("with no searches configured, the model is told to use the site's search box", () => {
    expect(searchUrl("Jira", "x", {})).toEqual({ ok: false, reason: "No site searches are set up; open the site and use its search box." })
  })
})

describe("desktopPrompt", () => {
  test("without site searches it is the base prompt", () => {
    expect(desktopPrompt("windows", {})).not.toContain("Site searches")
  })
  test("names each configured site search and how to open it", () => {
    const prompt = desktopPrompt("windows", { Jira: "https://jira.example.org/?q={query}" })
    const sites = prompt.slice(prompt.indexOf("Site searches"))
    for (const part of ["Jira", "windows_Open", "query"]) expect(sites).toContain(part)
  })
})

describe("resolveOpen: options.inprivate opens every web page InPrivate", () => {
  const searches = { Jira: "https://jira.example.org/?q={query}" }
  const isFolder = (p: string) => folders.has(p)
  const cases: [string, { target: string; query?: string; inprivate?: unknown }, boolean, readonly string[]][] = [
    ["forced: a page the model asked to open normally opens InPrivate", { target: "https://example.org/", inprivate: false }, true, ["--inprivate", "https://example.org/"]],
    ["forced: a site search opens InPrivate", { target: "Jira", query: "Drucker" }, true, ["--inprivate", "https://jira.example.org/?q=Drucker"]],
    ["forced: Edge itself opens InPrivate", { target: "Edge" }, true, ["--inprivate"]],
    ["forced: a folder is not a web page", { target: "C:\\Temp\\eval" }, true, ["C:\\Temp\\eval"]],
    ["not forced: the model's choice holds", { target: "https://example.org/", inprivate: true }, false, ["--inprivate", "https://example.org/"]],
    ["not forced, not asked: a normal window", { target: "https://example.org/" }, false, ["https://example.org/"]],
  ]
  for (const [name, request, forced, args] of cases) {
    test(name, () => {
      const plan = resolveOpen(request, { searches, inprivate: forced }, EDGE, isFolder)
      expect(plan.ok && plan.args).toEqual(args)
    })
  }
})
