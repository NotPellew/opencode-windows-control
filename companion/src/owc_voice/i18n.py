"""Pop-up strings in English and German (the Windows display language decides)."""

from __future__ import annotations

import ctypes

_STRINGS = {
    "en": {
        "off": "Off", "muted": "Muted", "hearing": "Hearing…", "transcribing": "Recognizing…", "listening": "Listening",
        "ready": "Ready", "starting": "Starting…", "acting": "Acting", "approval": "Needs your OK",
        "done": "Done", "failed": "Failed", "stopped": "Stopped",
        "allow": "Allow once", "deny": "Deny", "mute": "Mute", "unmute": "Unmute", "turn_off": "Off", "turn_on": "On",
        "stop": "Stop", "step": "Step",
        "mic_silent": "The microphone delivers silence \u2013 check privacy settings and mute.",
        "stop_hint": "To stop: say \u201cStop\u201d, move the mouse firmly, or press Esc twice.", "send_failed": "Could not send",
        "loading": "Loading speech models…", "starting_servers": "Starting OpenCode and Windows-MCP…",
    },
    "de": {
        "off": "Aus", "muted": "Stumm", "hearing": "Hört…", "transcribing": "Erkennt…", "listening": "Hört zu",
        "ready": "Bereit", "starting": "Startet…", "acting": "Arbeitet", "approval": "Bitte bestätigen",
        "done": "Fertig", "failed": "Fehler", "stopped": "Gestoppt",
        "allow": "Einmal erlauben", "deny": "Ablehnen", "mute": "Stumm", "unmute": "Laut", "turn_off": "Aus",
        "turn_on": "An", "stop": "Stopp", "step": "Schritt",
        "mic_silent": "Mikrofon liefert Stille \u2013 Datenschutz/Stummschaltung pr\u00fcfen",
        "stop_hint": "Stoppen: \u201eStopp\u201c sagen, die Maus kr\u00e4ftig bewegen oder zweimal Esc.",
        "send_failed": "Senden fehlgeschlagen", "loading": "Lade Sprachmodelle…",
        "starting_servers": "Starte OpenCode und Windows-MCP…",
    },
}

_lang = "en"


def set_language(lang: str) -> None:
    global _lang
    if lang == "auto":
        try:
            primary = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
            lang = "de" if primary == 0x07 else "en"
        except Exception:
            lang = "en"
    _lang = lang if lang in _STRINGS else "en"


def T(key: str) -> str:
    return _STRINGS[_lang].get(key) or _STRINGS["en"][key]
