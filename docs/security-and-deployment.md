# Security Hardening & `$0/month` Deployment

## Public Demo Security Controls (`EMG_PUBLIC_DEMO_MODE=true`)

When hosting the Playground publicly on Hugging Face Spaces or Render, set `EMG_PUBLIC_DEMO_MODE=true` (enabled by default in `Dockerfile` and `render.yaml`):

- **Stateless Processing & Zero Disk Persistence:** All Playground presets and `.edf` uploads are processed in memory (`io.BytesIO`) or ephemeral `TemporaryDirectory` scopes and discarded immediately after each response.
- **No Arbitrary Server Filesystem Access:** Path-based endpoints (`/v1/tools/call`, `/v1/workflow/verify-and-export`) return `403 Forbidden` in public demo mode; visitors interact exclusively with stateless `/v1/demo/*` and `/v1/workflow/upload` endpoints.
- **PHI / Privacy Hygiene:** Uploaded EDF `patient_id` fields are automatically redacted to `"[REDACTED]"` in public demo responses, and raw upload filenames are never reflected into `Content-Disposition` headers.
- **Abuse & Resource Limits:**
  - Bounded streaming uploads (`EMG_MAX_UPLOAD_BYTES=5242880` = 5 MB default in public mode; `413 Payload Too Large` on overflow).
  - Recording duration (`EMG_MAX_DURATION_SEC=60`) and total sample caps (`EMG_MAX_TOTAL_SAMPLES=2000000`) prevent CPU/RAM exhaustion.
  - Per-IP bounded-memory token-bucket rate limiting (`EMG_RATE_LIMIT_PER_MIN=30`, returning `429 Too Many Requests` + `Retry-After`).
- **Strict HTTP Headers & Non-Root Container:**
  - `Content-Security-Policy` with `script-src 'self'; style-src 'self'; object-src 'none'` (zero third-party CDN assets in the Playground UI), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Permissions-Policy`.
  - Docker container runs as unprivileged `USER appuser`.

## Free Deployment Options (`$0/month`)

### 1. Render — Free Web Service (Docker) *(Active Live Demo)*
- **Live URL:** [emg-export-agent-api.onrender.com](https://emg-export-agent-api.onrender.com/)
- **Resources:** 512 MB RAM · 750 free instance hours/month · `$0` (no credit card; spins down after 15 min idle with ~30–60s cold start).
- **Deploy:** Connect `PeterYouseph/emg_export` in Render Blueprints using the included `render.yaml` (`EMG_PUBLIC_DEMO_MODE=true`, `EMG_MAX_UPLOAD_BYTES=5242880`, non-root `appuser`).

### 2. GitHub Pages — Documentation Site (`0 ms` Cold Start)
- Included `.github/workflows/docs.yml` builds this MkDocs Material site (`mkdocs build --strict`) and deploys automatically to [peteryouseph.github.io/emg_export](https://peteryouseph.github.io/emg_export/) on every push to `main`.

### 3. Self-Hosted / Local Docker
- Run `docker compose up --build` for full local agent workspace mode (`PORT=8000`, `EMG_PUBLIC_DEMO_MODE=false`). *(Note: Hugging Face Docker SDK Spaces require HF PRO, so Render Free + GitHub Pages is used to keep total cost strictly `$0/month`.)*
