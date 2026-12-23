# MCP Server & FastAPI Agent Gateway

`emg_export` exposes the same 6 sandboxed biomedical tools over both **Model Context Protocol (MCP)** and **HTTP/OpenAI Function Calling**.

## Exposed Tools

| Tool | Description |
| :--- | :--- |
| `inspect_edf` | Parse EDF header metadata, channels, sampling frequencies, and physical limits |
| `verify_emg_quality` | Run automated biomedical QC (`PASS`/`WARN`/`FAIL`) and DSP recommendations |
| `detect_muscle_activations` | Segment EMG contraction bursts using sliding RMS envelope thresholding |
| `export_edf` | Quality-gated export to `.csv`, `.xlsx`, or Zstd `.parquet` with optional DSP |
| `batch_verify_and_export` | Multi-core `ProcessPoolExecutor` cohort verification & export |
| `generate_sample_edf` | Generate synthetic 2-channel EMG `.edf` files with optional artifacts |

## Connect an MCP Client (Claude Desktop / Cursor / Antigravity)

```json
{
  "mcpServers": {
    "emg-export": {
      "command": "emg-export-mcp",
      "args": ["--workspace", "/path/to/your/edf-recordings"]
    }
  }
}
```

## REST API & Interactive Playground Endpoints

| Method & Path | Purpose |
| :--- | :--- |
| `GET /` | Built-in zero-dependency Web Playground UI (time-domain + FFT canvas plots) |
| `GET /docs` · `GET /redoc` | OpenAPI 3.1 interactive Swagger UI & ReDoc |
| `GET /health` | Service status, version, upload bounds, and `public_demo_mode` flag |
| `GET /v1/demo/presets` | List 5 built-in synthetic presets |
| `POST /v1/demo/preset/{preset_id}` | Run stateless QC, bursts, DSP, and waveform/FFT preview on a preset |
| `POST /v1/demo/analyze-upload` | Upload de-identified `.edf` for in-memory QC + waveform/FFT preview |
| `POST /v1/demo/export-preset/{preset_id}` | Download verified CSV or Zstd Parquet (`422` if `FAIL`) |
| `POST /v1/demo/export-upload` | Upload `.edf` and download verified CSV or Zstd Parquet from memory |
| `GET /v1/tools` | Retrieve MCP & OpenAI/Gemini tool JSON schemas |
| `POST /v1/tools/call` | Execute a tool inside `EMG_WORKSPACE_ROOT` *(disabled in public demo mode)* |
| `GET /v1/telemetry/summary` | Live OpenTelemetry span counts, QC verdict distribution, and avg/p95 latencies |
