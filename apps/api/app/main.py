"""
main.py — FastAPI orchestrator for Markdownify.

Security posture baked in:
  C2  every protected route requires a valid Cloudflare Access assertion,
      verified at the origin (see auth.verify_access_token). AUTH_DISABLED is
      honored ONLY for local dev and must never be set on the host.
  H4  jobs are scoped to the authenticated principal.
  L1/CORS  the UI origin is allowed for browsers, but CORS is not the auth
      control — the Access JWT is.

Phase 1 (ebooks) runs here fully. Audio/video transcription delegates to the
GPU-backed transcription module.
"""
from __future__ import annotations

import os
import tempfile

from fastapi import Depends, FastAPI, Header, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from .auth import AuthError, Principal, verify_access_token
from .config import settings
from .jobs import store
from .workers.audio import AudioError, convert_audio
from .workers.ebook import EbookError, convert_ebook
from .workers.video import VideoError, convert_video

app = FastAPI(title="Markdownify", version="0.1")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ui_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


# --------------------------------------------------------------------------
# Auth dependency (C2) — applied to every protected route
# --------------------------------------------------------------------------
def current_principal(
    cf_access_jwt_assertion: str | None = Header(default=None, alias="Cf-Access-Jwt-Assertion"),
    cf_authorization: str | None = Header(default=None, alias="Cf-Access-Authorization"),
) -> Principal:
    if settings.auth_disabled:
        # Local dev only. Guard rail: refuse this if a CF domain is configured,
        # which indicates a real deployment.
        if settings.cf_team_domain:
            raise HTTPException(500, "AUTH_DISABLED must not be set in a deployed environment")
        return Principal(email="dev@local", subject="dev")

    token = cf_access_jwt_assertion or cf_authorization
    try:
        return verify_access_token(token or "")
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@app.get("/healthz")
def healthz() -> dict:
    # Unauthenticated liveness check only — no data exposed.
    return {"status": "ok"}


@app.get("/api/me")
def me(principal: Principal = Depends(current_principal)) -> dict:
    return {"email": principal.email}


@app.get("/api/jobs")
def list_jobs(principal: Principal = Depends(current_principal)) -> list[dict]:
    return store.list_for(principal.subject)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, principal: Principal = Depends(current_principal)) -> dict:
    job = store.get(job_id, principal.subject)
    if job is None:
        raise HTTPException(404, "job not found")  # also covers "not yours" (H4)
    return {
        "id": job.id, "kind": job.kind, "status": job.status,
        "created_at": job.created_at, "error": job.error, "meta": job.meta,
    }


@app.get("/api/jobs/{job_id}/markdown", response_class=PlainTextResponse)
def get_markdown(job_id: str, principal: Principal = Depends(current_principal)) -> str:
    job = store.get(job_id, principal.subject)
    if job is None or job.result_markdown is None:
        raise HTTPException(404, "result not available")
    return job.result_markdown


@app.post("/api/convert/ebook")
async def convert_ebook_route(
    file: UploadFile = File(...),
    split_by_chapter: bool = Form(True),
    add_frontmatter: bool = Form(True),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    # size limit (M3)
    contents = await file.read()
    if len(contents) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"file exceeds {settings.max_upload_mb} MB limit")

    job = store.create(principal.subject, "ebook", source_label=file.filename or "upload")
    store.update(job.id, principal.subject, status="processing")

    with tempfile.NamedTemporaryFile(delete=True, suffix=os.path.splitext(file.filename or "")[1]) as tmp:
        tmp.write(contents)
        tmp.flush()
        try:
            result = convert_ebook(
                tmp.name,
                split_by_chapter=split_by_chapter,
                add_frontmatter=add_frontmatter,
                source_label=file.filename or "upload",
            )
        except EbookError as exc:
            store.update(job.id, principal.subject, status="failed", error=str(exc))
            raise HTTPException(422, f"conversion failed: {exc}") from exc

    store.update(
        job.id, principal.subject, status="complete",
        result_markdown=result.markdown,
        meta={"chapters": len(result.chapters), **result.frontmatter},
    )
    return JSONResponse({"job_id": job.id, "chapters": len(result.chapters), "status": "complete"})


@app.post("/api/convert/audio")
async def convert_audio_route(
    file: UploadFile = File(...),
    diarize: bool = Form(False),
    keep_timestamps: bool = Form(True),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    # size limit (M3) — same cap as ebooks
    contents = await file.read()
    if len(contents) > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"file exceeds {settings.max_upload_mb} MB limit")

    job = store.create(principal.subject, "audio", source_label=file.filename or "upload")
    store.update(job.id, principal.subject, status="processing")

    with tempfile.NamedTemporaryFile(delete=True, suffix=os.path.splitext(file.filename or "")[1]) as tmp:
        tmp.write(contents)
        tmp.flush()
        try:
            result = convert_audio(
                tmp.name,
                diarize=diarize,
                keep_timestamps=keep_timestamps,
                source_label=file.filename or "upload",
            )
        except AudioError as exc:
            store.update(job.id, principal.subject, status="failed", error=str(exc))
            raise HTTPException(422, f"transcription failed: {exc}") from exc
        except NotImplementedError as exc:
            # GPU backend not wired on this box — honest 501, matches the video route.
            store.update(job.id, principal.subject, status="failed", error=str(exc))
            raise HTTPException(501, str(exc)) from exc

    store.update(
        job.id, principal.subject, status="complete",
        result_markdown=result.markdown,
        meta={"backend": result.backend},
    )
    return JSONResponse({"job_id": job.id, "backend": result.backend, "status": "complete"})


@app.post("/api/convert/video")
def convert_video_route(
    url: str = Form(...),
    principal: Principal = Depends(current_principal),
) -> JSONResponse:
    job = store.create(principal.subject, "video", source_label=url)
    store.update(job.id, principal.subject, status="processing")
    try:
        result = convert_video(url)
    except VideoError as exc:
        # SSRF rejection (C1) or bad URL lands here as a clean 400.
        store.update(job.id, principal.subject, status="failed", error=str(exc))
        raise HTTPException(400, str(exc)) from exc
    except NotImplementedError as exc:
        store.update(job.id, principal.subject, status="failed", error=str(exc))
        raise HTTPException(501, str(exc)) from exc

    store.update(
        job.id, principal.subject, status="complete",
        result_markdown=result.markdown,
        meta={"used_captions": result.used_captions},
    )
    return JSONResponse({"job_id": job.id, "used_captions": result.used_captions, "status": "complete"})


# --------------------------------------------------------------------------
# Static UI — mounted LAST so /api/* and /healthz above always win. Serving the
# UI from the API gives a single origin, which is what a one-port tunnel
# (NVIDIA Sync, cloudflared) needs: the browser's /api calls are same-origin
# and ride the same tunnel. Skipped cleanly if the web dir isn't present.
# --------------------------------------------------------------------------
if settings.web_dir and os.path.isdir(settings.web_dir):
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=settings.web_dir, html=True), name="ui")
