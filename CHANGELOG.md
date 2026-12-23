# Changelog

All notable changes to `emg_export` are documented in this file.
This project follows [Semantic Versioning](https://semver.org/) and [Conventional Commits](https://www.conventionalcommits.org/).

## [2.2.0] - 2026-12-22

### Added
- **Built-In Interactive Web Playground UI (`src/emg_export/ui/`):** Served directly by FastAPI at `GET /` (zero external CDN dependencies, packaged in the PyPI wheel) with 5 one-click synthetic presets, drag-and-drop `.edf` upload, HTML5 `<canvas>` time-domain EMG oscilloscope + burst overlay, frequency-domain FFT power spectrum (`0–250 Hz`, before vs. after DSP), in-memory CSV/Zstd Parquet downloads, and live OpenTelemetry latency/verdict panel.
- **Public-Demo Security Hardening (`src/emg_export/security.py`, `src/emg_export/demo_service.py`):** Added `EMG_PUBLIC_DEMO_MODE` toggle enforcing stateless processing, PHI `patient_id` redaction on uploads, per-IP token-bucket rate limiting (`429`), strict CSP & HTTP security headers, upload/duration/sample resource bounds, and non-root Docker execution (`USER appuser`).
- **GitHub Pages Documentation Site (`mkdocs.yml`, `docs/`, `.github/workflows/docs.yml`):** Auto-deployed MkDocs Material documentation covering architecture, DSP/QC math, MCP/API usage, and public-demo security.

## [2.1.1] - 2026-12-22

### Fixed
- **Unified `main` and Release Lineage:** Integrated `v2.1.0` observability, 8-case MCP safety evals, ADR-0001, and release CI cleanly on top of `main`'s scalability upgrades (Zstd Parquet export, multi-core `ProcessPoolExecutor` cohort batching, non-blocking `asyncio.to_thread` endpoints, and bounded streaming uploads with `413` guardrails).

## [2.1.0] - 2026-12-22

### Added
- **OpenTelemetry-Compatible Observability (`src/emg_export/telemetry.py`):** Structured tracing spans on `AgentToolkit.dispatch`, `run_verification_workflow`, `read_edf`, and `verify_recording_quality`, with optional `[otel]` OTLP/console exporter support and a zero-dependency in-process span recorder.
- **Telemetry Summary Endpoint (`GET /v1/telemetry/summary`):** Exposes live tool-call counts, QC verdict distribution (`PASS`/`WARN`/`FAIL`), and avg/p95 latency metrics per tool on the FastAPI gateway.
- **Deterministic MCP & Agent Safety Evaluation Suite (`evals/mcp_eval.py`):** 8 automated scenarios verifying clean workflow export, 60 Hz powerline & DC-offset auto-remediation (with spectral/offset verification), `FAIL` safety blocking, path-traversal defense, unknown-tool handling, and mixed-batch directory gating.
- **Architecture Decision Record:** Added [`docs/adr/0001-pure-python-edf-and-mcp-architecture.md`](docs/adr/0001-pure-python-edf-and-mcp-architecture.md).
- **Release & PyPI Automation (`.github/workflows/release.yml`):** Tag-triggered (`v*`) sdist/wheel build, `twine check`, GitHub Release artifact upload, and PyPI OIDC Trusted Publisher workflow.

### Changed
- **Hardened CI Pipeline (`.github/workflows/ci.yml`):** Added `ruff format --check`, `mypy src`, `pytest`, and strict MCP eval gating (`python evals/mcp_eval.py --strict`).

## [2.0.0] - 2026-12-08

### Added
- Pure-Python EDF binary reader, writer, and synthetic EMG generator (`edf_io.py`).
- Biomedical signal QC (`PASS`/`WARN`/`FAIL`), zero-phase SciPy DSP preprocessing, and RMS muscle activation burst detection (`signal_qc.py`).
- Sandboxed `AgentToolkit`, Model Context Protocol (MCP) JSON-RPC 2.0 stdio server, FastAPI agent gateway, CLI, Docker, Render blueprint, and initial test suite & CI.
