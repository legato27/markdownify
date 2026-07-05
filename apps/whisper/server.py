#!/usr/bin/env python3
"""
whisper server — OpenAI-compatible /v1/audio/transcriptions for Markdownify.

Runs on faster-whisper (CTranslate2) with NO dependencies beyond the stdlib and
faster-whisper. CPU-only by default (set WHISPER_DEVICE=cuda if your CTranslate2
build has CUDA): transcription runs on the CPU so it needs no GPU and won't
compete with any GPU workloads on the host. A sensible trade for batch work.

The Markdownify API points VLLM_BASE_URL at this server; the request/response
shape matches what app/workers/audio_transcription.py already sends and parses.

Config (env):
  WHISPER_MODEL     model name or path        (default: large-v3)
  WHISPER_DEVICE    cpu | cuda                (default: cpu)
  WHISPER_COMPUTE   int8 | int8_float16 | ... (default: int8)
  WHISPER_THREADS   CPU threads               (default: 16, leaves cores free)
  WHISPER_PORT      listen port               (default: 8123)
  WHISPER_HOST      bind address              (default: 127.0.0.1)
  WHISPER_MODEL_DIR download/cache dir        (default: ~/models/faster-whisper)

Model provenance (supply-chain, cf. C4): faster-whisper resolves names like
'large-v3' to the CTranslate2 conversions under the 'Systran/faster-whisper-*'
HF repos. These are CTranslate2 binary weights (model.bin) — not Python
pickles, so they do not execute code on load. Pin a specific repo/revision via
WHISPER_MODEL=<path> against a locally-vetted mirror for a hardened deployment.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from faster_whisper import WhisperModel

MODEL_NAME = os.environ.get("WHISPER_MODEL", "large-v3")
DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")
COMPUTE = os.environ.get("WHISPER_COMPUTE", "int8")
THREADS = int(os.environ.get("WHISPER_THREADS", "16"))
PORT = int(os.environ.get("WHISPER_PORT", "8123"))
HOST = os.environ.get("WHISPER_HOST", "127.0.0.1")
MODEL_DIR = os.environ.get("WHISPER_MODEL_DIR", os.path.expanduser("~/models/faster-whisper"))

_model: WhisperModel | None = None
_model_lock = threading.Lock()
_infer_lock = threading.Lock()   # serialize CPU inference; keeps latency sane


def get_model() -> WhisperModel:
    global _model
    with _model_lock:
        if _model is None:
            sys.stderr.write(f"[whisper] loading {MODEL_NAME} on {DEVICE}/{COMPUTE} …\n")
            _model = WhisperModel(
                MODEL_NAME, device=DEVICE, compute_type=COMPUTE,
                cpu_threads=THREADS, download_root=MODEL_DIR,
            )
            sys.stderr.write("[whisper] model ready\n")
        return _model


def _extract_upload(body: bytes, content_type: str) -> tuple[bytes, dict]:
    """
    Minimal multipart/form-data parser for our own client's requests.
    Returns (file_bytes, {form_field: value}). No cgi module (removed in 3.13).
    """
    if "boundary=" not in content_type:
        raise ValueError("expected multipart/form-data")
    boundary = content_type.split("boundary=", 1)[1].strip().strip('"')
    sep = ("--" + boundary).encode()
    file_bytes = b""
    fields: dict[str, str] = {}
    for part in body.split(sep):
        if not part or part in (b"--\r\n", b"--", b"\r\n"):
            continue
        head, _, data = part.partition(b"\r\n\r\n")
        if not data:
            continue
        data = data.rstrip(b"\r\n")
        headers = head.decode("utf-8", "replace").lower()
        if 'name="file"' in headers or "filename=" in headers:
            file_bytes = data
        else:
            # form field: name="model" etc.
            name = ""
            for tok in headers.split(";"):
                tok = tok.strip()
                if tok.startswith('name="'):
                    name = tok[6:].rstrip('"')
            if name:
                fields[name] = data.decode("utf-8", "replace").strip()
    if not file_bytes:
        raise ValueError("no file part in upload")
    return file_bytes, fields


def transcribe_bytes(audio: bytes, suffix: str = ".m4a") -> dict:
    model = get_model()
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
        tmp.write(audio)
        tmp.flush()
        with _infer_lock:
            segments, info = model.transcribe(
                tmp.name, vad_filter=True, beam_size=5,
            )
            seg_list = [
                {"id": i, "start": round(s.start, 3), "end": round(s.end, 3),
                 "text": s.text}
                for i, s in enumerate(segments)
            ]
    text = "".join(s["text"] for s in seg_list).strip()
    return {
        "task": "transcribe",
        "model": MODEL_NAME,
        "language": info.language,
        "duration": round(info.duration, 3),
        "text": text,
        "segments": seg_list,
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _json(self, code: int, obj: dict) -> None:
        payload = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):  # quiet default logging
        pass

    def do_GET(self):
        if self.path in ("/health", "/healthz"):
            self._json(200, {"status": "ok", "model": MODEL_NAME, "device": DEVICE})
        elif self.path in ("/v1/models", "/models"):
            self._json(200, {"object": "list",
                             "data": [{"id": MODEL_NAME, "object": "model"}]})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self.path.rstrip("/").endswith("audio/transcriptions"):
            self._json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            audio, fields = _extract_upload(body, self.headers.get("Content-Type", ""))
            result = transcribe_bytes(audio)
        except ValueError as exc:
            self._json(400, {"error": {"message": str(exc)}})
            return
        except Exception as exc:  # noqa: BLE001 — return a clean 500 to the client
            self._json(500, {"error": {"message": f"{type(exc).__name__}: {exc}"}})
            return

        if fields.get("response_format") == "text":
            payload = result["text"].encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            self._json(200, result)


def main() -> None:
    if "--preload" in sys.argv:
        get_model()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    sys.stderr.write(f"[whisper] listening on http://{HOST}:{PORT}  "
                     f"(POST /v1/audio/transcriptions)\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
