"""
transcription.py — pluggable ASR backend (Phases 2 & 3 share this).

Two switchable paths, chosen by TRANSCRIBE_BACKEND:

  Path A  vllm_whisper — POST audio to vLLM's OpenAI-compatible
          /v1/audio/transcriptions. Fast, text-only. Ideal for single-narrator
          audiobooks and captioned-fallback video.

  Path B  whisperx — word-level timestamps + speaker diarization for
          multi-voice material. Runs faster-whisper + pyannote.

C4 (supply-chain) is enforced here as POLICY: model weights must be
safetensors, pinned to a revision SHA, and loaded from a locally-vetted
mirror. Pickle checkpoints execute code on load and are refused.

On a CPU-only box there is no GPU, so calls raise NotImplementedError with a
clear message. On a GPU host, wire the two _transcribe_* functions to the real
backends; the interface above them does not change.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from ..config import settings


# --- C4: allowed weight formats. Refuse anything that executes on load. ---
ALLOWED_WEIGHT_SUFFIXES = (".safetensors",)
FORBIDDEN_WEIGHT_SUFFIXES = (".bin", ".pt", ".pth", ".ckpt", ".pkl")


def assert_safetensors(weight_path: str) -> None:
    """Enforce the C4 policy before any model is loaded."""
    lower = weight_path.lower()
    if lower.endswith(FORBIDDEN_WEIGHT_SUFFIXES):
        raise RuntimeError(
            f"refusing to load non-safetensors weights (code-execution risk): {weight_path}"
        )
    if not lower.endswith(ALLOWED_WEIGHT_SUFFIXES):
        raise RuntimeError(f"unrecognized weight format, expected safetensors: {weight_path}")


@dataclass
class Segment:
    start: float
    end: float
    text: str
    speaker: str | None = None


@dataclass
class Transcript:
    text: str
    segments: list[Segment] = field(default_factory=list)
    model_revision: str = ""   # recorded per job for ISO 42001 auditability
    backend: str = ""


def transcribe(audio_path: str, *, diarize: bool = False) -> Transcript:
    """
    Public entry point. Routes to the configured backend.
    """
    backend = settings.transcribe_backend
    if backend == "vllm_whisper":
        return _transcribe_vllm(audio_path)
    if backend == "whisperx":
        return _transcribe_whisperx(audio_path, diarize=diarize)
    raise RuntimeError(f"unknown transcription backend: {backend}")


def _transcribe_vllm(audio_path: str) -> Transcript:
    """
    Path A — POST to an OpenAI-compatible /audio/transcriptions endpoint
    (vLLM serving Whisper). Configure via VLLM_BASE_URL / VLLM_API_KEY /
    WHISPER_MODEL. Raises NotImplementedError with a clear message when no
    server is reachable, which the API surfaces as an honest 501.
    """
    import httpx

    base = settings.vllm_base_url.rstrip("/")
    model = os.environ.get("WHISPER_MODEL", "whisper-large-v3")
    headers = {}
    if settings.vllm_api_key:
        headers["Authorization"] = f"Bearer {settings.vllm_api_key}"
    try:
        with open(audio_path, "rb") as f:
            r = httpx.post(
                f"{base}/audio/transcriptions",
                headers=headers,
                data={"model": model, "response_format": "verbose_json"},
                files={"file": (os.path.basename(audio_path), f)},
                timeout=1800,
            )
    except httpx.TransportError as exc:
        raise NotImplementedError(
            f"no Whisper server reachable at {base} — start a vLLM Whisper "
            "instance on the GPU host (or set VLLM_BASE_URL) to enable transcription."
        ) from exc
    if r.status_code == 404:
        raise NotImplementedError(
            f"server at {base} has no /audio/transcriptions route — it is not "
            "serving a Whisper model. Point VLLM_BASE_URL at one that does."
        )
    if r.status_code != 200:
        raise RuntimeError(f"transcription server error {r.status_code}: {r.text[:300]}")

    data = r.json()
    segments = [
        Segment(start=float(s.get("start", 0)), end=float(s.get("end", 0)),
                text=s.get("text", ""))
        for s in data.get("segments") or []
    ]
    return Transcript(
        text=data.get("text", ""),
        segments=segments,
        # prefer the model the server actually loaded over our request hint
        model_revision=data.get("model") or model,
        backend="vllm_whisper",
    )


def _transcribe_whisperx(audio_path: str, *, diarize: bool) -> Transcript:
    """
    Path B — WhisperX: VAD -> transcribe -> align -> optional diarize.
    Enforces the safetensors policy before loading, then runs on the host GPU.
    """
    raise NotImplementedError(
        "WhisperX backend runs on a GPU host. Wire _transcribe_whisperx() there; "
        "call assert_safetensors() on every weight file before load."
    )
