"""
batch_cli.py — convert a folder of ebooks/audiobooks to Markdown from the shell.

    python -m app.batch_cli INPUT_DIR [-o OUTPUT_DIR] [options]

Runs entirely on local files — nothing is downloaded and no DRM is touched.
Ebooks convert with no GPU; audiobooks need a Whisper server (VLLM_BASE_URL),
and when none is reachable those files are reported as 'needs_backend' while
every ebook in the folder still converts.
"""
from __future__ import annotations

import argparse
import sys

from .workers.batch import Outcome, convert_folder

_ICON = {
    Outcome.CONVERTED: "✓",
    Outcome.FAILED: "✗",
    Outcome.SKIPPED: "–",
    Outcome.NEEDS_BACKEND: "⏳",
}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="markdownify-batch", description=__doc__)
    p.add_argument("input", help="file or directory to convert")
    p.add_argument("-o", "--out", default="./markdown-out", help="output directory (default: ./markdown-out)")
    p.add_argument("--no-split", action="store_true", help="do not split ebooks by chapter")
    p.add_argument("--no-frontmatter", action="store_true", help="omit YAML frontmatter")
    p.add_argument("--diarize", action="store_true", help="speaker diarization for audio")
    p.add_argument("--no-timestamps", action="store_true", help="drop timestamps from audio")
    p.add_argument("--dry-run", action="store_true", help="classify only; write nothing")
    args = p.parse_args(argv)

    def progress(done: int, total: int, item):
        print(f"[{done}/{total}] {_ICON[item.outcome]} {item.src}"
              + (f"  — {item.detail}" if item.detail else ""))

    try:
        result = convert_folder(
            args.input, args.out,
            split_by_chapter=not args.no_split,
            add_frontmatter=not args.no_frontmatter,
            diarize=args.diarize,
            keep_timestamps=not args.no_timestamps,
            write=not args.dry_run,
            on_progress=progress,
        )
    except FileNotFoundError:
        print(f"error: no such path: {args.input}", file=sys.stderr)
        return 2

    print("\n" + "  ".join(f"{k}: {v}" for k, v in sorted(result.summary().items())))
    if not args.dry_run and result.converted:
        print(f"→ wrote {result.converted} file(s) under {args.out}")
    if result.summary().get(Outcome.NEEDS_BACKEND.value):
        print("note: audio files need a Whisper server — set VLLM_BASE_URL and re-run.")
    return 1 if result.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
