"""Sandboxed AI Agent Tool Registry, OpenAI/MCP schemas, and autonomous QC workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from emg_export.edf_io import generate_synthetic_emg_edf, read_edf
from emg_export.exporter import batch_export_directory, export_edf_file
from emg_export.signal_qc import detect_muscle_activations, verify_recording_quality
from emg_export.telemetry import telemetry

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "inspect_edf",
        "description": (
            "Inspect an EDF biomedical recording header, returning patient/recording metadata, "
            "duration, channels, sampling frequencies, and physical amplitude limits."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Path to the .edf file inside workspace.",
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "verify_emg_quality",
        "description": (
            "Run automated biomedical EMG signal quality verification (NaN/Inf, flatline/electrode "
            "disconnect, ADC clipping, DC offset, 50/60 Hz powerline noise PSD, and SNR dB). "
            "Returns a PASS/WARN/FAIL verdict, per-channel diagnostics, and recommended DSP actions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the .edf file."},
                "powerline_hz": {
                    "type": "number",
                    "default": 60.0,
                    "description": "Local mains powerline frequency in Hz (60.0 in Americas, 50.0 in Europe).",
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "detect_muscle_activations",
        "description": (
            "Segment EMG muscle contraction bursts on a channel using a sliding RMS envelope, "
            "returning burst count, onset/offset timestamps, durations, and peak RMS amplitudes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the .edf file."},
                "channel": {"type": "string", "description": "Channel label (e.g. 'EMG_Biceps')."},
                "threshold_std": {
                    "type": "number",
                    "default": 2.0,
                    "description": "Standard deviations above resting baseline to flag activation.",
                },
                "min_duration_ms": {
                    "type": "number",
                    "default": 150.0,
                    "description": "Minimum contiguous activation duration in milliseconds.",
                },
            },
            "required": ["file_path", "channel"],
        },
    },
    {
        "name": "export_edf",
        "description": (
            "Convert an .edf file to CSV, Excel (.xlsx), or Parquet (.parquet) with optional biomedical DSP preprocessing "
            "(DC offset removal, 20-450 Hz bandpass filter, 50/60 Hz notch filter) and pre-export QC gate."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Source .edf file path."},
                "output_path": {
                    "type": "string",
                    "description": "Optional output .csv, .xlsx, or .parquet path.",
                },
                "output_format": {
                    "type": "string",
                    "enum": ["csv", "xlsx", "parquet"],
                    "default": "csv",
                },
                "channels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional subset of channel labels to export.",
                },
                "remove_dc": {"type": "boolean", "default": False},
                "bandpass": {"type": "boolean", "default": False},
                "notch_hz": {
                    "type": "number",
                    "description": "Optional notch filter frequency (50 or 60).",
                },
                "verify_before_export": {"type": "boolean", "default": True},
                "block_on_fail": {"type": "boolean", "default": True},
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "batch_verify_and_export",
        "description": (
            "Verify and export all .edf recordings in a directory, blocking corrupt/flatlined files "
            "and returning a structured per-file audit summary."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_dir": {"type": "string", "description": "Directory containing .edf files."},
                "output_dir": {"type": "string", "description": "Optional destination directory."},
                "output_format": {
                    "type": "string",
                    "enum": ["csv", "xlsx", "parquet"],
                    "default": "csv",
                },
                "remove_dc": {"type": "boolean", "default": False},
                "bandpass": {"type": "boolean", "default": False},
                "notch_hz": {"type": "number"},
                "block_on_fail": {"type": "boolean", "default": True},
                "max_workers": {
                    "type": "integer",
                    "default": 1,
                    "description": "Number of parallel worker processes for multi-file cohorts.",
                },
            },
            "required": ["input_dir"],
        },
    },
    {
        "name": "generate_sample_edf",
        "description": (
            "Generate a realistic 2-channel synthetic surface EMG .edf recording (clean or with an "
            "injected artifact such as powerline_60hz, clipping, flatline, or dc_offset) for testing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_path": {"type": "string", "description": "Destination .edf file path."},
                "duration_sec": {"type": "number", "default": 6.0},
                "sample_rate_hz": {"type": "integer", "default": 1000},
                "artifact": {
                    "type": "string",
                    "enum": ["none", "powerline_60hz", "clipping", "flatline", "dc_offset"],
                    "default": "none",
                },
            },
            "required": ["output_path"],
        },
    },
]


def get_mcp_tool_schemas() -> list[dict[str, Any]]:
    """Return tool schemas formatted for Model Context Protocol (MCP) `tools/list`."""
    return TOOL_DEFINITIONS


def get_openai_tool_schemas() -> list[dict[str, Any]]:
    """Return tool schemas formatted for OpenAI / Gemini / Anthropic function-calling APIs."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["inputSchema"],
            },
        }
        for tool in TOOL_DEFINITIONS
    ]


class AgentToolkit:
    """Executes biomedical tool calls safely inside a configured workspace boundary."""

    def __init__(self, workspace_root: str | Path | None = None) -> None:
        self.workspace_root = Path(workspace_root or Path.cwd()).resolve()

    def _resolve_safe_path(self, raw_path: str | Path) -> Path:
        candidate = Path(raw_path)
        resolved = (
            candidate.resolve()
            if candidate.is_absolute()
            else (self.workspace_root / candidate).resolve()
        )
        try:
            resolved.relative_to(self.workspace_root)
        except ValueError as exc:
            raise PermissionError(
                f"Access denied: path '{raw_path}' is outside workspace '{self.workspace_root}'."
            ) from exc
        return resolved

    def dispatch(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Dispatch a structured agent tool call by name and return a JSON-serializable dict."""
        args = arguments or {}

        with telemetry.span("emg.agent.tool_call", {"emg.tool": tool_name}) as span_attrs:
            result = self._execute_tool(tool_name, args)
            if tool_name == "verify_emg_quality" and "overall_status" in result:
                span_attrs["emg.qc.status"] = str(result["overall_status"])
            elif tool_name == "export_edf" and "exported" in result:
                span_attrs["emg.exported"] = bool(result["exported"])
                span_attrs["emg.qc.status"] = str(result.get("qc_status", "SKIPPED"))
            return result

    def _execute_tool(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name == "inspect_edf":
            path = self._resolve_safe_path(args["file_path"])
            return read_edf(path).header_summary()

        if tool_name == "verify_emg_quality":
            path = self._resolve_safe_path(args["file_path"])
            powerline_hz = float(args.get("powerline_hz", 60.0))
            return verify_recording_quality(read_edf(path), powerline_hz=powerline_hz).to_dict()

        if tool_name == "detect_muscle_activations":
            path = self._resolve_safe_path(args["file_path"])
            rec = read_edf(path)
            return detect_muscle_activations(
                rec,
                channel=str(args["channel"]),
                threshold_std=float(args.get("threshold_std", 2.0)),
                min_duration_ms=float(args.get("min_duration_ms", 150.0)),
            )

        if tool_name == "export_edf":
            src = self._resolve_safe_path(args["file_path"])
            dest = self._resolve_safe_path(args["output_path"]) if args.get("output_path") else None
            res = export_edf_file(
                src,
                dest,
                output_format=args.get("output_format", "csv"),
                channels=args.get("channels"),
                remove_dc=bool(args.get("remove_dc", False)),
                bandpass=bool(args.get("bandpass", False)),
                notch_hz=args.get("notch_hz"),
                verify_before_export=bool(args.get("verify_before_export", True)),
                block_on_fail=bool(args.get("block_on_fail", True)),
            )
            return res.to_dict()

        if tool_name == "batch_verify_and_export":
            in_dir = self._resolve_safe_path(args["input_dir"])
            out_dir = (
                self._resolve_safe_path(args["output_dir"]) if args.get("output_dir") else None
            )
            return batch_export_directory(
                in_dir,
                out_dir,
                output_format=args.get("output_format", "csv"),
                remove_dc=bool(args.get("remove_dc", False)),
                bandpass=bool(args.get("bandpass", False)),
                notch_hz=args.get("notch_hz"),
                block_on_fail=bool(args.get("block_on_fail", True)),
                max_workers=int(args.get("max_workers", 1)),
            )

        if tool_name == "generate_sample_edf":
            out = self._resolve_safe_path(args["output_path"])
            created = generate_synthetic_emg_edf(
                out,
                duration_sec=float(args.get("duration_sec", 6.0)),
                sample_rate_hz=int(args.get("sample_rate_hz", 1000)),
                artifact=args.get("artifact", "none"),
            )
            return {"created_file": str(created), "artifact": args.get("artifact", "none")}

        raise ValueError(
            f"Unknown tool '{tool_name}'. Available: {[t['name'] for t in TOOL_DEFINITIONS]}"
        )

    def run_verification_workflow(
        self,
        file_path: str,
        output_path: str | None = None,
        *,
        output_format: str = "csv",
        powerline_hz: float = 60.0,
        auto_remediate: bool = True,
    ) -> dict[str, Any]:
        """Run an autonomous multi-step agent verification loop with full tool-call trace.

        Steps: inspect_edf -> verify_emg_quality -> (auto-select DSP remediation if WARN, or halt if FAIL)
        -> detect_muscle_activations -> export_edf.
        """
        with telemetry.span(
            "emg.agent.verification_workflow",
            {"emg.file": file_path, "emg.auto_remediate": auto_remediate},
        ) as wf_attrs:
            result = self._run_workflow_steps(
                file_path=file_path,
                output_path=output_path,
                output_format=output_format,
                powerline_hz=powerline_hz,
                auto_remediate=auto_remediate,
            )
            wf_attrs["emg.workflow.status"] = str(result["workflow_status"])
            return result

    def _run_workflow_steps(
        self,
        file_path: str,
        output_path: str | None = None,
        *,
        output_format: str = "csv",
        powerline_hz: float = 60.0,
        auto_remediate: bool = True,
    ) -> dict[str, Any]:
        trace: list[dict[str, Any]] = []

        header = self.dispatch("inspect_edf", {"file_path": file_path})
        trace.append(
            {"step": 1, "tool": "inspect_edf", "status": "ok", "channels": header["num_channels"]}
        )

        qc = self.dispatch(
            "verify_emg_quality",
            {"file_path": file_path, "powerline_hz": powerline_hz},
        )
        trace.append(
            {
                "step": 2,
                "tool": "verify_emg_quality",
                "status": qc["overall_status"],
                "summary": qc["summary"],
            }
        )

        if qc["overall_status"] == "FAIL":
            return {
                "workflow_status": "BLOCKED",
                "reason": qc["summary"],
                "header": header,
                "quality_report": qc,
                "export": None,
                "trace": trace,
            }

        primary_channel = header["channels"][0]["label"]
        activations = self.dispatch(
            "detect_muscle_activations",
            {"file_path": file_path, "channel": primary_channel},
        )
        trace.append(
            {
                "step": 3,
                "tool": "detect_muscle_activations",
                "channel": primary_channel,
                "activation_count": activations["activation_count"],
            }
        )

        rec_pipe = qc["recommended_pipeline"] if auto_remediate else {}
        export_args: dict[str, Any] = {
            "file_path": file_path,
            "output_path": output_path,
            "output_format": output_format,
            "remove_dc": bool(rec_pipe.get("remove_dc", False)),
            "bandpass": bool(rec_pipe.get("bandpass_filter", False)),
            "notch_hz": rec_pipe.get("notch_hz"),
            "verify_before_export": False,  # Already verified in step 2
        }
        export_res = self.dispatch("export_edf", export_args)
        trace.append(
            {
                "step": 4,
                "tool": "export_edf",
                "exported": export_res["exported"],
                "remediation_applied": export_res["preprocessing_applied"],
            }
        )

        return {
            "workflow_status": "REMEDIATED_AND_EXPORTED"
            if qc["overall_status"] == "WARN" and auto_remediate
            else "VERIFIED_AND_EXPORTED",
            "header": header,
            "quality_report": qc,
            "activations": activations,
            "export": export_res,
            "trace": trace,
        }
