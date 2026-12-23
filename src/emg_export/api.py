"""FastAPI REST, Interactive Playground & AI Agent Tool-Calling Gateway for biomedical EMG workflows."""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from emg_export import __version__
from emg_export.agent_tools import AgentToolkit, get_mcp_tool_schemas, get_openai_tool_schemas
from emg_export.demo_service import (
    analyze_recording_for_ui,
    export_recording_bytes,
    get_preset_edf_bytes,
    list_demo_presets,
)
from emg_export.edf_io import read_edf_bytes
from emg_export.exporter import ExportFormat
from emg_export.security import (
    PublicDemoConfig,
    SecurityHeadersMiddleware,
    TokenBucketRateLimiter,
    extract_client_ip,
    redact_header_for_public_demo,
    validate_recording_limits,
)
from emg_export.signal_qc import detect_muscle_activations, verify_recording_quality
from emg_export.telemetry import telemetry

DEFAULT_MAX_UPLOAD_BYTES = int(os.getenv("EMG_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))
_UPLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MB streaming read chunks
_UI_DIR = Path(__file__).resolve().parent / "ui"


class ToolCallRequest(BaseModel):
    tool: str = Field(..., examples=["verify_emg_quality"])
    arguments: dict[str, Any] = Field(default_factory=dict)


class WorkflowRequest(BaseModel):
    file_path: str
    output_path: str | None = None
    output_format: str = Field(default="csv", pattern="^(csv|xlsx|parquet)$")
    powerline_hz: float = Field(default=60.0, gt=0)
    auto_remediate: bool = True


async def _read_upload_bounded(file: UploadFile, max_bytes: int) -> bytes:
    """Stream an uploaded file in chunks and reject payloads exceeding `max_bytes`."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Uploaded EDF file exceeds maximum allowed size of {max_bytes} bytes.",
            )
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded EDF file is empty.")
    return raw


def create_app(
    workspace_root: str | Path | None = None,
    *,
    max_upload_bytes: int | None = None,
    public_demo_mode: bool | None = None,
    rate_limit_per_min: int | None = None,
    max_duration_sec: float | None = None,
    max_total_samples: int | None = None,
) -> FastAPI:
    config = PublicDemoConfig.from_env(
        public_demo_mode=public_demo_mode,
        max_upload_bytes=max_upload_bytes,
        rate_limit_per_min=rate_limit_per_min,
        max_duration_sec=max_duration_sec,
        max_total_samples=max_total_samples,
    )
    root = Path(workspace_root or os.getenv("EMG_WORKSPACE_ROOT") or Path.cwd()).resolve()
    toolkit = AgentToolkit(workspace_root=root)
    rate_limiter = TokenBucketRateLimiter(config.rate_limit_per_min)

    app = FastAPI(
        title="emg_export — Biomedical Signal QC & Agent Tool Gateway",
        version=__version__,
        description=(
            "Agent-ready biomedical EMG (.edf) verification, DSP preprocessing, activation segmentation, "
            "and CSV/Excel/Parquet export API. Exposes OpenAI/MCP tool schemas, interactive Playground UI, "
            "and direct upload endpoints."
        ),
    )

    app.add_middleware(
        SecurityHeadersMiddleware,
        allow_iframe_embed=config.allow_iframe_embed,
    )
    if config.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(config.cors_origins),
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type"],
        )

    if _UI_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_UI_DIR)), name="static")

    def enforce_rate_limit(request: Request) -> None:
        if config.rate_limit_per_min <= 0:
            return
        client_ip = extract_client_ip(request)
        allowed, retry_after = rate_limiter.allow(client_ip)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded for public demo. Please retry shortly.",
                headers={"Retry-After": str(retry_after)},
            )

    @app.get("/", include_in_schema=False)
    def playground_index() -> Response:
        index_file = _UI_DIR / "index.html"
        if index_file.is_file():
            return FileResponse(index_file, media_type="text/html; charset=utf-8")
        return JSONResponse(
            {
                "status": "ok",
                "service": "emg-export-api",
                "version": __version__,
                "docs": "/docs",
            }
        )

    @app.get("/health", tags=["Health"])
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "emg-export-api",
            "version": __version__,
            "workspace_root": "[public-demo-stateless]" if config.public_demo_mode else str(root),
            "public_demo_mode": config.public_demo_mode,
            "tools_available": len(get_mcp_tool_schemas()),
            "max_upload_bytes": config.max_upload_bytes,
            "rate_limit_per_min": config.rate_limit_per_min,
        }

    @app.get("/v1/telemetry/summary", tags=["Observability"])
    def telemetry_summary() -> dict[str, Any]:
        """Return OpenTelemetry-compatible tool-call counts, QC verdict counts, and latency metrics."""
        return telemetry.summary()

    @app.get("/v1/tools", tags=["Agent Integration"])
    def list_agent_tools() -> dict[str, Any]:
        """Return tool definitions in both MCP and OpenAI/Gemini function-calling formats."""
        return {
            "mcp_tools": get_mcp_tool_schemas(),
            "openai_tools": get_openai_tool_schemas(),
        }

    @app.post(
        "/v1/tools/call",
        tags=["Agent Integration"],
        dependencies=[Depends(enforce_rate_limit)],
    )
    def call_agent_tool(payload: ToolCallRequest) -> dict[str, Any]:
        """Universal HTTP tool-call endpoint for external AI agents (LangGraph, CrewAI, n8n, OpenAI)."""
        if config.public_demo_mode:
            raise HTTPException(
                status_code=403,
                detail=(
                    "Workspace path-based tool execution is disabled in public demo mode. "
                    "Use stateless /v1/demo/* or /v1/workflow/upload endpoints instead."
                ),
            )
        try:
            result = toolkit.dispatch(payload.tool, payload.arguments)
            return {"tool": payload.tool, "ok": True, "result": result}
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValueError, KeyError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post(
        "/v1/workflow/verify-and-export",
        tags=["Agent Integration"],
        dependencies=[Depends(enforce_rate_limit)],
    )
    def run_workflow(payload: WorkflowRequest) -> dict[str, Any]:
        """Execute the autonomous verification -> auto-remediation -> export workflow."""
        if config.public_demo_mode:
            raise HTTPException(
                status_code=403,
                detail=(
                    "Server-filesystem workflows are disabled in public demo mode. "
                    "Use /v1/demo/preset/{preset_id} or /v1/workflow/upload instead."
                ),
            )
        try:
            return toolkit.run_verification_workflow(
                file_path=payload.file_path,
                output_path=payload.output_path,
                output_format=payload.output_format,
                powerline_hz=payload.powerline_hz,
                auto_remediate=payload.auto_remediate,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Stateless Interactive Playground Demo Endpoints
    # ------------------------------------------------------------------

    @app.get("/v1/demo/presets", tags=["Interactive Playground"])
    def get_demo_presets() -> dict[str, Any]:
        """List built-in synthetic EMG presets available for 1-click live testing."""
        return {
            "public_demo_mode": config.public_demo_mode,
            "max_upload_bytes": config.max_upload_bytes,
            "max_duration_sec": config.max_duration_sec,
            "presets": list_demo_presets(),
        }

    @app.post(
        "/v1/demo/preset/{preset_id}",
        tags=["Interactive Playground"],
        dependencies=[Depends(enforce_rate_limit)],
    )
    async def run_demo_preset(
        preset_id: str,
        powerline_hz: Annotated[float, Query(gt=0, le=100)] = 60.0,
        auto_remediate: Annotated[bool, Query()] = True,
    ) -> dict[str, Any]:
        """Run QC, burst detection, DSP remediation, and waveform/FFT previews on a synthetic preset."""
        try:
            raw = await asyncio.to_thread(get_preset_edf_bytes, preset_id)
            return await asyncio.to_thread(
                analyze_recording_for_ui,
                raw,
                config=config,
                source_label=f"preset:{preset_id}",
                is_preset=True,
                powerline_hz=powerline_hz,
                auto_remediate=auto_remediate,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post(
        "/v1/demo/analyze-upload",
        tags=["Interactive Playground"],
        dependencies=[Depends(enforce_rate_limit)],
    )
    async def analyze_uploaded_for_ui(
        file: Annotated[UploadFile, File(...)],
        powerline_hz: Annotated[float, Query(gt=0, le=100)] = 60.0,
        auto_remediate: Annotated[bool, Query()] = True,
    ) -> dict[str, Any]:
        """Upload a de-identified `.edf` file for in-memory QC, burst segmentation, and waveform/FFT plots."""
        raw = await _read_upload_bounded(file, config.max_upload_bytes)
        source_label = (
            "uploaded.edf" if config.public_demo_mode else (file.filename or "uploaded.edf")
        )
        try:
            return await asyncio.to_thread(
                analyze_recording_for_ui,
                raw,
                config=config,
                source_label=source_label,
                is_preset=False,
                powerline_hz=powerline_hz,
                auto_remediate=auto_remediate,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post(
        "/v1/demo/export-preset/{preset_id}",
        tags=["Interactive Playground"],
        dependencies=[Depends(enforce_rate_limit)],
    )
    async def export_demo_preset(
        preset_id: str,
        output_format: Annotated[ExportFormat, Query(pattern="^(csv|parquet)$")] = "csv",
        powerline_hz: Annotated[float, Query(gt=0, le=100)] = 60.0,
        auto_remediate: Annotated[bool, Query()] = True,
    ) -> Response:
        """Download verified/remediated CSV or Zstd Parquet for a built-in preset (blocked on FAIL)."""
        try:
            raw = await asyncio.to_thread(get_preset_edf_bytes, preset_id)
            payload, media_type, filename = await asyncio.to_thread(
                export_recording_bytes,
                raw,
                config=config,
                output_format=output_format,
                powerline_hz=powerline_hz,
                auto_remediate=auto_remediate,
            )
            safe_name = f"{preset_id}_{filename}"
            return Response(
                content=payload,
                media_type=media_type,
                headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post(
        "/v1/demo/export-upload",
        tags=["Interactive Playground"],
        dependencies=[Depends(enforce_rate_limit)],
    )
    async def export_demo_upload(
        file: Annotated[UploadFile, File(...)],
        output_format: Annotated[ExportFormat, Query(pattern="^(csv|parquet)$")] = "csv",
        powerline_hz: Annotated[float, Query(gt=0, le=100)] = 60.0,
        auto_remediate: Annotated[bool, Query()] = True,
    ) -> Response:
        """Upload an `.edf` file and download verified/remediated CSV or Zstd Parquet from memory."""
        raw = await _read_upload_bounded(file, config.max_upload_bytes)
        try:
            payload, media_type, filename = await asyncio.to_thread(
                export_recording_bytes,
                raw,
                config=config,
                output_format=output_format,
                powerline_hz=powerline_hz,
                auto_remediate=auto_remediate,
            )
            return Response(
                content=payload,
                media_type=media_type,
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )
        except PermissionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Stateless Direct Upload API Endpoints
    # ------------------------------------------------------------------

    def _verify_bytes_sync(raw: bytes, filename: str | None, powerline_hz: float) -> dict[str, Any]:
        rec = read_edf_bytes(raw)
        validate_recording_limits(rec, config)
        header = rec.header_summary()
        if config.public_demo_mode:
            header = redact_header_for_public_demo(header, is_preset=False)
        return {
            "filename": "uploaded.edf" if config.public_demo_mode else filename,
            "header": header,
            "quality_report": verify_recording_quality(rec, powerline_hz=powerline_hz).to_dict(),
        }

    def _activations_bytes_sync(
        raw: bytes, channel: str | None, threshold_std: float
    ) -> dict[str, Any]:
        rec = read_edf_bytes(raw)
        validate_recording_limits(rec, config)
        target_ch = channel or rec.channels[0].label
        return detect_muscle_activations(rec, channel=target_ch, threshold_std=threshold_std)

    def _workflow_bytes_sync(
        raw: bytes,
        filename: str | None,
        powerline_hz: float,
        auto_remediate: bool,
        output_format: str,
    ) -> dict[str, Any]:
        rec = read_edf_bytes(raw)
        validate_recording_limits(rec, config)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            safe_name = (
                "recording.edf"
                if config.public_demo_mode
                else Path(filename or "recording.edf").name
            )
            edf_file = tmp_dir / safe_name
            edf_file.write_bytes(raw)
            ext = (
                ".xlsx"
                if output_format == "xlsx"
                else (".parquet" if output_format == "parquet" else ".csv")
            )
            local_tk = AgentToolkit(workspace_root=tmp_dir)
            result = local_tk.run_verification_workflow(
                file_path=edf_file.name,
                output_path=f"{edf_file.stem}{ext}",
                output_format=output_format,
                powerline_hz=powerline_hz,
                auto_remediate=auto_remediate,
            )
            if config.public_demo_mode and isinstance(result.get("header"), dict):
                result["header"] = redact_header_for_public_demo(result["header"], is_preset=False)
            return result

    @app.post(
        "/v1/verify",
        tags=["Direct Upload"],
        dependencies=[Depends(enforce_rate_limit)],
    )
    async def verify_uploaded_edf(
        file: Annotated[UploadFile, File(...)],
        powerline_hz: Annotated[float, Query(gt=0)] = 60.0,
    ) -> dict[str, Any]:
        """Upload an `.edf` file directly for non-blocking biomedical quality verification."""
        raw = await _read_upload_bounded(file, config.max_upload_bytes)
        try:
            return await asyncio.to_thread(_verify_bytes_sync, raw, file.filename, powerline_hz)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post(
        "/v1/activations",
        tags=["Direct Upload"],
        dependencies=[Depends(enforce_rate_limit)],
    )
    async def detect_uploaded_activations(
        file: Annotated[UploadFile, File(...)],
        channel: Annotated[str | None, Query()] = None,
        threshold_std: Annotated[float, Query(gt=0)] = 2.0,
    ) -> dict[str, Any]:
        """Upload an `.edf` file and detect EMG muscle activation bursts off the event loop."""
        raw = await _read_upload_bounded(file, config.max_upload_bytes)
        try:
            return await asyncio.to_thread(_activations_bytes_sync, raw, channel, threshold_std)
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post(
        "/v1/workflow/upload",
        tags=["Direct Upload"],
        dependencies=[Depends(enforce_rate_limit)],
    )
    async def workflow_uploaded_edf(
        file: Annotated[UploadFile, File(...)],
        powerline_hz: Annotated[float, Query(gt=0)] = 60.0,
        auto_remediate: Annotated[bool, Query()] = True,
        output_format: Annotated[str, Query(pattern="^(csv|xlsx|parquet)$")] = "csv",
    ) -> dict[str, Any]:
        """Upload an `.edf` file and run the complete autonomous QC + remediation workflow."""
        raw = await _read_upload_bounded(file, config.max_upload_bytes)
        try:
            return await asyncio.to_thread(
                _workflow_bytes_sync,
                raw,
                file.filename,
                powerline_hz,
                auto_remediate,
                output_format,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app


app = create_app()
