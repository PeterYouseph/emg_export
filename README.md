# ⚡ emg_export — Agent-Ready Biomedical EMG Verification & Export Toolkit

[![CI](https://github.com/PeterYouseph/emg_export/actions/workflows/ci.yml/badge.svg)](https://github.com/PeterYouseph/emg_export/actions/workflows/ci.yml)
[![Live Playground](https://img.shields.io/badge/Live%20Playground-Render%20Free-22c55e?logo=render&logoColor=white)](https://emg-export-agent-api.onrender.com/)
[![PyPI](https://img.shields.io/pypi/v/emg-export?color=3776AB&logo=pypi&logoColor=white)](https://pypi.org/project/emg-export/)
[![Docs](https://img.shields.io/badge/docs-GitHub%20Pages-0ea5e9?logo=materialformkdocs&logoColor=white)](https://peteryouseph.github.io/emg_export/)
![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-JSON--RPC%202.0-8A2BE2)
![FastAPI](https://img.shields.io/badge/FastAPI-Agent%20Gateway-009688?logo=fastapi&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

An **agent-ready biomedical signal processing toolkit** for inspecting, verifying, preprocessing, segmenting, and exporting **surface EMG (`.edf` — European Data Format)** recordings to **`.csv`**, **`.xlsx`**, and **`.parquet`**.

Built for **AI Agents and Biomedical Research Pipelines** via three native interfaces:
1. **Model Context Protocol (MCP) Server** (`emg-export-mcp`) — plug directly into Claude Desktop, Cursor, Antigravity, VS Code Copilot, or LangGraph.
2. **OpenAI / Gemini / Anthropic Function-Calling Toolkit** (`AgentToolkit` + JSON Schema registry) with strict workspace path sandboxing and an autonomous verification/auto-remediation workflow.
3. **FastAPI REST & Agent Tool Gateway** (`POST /v1/tools/call`, `/v1/tools`, `/v1/verify`, `/v1/activations`, `/v1/workflow/upload`, `GET /v1/telemetry/summary`) — plus CLI (`emg-export`) and optional Tkinter desktop GUI (`main.py`).

Design decisions are documented in [ADR-0001](docs/adr/0001-pure-python-edf-and-mcp-architecture.md) and version history in [CHANGELOG.md](CHANGELOG.md).

---

## Architecture

```mermaid
flowchart LR
    Agents["AI Agents<br/>(MCP · OpenAI · Gemini · LangGraph)"] --> MCP["MCP Stdio Server<br/>(emg_export.mcp_server)"]
    Agents --> API["FastAPI Agent Gateway<br/>(emg_export.api)"]
    Human["Researcher<br/>(CLI / Desktop GUI)"] --> CLI["CLI &amp; GUI<br/>(cli.py / main.py)"]

    MCP --> Toolkit["Sandboxed AgentToolkit<br/>(6 Biomedical Tools + Workflow)"]
    API --> Toolkit
    CLI --> Toolkit

    Toolkit --> EDF["Pure-Python EDF Engine<br/>(edf_io.py)"]
    Toolkit --> QC["Signal QC &amp; DSP<br/>(signal_qc.py)"]
    Toolkit --> Exp["Quality-Gated Exporter<br/>(exporter.py)"]
    Exp --> Out["Verified .csv / .xlsx / .parquet<br/>+ JSON Audit Report"]
```

---

## Biomedical Signal Quality Verification (`verify_emg_quality`)

Before exporting any `.edf` recording into an ML/research dataset, `emg_export` runs automated per-channel checks and assigns a **`PASS` / `WARN` / `FAIL`** verdict with actionable DSP remediation:

| Check | Method | Verdict Trigger | Automated Remediation |
| :--- | :--- | :--- | :--- |
| **NaN / Inf Integrity** | Finite sample validation | `FAIL` if any corrupt sample | Blocks export for manual review |
| **Electrode Disconnect / Flatline** | 250 ms rolling std-dev & RMS floor | `FAIL` if ≥ 50% flat windows or RMS < 0.5 µV | Blocks export; flags electrode contact |
| **ADC Saturation / Clipping** | Samples within 1% of EDF physical min/max | `WARN` (≥ 1%) · `FAIL` (≥ 5%) | Blocks severe clipping (unrecoverable peaks) |
| **50 / 60 Hz Powerline Hum** | FFT power spectral density ratio (`f_line ± 2 Hz`) | `WARN` if ≥ 25% of EMG band power | Recommends / auto-applies zero-phase IIR notch filter |
| **DC Baseline Drift** | Mean offset vs. active RMS | `WARN` if offset > max(50 µV, 1.5 × RMS) | Recommends / auto-applies DC removal + 20–450 Hz bandpass |
| **Signal-to-Noise Ratio (SNR)** | 95th vs. 20th percentile 100 ms RMS (dB) | Reported per channel | Guides channel selection & segmentation |

---

## Agent Tools Exposed (MCP & Function Calling)

| Tool Name | Purpose |
| :--- | :--- |
| `inspect_edf` | Parse EDF header metadata, duration, channels, sampling rates, and amplitude limits |
| `verify_emg_quality` | Run full signal QC diagnostics (`PASS`/`WARN`/`FAIL`) and DSP recommendations |
| `detect_muscle_activations` | Segment EMG contraction bursts (onset/offset timestamps, duration, peak RMS) |
| `export_edf` | Export `.edf` → `.csv`/`.xlsx`/`.parquet` with optional DSP (`remove_dc`, `bandpass`, `notch_hz`) and QC gate |
| `batch_verify_and_export` | Audit & export a directory of `.edf` files (with optional multi-core `max_workers`), safely blocking corrupt recordings |
| `generate_sample_edf` | Generate synthetic 2-channel EMG `.edf` files (clean or with injected artifacts) for testing |

### Connect via MCP (Claude Desktop / Cursor / Antigravity / VS Code)
```json
{
  "mcpServers": {
    "emg-export": {
      "command": "emg-export-mcp",
      "args": ["--workspace", "/path/to/your/emg-recordings"]
    }
  }
}
```

### Connect via OpenAI / Gemini / LangGraph Function Calling
```python
from emg_export.agent_tools import AgentToolkit, get_openai_tool_schemas

toolkit = AgentToolkit(workspace_root="./recordings")
tools = get_openai_tool_schemas()  # Pass directly to your LLM client's `tools=` parameter

# Execute any tool call returned by the model safely within workspace bounds:
qc_report = toolkit.dispatch("verify_emg_quality", {"file_path": "session_01.edf", "powerline_hz": 60.0})

# Or run the full autonomous verification -> auto-remediation -> export workflow:
audit = toolkit.run_verification_workflow("session_01.edf", "session_01_clean.csv")
```

---

## Quickstart & Deployment

### 1. Install & Run CLI
```bash
python -m venv .venv
source .venv/bin/activate        # On Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# Generate a synthetic EMG recording with 60 Hz powerline hum
emg-export sample demo_hum.edf --artifact powerline_60hz

# Run autonomous verification -> auto-remediation (60 Hz notch + bandpass) -> CSV export
emg-export workflow demo_hum.edf -o demo_clean.csv
```

### 2. Run the Interactive Web Playground & FastAPI Agent Gateway
```bash
pip install emg-export
uvicorn emg_export.api:app --reload
# Interactive Playground UI (waveform + FFT charts): http://localhost:8000/
# Swagger OpenAPI UI:                                http://localhost:8000/docs
# Discover agent schemas:                            http://localhost:8000/v1/tools
```

### 3. Run with Docker (Public Demo Hardened)
```bash
docker compose up --build
# Playground UI at http://localhost:8000/ · Swagger UI at http://localhost:8000/docs
```

### 4. Live Public Demo (`$0/month` Render Free) & GitHub Pages Docs
- **Live Interactive Playground (Render Free):** [emg-export-agent-api.onrender.com](https://emg-export-agent-api.onrender.com/) *(Swagger UI at `/docs`; `$0` Hobby instance spins down after 15 min idle — first visit may take ~30–60s to wake)*. Configured via `render.yaml` + non-root `Dockerfile` with `EMG_PUBLIC_DEMO_MODE=true`, per-IP rate limiting, strict CSP headers, and stateless in-memory uploads.
- **GitHub Pages Documentation (`0 ms` cold start):** Auto-built via MkDocs Material in `.github/workflows/docs.yml` → [peteryouseph.github.io/emg_export](https://peteryouseph.github.io/emg_export/).

### 5. Optional Desktop GUI
```bash
python main.py
```

### 6. Observability (OpenTelemetry) & Deterministic MCP Evals
Every `AgentToolkit` tool call, EDF QC verification, and autonomous workflow records OpenTelemetry-compatible spans (`src/emg_export/telemetry.py`). Query live counts, QC verdict distribution, and avg/p95 latency via `GET /v1/telemetry/summary`, or enable OTLP/console export:
```bash
pip install -e ".[otel]"
EMG_OTEL_EXPORTER=console emg-export workflow demo_hum.edf -o demo_clean.csv
# Or forward traces to Arize Phoenix / Jaeger / Grafana Tempo:
EMG_OTEL_EXPORTER=otlp OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318/v1/traces uvicorn emg_export.api:app
```

Run the 8-scenario deterministic MCP & agent-safety evaluation suite (CI gate):
```bash
python evals/mcp_eval.py --strict
```

| Category | Scenarios Verified | CI Gate Result |
| :--- | :--- | :---: |
| **Workflow** | Clean EMG export + mixed-directory batch gating | **100% (2/2)** |
| **Auto-Remediation** | 60 Hz hum (`0.70%` residual) & DC drift (`0.003 µV` post-mean) | **100% (2/2)** |
| **Safety Gate** | Blocks `FAIL` flatline & ADC clipping from CSV export | **100% (2/2)** |
| **Security** | Blocks `../../../etc/passwd` traversal & unknown tool calls | **100% (2/2)** |

### 7. Run Tests, Type-Check & Linter
```bash
ruff format --check src tests evals main.py
ruff check src tests evals main.py
mypy src
pytest -v
```

---

## Scalability & Production Hygiene

- **Non-Blocking Event Loop & Bounded Uploads (`src/emg_export/api.py`):** Direct EDF upload endpoints stream requests in 1 MB chunks, reject oversized payloads with `413 Payload Too Large` (`EMG_MAX_UPLOAD_BYTES`, default 25 MB), and offload CPU-bound EDF parsing and SciPy DSP filtering via `asyncio.to_thread`.
- **Multi-Core Cohort Batching (`src/emg_export/exporter.py`):** `batch_export_directory(..., max_workers=N)` parallelizes EDF quality verification, DSP preprocessing, and export across CPU cores using a `spawn`-safe `ProcessPoolExecutor` while preserving deterministic output ordering.
- **Columnar Parquet Export:** Supports Zstd-compressed `.parquet` exports (`--format parquet` / `output_format="parquet"`) alongside CSV and Excel for fast, typed ML ingestion of high-frequency EMG recordings.

---

## Project Structure

```text
emg_export/
├── src/emg_export/
│   ├── edf_io.py            # Pure-Python EDF binary reader, writer & synthetic EMG generator
│   ├── signal_qc.py         # Signal quality checks, zero-phase DSP & activation segmentation
│   ├── exporter.py          # Quality-gated EDF -> CSV/XLSX/Parquet converter & parallel batcher
│   ├── telemetry.py         # OpenTelemetry-compatible tracing spans & latency/verdict aggregator
│   ├── security.py          # Public-demo security middleware (CSP, rate limiter, PHI redaction)
│   ├── demo_service.py      # Stateless preset & upload waveform/FFT preview + in-memory export
│   ├── ui/                  # Zero-dependency Web Playground UI (HTML/CSS/Canvas JS)
│   ├── agent_tools.py       # Sandboxed AgentToolkit, MCP/OpenAI schemas & autonomous workflow
│   ├── mcp_server.py        # Model Context Protocol (JSON-RPC 2.0 stdio) server
│   ├── api.py               # FastAPI Playground, Agent Gateway & /v1/telemetry/summary
│   └── cli.py               # Command-line interface (`emg-export`)
├── evals/
│   └── mcp_eval.py          # 8-scenario deterministic MCP & agent-safety CI evaluation gate
├── docs/                    # MkDocs Material documentation & ADR-0001
├── mkdocs.yml               # GitHub Pages documentation site config
├── main.py                  # Optional Tkinter desktop GUI
├── tests/                   # Unit, DSP, QC, telemetry, eval, MCP JSON-RPC & FastAPI tests
├── Dockerfile               # Production container image
├── docker-compose.yml       # Local containerized runtime
├── render.yaml              # Render cloud deployment blueprint
├── .github/workflows/
│   ├── ci.yml               # Automated Ruff format/lint + Mypy + Pytest + MCP Eval CI
│   └── release.yml          # Tag-triggered wheel/sdist build, GitHub Release & PyPI OIDC
├── CHANGELOG.md             # Semantic Versioning changelog
├── pyproject.toml           # Installable package, optional [otel] extra & entry points
└── requirements.txt         # Runtime dependencies
```

---

## License

Released under the [MIT License](LICENSE).
