"""Tests for OpenTelemetry-compatible span recording and deterministic MCP eval suite."""

from pathlib import Path

from fastapi.testclient import TestClient

from emg_export.agent_tools import AgentToolkit
from emg_export.api import create_app
from emg_export.telemetry import telemetry


def test_telemetry_captures_tool_calls_verdicts_and_errors(tmp_path: Path):
    telemetry.reset()
    tk = AgentToolkit(workspace_root=tmp_path)

    tk.dispatch("generate_sample_edf", {"output_path": "ok.edf", "artifact": "none"})
    tk.dispatch("generate_sample_edf", {"output_path": "flat.edf", "artifact": "flatline"})
    tk.dispatch("verify_emg_quality", {"file_path": "ok.edf"})
    tk.dispatch("verify_emg_quality", {"file_path": "flat.edf"})

    try:
        tk.dispatch("inspect_edf", {"file_path": "../../etc/passwd"})
    except PermissionError:
        pass

    summary = telemetry.summary()
    assert summary["total_spans"] >= 5
    assert summary["error_spans"] == 1
    assert summary["tool_call_counts"]["verify_emg_quality"] == 2
    assert summary["qc_verdicts"]["PASS"] >= 1
    assert summary["qc_verdicts"]["FAIL"] >= 1
    assert "verify_emg_quality" in summary["latency_by_tool_ms"]

    recent = telemetry.recent_spans(limit=10)
    assert len(recent) >= 5
    assert any(s["status"] == "ERROR" and s["error"] for s in recent)


def test_fastapi_telemetry_summary_endpoint(tmp_path: Path):
    telemetry.reset()
    client = TestClient(create_app(workspace_root=tmp_path))

    client.post(
        "/v1/tools/call",
        json={
            "tool": "generate_sample_edf",
            "arguments": {"output_path": "tel.edf", "artifact": "none"},
        },
    )
    client.post(
        "/v1/tools/call",
        json={"tool": "verify_emg_quality", "arguments": {"file_path": "tel.edf"}},
    )

    resp = client.get("/v1/telemetry/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "emg-export"
    assert body["tool_call_counts"]["verify_emg_quality"] == 1
    assert body["qc_verdicts"]["PASS"] >= 1


def test_deterministic_mcp_eval_suite_passes_all_scenarios():
    from evals.mcp_eval import run_eval_suite

    report = run_eval_suite()
    assert report["total_cases"] == 8
    assert report["passed_cases"] == 8
    assert report["pass_rate"] == 1.0
    assert report["telemetry_spans_captured"] > 0
    assert all(rate == 1.0 for rate in report["category_pass_rates"].values())
