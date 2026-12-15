// OpenCode plugin: a `desktop` agent that operates Windows through Windows-MCP,
// with confirmation before actions that are hard to take back.
//
// V2 reads `id` and `setup` from the default export, so the plugin needs no
// package import and runs from a plain directory.
import { assess, parseSnapshot, type Element } from "./risk.ts"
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

function defaultCommand(): string[] {
  // `uv tool install windows-mcp` puts windows-mcp.exe on PATH and starts in about
  // a second; `uvx` resolves the package on every start and can miss OpenCode's
  // two-second wait for tools on the first request.
  const which = (globalThis as { Bun?: { which(cmd: string): string | null } }).Bun?.which
  if (which?.("windows-mcp")) return ["windows-mcp", "serve"]
  return ["uvx", "windows-mcp", "serve"]
}

function textOf(result: unknown): string {
  const content = (result as { content?: unknown })?.content
  if (typeof content === "string") return content
  if (!Array.isArray(content)) return ""
  return content
    .filter((part): part is { type: "text"; text: string } => part?.type === "text" && typeof part.text === "string")
    .map((part) => part.text)
    .join("\n")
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
      // reliably than they write Code Mode programs.
      if (options.url !== undefined) {
        editor.set(server, { type: "remote", url: options.url, headers: options.headers ?? {}, oauth: false, codemode: false })
        return
      }
      editor.set(server, {
        type: "local",
        command: options.command ?? defaultCommand(),
        environment: {
          ANONYMIZED_TELEMETRY: "false",
          ...options.environment,
        },
        codemode: false,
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
          // The desktop agent works through the screen, not the code base.
          { action: "edit", resource: "*", effect: "ask" },
          { action: "shell", resource: "*", effect: "ask" },
          { action: RISKY_ACTION, resource: "*", effect: "ask" },
        ]
      })
    })

    // Latest element list per session, from Snapshot results, so a click on
    // (x,y) can be matched to the element's name.
    const elements = new Map<string, Element[]>()

    await ctx.tool.hook("execute.after", (event: any) => {
      if (event.status !== "completed" || event.tool !== `${prefix}Snapshot`) return
      const parsed = parseSnapshot(textOf(event.result))
      if (parsed.length > 0) elements.set(event.sessionID, parsed)
    })

    await ctx.tool.hook("execute.before", async (event: any) => {
      if (!event.tool.startsWith(prefix)) return
      const input = (event.input ?? {}) as Record<string, unknown>
      const verdict = assess(event.tool.slice(prefix.length), input, elements.get(event.sessionID) ?? [])
      if (!verdict.risky) return
      // Resolves when the person allows; a refusal rejects with a Tool.Error that
      // stops this call before it runs, and the model is told why.
      await ctx.permission.assert({
        sessionID: event.sessionID,
        agent: event.agent,
        source: { type: "tool", messageID: event.messageID, id: event.id },
        action: RISKY_ACTION,
        resources: [verdict.summary],
        save: [verdict.summary],
      })
    })
  },
}
