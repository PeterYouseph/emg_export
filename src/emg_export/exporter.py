"""Verified EDF-to-CSV / Excel / Parquet exporter with optional EMG DSP and parallel batching."""

from __future__ import annotations

import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

from emg_export.edf_io import EDFRecording, read_edf
from emg_export.signal_qc import preprocess_emg, verify_recording_quality

ExportFormat = Literal["csv", "xlsx", "parquet"]
_FORMAT_EXTENSIONS: dict[str, str] = {
    "csv": ".csv",
    "xlsx": ".xlsx",
    "parquet": ".parquet",
}


@dataclass
class ExportResult:
    source_file: str
    output_file: str | None
    output_format: ExportFormat
    exported: bool
    rows_exported: int
    channels_exported: list[str]
    qc_status: Literal["PASS", "WARN", "FAIL", "SKIPPED"]
    preprocessing_applied: dict[str, bool | float | None]
    message: str

    def to_dict(self) -> dict:
        return asdict(self)


def recording_to_dataframe(
    recording: EDFRecording,
    *,
    channels: list[str] | None = None,
    remove_dc: bool = False,
    bandpass: bool = False,
    notch_hz: float | None = None,
) -> pd.DataFrame:
    """Convert an `EDFRecording` into a sample-accurate DataFrame (fixing linspace time drift)."""
    selected = channels or [ch.label for ch in recording.channels]
    missing = [ch for ch in selected if ch not in recording.signals]
    if missing:
        raise KeyError(f"Requested channel(s) not found: {', '.join(missing)}")

    info_map = {ch.label: ch for ch in recording.channels}
    first_label = selected[0]
    sample_rate = info_map[first_label].sample_rate_hz
    num_samples = len(recording.signals[first_label])

    # Exact sample-accurate timestamps: t[k] = k / fs
    data: dict[str, np.ndarray] = {
        "Time (s)": np.round(np.arange(num_samples, dtype=np.float64) / sample_rate, 6)
    }

    for lbl in selected:
        sig = recording.signals[lbl]
        if len(sig) != num_samples:
            raise ValueError(
                f"Channel '{lbl}' has {len(sig)} samples, expected {num_samples} (mixed sampling rates)."
            )
        processed = preprocess_emg(
            sig,
            info_map[lbl].sample_rate_hz,
            remove_dc=remove_dc,
            bandpass=bandpass,
            notch_hz=notch_hz,
        )
        unit = info_map[lbl].physical_dimension or "uV"
        data[f"{lbl} ({unit})"] = np.round(processed, 6)

    return pd.DataFrame(data)


def export_edf_file(
    edf_path: str | Path,
    output_path: str | Path | None = None,
    *,
    output_format: ExportFormat = "csv",
    channels: list[str] | None = None,
    remove_dc: bool = False,
    bandpass: bool = False,
    notch_hz: float | None = None,
    verify_before_export: bool = True,
    block_on_fail: bool = True,
    powerline_hz: float = 60.0,
) -> ExportResult:
    """Read, optionally verify & preprocess, and export an `.edf` recording to CSV, Excel, or Parquet."""
    if output_format not in _FORMAT_EXTENSIONS:
        raise ValueError(
            f"Unsupported output_format '{output_format}'. Expected one of {sorted(_FORMAT_EXTENSIONS)}."
        )

    src = Path(edf_path)
    recording = read_edf(src)

    qc_status: Literal["PASS", "WARN", "FAIL", "SKIPPED"] = "SKIPPED"
    if verify_before_export:
        qc = verify_recording_quality(recording, powerline_hz=powerline_hz)
        qc_status = qc.overall_status
        if block_on_fail and qc.overall_status == "FAIL":
            return ExportResult(
                source_file=str(src),
                output_file=None,
                output_format=output_format,
                exported=False,
                rows_exported=0,
                channels_exported=[],
                qc_status="FAIL",
                preprocessing_applied={
                    "remove_dc": remove_dc,
                    "bandpass": bandpass,
                    "notch_hz": notch_hz,
                },
                message=f"Export blocked by quality gate: {qc.summary}",
            )

    df = recording_to_dataframe(
        recording,
        channels=channels,
        remove_dc=remove_dc,
        bandpass=bandpass,
        notch_hz=notch_hz,
    )

    ext = _FORMAT_EXTENSIONS[output_format]
    dest = Path(output_path) if output_path is not None else src.with_suffix(ext)
    dest.parent.mkdir(parents=True, exist_ok=True)

    if output_format == "xlsx":
        df.to_excel(dest, index=False)
    elif output_format == "parquet":
        df.to_parquet(dest, index=False, compression="zstd")
    else:
        df.to_csv(dest, index=False)

    exported_cols = [c for c in df.columns if c != "Time (s)"]
    return ExportResult(
        source_file=str(src),
        output_file=str(dest),
        output_format=output_format,
        exported=True,
        rows_exported=int(len(df)),
        channels_exported=exported_cols,
        qc_status=qc_status,
        preprocessing_applied={
            "remove_dc": remove_dc,
            "bandpass": bandpass,
            "notch_hz": notch_hz,
        },
        message=f"Exported {len(df)} samples across {len(exported_cols)} channel(s) to {dest.name}.",
    )


def _export_edf_worker(
    task: tuple[Path, Path, ExportFormat, bool, bool, float | None, bool, bool],
) -> dict:
    """Top-level picklable worker for ProcessPoolExecutor batch exports."""
    (
        edf_file,
        dest_file,
        output_format,
        remove_dc,
        bandpass,
        notch_hz,
        verify_before_export,
        block_on_fail,
    ) = task
    res = export_edf_file(
        edf_file,
        dest_file,
        output_format=output_format,
        remove_dc=remove_dc,
        bandpass=bandpass,
        notch_hz=notch_hz,
        verify_before_export=verify_before_export,
        block_on_fail=block_on_fail,
    )
    return res.to_dict()


def batch_export_directory(
    input_dir: str | Path,
    output_dir: str | Path | None = None,
    *,
    output_format: ExportFormat = "csv",
    remove_dc: bool = False,
    bandpass: bool = False,
    notch_hz: float | None = None,
    verify_before_export: bool = True,
    block_on_fail: bool = True,
    max_workers: int = 1,
) -> dict:
    """Batch-verify and convert all `.edf` files in `input_dir`, optionally across CPU workers."""
    if output_format not in _FORMAT_EXTENSIONS:
        raise ValueError(
            f"Unsupported output_format '{output_format}'. Expected one of {sorted(_FORMAT_EXTENSIONS)}."
        )

    in_path = Path(input_dir)
    if not in_path.exists() or not in_path.is_dir():
        raise FileNotFoundError(f"Input directory not found: {in_path}")

    out_path = Path(output_dir) if output_dir else in_path
    out_path.mkdir(parents=True, exist_ok=True)

    edf_files = sorted(in_path.glob("*.edf"))
    ext = _FORMAT_EXTENSIONS[output_format]
    tasks = [
        (
            edf_file,
            out_path / f"{edf_file.stem}{ext}",
            output_format,
            remove_dc,
            bandpass,
            notch_hz,
            verify_before_export,
            block_on_fail,
        )
        for edf_file in edf_files
    ]

    workers = max(1, int(max_workers))
    if workers > 1 and len(tasks) > 1:
        ctx = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=min(workers, len(tasks)), mp_context=ctx) as pool:
            results = list(pool.map(_export_edf_worker, tasks))
    else:
        results = [_export_edf_worker(task) for task in tasks]

    exported_count = sum(1 for r in results if r["exported"])
    blocked_count = sum(1 for r in results if not r["exported"])
    return {
        "input_dir": str(in_path),
        "output_dir": str(out_path),
        "total_files": len(edf_files),
        "exported_count": exported_count,
        "blocked_count": blocked_count,
        "workers_used": min(workers, len(tasks)) if tasks else 1,
        "results": results,
    }
