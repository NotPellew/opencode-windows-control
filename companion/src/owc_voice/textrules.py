"""Pure rules on transcripts: stop words, follow-up delivery, and noise to ignore."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

STOP_WORDS = frozenset({"stopp", "stop", "abbrechen", "abbruch", "halt"})
# Words that may surround a stop word without making it an instruction for the model.
_STOP_FILLER = frozenset(
    {"bitte", "sofort", "jetzt", "please", "now", "ok", "okay", "hey", "sofortiger", "alles", "everything", "it", "das"}
)

# Whisper's known hallucinations on silence or noise (subtitle credits and the like).
_NOISE = (
    "untertitel",
    "untertitelung",
    "vielen dank fürs zuschauen",
    "vielen dank für's zuschauen",
    "danke fürs zuschauen",
    "thanks for watching",
    "thank you for watching",
    "copyright",
    "amara.org",
)


def words(text: str) -> list[str]:
    """Lower-case words without punctuation; umlauts kept, accents elsewhere kept."""
    text = unicodedata.normalize("NFC", text).lower()
    return re.findall(r"[\wäöüß']+", text)


def is_stop_command(text: str) -> bool:
    """True when the whole utterance is a stop command ("Stopp!", "Stop, bitte", "Abbrechen").

    A sentence that merely contains "stop" ("stop the music") is an instruction for the
    model, not a stop command.
    """
    ws = words(text)
    if not ws or len(ws) > 4:
        return False
    rest = [w for w in ws if w not in _STOP_FILLER]
    return bool(rest) and all(w in STOP_WORDS for w in rest)


def is_noise(text: str) -> bool:
    """True for empty transcripts and Whisper's typical silence hallucinations."""
    ws = words(text)
    if not ws:
        return True
    low = " ".join(ws)
    return any(n in low for n in _NOISE)


class Delivery(Enum):
    STEER = "steer"  # fold into the running task ("and in German")
    QUEUE = "queue"  # do after the running task ("after that open Excel")
    INTERRUPT = "interrupt"  # cancel the running task, then send the rest ("no, wait ...")


@dataclass(frozen=True)
class FollowUp:
    delivery: Delivery
    text: str  # what to send; may be empty for a bare "no, wait"


_INTERRUPT_LEADS = (
    ("nein", "warte"),
    ("nein", "warten"),
    ("no", "wait"),
    ("warte", "mal"),
    ("moment", "mal"),
    ("warte",),
    ("wait",),
    ("hold", "on"),
)
_QUEUE_LEADS = (
    ("danach",),
    ("anschließend",),
    ("anschliessend",),
    ("und", "danach"),
    ("und", "dann"),
    ("dann",),
    ("after", "that"),
    ("and", "then"),
    ("then",),
    ("afterwards",),
    ("when", "you're", "done"),
    ("wenn", "du", "fertig", "bist"),
)


def _strip_lead(text: str, lead: tuple[str, ...]) -> str | None:
    """If `text` starts with the words of `lead`, return the text after them."""
    pattern = r"^\W*" + r"\W+".join(re.escape(w) for w in lead) + r"\b[\W]*"
    m = re.match(pattern, unicodedata.normalize("NFC", text), flags=re.IGNORECASE)
    return text[m.end() :].strip() if m else None


_OPENERS = frozenset({
    "öffne", "öffnen", "starte", "geh", "gehe", "navigiere", "zeig", "zeige", "such", "suche", "wechsel",
    "wechsle", "mach", "open", "start", "launch", "go", "navigate", "show", "switch", "search", "find", "bring",
})
_CONNECTORS = frozenset({"und", "and", "dann", "then", "danach"})
_LEAD_FILLER = frozenset({"bitte", "please", "jetzt", "now", "ok", "okay", "hey", "und", "and"})
# Words that make a request consequential: never started from partial speech.
_CONSEQUENTIAL = (
    "lösch", "entfern", "send", "schick", "kauf", "bestell", "bezahl", "überweis", "submit", "absend", "abschick",
    "delete", "remove", "buy", "order", "pay", "post", "publish", "veröffentlich", "erase", "format", "uninstall",
    "deinstall", "kündig", "cancel", "speicher", "save", "überschreib", "overwrite",
)


def early_start_text(stable: str) -> str | None:
    """The stable beginning of a request if it may start a reversible first step early
    ("öffne edge", "open the downloads folder"), else None."""
    ws = words(stable)
    while ws and ws[0] in _LEAD_FILLER:
        ws = ws[1:]
    if len(ws) < 2 or ws[0] not in _OPENERS:
        return None
    # Wait until the first clause is complete ("öffne Outlook und …"): a shorter prefix may
    # still turn into something the companion does itself ("navigate to my downloads").
    cut = next((i for i, w in enumerate(ws) if w in _CONNECTORS and i >= 2), None)
    if cut is None:
        return None
    ws = ws[:cut]
    if any(w.startswith(c) for w in ws for c in _CONSEQUENTIAL):
        return None
    return " ".join(ws)


def provisional_prompt(text: str) -> str:
    return (
        f'Spoken request, still being spoken (provisional): "{text} …"\n'
        "This is only the beginning; the rest follows in a moment. Do only the obvious, reversible first step "
        "now (for example open or switch to the named app, folder or page). Do not type, send, delete, buy or "
        "change anything yet."
    )


def final_after_provisional_prompt(text: str) -> str:
    return (
        f'The complete spoken request is: "{text}"\n'
        "Continue from what is already on screen; do not repeat steps that are already done."
    )


def classify_follow_up(text: str) -> FollowUp:
    """How to deliver an utterance that arrives while the agent is still working."""
    for lead in _INTERRUPT_LEADS:
        rest = _strip_lead(text, lead)
        if rest is not None:
            return FollowUp(Delivery.INTERRUPT, rest)
    for lead in _QUEUE_LEADS:
        if _strip_lead(text, lead) is not None:
            return FollowUp(Delivery.QUEUE, text.strip())
    return FollowUp(Delivery.STEER, text.strip())
