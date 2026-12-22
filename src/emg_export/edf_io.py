"""Pure-Python European Data Format (EDF) binary reader, writer, and synthetic EMG generator."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np


@dataclass(frozen=True)
class ChannelInfo:
    label: str
    transducer: str
    physical_dimension: str
    physical_min: float
    physical_max: float
    digital_min: int
    digital_max: int
    prefiltering: str
    samples_per_record: int
    sample_rate_hz: float


@dataclass
class EDFRecording:
    patient_id: str
    recording_id: str
    start_date: str
    start_time: str
    num_records: int
    record_duration_sec: float
    channels: list[ChannelInfo]
    signals: dict[str, np.ndarray]

    @property
    def duration_sec(self) -> float:
        return round(self.num_records * self.record_duration_sec, 4)

    def header_summary(self) -> dict:
        return {
            "patient_id": self.patient_id,
            "recording_id": self.recording_id,
            "start_date": self.start_date,
            "start_time": self.start_time,
            "num_records": self.num_records,
            "record_duration_sec": self.record_duration_sec,
            "duration_sec": self.duration_sec,
            "num_channels": len(self.channels),
            "channels": [
                {
                    "label": ch.label,
                    "unit": ch.physical_dimension,
                    "sample_rate_hz": ch.sample_rate_hz,
                    "physical_min": ch.physical_min,
                    "physical_max": ch.physical_max,
                    "num_samples": int(len(self.signals[ch.label])),
                }
                for ch in self.channels
            ],
        }


def _pad_ascii(value: str, width: int) -> bytes:
    encoded = value.encode("ascii", errors="replace")[:width]
    return encoded.ljust(width, b" ")


def _format_float_field(value: float, width: int = 8) -> bytes:
    s = f"{value:.6g}"
    if len(s) > width:
        s = f"{value:.2f}"[:width]
    return _pad_ascii(s, width)


def read_edf_bytes(raw: bytes) -> EDFRecording:
    """Parse an EDF binary buffer into an `EDFRecording`."""
    if len(raw) < 256:
        raise ValueError("Invalid EDF file: header is shorter than 256 bytes.")

    patient_id = raw[8:88].decode("ascii", errors="replace").strip()
    recording_id = raw[88:168].decode("ascii", errors="replace").strip()
    start_date = raw[168:176].decode("ascii", errors="replace").strip()
    start_time = raw[176:184].decode("ascii", errors="replace").strip()
    header_bytes = int(raw[184:192].decode("ascii").strip())
    num_records = int(raw[236:244].decode("ascii").strip())
    record_duration = float(raw[244:252].decode("ascii").strip())
    num_signals = int(raw[252:256].decode("ascii").strip())

    if num_signals <= 0:
        raise ValueError("Invalid EDF file: no signals declared in header.")
    if len(raw) < header_bytes:
        raise ValueError("Invalid EDF file: truncated signal header.")

    offset = 256

    def _read_fields(width: int) -> list[str]:
        nonlocal offset
        vals = [
            raw[offset + i * width : offset + (i + 1) * width]
            .decode("ascii", errors="replace")
            .strip()
            for i in range(num_signals)
        ]
        offset += num_signals * width
        return vals

    labels = _read_fields(16)
    transducers = _read_fields(80)
    phys_dims = _read_fields(8)
    phys_mins = [float(v) for v in _read_fields(8)]
    phys_maxs = [float(v) for v in _read_fields(8)]
    dig_mins = [int(float(v)) for v in _read_fields(8)]
    dig_maxs = [int(float(v)) for v in _read_fields(8)]
    prefilters = _read_fields(80)
    samples_per_rec = [int(v) for v in _read_fields(8)]

    # Deduplicate empty or repeated channel labels cleanly
    seen: dict[str, int] = {}
    unique_labels: list[str] = []
    for idx, lbl in enumerate(labels):
        base = lbl or f"Channel_{idx + 1}"
        count = seen.get(base, 0)
        seen[base] = count + 1
        unique_labels.append(base if count == 0 else f"{base}_{count + 1}")

    channels: list[ChannelInfo] = []
    for i in range(num_signals):
        sr = (
            samples_per_rec[i] / record_duration
            if record_duration > 0
            else float(samples_per_rec[i])
        )
        channels.append(
            ChannelInfo(
                label=unique_labels[i],
                transducer=transducers[i],
                physical_dimension=phys_dims[i] or "uV",
                physical_min=phys_mins[i],
                physical_max=phys_maxs[i],
                digital_min=dig_mins[i],
                digital_max=dig_maxs[i],
                prefiltering=prefilters[i],
                samples_per_record=samples_per_rec[i],
                sample_rate_hz=round(sr, 4),
            )
        )

    bytes_per_record = sum(samples_per_rec) * 2
    data_bytes = raw[header_bytes:]
    if num_records < 0:
        num_records = len(data_bytes) // max(bytes_per_record, 1)

    signals_chunks: list[list[np.ndarray]] = [[] for _ in range(num_signals)]
    pos = 0
    for _ in range(num_records):
        if pos + bytes_per_record > len(data_bytes):
            break
        for i, n_samp in enumerate(samples_per_rec):
            end = pos + n_samp * 2
            digital = np.frombuffer(data_bytes[pos:end], dtype="<i2").astype(np.float64)
            pos = end
            ch = channels[i]
            dig_span = max(ch.digital_max - ch.digital_min, 1)
            gain = (ch.physical_max - ch.physical_min) / dig_span
            physical = (digital - ch.digital_min) * gain + ch.physical_min
            signals_chunks[i].append(physical)

    signals = {
        channels[i].label: (
            np.concatenate(signals_chunks[i])
            if signals_chunks[i]
            else np.array([], dtype=np.float64)
        )
        for i in range(num_signals)
    }

    actual_records = len(signals_chunks[0]) if signals_chunks else 0
    return EDFRecording(
        patient_id=patient_id,
        recording_id=recording_id,
        start_date=start_date,
        start_time=start_time,
        num_records=actual_records,
        record_duration_sec=record_duration,
        channels=channels,
        signals=signals,
    )


def read_edf(path: str | Path) -> EDFRecording:
    """Read an `.edf` file from disk."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"EDF file not found: {file_path}")
    return read_edf_bytes(file_path.read_bytes())


def write_edf(
    path: str | Path,
    signals: dict[str, np.ndarray],
    sample_rate_hz: float = 1000.0,
    *,
    patient_id: str = "SUBJ-001",
    recording_id: str = "EMG-SESSION-01",
    unit: str = "uV",
    physical_limit: float = 1000.0,
    record_duration_sec: float = 1.0,
) -> Path:
    """Write multi-channel signals to a standards-compliant 16-bit EDF binary file."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    labels = list(signals.keys())
    if not labels:
        raise ValueError("At least one signal channel is required to write an EDF file.")

    samples_per_record = max(1, int(round(sample_rate_hz * record_duration_sec)))
    lengths = [len(signals[lbl]) for lbl in labels]
    if len(set(lengths)) != 1:
        raise ValueError("All channels must have equal length for write_edf.")

    total_samples = lengths[0]
    num_records = max(1, int(np.ceil(total_samples / samples_per_record)))
    padded_len = num_records * samples_per_record
    num_signals = len(labels)
    header_bytes = 256 + num_signals * 256

    dig_min, dig_max = -32768, 32767
    phys_min, phys_max = -float(physical_limit), float(physical_limit)

    header = bytearray()
    header += _pad_ascii("0", 8)
    header += _pad_ascii(patient_id, 80)
    header += _pad_ascii(recording_id, 80)
    header += _pad_ascii("08.12.26", 8)
    header += _pad_ascii("10.00.00", 8)
    header += _pad_ascii(str(header_bytes), 8)
    header += _pad_ascii("", 44)
    header += _pad_ascii(str(num_records), 8)
    header += _format_float_field(record_duration_sec, 8)
    header += _pad_ascii(str(num_signals), 4)

    for lbl in labels:
        header += _pad_ascii(lbl, 16)
    for _ in labels:
        header += _pad_ascii("AgAgCl surface EMG electrode", 80)
    for _ in labels:
        header += _pad_ascii(unit, 8)
    for _ in labels:
        header += _format_float_field(phys_min, 8)
    for _ in labels:
        header += _format_float_field(phys_max, 8)
    for _ in labels:
        header += _pad_ascii(str(dig_min), 8)
    for _ in labels:
        header += _pad_ascii(str(dig_max), 8)
    for _ in labels:
        header += _pad_ascii("HP:20Hz LP:450Hz", 80)
    for _ in labels:
        header += _pad_ascii(str(samples_per_record), 8)
    for _ in labels:
        header += _pad_ascii("", 32)

    assert len(header) == header_bytes

    # Quantize physical values to int16 records
    quantized: list[np.ndarray] = []
    gain = (dig_max - dig_min) / (phys_max - phys_min)
    for lbl in labels:
        arr = np.asarray(signals[lbl], dtype=np.float64)
        if len(arr) < padded_len:
            arr = np.pad(arr, (0, padded_len - len(arr)), mode="constant")
        clipped = np.clip(arr, phys_min, phys_max)
        digital = np.round((clipped - phys_min) * gain + dig_min).astype("<i2")
        quantized.append(digital)

    body = bytearray()
    for rec in range(num_records):
        s0 = rec * samples_per_record
        s1 = s0 + samples_per_record
        for q in quantized:
            body += struct.pack(f"<{samples_per_record}h", *q[s0:s1])

    out_path.write_bytes(bytes(header) + bytes(body))
    return out_path


def generate_synthetic_emg_edf(
    output_path: str | Path,
    *,
    duration_sec: float = 6.0,
    sample_rate_hz: int = 1000,
    artifact: Literal["none", "powerline_60hz", "clipping", "flatline", "dc_offset"] = "none",
    seed: int = 42,
) -> Path:
    """Generate a realistic 2-channel surface EMG `.edf` file (with optional injected artifacts)."""
    rng = np.random.default_rng(seed)
    n = int(round(duration_sec * sample_rate_hz))
    t = np.arange(n, dtype=np.float64) / sample_rate_hz

    def _make_emg_channel(burst_windows: list[tuple[float, float]], amplitude: float) -> np.ndarray:
        baseline = rng.normal(0.0, 12.0, size=n)
        envelope = np.zeros(n, dtype=np.float64)
        for start_s, end_s in burst_windows:
            mask = (t >= start_s) & (t <= end_s)
            envelope[mask] = amplitude
        # Band-like multi-frequency motor unit firing bursts
        carrier = (
            rng.normal(0.0, 1.0, size=n)
            + 0.4 * np.sin(2.0 * np.pi * 85.0 * t)
            + 0.3 * np.sin(2.0 * np.pi * 140.0 * t)
        )
        return baseline + envelope * carrier

    ch1 = _make_emg_channel([(1.0, 2.2), (3.5, 4.8)], amplitude=160.0)
    ch2 = _make_emg_channel([(1.4, 2.6), (4.0, 5.2)], amplitude=130.0)

    if artifact == "powerline_60hz":
        ch1 = ch1 + 220.0 * np.sin(2.0 * np.pi * 60.0 * t)
    elif artifact == "clipping":
        ch1 = np.clip(ch1 * 12.0, -1000.0, 1000.0)
    elif artifact == "flatline":
        ch2 = np.zeros(n, dtype=np.float64)
    elif artifact == "dc_offset":
        ch1 = ch1 + 350.0

    return write_edf(
        output_path,
        {"EMG_Biceps": ch1, "EMG_Triceps": ch2},
        sample_rate_hz=float(sample_rate_hz),
        patient_id="SYNTH-EMG-01",
        recording_id=f"ARTIFACT-{artifact.upper()}",
        physical_limit=1000.0,
    )
