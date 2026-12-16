"""Settings: defaults, overridden by `%APPDATA%\\owc-voice\\config.toml`, overridden by the
command line."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


def appdata_dir() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "owc-voice"


def local_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "owc-voice"


@dataclass
class Settings:
    # Speech
    language: str = "auto"  # auto | de | en
    whisper_model: str = "small"  # faster-whisper model for the final text when the streaming one is unsure
    whisper_threads: int = 0  # 0 = automatic
    fast_final_confidence: float = 0.90  # use the streaming (Vosk) final at or above this word confidence
    use_whisper: bool = True
    remote_stream_url: str = ""  # opt-in: streaming recognizer websocket (e.g. a home ASR server)
    remote_phrases: list = field(default_factory=lambda: ["Edge", "Jira", "Editor", "Notepad", "Downloads", "Stopp"])
    remote_stt_url: str = ""  # opt-in OpenAI-compatible /v1/audio/transcriptions; audio leaves the machine
    remote_stt_model: str = "whisper-1"
    remote_stt_key_env: str = "OWC_REMOTE_STT_KEY"  # name of the environment variable holding the key
    input_device: str = ""  # microphone name or index; empty = Windows default
    early_start: bool = True  # start a reversible first step from a stable partial transcript
    # Pop-up and keys
    hotkey: str = "ctrl+alt+space"
    start_listening: bool = True
    ui_language: str = "auto"  # auto | de | en
    # OpenCode
    # "provider/model#variant"; the variant (reasoning effort) is optional; empty = OpenCode's default model.
    # Low reasoning makes the hero flow about twice as fast without losing accuracy.
    model: str = "opencode-go/deepseek-v4.1-flash#low"
    agent: str = "desktop"
    # Web pages open in Edge InPrivate (the agent's and the companion's own), so nothing lands
    # in your normal Edge window or its history.
    inprivate: bool = True
    opencode_url: str = ""  # use an already running server instead of starting one (advanced)
    plugin_path: str = ""  # desktop plugin entry; empty = the plugin in this repository
    session_idle_minutes: float = 0.0  # 0 = one session for the whole run (the agent remembers earlier requests)
    # Extra OpenCode config for the companion's own workspace only (never the global config),
    # e.g. a provider base URL: [opencode_config.providers.opencode-go.settings] baseURL = "..."
    opencode_config: dict = field(default_factory=dict)
    # Windows-MCP (the companion's own instance)
    windows_mcp_consent_seconds: int = 1  # Windows-MCP countdown before the AI takes the desktop after you used it
    windows_mcp_idle_seconds: float = 10.0  # Windows-MCP default: idle wait before the AI may resume on its own
    windows_mcp_policy: str = "relaxed"
    # Diagnostics
    log_transcripts: bool = True
    extra: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        s = cls()
        p = path or appdata_dir() / "config.toml"
        if p.exists():
            data = tomllib.loads(p.read_text(encoding="utf-8"))
            names = {f.name for f in fields(cls)}
            for k, v in data.items():
                if k in names:
                    setattr(s, k, v)
                else:
                    s.extra[k] = v
        return s

    def model_ref(self) -> ModelRef | None:
        return ModelRef.parse(self.model) if self.model else None


@dataclass(frozen=True)
class ModelRef:
    provider: str
    id: str
    variant: str = ""  # e.g. "low": the model's reasoning effort; empty = its default

    @classmethod
    def parse(cls, text: str) -> ModelRef:
        """'provider/model' or 'provider/model#variant'."""
        ref, _, variant = text.partition("#")
        provider, _, model = ref.partition("/")
        if not provider or not model:
            raise ValueError(f"model must look like provider/model or provider/model#variant, got {text!r}")
        return cls(provider, model, variant)

    def __str__(self) -> str:
        return f"{self.provider}/{self.id}" + (f"#{self.variant}" if self.variant else "")
