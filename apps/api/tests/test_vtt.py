"""
Offline tests for the WebVTT -> Markdown pipeline (no network, no yt-dlp).
Covers rolling-caption dedupe (the auto-caption failure mode) and paragraph
grouping with timestamp anchors.
"""
from app.workers.video import Captions, _captions_to_markdown, cues_to_paragraphs, parse_vtt

ROLLING_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.000 --> 00:00:02.500
so the first thing to understand

00:00:02.500 --> 00:00:05.000
so the first thing to understand
is where the data actually lives

00:00:05.000 --> 00:00:07.500
is where the data actually lives
most teams describe it five ways

00:00:12.000 --> 00:00:14.000
<c>after a long pause</c> a new <00:00:13.000>paragraph starts
"""


def test_parse_vtt_dedupes_rolling_lines():
    cues = parse_vtt(ROLLING_VTT)
    text = " ".join(t for _, t in cues)
    assert text.count("so the first thing to understand") == 1
    assert text.count("is where the data actually lives") == 1
    assert "most teams describe it five ways" in text


def test_parse_vtt_strips_inline_tags():
    cues = parse_vtt(ROLLING_VTT)
    assert not any("<" in t for _, t in cues)


def test_paragraph_break_on_gap():
    cues = parse_vtt(ROLLING_VTT)
    paras = cues_to_paragraphs(cues, gap=2.5)
    assert len(paras) == 2                      # 12.0 - 5.0 > 2.5 -> break
    assert paras[1][0] == 12.0


def test_captions_to_markdown_shape():
    cap = Captions(vtt=ROLLING_VTT, kind="auto", title="Test Video", duration=754)
    md = _captions_to_markdown(cap, "https://youtu.be/x")
    assert md.startswith("---\n")
    assert "title: Test Video" in md
    assert "transcribed_with: captions (auto)" in md
    assert "duration: 00:12:34" in md
    assert "# Test Video" in md
    assert "[00:00]" in md and "[00:12]" in md   # paragraph anchors
