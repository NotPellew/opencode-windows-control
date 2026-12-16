// The fast, reversible way to open things: a web page, a Settings page, a known
// folder or one of a few built-in apps, started directly instead of through
// Windows-MCP's App tool, which waits up to 10 seconds for the window.
// Only targets that open a window are allowed; nothing here changes data.
// Pure: decides the program and arguments, the plugin starts them.

import { asBool } from "./risk.ts"

export type OpenPlan =
  | { readonly ok: true; readonly program: string; readonly args: readonly string[]; readonly what: string }
  | { readonly ok: false; readonly reason: string }

/** Programs by the names people use for them, English and German. */
const APPS: Record<string, { program: string; what: string }> = {
  notepad: { program: "notepad.exe", what: "Notepad" },
  editor: { program: "notepad.exe", what: "Notepad" },
  calculator: { program: "calc.exe", what: "Calculator" },
  calc: { program: "calc.exe", what: "Calculator" },
  rechner: { program: "calc.exe", what: "Calculator" },
  explorer: { program: "explorer.exe", what: "File Explorer" },
  "file explorer": { program: "explorer.exe", what: "File Explorer" },
  "datei-explorer": { program: "explorer.exe", what: "File Explorer" },
  paint: { program: "mspaint.exe", what: "Paint" },
}

const SETTINGS = /^(settings|einstellungen)$/i
const EDGE = /^(edge|microsoft edge|msedge)$/i
const WEB_URL = /^https?:\/\/[^\s"<>]+$/i
const FILE_URL = /^file:\/\/\/[^\s"<>]+\.html?(?:[?#][^\s"<>]*)?$/i
const SETTINGS_URI = /^ms-settings:[a-z0-9-]*$/i
const SHELL_FOLDER = /^shell:(downloads|personal|documents|desktop|my pictures|my music|my video|recent)$/i
const BARE_DOMAIN = /^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:\/[^\s"<>]*)?$/i

/**
 * `target` is what the model asked to open; `edge` is the path of msedge.exe;
 * `isFolder` tells whether a path is an existing folder.
 */
export function planOpen(target: string, inprivate: boolean, edge: string, isFolder: (path: string) => boolean): OpenPlan {
  const t = target.trim()
  const browser = (url: string, what: string): OpenPlan => ({
    ok: true,
    program: edge,
    args: inprivate ? ["--inprivate", url] : [url],
    what: `${what} in Edge${inprivate ? " InPrivate" : ""}`,
  })
  if (WEB_URL.test(t) || FILE_URL.test(t)) return browser(t, t)
  if (BARE_DOMAIN.test(t)) return browser(`https://${t}`, `https://${t}`)
  if (EDGE.test(t)) return inprivate ? { ok: true, program: edge, args: ["--inprivate"], what: "Edge InPrivate" } : { ok: true, program: edge, args: [], what: "Edge" }
  if (SETTINGS.test(t)) return { ok: true, program: "explorer.exe", args: ["ms-settings:"], what: "Settings" }
  if (SETTINGS_URI.test(t) || SHELL_FOLDER.test(t)) return { ok: true, program: "explorer.exe", args: [t], what: t }
  const app = APPS[t.toLowerCase()]
  if (app) return { ok: true, program: app.program, args: [], what: app.what }
  if (/^[a-z]:\\/i.test(t) && !/["<>|*?]/.test(t) && isFolder(t)) return { ok: true, program: "explorer.exe", args: [t], what: t }
  return {
    ok: false,
    reason: `Open handles web addresses, ms-settings: pages, shell: folders, existing folders and ${Object.keys(APPS).join(", ")}, edge, settings. Use App for "${t}".`,
  }
}

/**
 * A site search the person configured: `searches` maps a site name to a URL with
 * `{query}`, e.g. `{ "Jira": "https://jira.example.org/issues/?jql=text~%22{query}%22" }`.
 * One Open of the result page replaces opening the site and typing into its search box.
 */
export function searchUrl(
  site: string,
  query: string,
  searches: Readonly<Record<string, string>>,
): { readonly ok: true; readonly url: string } | { readonly ok: false; readonly reason: string } {
  const name = Object.keys(searches).find((key) => key.toLowerCase() === site.trim().toLowerCase())
  const template = name === undefined ? undefined : searches[name]
  if (template === undefined) {
    const known = Object.keys(searches)
    return {
      ok: false,
      reason: known.length > 0
        ? `No search is set up for "${site}"; searches: ${known.join(", ")}. Otherwise open the site and use its search box.`
        : "No site searches are set up; open the site and use its search box.",
    }
  }
  if (!WEB_URL.test(template.replace("{query}", "x")) || !template.includes("{query}")) {
    return { ok: false, reason: `The search for "${name}" is not an http(s) address with {query}.` }
  }
  return { ok: true, url: template.replaceAll("{query}", encodeURIComponent(query.trim())) }
}

/** What windows_Open was asked, and the person's settings for it. */
export interface OpenRequest {
  readonly target: string
  readonly query?: unknown
  readonly inprivate?: unknown
}
export interface OpenSettings {
  readonly searches: Readonly<Record<string, string>>
  /** Always open web targets InPrivate, whatever the model asks (options.inprivate). */
  readonly inprivate: boolean
}

/** Resolves a windows_Open call: a site search's results or the target, InPrivate when set or asked. */
export function resolveOpen(request: OpenRequest, settings: OpenSettings, edge: string, isFolder: (path: string) => boolean): OpenPlan {
  let target = request.target
  if (typeof request.query === "string" && request.query.trim() !== "") {
    const search = searchUrl(target, request.query, settings.searches)
    if (!search.ok) return search
    target = search.url
  }
  return planOpen(target, settings.inprivate || asBool(request.inprivate), edge, isFolder)
}
