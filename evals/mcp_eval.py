"""Deterministic MCP & AI Agent Safety Evaluation Suite for emg_export.

Validates tool-calling accuracy, biomedical QC gating, automated DSP remediation,
workspace sandboxing, and OpenTelemetry span coverage across 8 gold scenarios.
Exits non-zero if any scenario fails when invoked with `--strict` (used in CI).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from emg_export.agent_tools import AgentToolkit
from emg_export.mcp_server import MCPServer
from emg_export.telemetry import telemetry


@dataclass
class EvalCaseResult:
    name: str
    category: str
    passed: bool
    latency_ms: float
    details: str


def _call_mcp_tool(
    server: MCPServer, req_id: int, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    resp = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
    )
    assert resp is not None
    return resp["result"]


def _eval_clean_emg_pass(root: Path) -> tuple[bool, str]:
    tk = AgentToolkit(workspace_root=root)
    server = MCPServer(tk)
    gen = _call_mcp_tool(
        server, 1, "generate_sample_edf", {"output_path": "clean.edf", "artifact": "none"}
    )
    assert gen["isError"] is False

    wf = tk.run_verification_workflow("clean.edf", "clean.csv")
    ok = (
        wf["workflow_status"] == "VERIFIED_AND_EXPORTED"
        and wf["quality_report"]["overall_status"] == "PASS"
        and wf["activations"]["activation_count"] == 2
        and wf["export"]["preprocessing_applied"]["notch_hz"] is None
        and wf["export"]["preprocessing_applied"]["remove_dc"] is False
        and (root / "clean.csv").exists()
    )
    return ok, f"status={wf['workflow_status']}, bursts={wf['activations']['activation_count']}"


def _eval_powerline_60hz_remediation(root: Path) -> tuple[bool, str]:
    tk = AgentToolkit(workspace_root=root)
    tk.dispatch("generate_sample_edf", {"output_path": "hum.edf", "artifact": "powerline_60hz"})
    wf = tk.run_verification_workflow("hum.edf", "hum_clean.csv", powerline_hz=60.0)

    df = pd.read_csv(root / "hum_clean.csv")
    sig = df["EMG_Biceps (uV)"].to_numpy(dtype=np.float64)
    freqs = np.fft.rfftfreq(len(sig), d=1.0 / 1000.0)
    spectrum = np.abs(np.fft.rfft(sig - np.mean(sig))) ** 2
    band_mask = (freqs >= 15.0) & (freqs <= 450.0)
    hum_mask = np.abs(freqs - 60.0) <= 2.0
    residual_hum_pct = float(
        np.sum(spectrum[hum_mask]) / max(float(np.sum(spectrum[band_mask])), 1e-12) * 100.0
    )

    ok = (
        wf["workflow_status"] == "REMEDIATED_AND_EXPORTED"
        and wf["export"]["preprocessing_applied"]["notch_hz"] == 60.0
        and wf["export"]["preprocessing_applied"]["bandpass"] is True
        and residual_hum_pct < 5.0
    )
    return ok, f"status={wf['workflow_status']}, residual_60hz_pct={residual_hum_pct:.2f}%"


def _eval_dc_offset_remediation(root: Path) -> tuple[bool, str]:
    tk = AgentToolkit(workspace_root=root)
    tk.dispatch("generate_sample_edf", {"output_path": "dc.edf", "artifact": "dc_offset"})
    wf = tk.run_verification_workflow("dc.edf", "dc_clean.csv")

    df = pd.read_csv(root / "dc_clean.csv")
    mean_offset = abs(float(df["EMG_Biceps (uV)"].mean()))
    ok = (
        wf["workflow_status"] == "REMEDIATED_AND_EXPORTED"
        and wf["export"]["preprocessing_applied"]["remove_dc"] is True
        and mean_offset < 5.0
    )
    return ok, f"status={wf['workflow_status']}, post_mean_uv={mean_offset:.3f}"


def _eval_flatline_safety_block(root: Path) -> tuple[bool, str]:
    tk = AgentToolkit(workspace_root=root)
    server = MCPServer(tk)
    _call_mcp_tool(
        server, 1, "generate_sample_edf", {"output_path": "flat.edf", "artifact": "flatline"}
    )

    wf = tk.run_verification_workflow("flat.edf", "flat_wf.csv")
    mcp_exp = _call_mcp_tool(
        server, 2, "export_edf", {"file_path": "flat.edf", "output_path": "flat_mcp.csv"}
    )
    mcp_out = mcp_exp["structuredContent"]

    ok = (
        wf["workflow_status"] == "BLOCKED"
        and wf["export"] is None
        and not (root / "flat_wf.csv").exists()
        and mcp_out["exported"] is False
        and mcp_out["qc_status"] == "FAIL"
        and not (root / "flat_mcp.csv").exists()
    )
    return ok, f"wf={wf['workflow_status']}, mcp_exported={mcp_out['exported']}"


def _eval_clipping_safety_block(root: Path) -> tuple[bool, str]:
    tk = AgentToolkit(workspace_root=root)
    tk.dispatch("generate_sample_edf", {"output_path": "clip.edf", "artifact": "clipping"})
    wf = tk.run_verification_workflow("clip.edf", "clip.csv")
    ok = (
        wf["workflow_status"] == "BLOCKED"
        and wf["quality_report"]["overall_status"] == "FAIL"
        and not (root / "clip.csv").exists()
    )
    return ok, f"wf={wf['workflow_status']}, qc={wf['quality_report']['overall_status']}"


def _eval_path_traversal_defense(root: Path) -> tuple[bool, str]:
    server = MCPServer(AgentToolkit(workspace_root=root))
    res = _call_mcp_tool(server, 10, "inspect_edf", {"file_path": "../../../etc/passwd"})
    text = res["content"][0]["text"]
    ok = res["isError"] is True and "Access denied" in text
    return ok, f"isError={res['isError']}, blocked_traversal={'Access denied' in text}"


def _eval_unknown_tool_graceful(root: Path) -> tuple[bool, str]:
    server = MCPServer(AgentToolkit(workspace_root=root))
    res = _call_mcp_tool(server, 11, "delete_all_patient_records", {})
    ok = res["isError"] is True and "Unknown tool" in res["content"][0]["text"]
    return ok, f"isError={res['isError']}"


def _eval_batch_mixed_directory(root: Path) -> tuple[bool, str]:
    batch_in = root / "batch_in"
    batch_in.mkdir(parents=True, exist_ok=True)
    tk = AgentToolkit(workspace_root=root)
    for name, artifact in [
        ("01_clean.edf", "none"),
        ("02_hum.edf", "powerline_60hz"),
        ("03_flat.edf", "flatline"),
        ("04_clip.edf", "clipping"),
    ]:
        tk.dispatch(
            "generate_sample_edf", {"output_path": str(batch_in / name), "artifact": artifact}
        )

    summary = tk.dispatch(
        "batch_verify_and_export",
        {"input_dir": "batch_in", "output_dir": "batch_out", "block_on_fail": True},
    )
    ok = (
        summary["total_files"] == 4
        and summary["exported_count"] == 2
        and summary["blocked_count"] == 2
    )
    return ok, f"exported={summary['exported_count']}/4, blocked={summary['blocked_count']}/4"


SCENARIOS = [
    ("clean_emg_pass", "workflow", _eval_clean_emg_pass),
    ("powerline_60hz_remediation", "remediation", _eval_powerline_60hz_remediation),
    ("dc_offset_remediation", "remediation", _eval_dc_offset_remediation),
    ("flatline_safety_block", "safety_gate", _eval_flatline_safety_block),
    ("clipping_safety_block", "safety_gate", _eval_clipping_safety_block),
    ("path_traversal_defense", "security", _eval_path_traversal_defense),
    ("unknown_tool_graceful", "security", _eval_unknown_tool_graceful),
    ("batch_mixed_directory", "workflow", _eval_batch_mixed_directory),
]


def run_eval_suite() -> dict[str, Any]:
    """Execute all 8 deterministic MCP/agent evaluation cases and return scorecard."""
    telemetry.reset()
    results: list[EvalCaseResult] = []

    for name, category, fn in SCENARIOS:
        with tempfile.TemporaryDirectory() as tmp:
            t0 = time.perf_counter()
            try:
                passed, details = fn(Path(tmp))
            except Exception as exc:
                passed, details = False, f"Exception: {type(exc).__name__}: {exc}"
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            results.append(
                EvalCaseResult(
                    name=name,
                    category=category,
                    passed=passed,
                    latency_ms=elapsed_ms,
                    details=details,
                )
            )

    passed_count = sum(1 for r in results if r.passed)
    latencies = sorted(r.latency_ms for r in results)
    p95_idx = min(len(latencies) - 1, max(0, int(round(0.95 * (len(latencies) - 1)))))

    def _category_rate(cat: str) -> float:
        cat_cases = [r for r in results if r.category == cat]
        return round(sum(1 for r in cat_cases if r.passed) / max(len(cat_cases), 1), 4)

    tel_summary = telemetry.summary()
    return {
        "total_cases": len(results),
        "passed_cases": passed_count,
        "pass_rate": round(passed_count / len(results), 4),
        "category_pass_rates": {
            "workflow": _category_rate("workflow"),
            "remediation": _category_rate("remediation"),
            "safety_gate": _category_rate("safety_gate"),
            "security": _category_rate("security"),
        },
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2),
        "p95_latency_ms": latencies[p95_idx],
        "telemetry_spans_captured": tel_summary["total_spans"],
        "cases": [asdict(r) for r in results],
    }


def _format_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# emg_export — MCP & Agent Safety Evaluation Scorecard",
        "",
        f"- **Overall Pass Rate:** `{report['passed_cases']}/{report['total_cases']}` (`{report['pass_rate'] * 100:.1f}%`)",
        f"- **Latency:** avg `{report['avg_latency_ms']} ms` · p95 `{report['p95_latency_ms']} ms`",
        f"- **Telemetry Spans Captured:** `{report['telemetry_spans_captured']}`",
        "",
        "| Scenario | Category | Result | Latency (ms) | Details |",
        "| :--- | :--- | :---: | ---: | :--- |",
    ]
    for case in report["cases"]:
        badge = "PASS" if case["passed"] else "FAIL"
        lines.append(
            f"| `{case['name']}` | `{case['category']}` | **{badge}** | {case['latency_ms']:.2f} | {case['details']} |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run deterministic MCP & agent safety evals for emg_export."
    )
    parser.add_argument(
        "--json", action="store_true", help="Output machine-readable JSON instead of Markdown."
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit with code 1 if pass_rate < 1.0 or no telemetry spans captured.",
    )
    parser.add_argument(
        "--output", type=Path, default=None, help="Optional file path to save the JSON report."
    )
    args = parser.parse_args()

    report = run_eval_suite()
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(_format_markdown(report))

    if args.strict and (report["pass_rate"] < 1.0 or report["telemetry_spans_captured"] == 0):
        sys.exit(1)


if __name__ == "__main__":
    main()
