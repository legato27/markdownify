"""
workers/ebook.py — Phase 1, fully working, no GPU required.

Converts EPUB / MOBI / PDF / DOCX / HTML to structured Markdown with YAML
frontmatter and optional per-chapter splitting.

Security controls embedded:
  M6  archive safety — EPUB is a ZIP; we cap entry count / uncompressed size
      and refuse path-traversal ("zip slip") entries before extraction.
  C3  this worker is designed to run in a no-egress sandbox (see infra/); it
      never makes network calls itself.
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field

from ..security import strip_raw_html_markers

# --- archive safety limits (M6) ---
MAX_ZIP_ENTRIES = 5000
MAX_UNCOMPRESSED_BYTES = 500 * 1024 * 1024  # 500 MB


@dataclass
class EbookResult:
    markdown: str                       # merged single-file markdown
    chapters: list[tuple[str, str]] = field(default_factory=list)  # (title, md) per chapter
    frontmatter: dict = field(default_factory=dict)


class EbookError(Exception):
    pass


def _assert_safe_zip(path: str) -> None:
    """Reject zip-slip and decompression-bomb EPUBs before any extraction."""
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise EbookError("archive has too many entries")
        total = 0
        for info in infos:
            name = info.filename
            # zip slip: no absolute paths, no traversal
            if name.startswith("/") or ".." in name.replace("\\", "/").split("/"):
                raise EbookError(f"unsafe path in archive: {name!r}")
            total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise EbookError("archive uncompressed size exceeds limit")


def _yaml_frontmatter(meta: dict) -> str:
    lines = ["---"]
    for k, v in meta.items():
        if isinstance(v, list):
            v = "[" + ", ".join(str(x) for x in v) + "]"
        lines.append(f"{k}: {v}")
    lines.append("---\n")
    return "\n".join(lines)


def _detect_format(path: str) -> str:
    with open(path, "rb") as f:
        head = f.read(8)
    if head[:2] == b"PK":                 # zip-based
        return "epub"
    if head[:4] == b"%PDF":
        return "pdf"
    if head[:4] == b"\xd0\xcf\x11\xe0" or head[:2] == b"PK":
        return "docx"
    # fall back to extension
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    return ext or "unknown"


def _pandoc_to_md(src: str, from_fmt: str | None = None) -> str:
    cmd = ["pandoc", src, "-t", "gfm", "--wrap=none"]
    if from_fmt:
        cmd += ["-f", from_fmt]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if out.returncode != 0:
        raise EbookError(f"pandoc failed: {out.stderr.strip()[:400]}")
    return out.stdout


# Poppler's pdftotext reads PDFs (pandoc cannot — it only *writes* PDF).
_DEHYPHEN_RE = re.compile(r"(\w)-\n(\w)")


def _pdf_to_md(src: str) -> str:
    """
    Extract text from a digital PDF via `pdftotext` and reflow to paragraphs.
    Image-only (scanned) PDFs have no text layer and yield ~nothing — we detect
    that and raise a clear error pointing at the OCR/Docling upgrade path.
    """
    if not shutil.which("pdftotext"):
        raise EbookError("pdftotext (poppler-utils) is required to read PDFs")
    out = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", "-nopgbrk", src, "-"],
        capture_output=True, text=True, timeout=300,
    )
    if out.returncode != 0:
        raise EbookError(f"pdftotext failed: {out.stderr.strip()[:400]}")

    text = out.stdout
    if len(text.strip()) < 16:
        raise EbookError(
            "no extractable text — this looks like a scanned/image-only PDF. "
            "OCR (Docling/tesseract) is the upgrade path; it is not wired here yet."
        )
    return _reflow_pdf_text(text)


def _reflow_pdf_text(text: str) -> str:
    """Join hyphenated line breaks and reflow hard-wrapped lines to paragraphs."""
    text = _DEHYPHEN_RE.sub(r"\1\2", text)
    paragraphs = []
    for block in re.split(r"\n\s*\n", text):
        joined = " ".join(line.strip() for line in block.splitlines() if line.strip())
        if joined:
            paragraphs.append(joined)
    return "\n\n".join(paragraphs) + "\n"


_HEADING_RE = re.compile(r"^(#{1,2})\s+(.*)$", re.MULTILINE)


def _split_chapters(md: str) -> list[tuple[str, str]]:
    """Split merged markdown into (title, body) on top-level headings."""
    matches = list(_HEADING_RE.finditer(md))
    if not matches:
        return [("Document", md)]
    chapters = []
    for i, m in enumerate(matches):
        title = m.group(2).strip()
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(md)
        chapters.append((title, md[start:end].strip()))
    return chapters


def convert_ebook(
    path: str,
    *,
    split_by_chapter: bool = True,
    add_frontmatter: bool = True,
    source_label: str = "upload",
) -> EbookResult:
    """
    Convert an ebook file to Markdown. Runs entirely offline.
    """
    fmt = _detect_format(path)

    if fmt == "epub":
        _assert_safe_zip(path)
        md = _pandoc_to_md(path, from_fmt="epub")
    elif fmt == "pdf":
        # pandoc cannot READ pdf; use poppler's pdftotext. Docling/OCR is the
        # upgrade path for scanned/image-only PDFs.
        md = _pdf_to_md(path)
    else:
        md = _pandoc_to_md(path)

    md = strip_raw_html_markers(md)

    meta: dict = {}
    if add_frontmatter:
        meta = {
            "source": source_label,
            "converted": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
            "format": fmt,
            "tool": "markdownify/ebook",
        }

    chapters = _split_chapters(md) if split_by_chapter else [("Document", md)]

    front = _yaml_frontmatter(meta) if add_frontmatter else ""
    merged = front + md
    return EbookResult(markdown=merged, chapters=chapters, frontmatter=meta)
