# ADR-0001: Pure-Python EDF I/O, Quality-Gated MCP Server, and OpenTelemetry Instrumentation

- **Status:** Accepted
- **Date:** 2026-12-22
- **Author:** José Pedro Cândido Lopes Peres (`PeterYouseph`)

## Context

Surface electromyography (sEMG) recordings in biomedical research and clinical pipelines are commonly stored in the 16-bit binary **European Data Format (EDF)**. Existing tooling often depends on native C bindings (`pyedflib`), lacks automated pre-export signal quality gates (allowing disconnected electrodes or clipped ADC signals into downstream ML datasets), and cannot be safely called by AI agents.

We needed `emg_export` to satisfy four production requirements simultaneously:
1. **Zero C-toolchain friction** across Linux, macOS, Windows, Docker, and cloud sandboxes.
2. **Safety-first biomedical verification** (`PASS` / `WARN` / `FAIL`) that blocks unrecoverable corruption (`flatline`, `clipping`, `NaN/Inf`) while auto-remediating recoverable noise (`50/60 Hz` powerline hum, `DC` drift).
3. **Agent-native interoperability** over both **Model Context Protocol (MCP JSON-RPC 2.0 stdio)** and **HTTP/OpenAI function calling**, strictly confined to a workspace directory sandbox.
4. **Production observability & regression gating** so tool latency, QC verdicts, and agent safety invariants are measured automatically in CI.

## Decision

1. **Pure-Python EDF Binary Engine (`edf_io.py`):** Implement standards-compliant EDF header parsing, 16-bit little-endian quantization/dequantization, and sample-accurate timestamps (`t[k] = k / fs`) using only Python `struct` + `numpy`.
2. **Zero-Phase SciPy DSP & Deterministic QC Gate (`signal_qc.py`, `exporter.py`):** Use `scipy.signal.iirnotch` and 4th-order Butterworth `filtfilt` for zero-phase filtering, and enforce `block_on_fail=True` by default before exporting `.csv`/`.xlsx`.
3. **Sandboxed `AgentToolkit` + Dual MCP/FastAPI Interfaces (`agent_tools.py`, `mcp_server.py`, `api.py`):** Route every tool call through `_resolve_safe_path()` to prevent path traversal outside `workspace_root`, sharing one schema registry across MCP `tools/list` and OpenAI/Gemini `tools=`.
4. **OpenTelemetry-Compatible Telemetry (`telemetry.py`):** Emit structured spans on tool calls, EDF I/O, and QC verdicts via `opentelemetry-sdk` when the optional `[otel]` extra is installed, backed by a bounded in-process span recorder so `/v1/telemetry/summary` and CI evals work with zero external collectors.
5. **Deterministic CI Eval Gate (`evals/mcp_eval.py`):** Gate pull requests on 8 deterministic end-to-end scenarios covering clean exports, 60 Hz/DC auto-remediation, `FAIL` blocking, path-traversal defense, and mixed batch safety.

## Alternatives Considered

- **Wrapping `pyedflib`:** Faster C parsing for gigabyte recordings, but frequently fails pip builds on minimal Alpine/ARM containers and adds binary wheel coupling for typical multi-megabyte sEMG sessions. *(Future path: optional Rust/PyO3 accelerator for ultra-high-channel streaming.)*
- **LLM-in-the-loop CI evals:** Non-deterministic and incurs API costs per PR. Deterministic fixture-based MCP protocol evals guarantee repeatable safety verification on every commit at `$0`.
- **Mandatory OpenTelemetry Collector:** Too heavy for lightweight CLI/desktop researchers. Making `[otel]` an optional extra preserves zero-friction `pip install emg-export` while enabling OTLP export in production deployments.

## Consequences

- **Positive:** Pure-Python wheel builds cleanly on any OS; AI agents cannot leak files outside `workspace_root` or export flatlined/clipped recordings; every tool call is observable via OpenTelemetry or `/v1/telemetry/summary`; CI catches DSP, MCP, and security regressions automatically.
- **Trade-offs:** Pure-Python record iteration is slower than compiled C/Rust on multi-gigabyte continuous multi-hour EDF archives; EDF+ annotation channels (`EDF Annotations`) are not parsed as structured clinical event tables yet.
