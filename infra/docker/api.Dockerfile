# infra/docker/api.Dockerfile
# Hardened image for the orchestrator + ebook worker.
# - pin the base by DIGEST (replace the tag below with a real @sha256:... after
#   verifying on the registry; Chainguard/Wolfi python images are a low-CVE,
#   signed option and a good upgrade from the stock python image)
# - non-root user
# - only runtime deps

FROM python:3.12-slim

# system deps: pandoc for EPUB/DOCX/HTML, poppler-utils (pdftotext) to READ
# PDFs (pandoc can only write PDF). ffmpeg is added only in worker images.
RUN apt-get update && apt-get install -y --no-install-recommends \
      pandoc \
      poppler-utils \
    && rm -rf /var/lib/apt/lists/*

# non-root
RUN useradd --create-home --uid 10001 appuser
WORKDIR /app

COPY apps/api/pyproject.toml /app/pyproject.toml
RUN pip install --no-cache-dir \
      "fastapi" "uvicorn[standard]" "python-multipart" \
      "ebooklib" "markdownify" "beautifulsoup4" "lxml" \
      "pyjwt" "cryptography" "httpx"

COPY apps/api/app /app/app

USER appuser
EXPOSE 7878
# bind loopback only; the tunnel is the sole ingress
CMD ["uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "7878"]
