# emg_export

**Agent-ready biomedical surface EMG (`.edf`) verification, zero-phase DSP preprocessing, burst segmentation, and verified CSV / Excel / Parquet export toolkit.**

- **Live Interactive Playground (`$0` Render Free):** [emg-export-agent-api.onrender.com](https://emg-export-agent-api.onrender.com/) · [Swagger UI](https://emg-export-agent-api.onrender.com/docs) *(first visit after 15 min idle may take ~30–60s to wake)*
- **PyPI Package:** [`pip install emg-export`](https://pypi.org/project/emg-export/)
- **Source Code:** [github.com/PeterYouseph/emg_export](https://github.com/PeterYouseph/emg_export)

---

## Why `emg_export`?

Biomedical EMG datasets stored in binary **European Data Format (EDF)** often contain disconnected electrodes (`flatline`), saturated ADC clips, `50/60 Hz` mains interference, or `DC` baseline drift. Feeding corrupted files straight into ML pipelines silently degrades models, and naive AI agents cannot safely verify biomedical signals before exporting them.

`emg_export` solves this with four integrated layers:

1. **Pure-Python EDF Binary Engine (`edf_io.py`)** — Zero C-toolchain dependencies across Linux, macOS, Windows, and Docker.
2. **Automated Biomedical QC & Zero-Phase DSP (`signal_qc.py`)** — Assigns `PASS` / `WARN` / `FAIL`, auto-remediates recoverable hum/drift, and blocks corrupt recordings.
3. **Sandboxed AI Agent Interfaces (`mcp_server.py`, `api.py`)** — Exposes identical schemas over **MCP JSON-RPC 2.0 (stdio)** and **OpenAI/Gemini HTTP Function Calling**.
4. **Built-In Web Playground & OpenTelemetry Observability (`ui/`, `telemetry.py`)** — Visualizes raw vs. remediated waveforms, contraction bursts, and FFT spectra (`0–250 Hz`), backed by an 8-scenario deterministic CI evaluation gate.

---

## Quickstart

```bash
pip install emg-export

# Launch the Interactive Playground UI + Swagger API locally:
uvicorn emg_export.api:app --reload
# Open http://127.0.0.1:8000/ (Playground) or http://127.0.0.1:8000/docs (OpenAPI)
```

Or use the CLI directly:

```bash
emg-export sample demo_hum.edf --artifact powerline_60hz
emg-export workflow demo_hum.edf -o demo_clean.parquet --format parquet
```

---

## Architecture

```mermaid
flowchart LR
    Browser["Web Browser"] --> UI["Built-in Playground UI (GET /)"]
    Agents["AI Agents (MCP / OpenAI / Gemini)"] --> MCP["MCP Stdio Server"]
    Agents --> API["FastAPI Gateway + Security Middleware"]
    UI --> API
    MCP --> Toolkit["Sandboxed AgentToolkit (6 Tools)"]
    API --> Demo["Stateless Demo & Canvas Visualization Service"]
    API --> Toolkit
    Demo --> Core["EDF I/O + Signal QC + Zero-Phase DSP + Parquet/CSV"]
    Toolkit --> Core
    Core --> OTel["OpenTelemetry Spans (/v1/telemetry/summary)"]
```
