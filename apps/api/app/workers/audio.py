"""
workers/audio.py — Phase 2. Audiobook -> Markdown.

Thin orchestration over the shared transcription backend (audio_transcription).
On a CPU-only box the GPU backends raise NotImplementedError with a clear
"needs a transcription server" message; the route surfaces that as a 501 so the UI can say so
honestly. The interface here is stable — filling in the GPU backends is the
only remaining work.

Runs in the same no-egress worker sandbox as the ebook worker (C3): the file
is already on disk when we get it; nothing here touches the network.
"""
from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass

from .audio_transcription import Transcript, transcribe


@dataclass
class AudioResult:
    markdown: str
    source_label: str
    backend: str


class AudioError(Exception):
    pass


def _fmt_ts(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"[{h:02d}:{m:02d}:{s:02d}]" if h else f"[{m:02d}:{s:02d}]"


def _transcript_to_markdown(
    t: Transcript, *, source_label: str, keep_timestamps: bool, diarized: bool
) -> str:
    front = "\n".join(
        [
            "---",
            f"source: {source_label}",
            f"converted: {_dt.datetime.now(_dt.timezone.utc).isoformat(timespec='seconds')}",
            f"transcribed_with: {t.backend}",
            f"model_revision: {t.model_revision}",
            "tool: markdownify/audio",
            "---",
            "",
        ]
    )
    if not t.segments:
        return front + "\n" + t.text.strip() + "\n"

    lines: list[str] = []
    last_speaker = None
    for seg in t.segments:
        prefix = ""
        if keep_timestamps:
            prefix += _fmt_ts(seg.start) + " "
        if diarized and seg.speaker and seg.speaker != last_speaker:
            prefix += f"**{seg.speaker}:** "
            last_speaker = seg.speaker
        lines.append(prefix + seg.text.strip())
    return front + "\n" + "\n\n".join(lines) + "\n"


def convert_audio(
    path: str,
    *,
    diarize: bool = False,
    keep_timestamps: bool = True,
    source_label: str = "upload",
) -> AudioResult:
    """
    Transcribe an audiobook file to Markdown with YAML frontmatter.
    Raises NotImplementedError until a Whisper server is configured.
    """
    transcript = transcribe(path, diarize=diarize)
    md = _transcript_to_markdown(
        transcript,
        source_label=source_label,
        keep_timestamps=keep_timestamps,
        diarized=diarize,
    )
    return AudioResult(markdown=md, source_label=source_label, backend=transcript.backend)
