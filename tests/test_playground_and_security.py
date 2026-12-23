"""Tests for built-in Web Playground UI, waveform/FFT visualization API, and public-demo security."""

from __future__ import annotations

import io
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from emg_export.api import create_app
from emg_export.edf_io import generate_synthetic_emg_edf


def test_playground_ui_and_security_headers(tmp_path: Path):
    client = TestClient(create_app(workspace_root=tmp_path, public_demo_mode=False))

    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "emg_export" in resp.text
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert "script-src 'self'" in resp.headers["content-security-policy"]
    assert resp.headers["x-frame-options"] == "DENY"

    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200


def test_demo_presets_visualizations_and_safety_gate_exports(tmp_path: Path):
    client = TestClient(create_app(workspace_root=tmp_path, public_demo_mode=True))

    presets_resp = client.get("/v1/demo/presets")
    assert presets_resp.status_code == 200
    preset_ids = {p["id"] for p in presets_resp.json()["presets"]}
    assert preset_ids == {"clean", "powerline_60hz", "dc_offset", "flatline", "clipping"}

    # 60 Hz hum preset -> WARN auto-remediated with waveform & FFT before/after previews
    hum_resp = client.post("/v1/demo/preset/powerline_60hz?powerline_hz=60&auto_remediate=true")
    assert hum_resp.status_code == 200
    body = hum_resp.json()
    assert body["workflow_status"] == "REMEDIATED_AND_READY"
    assert body["export_allowed"] is True
    assert body["remediation_applied"]["notch_hz"] == 60.0
    assert body["post_remediation_quality"]["overall_status"] == "PASS"

    biceps_viz = body["visualizations"]["EMG_Biceps"]
    assert len(biceps_viz["raw_waveform"]["time_s"]) > 50
    assert biceps_viz["processed_waveform"] is not None
    assert len(biceps_viz["raw_psd"]["freqs_hz"]) > 50
    assert biceps_viz["processed_psd"] is not None

    # In-memory Zstd Parquet download succeeds with safe attachment filename
    pq_resp = client.post("/v1/demo/export-preset/powerline_60hz?output_format=parquet")
    assert pq_resp.status_code == 200
    assert (
        'filename="powerline_60hz_emg_verified.parquet"' in pq_resp.headers["content-disposition"]
    )
    df = pd.read_parquet(io.BytesIO(pq_resp.content))
    assert len(df) == 6000
    assert "Time (s)" in df.columns

    # Flatline preset -> FAIL safety gate blocks export with 422
    flat_resp = client.post("/v1/demo/preset/flatline")
    assert flat_resp.status_code == 200
    assert flat_resp.json()["workflow_status"] == "BLOCKED"
    assert flat_resp.json()["export_allowed"] is False

    blocked_export = client.post("/v1/demo/export-preset/flatline?output_format=csv")
    assert blocked_export.status_code == 422
    assert "safety gate" in blocked_export.json()["detail"].lower()


def test_public_demo_mode_blocks_filesystem_endpoints_and_redacts_phi(tmp_path: Path):
    client = TestClient(
        create_app(
            workspace_root=tmp_path,
            public_demo_mode=True,
            max_upload_bytes=2 * 1024 * 1024,
            max_duration_sec=10.0,
            rate_limit_per_min=100,
        )
    )

    health = client.get("/health").json()
    assert health["public_demo_mode"] is True
    assert health["workspace_root"] == "[public-demo-stateless]"

    # Filesystem-mutating endpoints must be blocked with 403
    r_tool = client.post(
        "/v1/tools/call",
        json={"tool": "generate_sample_edf", "arguments": {"output_path": "evil.edf"}},
    )
    assert r_tool.status_code == 403

    r_wf = client.post(
        "/v1/workflow/verify-and-export",
        json={"file_path": "evil.edf"},
    )
    assert r_wf.status_code == 403

    # Upload redacts patient_id in public demo mode and never writes to workspace
    edf_bytes = generate_synthetic_emg_edf(
        tmp_path / "source.edf", duration_sec=4.0, artifact="none"
    ).read_bytes()
    up_resp = client.post(
        "/v1/demo/analyze-upload",
        files={"file": ("patient_john_doe.edf", edf_bytes, "application/octet-stream")},
    )
    assert up_resp.status_code == 200
    assert up_resp.json()["header"]["patient_id"] == "[REDACTED]"
    assert up_resp.json()["source"] == "uploaded.edf"

    # Duration exceeding max_duration_sec is rejected with 400
    long_bytes = generate_synthetic_emg_edf(
        tmp_path / "long.edf", duration_sec=12.0, artifact="none"
    ).read_bytes()
    long_resp = client.post(
        "/v1/demo/analyze-upload",
        files={"file": ("long.edf", long_bytes, "application/octet-stream")},
    )
    assert long_resp.status_code == 400
    assert "duration" in long_resp.json()["detail"].lower()


def test_public_demo_rate_limiter_enforces_429(tmp_path: Path):
    client = TestClient(
        create_app(
            workspace_root=tmp_path,
            public_demo_mode=True,
            rate_limit_per_min=2,
        )
    )

    assert client.post("/v1/demo/preset/clean").status_code == 200
    assert client.post("/v1/demo/preset/clean").status_code == 200
    third = client.post("/v1/demo/preset/clean")
    assert third.status_code == 429
    assert "retry-after" in third.headers
