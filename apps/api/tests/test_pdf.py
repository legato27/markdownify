"""
Regression tests for the PDF path.

Bug this guards against: the ebook worker used to shell PDFs to pandoc, which
cannot READ pdf ("Unknown input format pdf") — so every PDF failed. PDFs now go
through poppler's pdftotext.

  - _reflow_pdf_text: pure text logic (de-hyphenation, paragraph reflow), no I/O.
  - _pdf_to_md / convert_ebook: real extraction via a hand-built minimal PDF,
    plus the scanned/image-only rejection path.
"""
import shutil
import struct  # noqa: F401 (kept for clarity on byte building)

import pytest

from app.workers.ebook import EbookError, _reflow_pdf_text, convert_ebook

pytestmark = pytest.mark.skipif(
    not shutil.which("pdftotext"), reason="pdftotext (poppler) not installed"
)


def test_reflow_dehyphenates_and_paragraphs():
    raw = "the same fact is described five diff-\nerent ways\nacross systems\n\nsecond paragraph here"
    out = _reflow_pdf_text(raw)
    assert "different ways" in out          # hyphen at line break joined
    assert out.count("\n\n") == 1           # one paragraph break preserved
    assert "across systems" in out and "five different ways across systems" in out


def _minimal_text_pdf(text: str) -> bytes:
    """A valid single-page PDF that renders `text`, with a correct xref table."""
    objs = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]"
        b"/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        None,  # filled below (content stream)
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    stream = b"BT /F1 18 Tf 72 700 Td (" + text.encode("latin-1") + b") Tj ET"
    objs[3] = b"<</Length %d>>\nstream\n%s\nendstream" % (len(stream), stream)

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref_pos = len(out)
    out += b"xref\n0 %d\n" % (len(objs) + 1)
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer<</Root 1 0 R/Size %d>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref_pos)
    return bytes(out)


def test_convert_real_pdf(tmp_path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(_minimal_text_pdf("Canonical Model Wins"))
    res = convert_ebook(str(pdf), source_label="doc.pdf")
    assert "Canonical Model Wins" in res.markdown
    assert "format: pdf" in res.markdown       # frontmatter present


def test_scanned_pdf_rejected(tmp_path):
    # valid PDF structure but no text-showing content -> no extractable text
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(_minimal_text_pdf(" "))
    with pytest.raises(EbookError, match="scanned|image-only|extractable"):
        convert_ebook(str(pdf))
