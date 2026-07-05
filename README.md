# Markdownify

Self-hosted pipeline that turns **ebooks, audiobooks, and video/YouTube into clean Markdown** — with YAML frontmatter, chapter splitting, and timestamp anchors. Everything runs on your own hardware; nothing is sent to a third party unless you explicitly point it at one.

![Markdownify — landing](docs/01-landing.png)

One intake, three engines. Drop an EPUB or PDF, point it at an audiobook, or paste a YouTube link — it routes to the right converter, transcribes only when it has to, and hands back structured Markdown you can preview, download, or export per-chapter.

![Markdownify — pipeline and result](docs/02-pipeline-and-result.png)

---

## Features

| Input | How it works | GPU needed? |
|---|---|---|
| **Ebook** (EPUB/MOBI/AZW3/DOCX/HTML/FB2) | `pandoc` → GFM, chapter split, YAML frontmatter | No |
| **PDF** | `pdftotext` (poppler) with de-hyphenation + paragraph reflow; scanned/image PDFs are detected and reported | No |
| **Video / YouTube** | `yt-dlp` fetches captions (manual → auto), reflows cue text to paragraphs with `[mm:ss]` anchors | No |
| **Video (no captions)** | falls back to audio extraction → local Whisper transcription | Optional* |
| **Audiobook** (M4B/MP3/M4A/FLAC/WAV/OGG) | local Whisper transcription → Markdown | Optional* |
| **Batch folder** | recursively convert a directory, mirroring its structure, with per-file error isolation | No |

\* Transcription runs on **CPU** via the bundled `faster-whisper` server — no GPU required. Point it at a GPU Whisper server if you have one.

Other niceties: a live pipeline view, in-browser Markdown preview (sanitized), raw `.md` view, one-file download, and a per-chapter ZIP export.

---

## Prerequisites

**Runtime tools** (must be on `PATH`):

| Tool | Purpose | Install (Debian/Ubuntu) |
|---|---|---|
| Python 3.12+ | the API and workers | system package |
| [uv](https://github.com/astral-sh/uv) | Python env + lockfile | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| `pandoc` | EPUB/MOBI/DOCX/HTML → Markdown | `apt install pandoc` |
| `poppler-utils` | PDF text extraction (`pdftotext`) | `apt install poppler-utils` |
| `yt-dlp` | video/YouTube fetch + captions | `apt install yt-dlp` (or `pipx install yt-dlp`) |
| `ffmpeg` | audio extraction for transcription | `apt install ffmpeg` |

**Python packages** (installed by `make setup` into a local venv): FastAPI, uvicorn, python-multipart, ebooklib, beautifulsoup4, lxml, pyjwt, cryptography, httpx.

**For transcription only:** `faster-whisper` (installs its own CTranslate2). Not needed if you only convert ebooks/PDFs/captioned video.

---

## Quick start (local)

```bash
git clone https://github.com/legato27/markdownify.git
cd markdownify

make setup            # create apps/api/.venv and install pinned deps (uv.lock)
make test             # prove it works — 31 tests

# one command brings up the whole stack (API serves the UI on one port):
scripts/markdownify.sh start
# → open the printed URL (default http://localhost:7878)
```

`scripts/markdownify.sh` starts everything in dependency order, waits for health, and prints the URL. Other subcommands: `stop`, `restart`, `status`, `run` (foreground). Tunables are environment variables documented in the script header (`WHISPER_MODEL`, `BIND`, `API_PORT`, `START_WHISPER`, …).

### Manual / two-port dev flow

```bash
make run-whisper      # transcription server on :8123 (optional; audiobooks/no-caption video)
make run-local        # API on :7878
make run-web          # static UI on :5173  → open http://localhost:5173
```

### Batch a whole folder

```bash
make batch IN=~/Books OUT=~/Books-md
# recurses, mirrors structure, isolates per-file errors; ebooks need no GPU.
```

---

## Transcription (audiobooks + no-caption video)

`apps/whisper/server.py` is a tiny OpenAI-compatible transcription server built on
[faster-whisper](https://github.com/SYSTRAN/faster-whisper). It is **CPU-only by
default** — no GPU required, and it won't compete with other GPU workloads on the
host. Pick a model by speed/quality:

```bash
make run-whisper                                # large-v3  (best quality, slower on CPU)
WHISPER_MODEL=distil-large-v3 make run-whisper  # ~6× faster, English — good for audiobooks
WHISPER_MODEL=base.en make run-whisper          # fastest, lower quality
```

The API reaches it via `VLLM_BASE_URL` (default `http://127.0.0.1:8123/v1`). With
the server down, audio requests return a clear 501 and every ebook still converts.
First run downloads the model weights (~3 GB for large-v3) to `~/models/faster-whisper`.
To use a GPU Whisper server instead, point `VLLM_BASE_URL` at its endpoint.

---

## Launch from NVIDIA Sync (or any launcher)

The API serves the UI **and** the `/api` endpoints on one port (7878), so a single
forwarded port carries the whole app. In NVIDIA Sync's **Add Custom** dialog:

| Field | Value |
|---|---|
| **Name** | `Markdownify` |
| **Port** | `7878` |
| **Auto open in browser** | ✔ (leave URL Path blank) |
| **Launch Script** | `<absolute-path-to-repo>/scripts/markdownify.sh start` |
| **Launch in Terminal** | off (background) — or on with `… run` to watch logs |

Replace `<absolute-path-to-repo>` with wherever you cloned it (e.g. `~/markdownify`).

---

## Internet-facing deployment (optional)

For access beyond your LAN, the repo includes a Cloudflare Access + Tunnel setup so
the origin is never directly exposed and every request carries a validated Access JWT:

1. **Cloudflare Access:** create a Zero Trust Access application for your API hostname; add a policy for the accounts you want. Copy the **Application Audience (AUD) tag** → `CF_ACCESS_AUD` and your team domain → `CF_TEAM_DOMAIN`.
2. **Tunnel:** `cloudflared tunnel create markdownify` and route DNS (see `infra/cloudflared/config.yml` — replace the example hostname with yours).
3. **`.env`:** copy `.env.example` → `.env` and fill it in. Do **not** set `AUTH_DISABLED`.
4. **Run:** `docker compose up -d`, then deploy `apps/web/` (or serve it from the API) behind the tunnel.

Config reference lives in `.env.example`.

---

## Security & privacy

This repo is safe to publish publicly. What's in place:

- **No secrets committed.** There are no API keys, tokens, passwords, or credentials anywhere in the tree. All secrets come from the environment / `.env` (gitignored). `.env.example` contains placeholders only.
- **`.gitignore` blocks** `.env*`, `*.pem`/`*.key`, `cloudflared/*.json` (tunnel credentials), `.venv/`, `.run/` (runtime pids/logs), downloaded `models/`, and local editor/OS state.
- **No personal infrastructure.** Hostnames, IP addresses, and internal system references have been genericized to `example.com` placeholders. Replace them with your own.
- **Security controls in the code** (from a prior security review):
  - **SSRF guard** (`app/security.py`) — video URLs are checked against a host allowlist and the *resolved* IP is verified against private/loopback ranges (defeats DNS-rebinding) before `yt-dlp` ever sees the URL.
  - **Origin-side auth** (`app/auth.py`) — when enabled, every protected route validates a Cloudflare Access JWT (signature, expiry, issuer, audience).
  - **Per-user job isolation** (`app/jobs.py`) — jobs are scoped to the authenticated principal.
  - **XSS defense** — converter output is sanitized server-side and with DOMPurify (raw HTML disabled) before rendering.
  - **Archive safety** — EPUB (a ZIP) is checked for zip-slip and decompression bombs before extraction.
  - **Upload/duration limits** on files and video length.

`AUTH_DISABLED=true` (the default for local/LAN use) turns auth off — anyone who can reach the port can use it. Only run that mode on a trusted network; never expose it to the internet.

### A note on DRM

Markdownify converts files **you already have on disk**. It does **not** log into any
store or remove DRM. Kindle (`.azw`/KFX) and Audible (`.aaxc`) files are DRM-protected;
converting those would require circumventing DRM, which this project does not do. Use
DRM-free files, your own documents, or content you're licensed to convert.

---

## Development

```bash
make test        # run the test suite (31 tests)
```

Tests are offline and need no GPU: ebook conversion (pandoc), PDF extraction (poppler),
WebVTT parsing/de-dupe, SSRF-guard rejection, auth enforcement, per-user isolation, and
the batch converter. The transcription path is exercised for its no-backend behavior.

## License

[MIT](LICENSE) © 2026 legato27
