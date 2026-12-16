# Screen history in a long session (proposal, not built)

The voice companion keeps one OpenCode session for many requests. Every desktop action
ends with "Screen after this action", the focused window's elements in short form, and
that text stays in the session's history.

## Measured

`session-cache` eval task: three requests in one session, opencode-go/deepseek-v4.1-flash#low.
Each request's first step is 99% cached, so the prompt prefix is stable between requests.

| Request | New input tokens | Cached input tokens | Seconds |
| ---: | ---: | ---: | ---: |
| 1 | 12,276 | 29,952 | 15.6 |
| 2 | 2,567 | 37,248 | 9.3 |
| 3 | 1,297 | 28,672 | 4.5 |

Each action adds about 2.6k characters (about 1.1k tokens) of screen. The prompt grew
from 9k to 16.7k tokens over these three requests (9 to 11 actions).

## Why not rewrite old screens

Providers cache the prompt from its start up to the first changed byte. Shortening or
dropping an old screen changes the history at that point, so everything after it is
sent uncached again. History must stay append-only.

## Proposal

1. When the focused window is the same as in the previous screen, end an action's
   result with only the lines that changed, plus a count of unchanged lines. Send the
   full screen when the focused window changed, or every N actions, so the model never
   has to rebuild a screen from a long chain of changes.
2. Let OpenCode's compaction shorten very long sessions. Compaction rewrites the history
   once: one uncached request, then cached again.

## Expected effect

- Typing in Notepad or clicking within a page changes a few lines, not 2.6k characters,
  so the history would grow much more slowly. This is an estimate; it has not been measured.
- Seconds hardly change: with a cached prefix, the time to the first token stays about
  1 s whatever the session length. The gain is in tokens.
- Risk: the model sees less at once, which can cost steps. Measure step counts and
  success on the eval set before keeping it.

## The time of one Click (measured, not changed)

Windows-MCP called directly on the Jira fixture's results page, five rounds, median:

| Part | ms |
| --- | ---: |
| Snapshot before the click (the plugin's refresh, for the gate) | 352 |
| Windows-MCP Click | 566 |
| Settle wait after an action (`SETTLE_MS`) | 300 |
| Snapshot after the click ("Screen after this action") | 387 |
| Total | 1,620 |

Two ideas, both left for later because the gain is small and the risk is not:

- **Reuse a recent Snapshot instead of the pre-click refresh** (saves up to ~0.35 s). The
  voice companion calls Windows-MCP over its own HTTP client, so the plugin never sees
  its Snapshots. Reuse needs an interface: the companion hands over its Snapshot of the
  same focused window with a timestamp (a file or a plugin hook), and the plugin uses it
  only if it is under about 1 s old and nothing acted since. Never skip the refresh when
  the screen may have changed.
- **A shorter settle wait** (300 to 150 ms, saves ~0.15 s). Only if the Snapshot after a
  click still shows the new page; measure that on page loads before changing it.
