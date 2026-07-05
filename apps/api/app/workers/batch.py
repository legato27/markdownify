"""
workers/batch.py — convert a whole folder of ebooks/audiobooks to Markdown.

Reuses the single-file workers (convert_ebook / convert_audio); this module only
adds discovery, routing by extension, and per-file error isolation so one bad
file never kills the run. No network, no Amazon, no DRM — it operates purely on
files already present on disk (obtained through whatever legitimate means).

Design notes:
  - audio routing depends on the transcription backend being reachable; when it
    isn't, that file is recorded as skipped-needs-backend, not a hard failure,
    so a mixed folder still converts every ebook.
  - output paths are derived from the *relative* path under the input root and
    re-rooted under out_dir, so nested folders are preserved and nothing can be
    written outside out_dir.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum

from .audio import AudioError, convert_audio
from .ebook import EbookError, convert_ebook

EBOOK_EXTS = frozenset({".epub", ".mobi", ".azw3", ".azw", ".pdf", ".docx", ".html", ".htm", ".fb2"})
AUDIO_EXTS = frozenset({".m4b", ".mp3", ".m4a", ".flac", ".wav", ".ogg", ".aac", ".opus"})


class Outcome(str, Enum):
    CONVERTED = "converted"
    FAILED = "failed"
    SKIPPED = "skipped"                 # unsupported extension
    NEEDS_BACKEND = "needs_backend"     # audio, but no transcription server up


@dataclass
class ItemResult:
    src: str                 # path relative to the input root
    kind: str                # ebook | audio | unknown
    outcome: Outcome
    out_path: str | None = None
    detail: str = ""


@dataclass
class BatchResult:
    items: list[ItemResult] = field(default_factory=list)

    @property
    def converted(self) -> int:
        return sum(1 for i in self.items if i.outcome is Outcome.CONVERTED)

    @property
    def failed(self) -> int:
        return sum(1 for i in self.items if i.outcome is Outcome.FAILED)

    def summary(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for i in self.items:
            out[i.outcome.value] = out.get(i.outcome.value, 0) + 1
        return out


def classify(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in EBOOK_EXTS:
        return "ebook"
    if ext in AUDIO_EXTS:
        return "audio"
    return "unknown"


def discover(root: str) -> list[str]:
    """Absolute paths of candidate files under root, sorted, hidden files skipped."""
    if os.path.isfile(root):
        return [root]
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in filenames:
            if name.startswith("."):
                continue
            found.append(os.path.join(dirpath, name))
    return sorted(found)


def _out_path(src_abs: str, root: str, out_dir: str) -> str:
    rel = os.path.relpath(src_abs, root if os.path.isdir(root) else os.path.dirname(root))
    return os.path.join(out_dir, os.path.splitext(rel)[0] + ".md")


def convert_folder(
    root: str,
    out_dir: str,
    *,
    split_by_chapter: bool = True,
    add_frontmatter: bool = True,
    diarize: bool = False,
    keep_timestamps: bool = True,
    write: bool = True,
    on_progress=None,
) -> BatchResult:
    """
    Convert every supported file under `root`, writing `.md` files under `out_dir`
    (mirroring the input's directory structure). Returns a per-file report.
    """
    root = os.path.abspath(root)
    out_dir = os.path.abspath(out_dir)
    if not os.path.exists(root):
        raise FileNotFoundError(root)

    result = BatchResult()
    files = discover(root)
    for idx, src in enumerate(files):
        rel = os.path.relpath(src, root if os.path.isdir(root) else os.path.dirname(root))
        kind = classify(src)
        item = ItemResult(src=rel, kind=kind, outcome=Outcome.SKIPPED)

        if kind == "unknown":
            item.detail = "unsupported extension"
        else:
            dst = _out_path(src, root, out_dir)
            try:
                if kind == "ebook":
                    res = convert_ebook(
                        src, split_by_chapter=split_by_chapter,
                        add_frontmatter=add_frontmatter, source_label=os.path.basename(src),
                    )
                    md = res.markdown
                else:  # audio
                    res = convert_audio(
                        src, diarize=diarize, keep_timestamps=keep_timestamps,
                        source_label=os.path.basename(src),
                    )
                    md = res.markdown
                if write:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    with open(dst, "w", encoding="utf-8") as f:
                        f.write(md)
                item.outcome = Outcome.CONVERTED
                item.out_path = dst
            except NotImplementedError as exc:
                # audio with no transcription server reachable — recoverable
                item.outcome = Outcome.NEEDS_BACKEND
                item.detail = str(exc).split(".")[0]
            except (EbookError, AudioError) as exc:
                item.outcome = Outcome.FAILED
                item.detail = str(exc)[:200]
            except Exception as exc:  # never let one file abort the batch
                item.outcome = Outcome.FAILED
                item.detail = f"{type(exc).__name__}: {exc}"[:200]

        result.items.append(item)
        if on_progress:
            on_progress(idx + 1, len(files), item)
    return result
