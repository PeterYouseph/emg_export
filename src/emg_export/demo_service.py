"""Stateless interactive demo service for waveform/FFT visualization and in-memory export."""

from __future__ import annotations

import io
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import numpy as np

from emg_export.edf_io import EDFRecording, generate_synthetic_emg_edf, read_edf_bytes
from emg_export.exporter import ExportFormat, recording_to_dataframe
from emg_export.security import (
    PublicDemoConfig,
    redact_header_for_public_demo,
    validate_recording_limits,
)
from emg_export.signal_qc import (
    detect_muscle_activations,
    preprocess_emg,
    verify_recording_quality,
)
from emg_export.telemetry import telemetry

ArtifactKind = Literal["none", "powerline_60hz", "dc_offset", "flatline", "clipping"]

DEMO_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "clean",
        "label": "Clean sEMG",
        "expected_verdict": "PASS",
        "artifact": "none",
        "description": "Healthy 2-channel surface EMG (Biceps + Triceps) with 2 clean contraction bursts.",
    },
    {
        "id": "powerline_60hz",
        "label": "60 Hz Hum",
        "expected_verdict": "WARN",
        "artifact": "powerline_60hz",
        "description": "Strong 60 Hz mains interference on Biceps (~70% band power); auto-remediated via zero-phase notch + bandpass.",
    },
    {
        "id": "dc_offset",
        "label": "DC Drift",
        "expected_verdict": "WARN",
        "artifact": "dc_offset",
        "description": "+350 uV DC baseline drift on Biceps; auto-remediated via DC removal + 20-450 Hz bandpass.",
    },
    {
        "id": "flatline",
        "label": "Flatline Disconnect",
        "expected_verdict": "FAIL",
        "artifact": "flatline",
        "description": "100% flatlined Triceps electrode (0.00 uV RMS); safety gate blocks export.",
    },
    {
        "id": "clipping",
        "label": "ADC Clipping",
        "expected_verdict": "FAIL",
        "artifact": "clipping",
        "description": "Severe ADC rail saturation on Biceps; unrecoverable peaks trigger safety block.",
    },
)

_PRESET_ARTIFACT_MAP: dict[str, ArtifactKind] = {
    preset["id"]: preset["artifact"] for preset in DEMO_PRESETS
}


def list_demo_presets() -> list[dict[str, Any]]:
    """Return metadata for all built-in synthetic EMG presets."""
    return [dict(p) for p in DEMO_PRESETS]


@lru_cache(maxsize=8)
def get_preset_edf_bytes(preset_id: str) -> bytes:
    """Generate and cache synthetic `.edf` bytes for a named preset without persisting files."""
    if preset_id not in _PRESET_ARTIFACT_MAP:
        raise KeyError(
            f"Unknown preset '{preset_id}'. Available: {list(_PRESET_ARTIFACT_MAP.keys())}"
        )
    artifact = _PRESET_ARTIFACT_MAP[preset_id]
    with tempfile.TemporaryDirectory() as tmp:
        edf_path = Path(tmp) / f"{preset_id}.edf"
        generate_synthetic_emg_edf(
            edf_path, duration_sec=6.0, sample_rate_hz=1000, artifact=artifact
        )
        return edf_path.read_bytes()


def _downsample_min_max(
    signal: np.ndarray,
    fs: float,
    *,
    max_buckets: int = 320,
) -> dict[str, list[float]]:
    """Downsample a high-rate EMG signal into min/max/mean envelope buckets for crisp canvas plots."""
    arr = np.asarray(signal, dtype=np.float64)
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    n = len(arr)
    if n == 0 or fs <= 0:
        return {"time_s": [], "min_uv": [], "max_uv": [], "mean_uv": []}

    buckets = min(max_buckets, n)
    edges = np.linspace(0, n, buckets + 1, dtype=int)
    times: list[float] = []
    mins: list[float] = []
    maxs: list[float] = []
    means: list[float] = []
    for i in range(buckets):
        start, end = int(edges[i]), int(edges[i + 1])
        if end <= start:
            continue
        seg = arr[start:end]
        times.append(round(((start + end) * 0.5) / fs, 4))
        mins.append(round(float(np.min(seg)), 2))
        maxs.append(round(float(np.max(seg)), 2))
        means.append(round(float(np.mean(seg)), 2))

    return {"time_s": times, "min_uv": mins, "max_uv": maxs, "mean_uv": means}


def _compute_fft_psd(
    signal: np.ndarray,
    fs: float,
    *,
    max_hz: float = 250.0,
    num_bins: int = 160,
) -> dict[str, list[float]]:
    """Compute a compact binned FFT power spectrum (0..max_hz) for before/after DSP inspection."""
    arr = np.asarray(signal, dtype=np.float64)
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    if len(arr) < 32 or fs <= 0:
        return {"freqs_hz": [], "power_norm": []}

    centered = arr - np.mean(arr)
    spectrum = np.abs(np.fft.rfft(centered)) ** 2
    freqs = np.fft.rfftfreq(len(centered), d=1.0 / fs)

    upper = min(max_hz, fs / 2.0)
    mask = (freqs >= 0.0) & (freqs <= upper)
    f_sel = freqs[mask]
    p_sel = spectrum[mask]
    if len(f_sel) == 0:
        return {"freqs_hz": [], "power_norm": []}

    bins = min(num_bins, len(f_sel))
    edges = np.linspace(0, len(f_sel), bins + 1, dtype=int)
    binned_f: list[float] = []
    binned_p: list[float] = []
    for i in range(bins):
        s0, s1 = int(edges[i]), int(edges[i + 1])
        if s1 <= s0:
            continue
        # Preserve sharp spectral peaks (like 50/60 Hz hum) via max-pooling per bin.
        peak_idx = s0 + int(np.argmax(p_sel[s0:s1]))
        binned_f.append(round(float(f_sel[peak_idx]), 2))
        binned_p.append(float(p_sel[peak_idx]))

    max_power = max(binned_p) if binned_p else 0.0
    if max_power > 1e-12:
        norm_p = [round(p / max_power * 100.0, 2) for p in binned_p]
    else:
        norm_p = [0.0 for _ in binned_p]

    return {"freqs_hz": binned_f, "power_norm": norm_p}


def analyze_recording_for_ui(
    raw_bytes: bytes,
    *,
    config: PublicDemoConfig,
    source_label: str,
    is_preset: bool,
    powerline_hz: float = 60.0,
    auto_remediate: bool = True,
) -> dict[str, Any]:
    """Run stateless QC, optional DSP remediation, burst detection, and waveform/FFT previews."""
    with telemetry.span(
        "emg.demo.analyze",
        {"emg.source": source_label, "emg.is_preset": is_preset},
    ) as span_attrs:
        recording = read_edf_bytes(raw_bytes)
        validate_recording_limits(recording, config)

        header = recording.header_summary()
        if config.public_demo_mode:
            header = redact_header_for_public_demo(header, is_preset=is_preset)

        qc = verify_recording_quality(recording, powerline_hz=powerline_hz)
        span_attrs["emg.qc.status"] = qc.overall_status

        rec_pipe = (
            qc.recommended_pipeline if (auto_remediate and qc.overall_status == "WARN") else {}
        )
        apply_remove_dc = bool(rec_pipe.get("remove_dc", False))
        apply_bandpass = bool(rec_pipe.get("bandpass_filter", False))
        apply_notch = rec_pipe.get("notch_hz")
        remediation_applied = apply_remove_dc or apply_bandpass or (apply_notch is not None)

        processed_signals: dict[str, np.ndarray] = {}
        for ch in recording.channels:
            raw_sig = recording.signals[ch.label]
            if remediation_applied:
                processed_signals[ch.label] = preprocess_emg(
                    raw_sig,
                    ch.sample_rate_hz,
                    remove_dc=apply_remove_dc,
                    bandpass=apply_bandpass,
                    notch_hz=float(apply_notch) if apply_notch is not None else None,
                )
            else:
                processed_signals[ch.label] = raw_sig

        post_qc_dict: dict[str, Any] | None = None
        eval_recording = recording
        if remediation_applied:
            eval_recording = EDFRecording(
                patient_id=recording.patient_id,
                recording_id=recording.recording_id,
                start_date=recording.start_date,
                start_time=recording.start_time,
                num_records=recording.num_records,
                record_duration_sec=recording.record_duration_sec,
                channels=recording.channels,
                signals=processed_signals,
            )
            post_qc_dict = verify_recording_quality(
                eval_recording, powerline_hz=powerline_hz
            ).to_dict()

        activations_by_channel: dict[str, Any] = {}
        visualizations: dict[str, Any] = {}
        for ch in recording.channels:
            raw_sig = recording.signals[ch.label]
            proc_sig = processed_signals[ch.label]
            activations_by_channel[ch.label] = (
                detect_muscle_activations(eval_recording, channel=ch.label)
                if qc.overall_status != "FAIL"
                else {
                    "channel": ch.label,
                    "sample_rate_hz": ch.sample_rate_hz,
                    "baseline_rms_uv": 0.0,
                    "threshold_uv": 0.0,
                    "activation_count": 0,
                    "activations": [],
                }
            )
            visualizations[ch.label] = {
                "unit": ch.physical_dimension or "uV",
                "sample_rate_hz": ch.sample_rate_hz,
                "raw_waveform": _downsample_min_max(raw_sig, ch.sample_rate_hz),
                "processed_waveform": (
                    _downsample_min_max(proc_sig, ch.sample_rate_hz)
                    if remediation_applied
                    else None
                ),
                "raw_psd": _compute_fft_psd(raw_sig, ch.sample_rate_hz),
                "processed_psd": (
                    _compute_fft_psd(proc_sig, ch.sample_rate_hz) if remediation_applied else None
                ),
            }

        if qc.overall_status == "FAIL":
            workflow_status = "BLOCKED"
        elif remediation_applied:
            workflow_status = "REMEDIATED_AND_READY"
        else:
            workflow_status = "VERIFIED_AND_READY"

        span_attrs["emg.workflow.status"] = workflow_status

        return {
            "source": source_label,
            "workflow_status": workflow_status,
            "export_allowed": qc.overall_status != "FAIL",
            "remediation_applied": {
                "applied": remediation_applied,
                "remove_dc": apply_remove_dc,
                "bandpass": apply_bandpass,
                "notch_hz": apply_notch,
            },
            "header": header,
            "quality_report": qc.to_dict(),
            "post_remediation_quality": post_qc_dict,
            "activations": activations_by_channel,
            "visualizations": visualizations,
        }


def export_recording_bytes(
    raw_bytes: bytes,
    *,
    config: PublicDemoConfig,
    output_format: ExportFormat = "csv",
    powerline_hz: float = 60.0,
    auto_remediate: bool = True,
) -> tuple[bytes, str, str]:
    """Verify, optionally auto-remediate, and serialize `.edf` bytes to in-memory CSV or Parquet."""
    if output_format not in ("csv", "parquet"):
        raise ValueError("Demo download supports 'csv' or 'parquet'.")

    with telemetry.span("emg.demo.export", {"emg.format": output_format}) as span_attrs:
        recording = read_edf_bytes(raw_bytes)
        validate_recording_limits(recording, config)

        qc = verify_recording_quality(recording, powerline_hz=powerline_hz)
        span_attrs["emg.qc.status"] = qc.overall_status
        if qc.overall_status == "FAIL":
            raise PermissionError(f"Export blocked by biomedical safety gate: {qc.summary}")

        rec_pipe = (
            qc.recommended_pipeline if (auto_remediate and qc.overall_status == "WARN") else {}
        )
        notch_val = rec_pipe.get("notch_hz")
        df = recording_to_dataframe(
            recording,
            remove_dc=bool(rec_pipe.get("remove_dc", False)),
            bandpass=bool(rec_pipe.get("bandpass_filter", False)),
            notch_hz=float(notch_val) if notch_val is not None else None,
        )

        buf = io.BytesIO()
        if output_format == "parquet":
            df.to_parquet(buf, index=False, compression="zstd")
            return buf.getvalue(), "application/octet-stream", "emg_verified.parquet"

        csv_text = df.to_csv(index=False)
        return csv_text.encode("utf-8"), "text/csv; charset=utf-8", "emg_verified.csv"
