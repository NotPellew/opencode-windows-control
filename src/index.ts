// OpenCode plugin: a `desktop` agent that operates Windows through Windows-MCP,
// with confirmation before actions that are hard to take back.
//
// V2 reads `id` and `setup` from the default export, so the plugin needs no
// package import and runs from a plain directory.
import { appendFileSync, existsSync, readFileSync, statSync } from "node:fs"
import { join } from "node:path"
import { assess, dependsOnScreen, NO_SCREEN, parseSnapshot, type Screen } from "./risk.ts"
import {
  allowedWhileProvisional,
  CHANGED_REASON,
  DECLINED_REASON,
  gate,
  looksOnly,
  parseCompanionState,
  sameAsApproved,
  SCREEN_CHANGED_REASON,
  stillCurrent,
  type CompanionState,
} from "./gate.ts"
import { compactView, openedWindow, windowList } from "./view.ts"
import { planOpen, searchUrl } from "./open.ts"
import { desktopPrompt } from "./prompt.ts"

interface Options {
  /** MCP server name; tools appear as `<server>_<Tool>`. */
  server?: string
  /** Agent id of the desktop agent. */
  agent?: string
  /** Command that starts Windows-MCP over stdio. */
  command?: string[]
  /** Extra environment for Windows-MCP, merged over the defaults. */
  environment?: Record<string, string>
  /** Let every agent use the desktop tools, not only the desktop agent. */
  allAgents?: boolean
  /**
   * Streamable HTTP endpoint of a Windows-MCP running on another machine, e.g.
   * `http://100.x.y.z:8765/mcp`. When set, OpenCode can run anywhere and drives
   * that machine's desktop; `command` and the platform check are ignored.
   */
  url?: string
  /** HTTP headers for `url`, e.g. `{ "Authorization": "Bearer {env:WINDOWS_MCP_KEY}" }`. */
  headers?: Record<string, string>
  /** Register on a non-Windows host too (for testing with a stand-in server). */
  anyPlatform?: boolean
  /** Most model steps per request before the agent must stop and summarize. */
  steps?: number
  /**
   * Show the model a short Snapshot (the focused window's elements and the other
   * windows' names) and the screen after every action. Default true.
   */
  compact?: boolean
  /**
   * Offer the desktop tools through OpenCode Code Mode (one program chains several
   * calls) instead of as direct tools. Every call inside still passes the same checks.
   */
  codemode?: boolean
  /**
   * Site searches the agent opens directly: name → URL with `{query}`, e.g.
   * `{ "Jira": "https://jira.example.org/issues/?jql=text~%22{query}%22" }`.
   */
  searches?: Record<string, string>
}

// The permission action that risky desktop calls are checked against.
const RISKY_ACTION = "desktop_confirm"

// Windows-MCP tools the desktop agent does not need for screen work. Fewer tools
// make a shorter tool list. Without PowerShell and FileSystem the agent finds files
// on screen, so the person's first confirmation is for the real action (deleting
// the file) rather than for a read-only listing. Set WINDOWS_MCP_EXCLUDE_TOOLS in
// `environment` to bring them back.
export const DEFAULT_EXCLUDED_TOOLS = "Registry,Process,Notification,DisplayInventory,MultiEdit,Scrape,PowerShell,FileSystem"

// Windows-MCP 0.9 needs about 4 seconds to start; OpenCode waits 2 seconds for MCP
// servers before the first request goes out without their tools. The first prompt
// waits this long at most for the server to connect.
const STARTUP_WAIT_MS = 30_000

// Tools whose calls take desktop control in Windows-MCP's default "balanced" policy
// (its tools/control_policy.py): only these can leave the desktop owned by the AI.
const CONTROLLING = new Set(["Click", "Type", "Scroll", "Move", "Shortcut", "MultiSelect", "MultiEdit", "App", "PowerShell", "Notification", "Process", "Clipboard"])

// Actions whose result gets the screen after them, so the model needs no Snapshot call.
const ACTIONS = new Set(["Click", "Type", "Scroll", "Move", "Shortcut", "MultiSelect", "App"])

// How long the screen gets to settle after an action before the plugin looks.
const SETTLE_MS = 300

/** `result` with its text replaced by `text`; pictures stay. */
function withText(result: any, text: string, append: boolean): any {
  const content: any[] = Array.isArray(result?.content) ? result.content : []
  const media = content.filter((part) => part?.type !== "text")
  const before = append ? textOf(result) : ""
  const joined = before ? `${before}\n\n${text}` : text
  return { ...result, output: joined, content: [{ type: "text", text: joined }, ...media] }
}

// Tools that do not change the screen, so a Snapshot taken before them is still current.
const KEEPS_SCREEN = new Set(["Snapshot", "Screenshot", "Wait", "WaitFor", "DisplayInventory", "ControlStatus", "Scrape", "FileSystem", "Registry"])

function edgePath(): string {
  const candidates = [process.env["ProgramFiles(x86)"], process.env.ProgramFiles]
    .filter((dir): dir is string => dir !== undefined)
    .map((dir) => join(dir, "Microsoft", "Edge", "Application", "msedge.exe"))
  return candidates.find((path) => existsSync(path)) ?? "msedge.exe"
}

const isFolder = (path: string) => {
  try {
    return statSync(path).isDirectory()
  } catch {
    return false
  }
}

function defaultCommand(): string[] {
  // `uv tool install windows-mcp` puts windows-mcp.exe on PATH and starts in about
  // 4 seconds; `uvx` resolves the package on every start and takes longer.
  const which = (globalThis as { Bun?: { which(cmd: string): string | null } }).Bun?.which
  if (which?.("windows-mcp")) return ["windows-mcp", "serve"]
  return ["uvx", "windows-mcp", "serve"]
}

export function textOf(result: unknown): string {
  const { content, output } = (result ?? {}) as { content?: unknown; output?: unknown }
  if (Array.isArray(content)) {
    const text = content
      .filter((part): part is { type: "text"; text: string } => part?.type === "text" && typeof part.text === "string")
      .map((part) => part.text)
      .join("\n")
    if (text) return text
  }
  if (typeof content === "string") return content
  return typeof output === "string" ? output : ""
}

// The Snapshot as OpenCode hands it over: the decoded list when the server sent
// JSON, otherwise the text.
function snapshotOf(result: unknown): unknown {
  const output = (result as { output?: unknown } | undefined)?.output
  return Array.isArray(output) ? output : textOf(result)
}

/** The voice companion's state file, read on every desktop call; it is tiny. */
export function companionStatePath(): string | undefined {
  // OWC_STATE_FILE points tests at their own file instead of the companion's.
  if (process.env.OWC_STATE_FILE) return process.env.OWC_STATE_FILE
  const base = process.env.LOCALAPPDATA
  return base ? join(base, "opencode-windows-control", "state.json") : undefined
}

function readCompanionState(path: string | undefined): CompanionState | undefined {
  if (path === undefined) return undefined
  try {
    return parseCompanionState(readFileSync(path, "utf8"))
  } catch {
    return undefined // No companion running.
  }
}

/** Opt-in local debug log (OWC_PLUGIN_LOG=<file>): what the plugin did, never sent anywhere. */
function debug(entry: Record<string, unknown>): void {
  const file = process.env.OWC_PLUGIN_LOG
  if (!file) return
  try {
    appendFileSync(file, JSON.stringify({ time: new Date().toISOString(), ...entry }) + "\n")
  } catch {}
}

/** Per-session desktop state the confirmation rules and control release need. */
interface SessionState {
  screen: Screen
  /** The screen may have changed since `screen` was read. */
  stale: boolean
  /** A controlling tool ran since the last release, so the AI may own the desktop. */
  holds: boolean
  /** The person declined a step since their last message: only looking runs. */
  declined: boolean
  /** Identity of the latest desktop call, reused for the plugin's own calls. */
  agent: string
  messageID: string
}

export default {
  id: "windows-control",
  async setup(ctx: any) {
    const options = (ctx.options ?? {}) as Options
    if (process.platform !== "win32" && options.anyPlatform !== true && options.url === undefined) return

    const server = options.server ?? "windows"
    // From the person's config: keep only name → text pairs; searchUrl checks each address.
    const searches: Record<string, string> = Object.fromEntries(
      Object.entries(typeof options.searches === "object" && options.searches !== null ? options.searches : {}).filter(
        (entry): entry is [string, string] => typeof entry[1] === "string",
      ),
    )
    const agentID = options.agent ?? "desktop"
    const prefix = `${server}_`

    // Tools the desktop agent never gets: commands, files, registry and processes go
    // around the screen and its confirmations. options.environment may set another list.
    const excludedTools = (options.environment?.WINDOWS_MCP_EXCLUDE_TOOLS ?? DEFAULT_EXCLUDED_TOOLS)
      .split(",")
      .map((tool) => tool.trim())
      .filter((tool) => tool !== "")

    await ctx.mcp.transform((editor: any) => {
      // A server the person configured themselves wins.
      if (editor.get(server)) return
      // Direct tools (codemode false): local models call native tools far more
      // reliably than they write Code Mode programs. Protocol "legacy": with OpenCode's
      // default "auto" probe, Windows-MCP 0.9.1 drops the connection on the first tool
      // call ("the initialize handshake is not accepted"); the plain handshake works
      // with every Windows-MCP version.
      if (options.url !== undefined) {
        editor.set(server, { type: "remote", url: options.url, headers: options.headers ?? {}, oauth: false, codemode: options.codemode === true, protocol: "legacy" })
        return
      }
      editor.set(server, {
        type: "local",
        command: options.command ?? defaultCommand(),
        environment: {
          ANONYMIZED_TELEMETRY: "false",
          ...options.environment,
          WINDOWS_MCP_EXCLUDE_TOOLS: excludedTools.join(","),
        },
        codemode: options.codemode === true,
        protocol: "legacy",
        timeout: { startup: 60_000 },
      })
    })

    await ctx.agent.transform((editor: any) => {
      for (const agent of editor.list()) {
        if (agent.id === agentID || options.allAgents === true) continue
        editor.update(agent.id, (a: any) => {
          a.permissions = [...a.permissions, { action: `${server}_*`, resource: "*", effect: "deny" }]
        })
      }
      editor.update(agentID, (a: any) => {
        a.description = "Operates the Windows desktop: clicks, types and reads apps on screen"
        a.mode = "primary"
        a.color = "#2f81f7"
        a.system = desktopPrompt(server, searches)
        // A screen that never shows the expected result must not loop forever.
        a.steps = options.steps ?? 60
        a.permissions = [
          ...a.permissions,
          // The desktop agent works through the screen only. Denied tools are left
          // out of its tool list, which also keeps every request short.
          { action: "*", resource: "*", effect: "deny" },
          { action: `${server}_*`, resource: "*", effect: "allow" },
          // Also when Windows-MCP was started elsewhere (options.url, the person's own
          // server), which may offer tools the plugin would have excluded.
          ...excludedTools.map((tool) => ({ action: `${server}_${tool}`, resource: "*", effect: "deny" })),
          ...(options.codemode === true ? [{ action: "execute", resource: "*", effect: "allow" }] : []),
          { action: RISKY_ACTION, resource: "*", effect: "ask" },
        ]
      })
    })

    const statePath = companionStatePath()
    const compact = options.compact !== false
    const sessions = new Map<string, SessionState>()
    const startedAt = new Map<string, number>()
    const state = (sessionID: string, agent: string, messageID: string): SessionState => {
      let s = sessions.get(sessionID)
      if (!s) {
        s = { screen: NO_SCREEN, stale: true, holds: false, declined: false, agent, messageID }
        sessions.set(sessionID, s)
      }
      s.agent = agent
      s.messageID = messageID
      return s
    }

    // Calls a Windows-MCP tool for the plugin itself. It goes straight to the MCP
    // client, past the execute hooks, so it is neither assessed nor shown as a step.
    let calls = 0
    const call = async (tool: string, input: Record<string, unknown>, sessionID: string, s: SessionState) => {
      const info = (await ctx.tool.list()).find((t: any) => t.id === `${prefix}${tool}`)
      if (!info) throw new Error(`${prefix}${tool} is not available`)
      return info.execute(input, {
        sessionID,
        agent: s.agent,
        messageID: s.messageID,
        id: `windows-control-${++calls}`,
        signal: AbortSignal.timeout(20_000),
        progress: async () => {},
        tool: { call: () => Promise.reject(new Error("nested tool calls are not supported here")) },
      })
    }

    // Hands the desktop back to the person: Windows-MCP keeps AI control, and swallows
    // the person's keyboard and mouse, until it is released or taken over.
    const release = async (sessionID: string, why: string) => {
      const s = sessions.get(sessionID)
      if (!s?.holds) return
      s.holds = false
      try {
        const result = await call("ControlStatus", { release: true }, sessionID, s)
        debug({ event: "release", sessionID, why, state: (result?.output as { state?: unknown } | undefined)?.state ?? textOf(result).slice(0, 200) })
      } catch (error) {
        // The server is gone or restarting; it holds no control then.
        debug({ event: "release-failed", sessionID, why, error: String(error).slice(0, 200) })
      }
    }

    // windows_Open: opens allow-listed targets directly, then shows the new window.
    if (compact) {
      const edge = edgePath()
      await ctx.tool.transform((editor: any) => {
        editor.add({
          name: "Open",
          options: { namespace: server, codemode: false },
          description:
            "Open fast, without waiting: a web address (in Edge; inprivate: true for an InPrivate window), an ms-settings: page, shell:Downloads and other shell: folders, an existing folder path, or Notepad/Editor, Calculator/Rechner, Explorer, Paint, Edge, Settings. With query, opens a configured site search's results. Returns the screen afterwards. For other programs use App.",
          input: {
            type: "object",
            properties: {
              target: { type: "string", description: "URL, ms-settings: page, shell: folder, folder path or app name" },
              inprivate: { type: "boolean", description: "Open a web address in an Edge InPrivate window" },
              query: { type: "string", description: "Search words, with target set to a configured site search's name" },
            },
            required: ["target"],
          },
          execute: async (input: { target: string; inprivate?: boolean; query?: string }, context: any) => {
            // Open works on after its own check: a Stop or new request ends it before each step.
            const companionAtStart = readCompanionState(statePath)
            const stopped = () => !stillCurrent(companionAtStart, readCompanionState(statePath), context.sessionID)
            const STOPPED_TEXT = { content: [{ type: "text", text: "Stopped: the person stopped or changed the request." }] }
            let target = String(input.target ?? "")
            if (typeof input.query === "string" && input.query.trim() !== "") {
              const search = searchUrl(target, input.query, searches)
              if (!search.ok) throw new Error(search.reason)
              target = search.url
            }
            const plan = planOpen(target, input.inprivate === true, edge, isFolder)
            if (!plan.ok) throw new Error(plan.reason)
            const s = state(context.sessionID, context.agent, context.messageID)
            const look = async () => {
              const raw = snapshotOf(await call("Snapshot", { use_vision: false }, context.sessionID, s))
              const screen = parseSnapshot(raw)
              if (screen.elements.length > 0) {
                s.screen = screen
                s.stale = false
              }
              return { raw, screen }
            }
            const before = windowList((await look()).raw)
            Bun.spawn([plan.program, ...plan.args], { stdio: ["ignore", "ignore", "ignore"] }).unref()
            // Find the new window, then let Windows-MCP bring it to the front: a program
            // started from a background process opens behind the focused window.
            let view = ""
            const deadline = Date.now() + 8_000
            while (Date.now() < deadline) {
              await new Promise((resolve) => setTimeout(resolve, 300))
              const { raw, screen } = await look()
              view = compactView(raw)
              const opened = openedWindow(before, windowList(raw))
              if (!opened) continue
              let switched = "already in front"
              if (screen.focused !== opened.name) {
                if (stopped()) return STOPPED_TEXT
                s.holds = true
                switched = await call("App", { mode: "switch", name: opened.name }, context.sessionID, s).then(
                  () => "switched",
                  () => "switch failed",
                )
                let now = await look()
                // Store apps such as Calculator refuse the switch, and Windows may keep
                // another window in front anyway; the taskbar button works for both.
                if (now.screen.focused !== opened.name) {
                  if (stopped()) return STOPPED_TEXT
                  const button = screen.elements.find((e) =>
                    e.window === "Taskleiste" || e.window === "Taskbar" ? e.name.startsWith(opened.name) : false,
                  )
                  if (button) await call("Click", { loc: [button.x, button.y] }, context.sessionID, s).catch(() => {})
                  switched += button ? ", taskbar clicked" : ", no taskbar button"
                  now = await look()
                }
                view = compactView(now.raw)
                debug({ event: "open", sessionID: context.sessionID, opened: opened.name, switched, focused: now.screen.focused })
              }
              break
            }
            const text = `Opened ${plan.what}.${view ? `\n\nScreen now:\n${view}` : ""}`
            return { content: [{ type: "text", text }] }
          },
        })
      })
    }

    // The first prompt after start waits for Windows-MCP, so the model gets its tools.
    let ready = false
    await ctx.session.hook("prompt", async (event: any) => {
      // A new message from the person answers an earlier decline.
      const declined = sessions.get(event.sessionID)
      if (declined) declined.declined = false
      if (ready) return
      const deadline = Date.now() + STARTUP_WAIT_MS
      while (Date.now() < deadline) {
        const listed = await ctx.mcp.list()
        const entry = (Array.isArray(listed) ? listed : (listed?.data ?? [])).find((m: any) => m.name === server)
        // Not listed yet, or still starting: wait. Connected or failed: go on.
        if (entry !== undefined && entry.status?.status !== "pending") break
        await new Promise((resolve) => setTimeout(resolve, 250))
      }
      ready = true
    })

    // Free models answer a burst of requests with a short "free usage limit" (429)
    // and a retry time of seconds; a desktop task then died mid-way. Retry a few times.
    await ctx.session.hook("retry", (event: any) => {
      if (event.agent !== agentID) return
      const retryAfter = event.error?.retryAfterMs
      if (event.error?.type !== "provider.free-limit" || typeof retryAfter !== "number" || retryAfter > 60_000) return
      if (event.attempt <= 3) event.decision = { retry: true, delay: Math.max(retryAfter, 5_000) * event.attempt }
    })

    // Release after every run, however it ends.
    void (async () => {
      const types = ["session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"]
      for await (const event of ctx.event.subscribe({ types })) {
        const sessionID = event?.data?.sessionID
        if (typeof sessionID === "string" && types.includes(event.type)) await release(sessionID, event.type)
      }
    })().catch(() => {})

    await ctx.tool.hook("execute.after", async (event: any) => {
      if (!event.tool.startsWith(prefix)) return
      const started = startedAt.get(event.id)
      startedAt.delete(event.id)
      if (started !== undefined) debug({ event: "tool", sessionID: event.sessionID, tool: event.tool, ms: Date.now() - started })
      const tool = event.tool.slice(prefix.length)
      const s = state(event.sessionID, event.agent, event.messageID)
      if (CONTROLLING.has(tool)) s.holds = true
      if (tool === "ControlStatus" && (event.input as { release?: unknown } | undefined)?.release === true) s.holds = false
      if (tool === "Snapshot" && event.status === "completed") {
        const raw = snapshotOf(event.result)
        const screen = parseSnapshot(raw)
        if (screen.elements.length > 0) {
          s.screen = screen
          s.stale = false
        }
        if (compact) event.result = withText(event.result, compactView(raw), false)
        return
      }
      if (!KEEPS_SCREEN.has(tool)) s.stale = true
      if (!compact || event.status !== "completed" || !ACTIONS.has(tool)) return
      if (readCompanionState(statePath)?.mode === "stopped") return
      try {
        await new Promise((resolve) => setTimeout(resolve, SETTLE_MS))
        const raw = snapshotOf(await call("Snapshot", { use_vision: false }, event.sessionID, s))
        const screen = parseSnapshot(raw)
        if (screen.elements.length > 0) {
          s.screen = screen
          s.stale = false
        }
        event.result = withText(event.result, `Screen after this action:\n${compactView(raw)}`, true)
      } catch {
        // The model can still call Snapshot itself.
      }
    })

    await ctx.tool.hook("execute.before", async (event: any) => {
      if (!event.tool.startsWith(prefix)) return
      // Debug-log timing: from the gate's check to the result, screen refreshes included.
      if (process.env.OWC_PLUGIN_LOG) startedAt.set(event.id, Date.now())
      const tool = event.tool.slice(prefix.length)
      const input = (event.input ?? {}) as Record<string, unknown>
      const s = state(event.sessionID, event.agent, event.messageID)
      const companion = readCompanionState(statePath)
      const provisional = companion?.sessionID === event.sessionID && companion.mode === "provisional"
      // Decide on what is on screen now, not on what the model last looked at.
      const needsScreen = dependsOnScreen(tool, input) || (provisional && tool === "Type")
      if (s.stale && needsScreen && companion?.mode !== "stopped") {
        try {
          const screen = parseSnapshot(snapshotOf(await call("Snapshot", { use_vision: false }, event.sessionID, s)))
          if (screen.elements.length > 0) {
            s.screen = screen
            s.stale = false
          }
        } catch {
          // Decided below as with no Snapshot.
        }
      }
      // A screen that may have changed since it was read tells nothing about this call:
      // a click there asks, and a Delete is refused because the selection is unknown.
      const screen = s.stale && needsScreen ? NO_SCREEN : s.screen
      if (s.declined && !looksOnly(tool, input)) {
        debug({ event: "gate", sessionID: event.sessionID, tool, decision: { kind: "refuse", reason: "declined earlier" } })
        throw new Error(DECLINED_REASON)
      }
      const decision = gate(companion, event.sessionID, assess(tool, input, screen), allowedWhileProvisional(tool, input, screen))
      if (decision.kind === "run") return
      // The person must be able to answer, or has stopped: give the desktop back.
      await release(event.sessionID, decision.kind === "ask" ? "before-confirmation" : "refused")
      debug({ event: "gate", sessionID: event.sessionID, tool, decision })
      // Throwing fails this call before it runs; the model reads the reason.
      if (decision.kind === "refuse") throw new Error(decision.reason)
      // Resolves when the person allows; a refusal rejects with a Tool.Error that
      // stops this call before it runs, and the model is told why.
      try {
        await ctx.permission.assert({
          sessionID: event.sessionID,
          agent: event.agent,
          source: { type: "tool", messageID: event.messageID, id: event.id },
          action: RISKY_ACTION,
          resources: [decision.summary],
          save: [decision.summary],
        })
      } catch (error) {
        s.declined = true
        throw error
      }
      // The person may have said Stop, or started a new request, while the prompt waited.
      if (!stillCurrent(companion, readCompanionState(statePath), event.sessionID)) {
        debug({ event: "gate", sessionID: event.sessionID, tool, decision: { kind: "refuse", reason: "changed after approval" } })
        throw new Error(CHANGED_REASON)
      }
      // The person read the confirmation for the screen as it was; act only if it still is.
      if (needsScreen) {
        let now: Screen = NO_SCREEN
        try {
          const fresh = parseSnapshot(snapshotOf(await call("Snapshot", { use_vision: false }, event.sessionID, s)))
          if (fresh.elements.length > 0) {
            s.screen = fresh
            s.stale = false
            now = fresh
          }
        } catch {}
        const verdict = assess(tool, input, now)
        if (!sameAsApproved(decision.summary, verdict)) {
          debug({ event: "gate", sessionID: event.sessionID, tool, decision: { kind: "refuse", reason: "screen changed after approval", now: verdict } })
          throw new Error(SCREEN_CHANGED_REASON)
        }
      }
    })

    return async () => {
      await Promise.all([...sessions.keys()].map((id) => release(id, "plugin-stop")))
    }
  },
}
