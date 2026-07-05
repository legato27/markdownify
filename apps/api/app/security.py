"""
security.py — network + content safety controls.

Implements the two content-facing Critical findings from the security review:

  C1  SSRF guard for the video worker: reject any URL that is not on the
      domain allowlist, and re-check the *resolved* IP against private /
      loopback / link-local ranges to defeat DNS-rebinding.

  H3  Markdown output sanitization helper (raw-HTML stripping) so pipeline
      output can be rendered safely in the UI.

These are defense-in-depth *inside* the app. They do NOT replace the
network-namespace egress firewall on the video worker (see infra/), which is
the real enforcement boundary — this is the second layer.
"""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# C1 — SSRF guard
# ---------------------------------------------------------------------------

# Only these hosts (and their subdomains) may be fetched by the video worker.
# Family use = YouTube. Add more explicitly; never widen to "*".
DEFAULT_ALLOWED_HOSTS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtu.be",
        "youtube-nocookie.com",
    }
)

ALLOWED_SCHEMES = frozenset({"http", "https"})


class UnsafeURLError(ValueError):
    """Raised when a URL fails an SSRF safety check."""


def _host_allowed(host: str, allowed: frozenset[str]) -> bool:
    host = host.lower().strip(".")
    if host in allowed:
        return True
    # allow subdomains of an allowed apex (e.g. music.youtube.com)
    return any(host.endswith("." + apex) for apex in allowed)


def _ip_is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def assert_safe_url(url: str, allowed_hosts: frozenset[str] | None = None) -> str:
    """
    Validate a user-supplied media URL before handing it to yt-dlp.

    Raises UnsafeURLError on: bad scheme, non-allowlisted host, or a host that
    resolves to any private/loopback/link-local address (DNS-rebinding).
    Returns the URL unchanged if safe.
    """
    allowed = allowed_hosts or DEFAULT_ALLOWED_HOSTS
    parsed = urlparse(url)

    if parsed.scheme not in ALLOWED_SCHEMES:
        raise UnsafeURLError(f"scheme not allowed: {parsed.scheme!r}")

    host = parsed.hostname
    if not host:
        raise UnsafeURLError("no host in URL")

    if not _host_allowed(host, allowed):
        raise UnsafeURLError(f"host not on allowlist: {host!r}")

    # Resolve and check EVERY returned address. A host on the allowlist that
    # resolves to a private IP (DNS rebinding) is still rejected.
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"cannot resolve host: {host!r}") from exc

    for *_, sockaddr in infos:
        ip = sockaddr[0]
        if not _ip_is_public(ip):
            raise UnsafeURLError(f"host resolves to non-public address: {ip}")

    return url


# ---------------------------------------------------------------------------
# H3 — Markdown render safety
# ---------------------------------------------------------------------------

_DANGEROUS_MD_PATTERNS = (
    "<script",
    "javascript:",
    "data:text/html",
    "<iframe",
    "<object",
    "<embed",
    "onerror=",
    "onload=",
)


def strip_raw_html_markers(md: str) -> str:
    """
    Conservative server-side scrub of the most dangerous inline HTML markers in
    generated Markdown. The UI must ALSO sanitize on render (DOMPurify) and set
    a strict CSP — this is belt-and-braces, not the only control.
    """
    cleaned = md
    for pat in _DANGEROUS_MD_PATTERNS:
        # case-insensitive removal
        idx = cleaned.lower().find(pat)
        while idx != -1:
            cleaned = cleaned[:idx] + cleaned[idx + len(pat):]
            idx = cleaned.lower().find(pat)
    return cleaned
