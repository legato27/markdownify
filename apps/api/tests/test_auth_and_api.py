"""
Tests for C2 (auth enforcement) and the ebook API path.
Auth is tested two ways:
  1. With no CF config and AUTH_DISABLED=true -> dev principal (local only).
  2. Without AUTH_DISABLED -> missing assertion is rejected 401.
Run: python -m pytest -q
"""
import io
import os
import importlib

import pytest
from fastapi.testclient import TestClient


def _client(auth_disabled: bool):
    # configure env BEFORE importing the app modules
    os.environ.pop("CF_TEAM_DOMAIN", None)
    os.environ["AUTH_DISABLED"] = "true" if auth_disabled else "false"
    os.environ["FAMILY_ALLOWLIST"] = ""
    import app.config as config
    importlib.reload(config)
    import app.auth as auth
    importlib.reload(auth)
    import app.jobs as jobs
    importlib.reload(jobs)
    import app.main as main
    importlib.reload(main)
    return TestClient(main.app)


def test_health_is_open():
    c = _client(auth_disabled=True)
    assert c.get("/healthz").status_code == 200


def test_missing_assertion_rejected_when_auth_enabled():
    c = _client(auth_disabled=False)
    # no Cf-Access-Jwt-Assertion header -> 401
    r = c.get("/api/jobs")
    assert r.status_code == 401


def test_ebook_convert_end_to_end_dev():
    c = _client(auth_disabled=True)
    # build a tiny epub on the fly
    from ebooklib import epub
    book = epub.EpubBook()
    book.set_identifier("t"); book.set_title("T"); book.set_language("en")
    ch = epub.EpubHtml(title="C1", file_name="c1.xhtml")
    ch.content = "<h1>Alpha</h1><p>body text here</p>"
    book.add_item(ch); book.spine = ["nav", ch]
    book.add_item(epub.EpubNcx()); book.add_item(epub.EpubNav())
    epub.write_epub("/tmp/unit.epub", book)

    with open("/tmp/unit.epub", "rb") as f:
        r = c.post(
            "/api/convert/ebook",
            files={"file": ("unit.epub", f, "application/epub+zip")},
            data={"split_by_chapter": "true"},
        )
    assert r.status_code == 200
    job_id = r.json()["job_id"]

    md = c.get(f"/api/jobs/{job_id}/markdown")
    assert md.status_code == 200
    assert "Alpha" in md.text


def test_audio_convert_501_without_gpu_backend():
    # The audio route exists and is wired, but without a GPU the GPU
    # transcription backend raises NotImplementedError -> honest 501.
    c = _client(auth_disabled=True)
    r = c.post(
        "/api/convert/audio",
        files={"file": ("book.mp3", io.BytesIO(b"\xff\xfb\x90\x00 fake mp3"), "audio/mpeg")},
    )
    assert r.status_code == 501
    assert "Whisper" in r.json()["detail"] or "VLLM_BASE_URL" in r.json()["detail"]


def test_audio_convert_requires_auth():
    c = _client(auth_disabled=False)
    r = c.post(
        "/api/convert/audio",
        files={"file": ("book.mp3", io.BytesIO(b"x"), "audio/mpeg")},
    )
    assert r.status_code == 401


def test_job_isolation_h4():
    # A job created by the dev principal is not retrievable under a different owner.
    c = _client(auth_disabled=True)
    import app.jobs as jobs
    j = jobs.store.create("owner-A", "ebook", "x.epub")
    assert jobs.store.get(j.id, "owner-A") is not None
    assert jobs.store.get(j.id, "owner-B") is None   # H4: no cross-user access
