# ⚡ emg_export — Agent-Ready Biomedical EMG Verification & Export Toolkit

[![CI](https://github.com/PeterYouseph/emg_export/actions/workflows/ci.yml/badge.svg)](https://github.com/PeterYouseph/emg_export/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-JSON--RPC%202.0-8A2BE2)
![FastAPI](https://img.shields.io/badge/FastAPI-Agent%20Gateway-009688?logo=fastapi&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

An **agent-ready biomedical signal processing toolkit** for inspecting, verifying, preprocessing, segmenting, and exporting **surface EMG (`.edf` — European Data Format)** recordings to **`.csv`**, **`.xlsx`**, and **`.parquet`**.

Built for **AI Agents and Biomedical Research Pipelines** via three native interfaces:
1. **Model Context Protocol (MCP) Server** (`emg-export-mcp`) — plug directly into Claude Desktop, Cursor, Antigravity, VS Code Copilot, or LangGraph.
2. **OpenAI / Gemini / Anthropic Function-Calling Toolkit** (`AgentToolkit` + JSON Schema registry) with strict workspace path sandboxing and an autonomous verification/auto-remediation workflow.
3. **FastAPI REST & Agent Tool Gateway** (`POST /v1/tools/call`, `/v1/tools`, `/v1/verify`, `/v1/activations`, `/v1/workflow/upload`) — plus CLI (`emg-export`) and optional Tkinter desktop GUI (`main.py`).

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
    Exp --> Out["Verified .csv / .xlsx<br/>+ JSON Audit Report"]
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

### 2. Run the FastAPI Agent Gateway
```bash
uvicorn emg_export.api:app --reload
# Open Swagger UI at http://localhost:8000/docs
# Discover agent schemas at http://localhost:8000/v1/tools
```

### 3. Run with Docker
```bash
docker compose up --build
# Open http://localhost:8000/docs
```

### 4. One-Click Cloud Deploy (Render)
Connect **`PeterYouseph/emg_export`** in [Render Blueprints](https://dashboard.render.com/blueprints) — `render.yaml` builds the `Dockerfile` and exposes `/docs`, `/v1/tools`, `/v1/verify`, `/v1/activations`, and `/v1/workflow/upload`.

### 5. Optional Desktop GUI
```bash
python main.py
```

### 6. Run Tests & Linter
```bash
ruff check src tests main.py
pytest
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
│   ├── exporter.py          # Quality-gated EDF -> CSV/XLSX converter (sample-accurate time axis)
│   ├── agent_tools.py       # Sandboxed AgentToolkit, MCP/OpenAI schemas & autonomous workflow
│   ├── mcp_server.py        # Model Context Protocol (JSON-RPC 2.0 stdio) server
│   ├── api.py               # FastAPI Agent Tool Gateway & direct EDF upload endpoints
│   └── cli.py               # Command-line interface (`emg-export`)
├── main.py                  # Optional Tkinter desktop GUI
├── tests/                   # Unit, DSP, QC, MCP JSON-RPC & FastAPI integration tests
├── Dockerfile               # Production container image
├── docker-compose.yml       # Local containerized runtime
├── render.yaml              # Render cloud deployment blueprint
├── .github/workflows/ci.yml # Automated Ruff lint + Pytest CI
├── pyproject.toml           # Installable package & entry points
└── requirements.txt         # Runtime dependencies
```

---

## License

Released under the [MIT License](LICENSE).
