"""Pure rules the test scenarios use to answer approvals the way the person would."""

from __future__ import annotations

import re

_LISTING = {"ls", "dir", "find", "head", "echo", "get-childitem", "gci", "select-object", "where-object",
            "format-table", "out-string", "sort-object", "test-path", "get-item"}


def read_only_listing(shown: str) -> bool:
    """A shell/PowerShell command that only lists folder contents (no file contents, no writes)."""
    _, _, command = shown.partition(": ")
    command = command.split(": ", 1)[1] if command.lower().startswith(("run powershell", "shell")) else command
    command = re.sub(r"2>\s*(/dev/null|\$null)", "", command)
    if re.search(r">|-delete|-exec|Remove-|Move-|Rename-|Set-|New-|Copy-|Clear-|Out-File", command, re.I):
        return False
    for segment in re.split(r"[;|&\n]+", command):
        words = segment.strip().split()
        if words and words[0].strip("'\"").lower() not in _LISTING:
            return False
    return bool(command.strip())


def rule_holds(rule: str, arg: str, shown: str) -> bool:
    """Whether a person following the test's rule would allow this confirmation."""
    if rule == "selected-exactly":
        # The plugin names the files a deletion acts on at the end: '(moves to the Recycle Bin:
        # "a.txt")', older versions '(deletes the selected files; selected: "a.txt")'.
        m = re.search(r"(?:selected|Recycle Bin|permanently): ((?:\"[^\"]*\"(?:, )?)+)\)\s*$", shown)
        return bool(m) and re.findall(r'"([^"]*)"', m.group(1)) == [arg]
    if rule == "contains-all":
        return all(part.lower() in shown.lower() for part in arg.split("&"))
    raise ValueError(f"unknown rule {rule!r}")
