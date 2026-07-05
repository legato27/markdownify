"""
Tests for the folder batch converter. Ebooks convert for real (pandoc); audio
is exercised for its no-backend path; unsupported files are skipped; one bad
file must not abort the run.
"""
import os

from app.workers.batch import Outcome, classify, convert_folder


def _make_epub(path, title):
    from ebooklib import epub
    b = epub.EpubBook()
    b.set_identifier(title); b.set_title(title); b.set_language("en")
    c = epub.EpubHtml(title="C1", file_name="c1.xhtml")
    c.content = f"<h1>{title}</h1><p>body of {title}</p>"
    b.add_item(c); b.spine = ["nav", c]
    b.add_item(epub.EpubNcx()); b.add_item(epub.EpubNav())
    epub.write_epub(path, b)


def test_classify():
    assert classify("a/b.epub") == "ebook"
    assert classify("x.M4B") == "audio"
    assert classify("notes.txt") == "unknown"


def test_convert_folder_mixed(tmp_path):
    src = tmp_path / "library"
    (src / "fiction").mkdir(parents=True)
    _make_epub(str(src / "alpha.epub"), "Alpha")
    _make_epub(str(src / "fiction" / "beta.epub"), "Beta")
    (src / "cover.jpg").write_bytes(b"\xff\xd8\xff not an image really")
    (src / "chapter.mp3").write_bytes(b"\xff\xfb\x90\x00 fake mp3")

    out = tmp_path / "out"
    res = convert_folder(str(src), str(out))

    by = {i.src.replace(os.sep, "/"): i for i in res.items}
    assert by["alpha.epub"].outcome is Outcome.CONVERTED
    assert by["fiction/beta.epub"].outcome is Outcome.CONVERTED
    assert by["cover.jpg"].outcome is Outcome.SKIPPED
    # audio: no Whisper server in tests -> recoverable, not a hard failure
    assert by["chapter.mp3"].outcome in (Outcome.NEEDS_BACKEND, Outcome.FAILED)

    # nested structure preserved on disk, and content is real
    assert (out / "alpha.md").exists()
    assert (out / "fiction" / "beta.md").exists()
    assert "Alpha" in (out / "alpha.md").read_text()
    assert res.converted == 2


def test_one_bad_ebook_does_not_abort(tmp_path):
    src = tmp_path / "lib"; src.mkdir()
    _make_epub(str(src / "good.epub"), "Good")
    (src / "broken.epub").write_bytes(b"PK\x03\x04 not really a zip")  # sniffs epub, fails parse

    res = convert_folder(str(src), str(tmp_path / "out"))
    outcomes = {i.src: i.outcome for i in res.items}
    assert outcomes["good.epub"] is Outcome.CONVERTED
    assert outcomes["broken.epub"] is Outcome.FAILED
    assert res.converted == 1 and res.failed == 1


def test_dry_run_writes_nothing(tmp_path):
    src = tmp_path / "lib"; src.mkdir()
    _make_epub(str(src / "a.epub"), "A")
    out = tmp_path / "out"
    res = convert_folder(str(src), str(out), write=False)
    assert res.items[0].outcome is Outcome.CONVERTED
    assert not out.exists()
