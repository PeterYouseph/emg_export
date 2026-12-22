"""Tests for emg_export scalability: Parquet output, parallel batching, and bounded uploads."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from emg_export.api import create_app
from emg_export.edf_io import generate_synthetic_emg_edf
from emg_export.exporter import batch_export_directory, export_edf_file


def test_parquet_export_roundtrip_and_compression_vs_csv(tmp_path: Path):
    edf = generate_synthetic_emg_edf(
        tmp_path / "cohort_01.edf", duration_sec=6.0, sample_rate_hz=1000
    )

    csv_res = export_edf_file(edf, tmp_path / "cohort_01.csv", output_format="csv", bandpass=True)
    pq_res = export_edf_file(
        edf, tmp_path / "cohort_01.parquet", output_format="parquet", bandpass=True
    )

    assert csv_res.exported is True
    assert pq_res.exported is True
    assert pq_res.rows_exported == csv_res.rows_exported == 6000

    pq_df = pd.read_parquet(tmp_path / "cohort_01.parquet")
    assert list(pq_df.columns)[0] == "Time (s)"
    assert len(pq_df) == 6000
    assert (tmp_path / "cohort_01.parquet").stat().st_size < (
        tmp_path / "cohort_01.csv"
    ).stat().st_size


def test_parallel_batch_export_matches_serial_order_and_counts(tmp_path: Path):
    in_dir = tmp_path / "in"
    in_dir.mkdir()
    for idx in range(4):
        artifact = "flatline" if idx == 3 else "none"
        generate_synthetic_emg_edf(
            in_dir / f"rec_{idx:02d}.edf", duration_sec=2.0, artifact=artifact
        )

    serial = batch_export_directory(
        in_dir, tmp_path / "out_serial", output_format="parquet", max_workers=1
    )
    parallel = batch_export_directory(
        in_dir, tmp_path / "out_parallel", output_format="parquet", max_workers=2
    )

    assert serial["total_files"] == parallel["total_files"] == 4
    assert serial["exported_count"] == parallel["exported_count"] == 3
    assert serial["blocked_count"] == parallel["blocked_count"] == 1
    assert parallel["workers_used"] == 2
    assert [Path(r["source_file"]).name for r in serial["results"]] == [
        Path(r["source_file"]).name for r in parallel["results"]
    ]


def test_api_enforces_upload_size_limit_and_offloads_dsp(tmp_path: Path):
    edf = generate_synthetic_emg_edf(tmp_path / "sample.edf", duration_sec=2.0)
    raw = edf.read_bytes()

    # Tiny cap triggers 413 Payload Too Large
    small_app = create_app(workspace_root=tmp_path, max_upload_bytes=128)
    small_client = TestClient(small_app)
    rejected = small_client.post(
        "/v1/verify",
        files={"file": ("sample.edf", raw, "application/octet-stream")},
    )
    assert rejected.status_code == 413

    # Generous cap succeeds cleanly via asyncio.to_thread
    ok_app = create_app(workspace_root=tmp_path, max_upload_bytes=10 * 1024 * 1024)
    ok_client = TestClient(ok_app)
    ok = ok_client.post(
        "/v1/verify",
        files={"file": ("sample.edf", raw, "application/octet-stream")},
    )
    assert ok.status_code == 200
    assert ok.json()["quality_report"]["overall_status"] == "PASS"
