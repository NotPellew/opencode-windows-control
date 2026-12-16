"""Small, unambiguous, reversible requests the companion does itself, without the model:
opening an app, a folder or a web page, and a Jira search. They run as soon as the
words are stable, so the screen moves while the person is still speaking. Everything
else, and anything consequential, goes to the model and through its safety gate.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .textrules import _CONSEQUENTIAL, words

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Intent:
    kind: str  # browser | notepad | calculator | folder | url | jira_search
    target: str = ""  # folder name, URL or search text
    words_used: int = 0  # how many leading words of the request it covers

    def context(self) -> str:
        """What the model is told: the action, and that its result is on screen to work in."""
        if self.kind == "jira_search":
            # The results are in front: the model need not search, open or switch anything.
            return (f'opened the Jira search results for "{self.target}" in Microsoft Edge; they are in front '
                    "now (do not search again or switch windows: take a Snapshot, click the matching ticket, "
                    "then answer)")
        return self.describe() + " (it is on screen now; work in it)"

    def describe(self) -> str:
        return {
            "browser": "opened Microsoft Edge (new window)",
            "notepad": "opened a new, empty Notepad tab (it has the focus)",
            "calculator": "opened Calculator",
            "folder": f"opened File Explorer at the {self.target} folder",
            "url": f"opened {self.target} in Microsoft Edge",
            "jira_search": f'opened the Jira search for "{self.target}" in Microsoft Edge',
        }[self.kind]


_OPEN = r"(?:öffne|öffnen|starte|start|open|launch|geh\w* (?:zu|in|auf)|navigiere (?:zu|in)|navigate to|go to|zeig\w*|show)"
_APPS = {
    # Small recognizers often hear "Edge" as "x", "etch" or "edsch".
    "browser": r"(?:microsoft )?(?:edge|edsch|etch|x)|(?:den |the )?browser",
    "notepad": r"(?:den |the )?(?:editor|notepad|text ?editor)",
    "calculator": r"(?:den |the )?(?:rechner|taschenrechner|calculator)",
}
_FOLDERS = {
    "Downloads": r"(?:(?:den |meinen |mein |my |the )?downloads?(?:[- ]?ordner| folder)?)",
    "Documents": r"(?:(?:den |meine |my |the )?(?:dokumente|documents)(?:[- ]?ordner| folder)?)",
    "Desktop": r"(?:(?:den |meinen |my |the )?desktop(?:[- ]?ordner| folder)?)",
}
_SHELL = {"Downloads": "shell:Downloads", "Documents": "shell:Personal", "Desktop": "shell:Desktop"}
_JIRA = re.compile(
    r"(?:such\w*|find\w*|search(?: for)?|öffne|open|zeig\w*|show)\s+(?:mir\s+)?(?:das |den |ein |the |a )?"
    # "Jira" is often misheard ("ihrer", "gere a"): accept up to two words before "Ticket".
    r"(?:[\w-]+[- ]){0,2}(?:ticket|issue|vorgang)\s+(?:über|zu|zum thema|zur|zum|about|on|for|regarding)\s+(?P<topic>.+)",
    re.IGNORECASE,
)
_SPLIT = re.compile(r"\s+(?:und|and|dann|then)\s+", re.IGNORECASE)


def _norm(text: str) -> str:
    return " ".join(words(text))


def parse_prefix(text: str, web_apps: Mapping[str, str] | None = None) -> Intent | None:
    """A local intent at the start of `text` (stable words only), or None.

    `web_apps` maps spoken names to web pages ("chat" -> its URL): "open the chat" opens it.
    """
    t = _norm(text)
    if any(w.startswith(c) for w in t.split() for c in _CONSEQUENTIAL):
        # "öffne den Editor und lösche ..." still opens the editor first, but only from
        # the clause before the consequential part.
        t = _SPLIT.split(t)[0]
        if any(w.startswith(c) for w in t.split() for c in _CONSEQUENTIAL):
            return None
    t = re.sub(r"^(?:bitte|please|ok|okay|hey|jetzt|now)\s+", "", t)
    for kind, pat in _APPS.items():
        m = re.match(rf"{_OPEN}\s+(?:{pat})\b", t)
        if not m:
            m = re.match(rf"(?:{pat})\s+(?:öffnen|starten|auf)\b", t)
        if m:
            return Intent(kind, words_used=len(m.group(0).split()))
    for name, pat in _FOLDERS.items():
        m = re.match(rf"{_OPEN}\s+(?:{pat})\b", t)
        if m:
            return Intent("folder", name, len(m.group(0).split()))
    for name, url in (web_apps or {}).items():
        spoken = r"\s+".join(re.escape(w) for w in words(name))
        m = re.match(rf"{_OPEN}\s+(?:(?:den|die|das|the|my|mein\w*)\s+)?{spoken}(?:\s+app)?\b", t)
        if m:
            return Intent("url", url, len(m.group(0).split()))
    return None


def parse_jira(text: str) -> Intent | None:
    """'such das Jira-Ticket über X' anywhere in a request, final or the stable words so far.

    From stable words the topic may still grow ("backup" before "backup job"); the caller
    searches again if the final topic differs.
    """
    m = _JIRA.search(text)
    if not m:
        return None
    topic = re.split(r"[.!?]", m.group("topic"))[0].strip()
    topic = re.split(r"\s+(?:und|and)\s+(?:öffne|open|zeig|show|sag|tell)\b", topic, flags=re.IGNORECASE)[0]
    topic = re.sub(r"^(?:den|die|das|dem|der|einen|eine|the|a|an)(?:\s+|$)", "", topic, flags=re.IGNORECASE)
    topic = re.sub(r"\s+(?:und|and)$", "", topic, flags=re.IGNORECASE).strip()
    return Intent("jira_search", topic) if topic else None


def same_search(a: Intent, b: Intent) -> bool:
    return _norm(a.target) == _norm(b.target)


def is_fully_covered(text: str, intent: Intent, web_apps: Mapping[str, str] | None = None) -> bool:
    """True when the request is nothing but the local intent ("Öffne Edge.")."""
    full = parse_prefix(text, web_apps)  # the final text may cover more words ("... downloads folder")
    if full is None or (full.kind, full.target) != (intent.kind, intent.target):
        return False
    ws = words(text)
    rest = [w for w in ws[full.words_used:] if w not in ("bitte", "please", "jetzt", "now", "mal")]
    return not rest


class LocalActions:
    def __init__(self, browser_args: list[str] | None = None, jira_search_url: str = "",
                 notes_dir: Path | None = None, browser_home: str = "",
                 web_apps: Mapping[str, str] | None = None) -> None:
        self.web_apps = dict(web_apps or {})
        self.browser_args = browser_args or []
        self.jira_search_url = jira_search_url
        self.notes_dir = notes_dir
        self.browser_home = browser_home
        self.edge = shutil.which("msedge") or _edge_path()
        self.launched: list[tuple[str, str]] = []

    def run(self, intent: Intent) -> bool:
        try:
            if intent.kind == "browser":
                self._edge(["--new-window", *([self.browser_home] if self.browser_home else [])])
            elif intent.kind == "url":
                self._edge([intent.target])
            elif intent.kind == "jira_search":
                if not self.jira_search_url:
                    return False
                url = self.jira_search_url.format(query=urllib.parse.quote(intent.target))
                self._edge([url])
            elif intent.kind == "notepad":
                if self.notes_dir is None:
                    return False
                self.notes_dir.mkdir(parents=True, exist_ok=True)
                self._spawn(["notepad.exe", str(new_note(self.notes_dir))])
            elif intent.kind == "calculator":
                self._spawn(["calc.exe"])
            elif intent.kind == "folder":
                self._spawn(["explorer.exe", _SHELL[intent.target]])
            else:
                return False
        except OSError as e:
            log.warning("local action %s failed: %s", intent.kind, e)
            return False
        self.launched.append((intent.kind, intent.target))
        log.info("local action: %s", intent.describe())
        return True

    def _edge(self, args: list[str]) -> None:
        if not self.edge:
            raise OSError("Microsoft Edge not found")
        self._spawn([self.edge, *self.browser_args, *args])

    @staticmethod
    def _spawn(cmd: list[str]) -> None:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)


def new_note(notes_dir: Path) -> Path:
    """An empty note file that did not exist before (never an earlier note)."""
    stem = f"Notiz {time.strftime('%Y-%m-%d %H-%M-%S')}"
    for n in range(1, 1000):
        note = notes_dir / (f"{stem}.txt" if n == 1 else f"{stem} ({n}).txt")
        try:
            with open(note, "x", encoding="utf-8"):
                return note
        except FileExistsError:
            continue
    raise OSError("no free note name")


def _edge_path() -> str | None:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.exists():
                return str(p)
    return None
