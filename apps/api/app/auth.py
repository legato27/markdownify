"""
auth.py — the C2 fix: verify the Cloudflare Access assertion at the ORIGIN.

Cloudflare Access authenticates at the edge, but the edge is only a real
boundary if the origin refuses any request that does not carry a valid,
signed Access JWT. Otherwise a direct-to-origin request (or a leaked tunnel
token) bypasses auth entirely.

This module:
  • fetches and caches Cloudflare's public signing keys (JWKS) for your team
  • verifies the JWT signature, expiry, issuer, and — critically — the `aud`
    (Application Audience) tag, so a token minted for a different app is rejected
  • extracts the authenticated family member's email and checks it against the
    family allowlist

Family sizing: auth is a small allowlist of Google identities configured in
Cloudflare Access. No passwords are stored by this app.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import jwt  # PyJWT
from jwt import PyJWKClient

from .config import settings


class AuthError(Exception):
    """Raised when a request is not a valid, allowlisted Access request."""


@dataclass(frozen=True)
class Principal:
    """An authenticated family member."""
    email: str
    subject: str  # stable per-user id from Cloudflare; used to scope jobs (H4)


# JWKS client is cached; PyJWKClient handles key caching + rotation.
_jwk_client: PyJWKClient | None = None
_jwk_client_created: float = 0.0
_JWK_TTL = 3600  # refresh the client hourly


def _get_jwk_client() -> PyJWKClient:
    global _jwk_client, _jwk_client_created
    now = time.time()
    if _jwk_client is None or (now - _jwk_client_created) > _JWK_TTL:
        certs_url = f"https://{settings.cf_team_domain}/cdn-cgi/access/certs"
        _jwk_client = PyJWKClient(certs_url)
        _jwk_client_created = now
    return _jwk_client


def verify_access_token(token: str) -> Principal:
    """
    Verify a Cloudflare Access JWT and return the Principal.

    Raises AuthError on any failure: bad signature, wrong audience, expired,
    or an email not on the family allowlist.
    """
    if not token:
        raise AuthError("missing Access assertion")

    try:
        signing_key = _get_jwk_client().get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256", "ES256"],
            audience=settings.cf_access_aud,          # <-- the critical check
            issuer=f"https://{settings.cf_team_domain}",
            options={"require": ["exp", "iat", "aud"]},
        )
    except jwt.InvalidAudienceError as exc:
        raise AuthError("token audience does not match this application") from exc
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("Access assertion expired") from exc
    except jwt.PyJWTError as exc:
        raise AuthError(f"invalid Access assertion: {exc}") from exc

    email = str(claims.get("email", "")).lower()
    subject = str(claims.get("sub", ""))

    if not email or not subject:
        raise AuthError("assertion missing identity")

    if settings.family_allowlist and email not in settings.family_allowlist:
        # Cloudflare Access should already enforce this, but we defend in depth:
        # the origin independently confirms the identity is a known family member.
        raise AuthError(f"identity not in family allowlist: {email}")

    return Principal(email=email, subject=subject)
