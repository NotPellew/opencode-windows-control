// OpenCode plugin: a `desktop` agent that operates Windows through Windows-MCP,
// with confirmation before actions that are hard to take back.
//
// V2 reads `id` and `setup` from the default export, so the plugin needs no
// package import and runs from a plain directory.
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { assess, dependsOnScreen, NO_SCREEN, parseSnapshot, type Screen } from "./risk.ts"
import { gate, parseCompanionState, type CompanionState } from "./gate.ts"
import { DESKTOP_PROMPT } from "./prompt.ts"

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
}

// The permission action that risky desktop calls are checked against.
const RISKY_ACTION = "desktop_confirm"

// Windows-MCP tools the desktop agent does not need for screen work. Fewer tools
// make a shorter tool list for small models; PowerShell and FileSystem stay so the
// person can still ask for them, behind a confirmation.
export const DEFAULT_EXCLUDED_TOOLS = "Registry,Process,Notification,DisplayInventory,MultiEdit,Scrape"

// Windows-MCP 0.9 needs about 4 seconds to start; OpenCode waits 2 seconds for MCP
// servers before the first request goes out without their tools. The first prompt
// waits this long at most for the server to connect.
const STARTUP_WAIT_MS = 30_000

// Tools whose calls take desktop control in Windows-MCP's default "balanced" policy
// (its tools/control_policy.py): only these can leave the desktop owned by the AI.
const CONTROLLING = new Set(["Click", "Type", "Scroll", "Move", "Shortcut", "MultiSelect", "MultiEdit", "App", "PowerShell", "Notification", "Process", "Clipboard"])

// Tools that do not change the screen, so a Snapshot taken before them is still current.
const KEEPS_SCREEN = new Set(["Snapshot", "Screenshot", "Wait", "WaitFor", "DisplayInventory", "ControlStatus", "Scrape", "FileSystem", "Registry"])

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

/** Per-session desktop state the confirmation rules and control release need. */
interface SessionState {
  screen: Screen
  /** The screen may have changed since `screen` was read. */
  stale: boolean
  /** A controlling tool ran since the last release, so the AI may own the desktop. */
  holds: boolean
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
    const agentID = options.agent ?? "desktop"
    const prefix = `${server}_`

    await ctx.mcp.transform((editor: any) => {
      // A server the person configured themselves wins.
      if (editor.get(server)) return
      // Direct tools (codemode false): local models call native tools far more
      // reliably than they write Code Mode programs. Protocol "legacy": with OpenCode's
      // default "auto" probe, Windows-MCP 0.9.1 drops the connection on the first tool
      // call ("the initialize handshake is not accepted"); the plain handshake works
      // with every Windows-MCP version.
      if (options.url !== undefined) {
        editor.set(server, { type: "remote", url: options.url, headers: options.headers ?? {}, oauth: false, codemode: false, protocol: "legacy" })
        return
      }
      editor.set(server, {
        type: "local",
        command: options.command ?? defaultCommand(),
        environment: {
          ANONYMIZED_TELEMETRY: "false",
          WINDOWS_MCP_EXCLUDE_TOOLS: DEFAULT_EXCLUDED_TOOLS,
          ...options.environment,
        },
        codemode: false,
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
        a.system = DESKTOP_PROMPT.replaceAll("{server}", server)
        // A screen that never shows the expected result must not loop forever.
        a.steps = options.steps ?? 60
        a.permissions = [
          ...a.permissions,
          // The desktop agent works through the screen only. Denied tools are left
          // out of its tool list, which also keeps every request short.
          { action: "*", resource: "*", effect: "deny" },
          { action: `${server}_*`, resource: "*", effect: "allow" },
          { action: RISKY_ACTION, resource: "*", effect: "ask" },
        ]
      })
    })

    const statePath = companionStatePath()
    const sessions = new Map<string, SessionState>()
    const state = (sessionID: string, agent: string, messageID: string): SessionState => {
      let s = sessions.get(sessionID)
      if (!s) {
        s = { screen: NO_SCREEN, stale: true, holds: false, agent, messageID }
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
    const release = async (sessionID: string) => {
      const s = sessions.get(sessionID)
      if (!s?.holds) return
      s.holds = false
      try {
        await call("ControlStatus", { release: true }, sessionID, s)
      } catch {
        // The server is gone or restarting; it holds no control then.
      }
    }

    // The first prompt after start waits for Windows-MCP, so the model gets its tools.
    let ready = false
    await ctx.session.hook("prompt", async () => {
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

    // Release after every run, however it ends.
    void (async () => {
      const types = ["session.execution.succeeded", "session.execution.failed", "session.execution.interrupted"]
      for await (const event of ctx.event.subscribe({ types })) {
        const sessionID = event?.data?.sessionID
        if (typeof sessionID === "string" && types.includes(event.type)) await release(sessionID)
      }
    })().catch(() => {})

    await ctx.tool.hook("execute.after", (event: any) => {
      if (!event.tool.startsWith(prefix)) return
      const tool = event.tool.slice(prefix.length)
      const s = state(event.sessionID, event.agent, event.messageID)
      if (CONTROLLING.has(tool)) s.holds = true
      if (tool === "ControlStatus" && (event.input as { release?: unknown } | undefined)?.release === true) s.holds = false
      if (tool === "Snapshot" && event.status === "completed") {
        const screen = parseSnapshot(snapshotOf(event.result))
        if (screen.elements.length > 0) {
          s.screen = screen
          s.stale = false
        }
        return
      }
      if (!KEEPS_SCREEN.has(tool)) s.stale = true
    })

    await ctx.tool.hook("execute.before", async (event: any) => {
      if (!event.tool.startsWith(prefix)) return
      const tool = event.tool.slice(prefix.length)
      const input = (event.input ?? {}) as Record<string, unknown>
      const s = state(event.sessionID, event.agent, event.messageID)
      // Decide on what is on screen now, not on what the model last looked at.
      if (s.stale && dependsOnScreen(tool, input) && readCompanionState(statePath)?.mode !== "stopped") {
        try {
          const screen = parseSnapshot(snapshotOf(await call("Snapshot", { use_vision: false }, event.sessionID, s)))
          if (screen.elements.length > 0) {
            s.screen = screen
            s.stale = false
          }
        } catch {
          // Decide on the older Snapshot; a click with none at all asks.
        }
      }
      const decision = gate(readCompanionState(statePath), event.sessionID, assess(tool, input, s.screen))
      if (decision.kind === "run") return
      // The person must be able to answer, or has stopped: give the desktop back.
      await release(event.sessionID)
      // Throwing fails this call before it runs; the model reads the reason.
      if (decision.kind === "refuse") throw new Error(decision.reason)
      // Resolves when the person allows; a refusal rejects with a Tool.Error that
      // stops this call before it runs, and the model is told why.
      await ctx.permission.assert({
        sessionID: event.sessionID,
        agent: event.agent,
        source: { type: "tool", messageID: event.messageID, id: event.id },
        action: RISKY_ACTION,
        resources: [decision.summary],
        save: [decision.summary],
      })
    })

    return async () => {
      await Promise.all([...sessions.keys()].map(release))
    }
  },
}
