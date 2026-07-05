"""
workers/video.py — Phase 3. Caption-first, SSRF-guarded.

Flow:
  1. assert_safe_url()  <-- C1: reject non-allowlisted / private-resolving URLs
  2. probe for manual subtitles -> auto subtitles (yt-dlp, no GPU needed)
  3. only if none: extract audio -> shared transcription backend (Phase 2)
  4. VTT -> markdown (rolling-caption dedupe, paragraph reflow, [mm:ss] anchors)

The app-layer SSRF guard here is the SECOND layer. The first is the network
namespace the worker runs in (see infra/), which can reach the public internet
only — never the LAN or loopback. Both must be present.

yt-dlp is invoked as a binary with argument lists (never a shell string), and
only ever receives a URL that already passed assert_safe_url().
"""
from __future__ import annotations

import datetime as _dt
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

from ..config import settings
from ..security import UnsafeURLError, assert_safe_url
from .audio_transcription import transcribe

YTDLP = shutil.which("yt-dlp") or os.path.expanduser("~/.local/bin/yt-dlp")

# caption languages, best first: manual English, then any-English variants
SUB_LANGS = "en,en-US,en-GB,en-orig,en.*"


@dataclass
class VideoResult:
    markdown: str
    used_captions: bool
    source_url: str


@dataclass
class Captions:
    vtt: str                 # raw WebVTT text
    kind: str                # "manual" | "auto"
    title: str = ""
    duration: float = 0.0    # seconds
    video_id: str = ""


class VideoError(Exception):
    pass


def convert_video(url: str) -> VideoResult:
    # --- C1: never hand an unvalidated URL to yt-dlp ---
    try:
        safe_url = assert_safe_url(url)
    except UnsafeURLError as exc:
        raise VideoError(f"rejected unsafe URL: {exc}") from exc

    captions = _fetch_captions(safe_url)
    if captions is not None:
        md = _captions_to_markdown(captions, safe_url)
        return VideoResult(markdown=md, used_captions=True, source_url=safe_url)

    # Fallback: transcribe. Requires a Whisper backend (vLLM/WhisperX).
    meta = _probe(safe_url)
    duration_min = (meta.get("duration") or 0) / 60
    if duration_min > settings.max_video_minutes:  # M3
        raise VideoError(
            f"video is {duration_min:.0f} min; cap is {settings.max_video_minutes} min"
        )
    audio_path = _extract_audio(safe_url)
    try:
        transcript = transcribe(audio_path, diarize=False)
    finally:
        shutil.rmtree(os.path.dirname(audio_path), ignore_errors=True)
    md = _transcript_to_markdown(transcript, safe_url, meta)
    return VideoResult(markdown=md, used_captions=False, source_url=safe_url)


# --------------------------------------------------------------------------
# yt-dlp plumbing — binary invocations with argv lists, never shell strings
# --------------------------------------------------------------------------

def _run_ytdlp(args: list[str], *, timeout: int) -> subprocess.CompletedProcess:
    if not YTDLP or not os.path.exists(YTDLP):
        raise VideoError("yt-dlp not installed on this host")
    return subprocess.run(
        [YTDLP, "--no-warnings", "--no-playlist", *args],
        capture_output=True, text=True, timeout=timeout,
    )


def _probe(url: str) -> dict:
    """Metadata only — no media download."""
    out = _run_ytdlp(["--skip-download", "-J", url], timeout=120)
    if out.returncode != 0:
        raise VideoError(f"yt-dlp probe failed: {out.stderr.strip()[:300]}")
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError as exc:
        raise VideoError("yt-dlp returned unparseable metadata") from exc


def _fetch_captions(url: str) -> Captions | None:
    """
    Return caption text (manual preferred, else auto) or None.
    """
    meta = _probe(url)
    has_manual = any(k.startswith("en") for k in (meta.get("subtitles") or {}))
    has_auto = any(k.startswith("en") for k in (meta.get("automatic_captions") or {}))
    if not has_manual and not has_auto:
        return None

    kind = "manual" if has_manual else "auto"
    sub_flag = "--write-subs" if has_manual else "--write-auto-subs"
    tmp = tempfile.mkdtemp(prefix="mdfy-cap-")
    try:
        out = _run_ytdlp(
            ["--skip-download", sub_flag, "--sub-langs", SUB_LANGS,
             "--sub-format", "vtt", "--convert-subs", "vtt",
             "-o", os.path.join(tmp, "cap"), url],
            timeout=300,
        )
        files = glob.glob(os.path.join(tmp, "cap*.vtt"))
        if not files:
            if out.returncode != 0:
                raise VideoError(f"caption download failed: {out.stderr.strip()[:300]}")
            return None
        with open(files[0], encoding="utf-8") as f:
            vtt = f.read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return Captions(
        vtt=vtt, kind=kind,
        title=meta.get("title") or "",
        duration=float(meta.get("duration") or 0),
        video_id=meta.get("id") or "",
    )


def _extract_audio(url: str) -> str:
    """Pull best audio into a temp dir; caller owns cleanup of the dir."""
    tmp = tempfile.mkdtemp(prefix="mdfy-aud-")
    out = _run_ytdlp(
        ["-x", "--audio-format", "m4a", "--audio-quality", "5",
         "-o", os.path.join(tmp, "audio.%(ext)s"), url],
        timeout=1800,
    )
    files = glob.glob(os.path.join(tmp, "audio.*"))
    if out.returncode != 0 or not files:
        shutil.rmtree(tmp, ignore_errors=True)
        raise VideoError(f"audio extraction failed: {out.stderr.strip()[:300]}")
    return files[0]


# --------------------------------------------------------------------------
# WebVTT -> Markdown
# --------------------------------------------------------------------------

_TS_LINE = re.compile(
    r"^(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}"
)
_INLINE_TAGS = re.compile(r"<[^>]+>")   # <c>, <00:00:01.319>, <b>, ...


def _ts_seconds(ts: str) -> float:
    parts = ts.replace(",", ".").split(":")
    parts = [float(p) for p in parts]
    while len(parts) < 3:
        parts.insert(0, 0.0)
    h, m, s = parts
    return h * 3600 + m * 60 + s


def _fmt_anchor(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"[{h:02d}:{m:02d}:{s:02d}]" if h else f"[{m:02d}:{s:02d}]"


def parse_vtt(vtt: str) -> list[tuple[float, str]]:
    """
    WebVTT -> [(start_seconds, text)] with rolling-caption dedupe.
    Auto-captions repeat each line across overlapping cues; we drop a line if
    it matches the tail of what we've already emitted.
    """
    cues: list[tuple[float, str]] = []
    start = None
    buf: list[str] = []
    tail = ""   # last emitted line, for dedupe

    def flush():
        nonlocal start, buf, tail
        if start is not None and buf:
            text = " ".join(buf).strip()
            if text:
                cues.append((start, text))
                tail = buf[-1]
        start, buf = None, []

    for raw in vtt.splitlines():
        line = raw.strip()
        if not line:
            flush()
            continue
        m = _TS_LINE.match(line)
        if m:
            flush()
            start = _ts_seconds(line.split("-->")[0].strip())
            continue
        if start is None:               # header / cue ids / NOTE blocks
            continue
        line = _INLINE_TAGS.sub("", line).replace("&nbsp;", " ").strip()
        if not line or line == tail or (buf and line == buf[-1]):
            continue
        if not buf and line == tail:
            continue
        buf.append(line)
    flush()
    return cues


def cues_to_paragraphs(
    cues: list[tuple[float, str]], *, gap: float = 2.5, max_chars: int = 700
) -> list[tuple[float, str]]:
    """Group cues into paragraphs on silence gaps or length."""
    paras: list[tuple[float, str]] = []
    cur_start, cur_text, last_end = None, "", 0.0
    for start, text in cues:
        if cur_start is None:
            cur_start, cur_text = start, text
        elif start - last_end > gap or len(cur_text) > max_chars:
            paras.append((cur_start, cur_text))
            cur_start, cur_text = start, text
        else:
            cur_text += " " + text
        # approximate cue end by its start; gap test uses inter-cue distance
        last_end = start
    if cur_start is not None and cur_text:
        paras.append((cur_start, cur_text))
    return paras


def _frontmatter(pairs: dict) -> str:
    lines = ["---"]
    lines += [f"{k}: {v}" for k, v in pairs.items() if v not in ("", None)]
    lines += ["---", ""]
    return "\n".join(lines)


def _fmt_duration(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _captions_to_markdown(cap: Captions, url: str) -> str:
    cues = parse_vtt(cap.vtt)
    if not cues:
        raise VideoError("caption track was empty after parsing")
    paras = cues_to_paragraphs(cues)
    front = _frontmatter({
        "title": cap.title,
        "source": url,
        "duration": _fmt_duration(cap.duration) if cap.duration else None,
        "transcribed_with": f"captions ({cap.kind})",
        "converted": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "tool": "markdownify/video",
    })
    body = "\n\n".join(f"{_fmt_anchor(t)} {text}" for t, text in paras)
    title_h = f"# {cap.title}\n\n" if cap.title else ""
    return front + "\n" + title_h + body + "\n"


def _transcript_to_markdown(transcript, url: str, meta: dict) -> str:
    front = _frontmatter({
        "title": meta.get("title") or None,
        "source": url,
        "duration": _fmt_duration(meta.get("duration") or 0),
        "transcribed_with": transcript.backend,
        "model_revision": transcript.model_revision,
        "converted": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "tool": "markdownify/video",
    })
    if transcript.segments:
        paras = cues_to_paragraphs([(s.start, s.text.strip()) for s in transcript.segments])
        body = "\n\n".join(f"{_fmt_anchor(t)} {text}" for t, text in paras)
    else:
        body = transcript.text.strip()
    title_h = f"# {meta.get('title')}\n\n" if meta.get("title") else ""
    return front + "\n" + title_h + body + "\n"
