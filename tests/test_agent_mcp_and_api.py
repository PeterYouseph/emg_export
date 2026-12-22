"""Tests for AI Agent Toolkit, MCP JSON-RPC 2.0 stdio server, sandboxing, and FastAPI gateway."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from emg_export.agent_tools import (
    AgentToolkit,
    get_mcp_tool_schemas,
    get_openai_tool_schemas,
)
from emg_export.api import create_app
from emg_export.edf_io import generate_synthetic_emg_edf
from emg_export.mcp_server import MCPServer


def test_tool_schemas_and_workspace_sandboxing(tmp_path: Path):
    assert len(get_mcp_tool_schemas()) == 6
    openai_tools = get_openai_tool_schemas()
    assert len(openai_tools) == 6
    assert all(t["type"] == "function" for t in openai_tools)

    tk = AgentToolkit(workspace_root=tmp_path)
    with pytest.raises(PermissionError, match="outside workspace"):
        tk.dispatch("inspect_edf", {"file_path": "../../etc/passwd"})


def test_autonomous_verification_workflow_remediates_and_blocks(tmp_path: Path):
    tk = AgentToolkit(workspace_root=tmp_path)

    # 1. Clean file -> verified & exported without extra filtering
    tk.dispatch("generate_sample_edf", {"output_path": "clean.edf", "artifact": "none"})
    wf_clean = tk.run_verification_workflow("clean.edf", "clean.csv")
    assert wf_clean["workflow_status"] == "VERIFIED_AND_EXPORTED"
    assert wf_clean["activations"]["activation_count"] == 2
    assert (tmp_path / "clean.csv").exists()

    # 2. Powerline 60 Hz hum -> auto-remediated with 60 Hz notch + bandpass
    tk.dispatch("generate_sample_edf", {"output_path": "hum.edf", "artifact": "powerline_60hz"})
    wf_hum = tk.run_verification_workflow("hum.edf", "hum_clean.csv")
    assert wf_hum["workflow_status"] == "REMEDIATED_AND_EXPORTED"
    assert wf_hum["export"]["preprocessing_applied"]["notch_hz"] == 60.0
    assert (tmp_path / "hum_clean.csv").exists()

    # 3. Flatlined channel -> blocked cleanly
    tk.dispatch("generate_sample_edf", {"output_path": "flat.edf", "artifact": "flatline"})
    wf_flat = tk.run_verification_workflow("flat.edf", "flat.csv")
    assert wf_flat["workflow_status"] == "BLOCKED"
    assert wf_flat["export"] is None
    assert not (tmp_path / "flat.csv").exists()


def test_mcp_jsonrpc_server_handshake_and_tool_calls(tmp_path: Path):
    server = MCPServer(AgentToolkit(workspace_root=tmp_path))

    init_resp = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "emg-export-mcp"

    assert server.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}

    tools_resp = server.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert len(tools_resp["result"]["tools"]) == 6

    gen_resp = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "generate_sample_edf",
                "arguments": {"output_path": "mcp_demo.edf", "artifact": "none"},
            },
        }
    )
    assert gen_resp["result"]["isError"] is False

    qc_resp = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "verify_emg_quality", "arguments": {"file_path": "mcp_demo.edf"}},
        }
    )
    assert qc_resp["result"]["isError"] is False
    assert qc_resp["result"]["structuredContent"]["overall_status"] == "PASS"

    bad_method = server.handle_request({"jsonrpc": "2.0", "id": 6, "method": "nonexistent"})
    assert bad_method["error"]["code"] == -32601


def test_fastapi_agent_gateway_and_upload_endpoints(tmp_path: Path):
    client = TestClient(create_app(workspace_root=tmp_path))

    assert client.get("/health").status_code == 200
    tools_resp = client.get("/v1/tools")
    assert tools_resp.status_code == 200
    assert len(tools_resp.json()["openai_tools"]) == 6

    # Tool-call gateway via HTTP
    gen = client.post(
        "/v1/tools/call",
        json={
            "tool": "generate_sample_edf",
            "arguments": {"output_path": "api.edf", "artifact": "none"},
        },
    )
    assert gen.status_code == 200
    assert gen.json()["ok"] is True

    wf = client.post(
        "/v1/workflow/verify-and-export",
        json={"file_path": "api.edf", "output_path": "api.csv"},
    )
    assert wf.status_code == 200
    assert wf.json()["workflow_status"] == "VERIFIED_AND_EXPORTED"

    # Direct file upload endpoints
    edf_bytes = generate_synthetic_emg_edf(
        tmp_path / "up.edf", artifact="powerline_60hz"
    ).read_bytes()
    ver_up = client.post(
        "/v1/verify",
        files={"file": ("up.edf", edf_bytes, "application/octet-stream")},
    )
    assert ver_up.status_code == 200
    assert ver_up.json()["quality_report"]["overall_status"] == "WARN"

    act_up = client.post(
        "/v1/activations",
        files={"file": ("up.edf", edf_bytes, "application/octet-stream")},
    )
    assert act_up.status_code == 200
    assert act_up.json()["activation_count"] >= 1

    wf_up = client.post(
        "/v1/workflow/upload",
        files={"file": ("up.edf", edf_bytes, "application/octet-stream")},
    )
    assert wf_up.status_code == 200
    assert wf_up.json()["workflow_status"] == "REMEDIATED_AND_EXPORTED"
