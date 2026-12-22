"""FastAPI REST & AI Agent Tool-Calling Gateway for biomedical EMG workflows."""

import asyncio
import os
import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from emg_export import __version__
from emg_export.agent_tools import AgentToolkit, get_mcp_tool_schemas, get_openai_tool_schemas
from emg_export.edf_io import read_edf_bytes
from emg_export.signal_qc import detect_muscle_activations, verify_recording_quality
from emg_export.telemetry import telemetry

DEFAULT_MAX_UPLOAD_BYTES = int(os.getenv("EMG_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))
_UPLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MB streaming read chunks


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
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
) -> FastAPI:
    root = Path(workspace_root or os.getenv("EMG_WORKSPACE_ROOT") or Path.cwd()).resolve()
    toolkit = AgentToolkit(workspace_root=root)

    app = FastAPI(
        title="emg_export — Biomedical Signal QC & Agent Tool Gateway",
        version=__version__,
        description=(
            "Agent-ready biomedical EMG (.edf) verification, DSP preprocessing, activation segmentation, "
            "and CSV/Excel/Parquet export API. Exposes OpenAI/MCP tool schemas and direct upload endpoints."
        ),
    )

    @app.get("/", tags=["Health"])
    @app.get("/health", tags=["Health"])
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "emg-export-api",
            "version": __version__,
            "workspace_root": str(root),
            "tools_available": len(get_mcp_tool_schemas()),
            "max_upload_bytes": max_upload_bytes,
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

    @app.post("/v1/tools/call", tags=["Agent Integration"])
    def call_agent_tool(payload: ToolCallRequest) -> dict[str, Any]:
        """Universal HTTP tool-call endpoint for external AI agents (LangGraph, CrewAI, n8n, OpenAI)."""
        try:
            result = toolkit.dispatch(payload.tool, payload.arguments)
            return {"tool": payload.tool, "ok": True, "result": result}
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValueError, KeyError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/workflow/verify-and-export", tags=["Agent Integration"])
    def run_workflow(payload: WorkflowRequest) -> dict[str, Any]:
        """Execute the autonomous verification -> auto-remediation -> export workflow."""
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

    def _verify_bytes_sync(raw: bytes, filename: str | None, powerline_hz: float) -> dict[str, Any]:
        rec = read_edf_bytes(raw)
        return {
            "filename": filename,
            "header": rec.header_summary(),
            "quality_report": verify_recording_quality(rec, powerline_hz=powerline_hz).to_dict(),
        }

    def _activations_bytes_sync(
        raw: bytes, channel: str | None, threshold_std: float
    ) -> dict[str, Any]:
        rec = read_edf_bytes(raw)
        target_ch = channel or rec.channels[0].label
        return detect_muscle_activations(rec, channel=target_ch, threshold_std=threshold_std)

    def _workflow_bytes_sync(
        raw: bytes,
        filename: str | None,
        powerline_hz: float,
        auto_remediate: bool,
        output_format: str,
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            edf_file = tmp_dir / (Path(filename or "recording.edf").name)
            edf_file.write_bytes(raw)
            ext = (
                ".xlsx"
                if output_format == "xlsx"
                else (".parquet" if output_format == "parquet" else ".csv")
            )
            local_tk = AgentToolkit(workspace_root=tmp_dir)
            return local_tk.run_verification_workflow(
                file_path=edf_file.name,
                output_path=f"{edf_file.stem}{ext}",
                output_format=output_format,
                powerline_hz=powerline_hz,
                auto_remediate=auto_remediate,
            )

    @app.post("/v1/verify", tags=["Direct Upload"])
    async def verify_uploaded_edf(
        file: Annotated[UploadFile, File(...)],
        powerline_hz: Annotated[float, Query(gt=0)] = 60.0,
    ) -> dict[str, Any]:
        """Upload an `.edf` file directly for non-blocking biomedical quality verification."""
        raw = await _read_upload_bounded(file, max_upload_bytes)
        try:
            return await asyncio.to_thread(_verify_bytes_sync, raw, file.filename, powerline_hz)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/activations", tags=["Direct Upload"])
    async def detect_uploaded_activations(
        file: Annotated[UploadFile, File(...)],
        channel: Annotated[str | None, Query()] = None,
        threshold_std: Annotated[float, Query(gt=0)] = 2.0,
    ) -> dict[str, Any]:
        """Upload an `.edf` file and detect EMG muscle activation bursts off the event loop."""
        raw = await _read_upload_bounded(file, max_upload_bytes)
        try:
            return await asyncio.to_thread(_activations_bytes_sync, raw, channel, threshold_std)
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/workflow/upload", tags=["Direct Upload"])
    async def workflow_uploaded_edf(
        file: Annotated[UploadFile, File(...)],
        powerline_hz: Annotated[float, Query(gt=0)] = 60.0,
        auto_remediate: Annotated[bool, Query()] = True,
        output_format: Annotated[str, Query(pattern="^(csv|xlsx|parquet)$")] = "csv",
    ) -> dict[str, Any]:
        """Upload an `.edf` file and run the complete autonomous QC + remediation workflow."""
        raw = await _read_upload_bounded(file, max_upload_bytes)
        return await asyncio.to_thread(
            _workflow_bytes_sync,
            raw,
            file.filename,
            powerline_hz,
            auto_remediate,
            output_format,
        )

    return app


app = create_app()
