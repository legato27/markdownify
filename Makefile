# Makefile — dev, test, and the security baseline (Step 1 of the guide).

.PHONY: setup test dev security-scan sbom run-local run-web run-lan run-web-lan run-whisper batch

# Whisper transcription server (faster-whisper, CPU-only — does NOT touch the
# production vLLM GPU stack). Audio/audiobook + no-caption video need this up.
# Override the model for speed/quality: WHISPER_MODEL=distil-large-v3 make run-whisper
WHISPER_MODEL ?= large-v3
WHISPER_PORT ?= 8123
run-whisper:
	WHISPER_MODEL=$(WHISPER_MODEL) WHISPER_PORT=$(WHISPER_PORT) \
		python3 apps/whisper/server.py --preload

# The API reaches Whisper here; keep in sync with run-whisper's port.
WHISPER_URL := http://127.0.0.1:$(WHISPER_PORT)/v1

# One-time: create apps/api/.venv from pyproject (uv.lock is the truth).
setup:
	cd apps/api && uv sync --extra dev

test:
	cd apps/api && .venv/bin/python -m pytest -q

# Run the API locally with auth disabled (LOCAL ONLY — never in production).
run-local:
	cd apps/api && AUTH_DISABLED=true UI_ORIGIN=http://localhost:5173 \
		VLLM_BASE_URL=$(WHISPER_URL) \
		.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 7878 --reload

# Serve the UI at http://localhost:5173 (append ?api=http://127.0.0.1:<port>
# to the page URL if the API is not on :7878).
run-web:
	cd apps/web && python3 -m http.server 5173 --bind 127.0.0.1

# --- LAN access (trusted home network ONLY — auth is still disabled) ---
# Binds both servers on all interfaces; CORS allows the LAN IP + hostname.
# Browse from another machine: http://<this-host-or-ip>:5173
LAN_IP := $(shell hostname -I 2>/dev/null | awk '{print $$1}')
run-lan:
	cd apps/api && AUTH_DISABLED=true \
		UI_ORIGIN="http://localhost:5173,http://127.0.0.1:5173,http://$(LAN_IP):5173,http://$(shell hostname):5173" \
		VLLM_BASE_URL=$(WHISPER_URL) \
		.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 7878 --reload

run-web-lan:
	cd apps/web && python3 -m http.server 5173 --bind 0.0.0.0

# Batch-convert a whole folder of ebooks/audiobooks to Markdown.
#   make batch IN=~/Books OUT=~/Books-md
IN ?= .
OUT ?= ./markdown-out
batch:
	cd apps/api && PATH="$$HOME/.local/bin:$$PATH" VLLM_BASE_URL=$(WHISPER_URL) \
		.venv/bin/python -m app.batch_cli "$(IN)" -o "$(OUT)"

# --- security baseline ---
# Install the tools first (see README). This is the control that actually
# protects against vulnerable/malicious deps — more than any single version pin.
security-scan: sbom
	@echo ">> pip-audit (Python CVEs)"
	-pip-audit -r <(cd apps/api && pip freeze) || true
	@echo ">> trivy (filesystem)"
	-trivy fs --scanners vuln,secret,misconfig .
	@echo ">> grype (against SBOM)"
	-grype sbom:sbom.cdx.json
	@echo ">> gitleaks (secret scan)"
	-gitleaks detect --no-banner || true

sbom:
	@echo ">> syft (generate CycloneDX SBOM)"
	-syft . -o cyclonedx-json=sbom.cdx.json
