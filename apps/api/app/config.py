"""
config.py — application settings.

Everything sensitive comes from the environment (injected at runtime on the
the host via docker-compose env / systemd credentials), never hard-coded.
See .env.example for the full list.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _csv_env(name: str) -> frozenset[str]:
    raw = os.environ.get(name, "")
    return frozenset(x.strip().lower() for x in raw.split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    # --- Cloudflare Access (C2) ---
    cf_team_domain: str = os.environ.get("CF_TEAM_DOMAIN", "")          # e.g. yourteam.cloudflareaccess.com
    cf_access_aud: str = os.environ.get("CF_ACCESS_AUD", "")            # Application Audience tag

    # --- Family access ---
    # Comma-separated emails allowed to use the app. Empty = rely on CF Access only.
    family_allowlist: frozenset[str] = field(default_factory=lambda: _csv_env("FAMILY_ALLOWLIST"))

    # --- UI origin(s) (CORS; not an auth control, see L1) ---
    # Comma-separated to allow LAN access by IP and hostname simultaneously.
    ui_origin: str = os.environ.get("UI_ORIGIN", "https://markdownify.example.com")

    @property
    def ui_origins(self) -> list[str]:
        return [o.strip() for o in self.ui_origin.split(",") if o.strip()]

    # --- Transcription backend (C4-safe) ---
    transcribe_backend: str = os.environ.get("TRANSCRIBE_BACKEND", "vllm_whisper")  # vllm_whisper | whisperx
    vllm_base_url: str = os.environ.get("VLLM_BASE_URL", "http://127.0.0.1:8001/v1")
    vllm_api_key: str = os.environ.get("VLLM_API_KEY", "")

    # --- Serve the web UI from the API (single-origin; needed for one-port
    #     tunnels like NVIDIA Sync). Empty = don't serve static, API only. ---
    web_dir: str = os.environ.get(
        "WEB_DIR",
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "web")),
    )

    # --- Storage / limits ---
    data_dir: str = os.environ.get("DATA_DIR", "/data")
    max_upload_mb: int = int(os.environ.get("MAX_UPLOAD_MB", "200"))
    max_video_minutes: int = int(os.environ.get("MAX_VIDEO_MINUTES", "180"))

    # --- Dev switch: disable auth ONLY for local, never on the host ---
    auth_disabled: bool = os.environ.get("AUTH_DISABLED", "false").lower() == "true"


settings = Settings()
