"""FastAPI REST & AI Agent Tool-Calling Gateway for biomedical EMG workflows."""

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


class ToolCallRequest(BaseModel):
    tool: str = Field(..., examples=["verify_emg_quality"])
    arguments: dict[str, Any] = Field(default_factory=dict)


class WorkflowRequest(BaseModel):
    file_path: str
    output_path: str | None = None
    output_format: str = Field(default="csv", pattern="^(csv|xlsx)$")
    powerline_hz: float = Field(default=60.0, gt=0)
    auto_remediate: bool = True


def create_app(workspace_root: str | Path | None = None) -> FastAPI:
    root = Path(workspace_root or os.getenv("EMG_WORKSPACE_ROOT") or Path.cwd()).resolve()
    toolkit = AgentToolkit(workspace_root=root)

    app = FastAPI(
        title="emg_export — Biomedical Signal QC & Agent Tool Gateway",
        version=__version__,
        description=(
            "Agent-ready biomedical EMG (.edf) verification, DSP preprocessing, activation segmentation, "
            "and CSV/Excel export API. Exposes OpenAI/MCP tool schemas and direct upload endpoints."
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

    @app.post("/v1/verify", tags=["Direct Upload"])
    async def verify_uploaded_edf(
        file: Annotated[UploadFile, File(...)],
        powerline_hz: Annotated[float, Query(gt=0)] = 60.0,
    ) -> dict[str, Any]:
        """Upload an `.edf` file directly for immediate biomedical quality verification."""
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded EDF file is empty.")
        try:
            rec = read_edf_bytes(raw)
            return {
                "filename": file.filename,
                "header": rec.header_summary(),
                "quality_report": verify_recording_quality(
                    rec, powerline_hz=powerline_hz
                ).to_dict(),
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/activations", tags=["Direct Upload"])
    async def detect_uploaded_activations(
        file: Annotated[UploadFile, File(...)],
        channel: Annotated[str | None, Query()] = None,
        threshold_std: Annotated[float, Query(gt=0)] = 2.0,
    ) -> dict[str, Any]:
        """Upload an `.edf` file and detect EMG muscle activation bursts."""
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded EDF file is empty.")
        try:
            rec = read_edf_bytes(raw)
            target_ch = channel or rec.channels[0].label
            return detect_muscle_activations(rec, channel=target_ch, threshold_std=threshold_std)
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/v1/workflow/upload", tags=["Direct Upload"])
    async def workflow_uploaded_edf(
        file: Annotated[UploadFile, File(...)],
        powerline_hz: Annotated[float, Query(gt=0)] = 60.0,
        auto_remediate: Annotated[bool, Query()] = True,
    ) -> dict[str, Any]:
        """Upload an `.edf` file and run the complete autonomous QC + remediation workflow in a sandbox."""
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded EDF file is empty.")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            edf_file = tmp_dir / (Path(file.filename or "recording.edf").name)
            edf_file.write_bytes(raw)
            local_tk = AgentToolkit(workspace_root=tmp_dir)
            return local_tk.run_verification_workflow(
                file_path=edf_file.name,
                output_path=f"{edf_file.stem}.csv",
                powerline_hz=powerline_hz,
                auto_remediate=auto_remediate,
            )

    return app


app = create_app()
