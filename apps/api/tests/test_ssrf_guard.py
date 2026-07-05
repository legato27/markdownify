"""Tests for the C1 SSRF guard. Run with: python -m pytest -q"""
import pytest

from app.security import assert_safe_url, UnsafeURLError, strip_raw_html_markers


@pytest.mark.parametrize("url", [
    "http://localhost:8000/api/jobs",
    "http://127.0.0.1/",
    "http://169.254.169.254/latest/meta-data/",   # cloud metadata
    "http://192.168.1.10/",
    "http://10.0.0.5:8080/",
    "http://[::1]/",
    "file:///etc/passwd",
    "ftp://youtube.com/x",
    "http://internal-nas.local/",
])
def test_rejects_unsafe(url):
    with pytest.raises(UnsafeURLError):
        assert_safe_url(url)


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=abc123",
    "https://youtu.be/abc123",
    "https://music.youtube.com/watch?v=abc",   # subdomain of allowed apex
])
def test_allows_youtube(url):
    # Resolution must succeed and be public; these are real public hosts.
    assert assert_safe_url(url) == url


def test_non_allowlisted_public_host_rejected():
    with pytest.raises(UnsafeURLError):
        assert_safe_url("https://example.com/video")


def test_markdown_scrub():
    dirty = 'Hello <script>alert(1)</script> [x](javascript:alert(1))'
    clean = strip_raw_html_markers(dirty)
    assert "<script" not in clean.lower()
    assert "javascript:" not in clean.lower()
