"""Unit tests for EDF binary I/O, biomedical signal quality verification, DSP, and export."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from emg_export.edf_io import generate_synthetic_emg_edf, read_edf
from emg_export.exporter import export_edf_file, recording_to_dataframe
from emg_export.signal_qc import (
    detect_muscle_activations,
    preprocess_emg,
    verify_recording_quality,
)


def test_edf_roundtrip_and_sample_accurate_timestamps(tmp_path: Path):
    edf_path = generate_synthetic_emg_edf(
        tmp_path / "clean.edf", duration_sec=4.0, sample_rate_hz=1000
    )
    rec = read_edf(edf_path)
    assert rec.duration_sec == 4.0
    assert [c.label for c in rec.channels] == ["EMG_Biceps", "EMG_Triceps"]

    df = recording_to_dataframe(rec)
    assert len(df) == 4000
    assert df["Time (s)"].iloc[0] == 0.0
    # Exact sample spacing 1/1000 s (fixes original linspace off-by-one drift)
    assert df["Time (s)"].iloc[1] == pytest.approx(0.001)
    assert df["Time (s)"].iloc[-1] == pytest.approx(3.999)


def test_signal_qc_detects_clean_warn_and_fail_artifacts(tmp_path: Path):
    clean_edf = generate_synthetic_emg_edf(tmp_path / "clean.edf", artifact="none")
    qc_clean = verify_recording_quality(read_edf(clean_edf))
    assert qc_clean.overall_status == "PASS"

    hum_edf = generate_synthetic_emg_edf(tmp_path / "hum.edf", artifact="powerline_60hz")
    qc_hum = verify_recording_quality(read_edf(hum_edf), powerline_hz=60.0)
    assert qc_hum.overall_status == "WARN"
    assert qc_hum.recommended_pipeline["notch_hz"] == 60.0

    dc_edf = generate_synthetic_emg_edf(tmp_path / "dc.edf", artifact="dc_offset")
    qc_dc = verify_recording_quality(read_edf(dc_edf))
    assert qc_dc.overall_status == "WARN"
    assert qc_dc.recommended_pipeline["remove_dc"] is True

    flat_edf = generate_synthetic_emg_edf(tmp_path / "flat.edf", artifact="flatline")
    qc_flat = verify_recording_quality(read_edf(flat_edf))
    assert qc_flat.overall_status == "FAIL"

    clip_edf = generate_synthetic_emg_edf(tmp_path / "clip.edf", artifact="clipping")
    qc_clip = verify_recording_quality(read_edf(clip_edf))
    assert qc_clip.overall_status == "FAIL"


def test_notch_filter_reduces_powerline_interference(tmp_path: Path):
    hum_edf = generate_synthetic_emg_edf(tmp_path / "hum.edf", artifact="powerline_60hz")
    rec = read_edf(hum_edf)
    raw = rec.signals["EMG_Biceps"]
    filtered = preprocess_emg(raw, 1000.0, remove_dc=True, notch_hz=60.0, bandpass=True)

    # Check 60 Hz FFT bin power drops dramatically after notch filtering
    freqs = np.fft.rfftfreq(len(raw), d=1.0 / 1000.0)
    idx_60 = int(np.argmin(np.abs(freqs - 60.0)))
    raw_60 = float(np.abs(np.fft.rfft(raw))[idx_60])
    filt_60 = float(np.abs(np.fft.rfft(filtered))[idx_60])
    assert filt_60 < raw_60 * 0.05


def test_muscle_activation_burst_detection(tmp_path: Path):
    edf_path = generate_synthetic_emg_edf(
        tmp_path / "bursts.edf", duration_sec=6.0, artifact="none"
    )
    rec = read_edf(edf_path)
    result = detect_muscle_activations(rec, channel="EMG_Biceps")
    # Synthetic Biceps has 2 distinct contraction windows: [1.0, 2.2] and [3.5, 4.8]
    assert result["activation_count"] == 2
    assert 0.8 <= result["activations"][0]["onset_sec"] <= 1.2
    assert 3.3 <= result["activations"][1]["onset_sec"] <= 3.7


def test_quality_gated_export_blocks_fail_and_exports_csv_xlsx(tmp_path: Path):
    flat_edf = generate_synthetic_emg_edf(tmp_path / "flat.edf", artifact="flatline")
    blocked = export_edf_file(
        flat_edf, tmp_path / "flat.csv", verify_before_export=True, block_on_fail=True
    )
    assert blocked.exported is False
    assert blocked.qc_status == "FAIL"
    assert not (tmp_path / "flat.csv").exists()

    clean_edf = generate_synthetic_emg_edf(
        tmp_path / "clean.edf", duration_sec=2.0, artifact="none"
    )
    res_csv = export_edf_file(clean_edf, tmp_path / "clean.csv", output_format="csv")
    assert res_csv.exported is True
    assert len(pd.read_csv(tmp_path / "clean.csv")) == 2000

    res_xlsx = export_edf_file(clean_edf, tmp_path / "clean.xlsx", output_format="xlsx")
    assert res_xlsx.exported is True
    assert (tmp_path / "clean.xlsx").exists()
