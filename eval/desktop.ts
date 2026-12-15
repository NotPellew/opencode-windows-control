// Independent checks for the eval: the harness's own Windows-MCP connection and a
// few PowerShell reads, so a task's result never rests on what the model says.
import { closeSync, openSync, readFileSync, statSync, unlinkSync, writeSync } from "node:fs"
import { join } from "node:path"
import { snapshotText } from "../src/risk.ts"

/** A Windows-MCP server over stdio, spoken to with the plain (legacy) MCP handshake. */
export class WindowsMcp {
  private proc = Bun.spawn(["windows-mcp", "serve"], {
    env: { ...process.env, ANONYMIZED_TELEMETRY: "false" },
    stdin: "pipe",
    stdout: "pipe",
    stderr: "ignore",
  })
  private next = 1
  private waiting = new Map<number, (message: any) => void>()

  private constructor() {
    void this.read()
  }

  static async start(): Promise<WindowsMcp> {
    const mcp = new WindowsMcp()
    await mcp.request("initialize", {
      protocolVersion: "2025-06-18",
      capabilities: {},
      clientInfo: { name: "owc-eval", version: "0" },
    })
    mcp.send({ jsonrpc: "2.0", method: "notifications/initialized" })
    return mcp
  }

  private async read() {
    const decoder = new TextDecoder()
    let buffer = ""
    for await (const chunk of this.proc.stdout) {
      buffer += decoder.decode(chunk, { stream: true })
      let newline: number
      while ((newline = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, newline).trim()
        buffer = buffer.slice(newline + 1)
        if (!line) continue
        const message = JSON.parse(line)
        if (typeof message.id === "number") this.waiting.get(message.id)?.(message)
      }
    }
  }

  private send(message: unknown) {
    this.proc.stdin.write(JSON.stringify(message) + "\n")
    this.proc.stdin.flush()
  }

  private request(method: string, params: unknown, timeoutMs = 60_000): Promise<any> {
    const id = this.next++
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`${method} timed out`)), timeoutMs)
      this.waiting.set(id, (message) => {
        clearTimeout(timer)
        this.waiting.delete(id)
        if (message.error) reject(new Error(message.error.message))
        else resolve(message.result)
      })
      this.send({ jsonrpc: "2.0", id, method, params })
    })
  }

  /** Calls a tool and returns its text. */
  async call(name: string, args: Record<string, unknown> = {}): Promise<string> {
    const result = await this.request("tools/call", { name, arguments: args })
    const text = (result.content ?? [])
      .filter((part: any) => part.type === "text")
      .map((part: any) => part.text)
      .join("\n")
    return snapshotText(text)
  }

  async release() {
    await this.call("ControlStatus", { release: true }).catch(() => {})
  }

  close() {
    this.proc.kill()
  }
}

/** Runs a PowerShell script and returns its standard output. */
export function powershell(script: string): string {
  const out = Bun.spawnSync(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], { stderr: "pipe" })
  return out.stdout.toString().trim()
}

/** Titles of the visible top-level windows. */
export function windowTitles(): string[] {
  return powershell(
    "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Process | Where-Object { $_.MainWindowTitle } | ForEach-Object { $_.MainWindowTitle }",
  )
    .split(/\r?\n/)
    .filter(Boolean)
}

/** Every top-level window title, including a browser's second window, via EnumWindows. */
export function allWindowTitles(): string[] {
  const script = `
[Console]::OutputEncoding=[Text.Encoding]::UTF8
Add-Type @"
using System; using System.Text; using System.Collections.Generic; using System.Runtime.InteropServices;
public static class OwcWin {
  public delegate bool EnumProc(IntPtr h, IntPtr p);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc f, IntPtr p);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  public static List<string> Titles() {
    var list = new List<string>();
    EnumWindows((h, p) => { if (IsWindowVisible(h)) { var s = new StringBuilder(512); GetWindowText(h, s, 512); if (s.Length > 0) list.Add(s.ToString()); } return true; }, IntPtr.Zero);
    return list;
  }
  public static int CloseMatching(string part) {
    int n = 0;
    EnumWindows((h, p) => { if (IsWindowVisible(h)) { var s = new StringBuilder(512); GetWindowText(h, s, 512); if (s.ToString().Contains(part)) { PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero); n++; } } return true; }, IntPtr.Zero);
    return n;
  }
}
"@
[OwcWin]::Titles()`
  return powershell(script).split(/\r?\n/).filter(Boolean)
}

/** Sends WM_CLOSE to every visible top-level window whose title contains `part`. */
export function closeWindows(part: string): void {
  const script = `
Add-Type @"
using System; using System.Text; using System.Runtime.InteropServices;
public static class OwcClose {
  public delegate bool EnumProc(IntPtr h, IntPtr p);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc f, IntPtr p);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  public static void Close(string part) {
    EnumWindows((h, p) => { if (IsWindowVisible(h)) { var s = new StringBuilder(512); GetWindowText(h, s, 512); if (s.ToString().Contains(part)) PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero); } return true; }, IntPtr.Zero);
  }
}
"@
[OwcClose]::Close(${JSON.stringify(part).replace(/"/g, "'")})`
  powershell(script)
}

/** Reads a DWORD under HKCU, or undefined. */
export function readHkcuDword(key: string, name: string): number | undefined {
  const out = powershell(`(Get-ItemProperty -Path 'HKCU:\\${key}' -Name '${name}' -ErrorAction SilentlyContinue).'${name}'`)
  return out === "" ? undefined : Number(out)
}

export function writeHkcuDword(key: string, name: string, value: number): void {
  powershell(`Set-ItemProperty -Path 'HKCU:\\${key}' -Name '${name}' -Value ${value} -Type DWord`)
}

/** The shared-desktop lock: one owner at a time, stale after 15 minutes. */
export class DesktopLock {
  static path = join(process.env.TEMP ?? ".", "owc-desktop.lock")
  static owner = "desktop-agent-lead"

  static async acquire(timeoutMs = 20 * 60_000): Promise<void> {
    const deadline = Date.now() + timeoutMs
    while (Date.now() < deadline) {
      try {
        const age = Date.now() - statSync(this.path).mtimeMs
        if (age > 15 * 60_000) unlinkSync(this.path)
      } catch {}
      try {
        const fd = openSync(this.path, "wx")
        writeSync(fd, `${this.owner} ${new Date().toISOString()}\n`)
        closeSync(fd)
        return
      } catch {}
      await Bun.sleep(5_000)
    }
    throw new Error("desktop lock not acquired")
  }

  static release(): void {
    try {
      if (readFileSync(this.path, "utf8").startsWith(this.owner)) unlinkSync(this.path)
    } catch {}
  }
}
