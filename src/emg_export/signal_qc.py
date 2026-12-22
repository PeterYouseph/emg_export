"""Biomedical EMG signal quality verification, DSP preprocessing, and activation segmentation."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

import numpy as np
from scipy.signal import butter, filtfilt, iirnotch

from emg_export.edf_io import ChannelInfo, EDFRecording
from emg_export.telemetry import telemetry


@dataclass
class ChannelQualityReport:
    channel: str
    sample_rate_hz: float
    num_samples: int
    status: Literal["PASS", "WARN", "FAIL"]
    rms_uv: float
    peak_abs_uv: float
    dc_offset_uv: float
    nan_count: int
    clipping_ratio_pct: float
    flatline_ratio_pct: float
    powerline_noise_ratio_pct: float
    estimated_snr_db: float
    issues: list[str]
    recommended_actions: list[str]


@dataclass
class QualityReport:
    overall_status: Literal["PASS", "WARN", "FAIL"]
    duration_sec: float
    powerline_hz: float
    channels: list[ChannelQualityReport]
    summary: str
    recommended_pipeline: dict[str, bool | float | None]

    def to_dict(self) -> dict:
        return {
            "overall_status": self.overall_status,
            "duration_sec": self.duration_sec,
            "powerline_hz": self.powerline_hz,
            "summary": self.summary,
            "recommended_pipeline": self.recommended_pipeline,
            "channels": [asdict(ch) for ch in self.channels],
        }


def _compute_powerline_ratio(signal: np.ndarray, fs: float, powerline_hz: float) -> float:
    """Estimate fraction of spectral power concentrated around 50/60 Hz powerline hum."""
    if len(signal) < 64 or fs <= 2.2 * powerline_hz:
        return 0.0
    centered = signal - np.mean(signal)
    spectrum = np.abs(np.fft.rfft(centered)) ** 2
    freqs = np.fft.rfftfreq(len(centered), d=1.0 / fs)
    band_mask = (freqs >= 15.0) & (freqs <= min(450.0, fs / 2.0 - 1.0))
    total_power = float(np.sum(spectrum[band_mask]))
    if total_power <= 1e-12:
        return 0.0
    hum_mask = np.abs(freqs - powerline_hz) <= 2.0
    hum_power = float(np.sum(spectrum[hum_mask]))
    return round(hum_power / total_power * 100.0, 2)


def _compute_flatline_ratio(signal: np.ndarray, fs: float) -> float:
    """Fraction of 250ms windows with near-zero standard deviation (electrode disconnect)."""
    win = max(16, int(round(0.25 * fs)))
    if len(signal) < win:
        return 100.0 if float(np.std(signal)) < 1e-3 else 0.0
    n_wins = len(signal) // win
    trimmed = signal[: n_wins * win].reshape(n_wins, win)
    stds = np.std(trimmed, axis=1)
    return round(float(np.mean(stds < 1e-3) * 100.0), 2)


def _estimate_snr_db(signal: np.ndarray, fs: float) -> float:
    """Estimate active-to-baseline SNR in dB using 100ms RMS windows."""
    centered = signal - np.mean(signal)
    win = max(10, int(round(0.1 * fs)))
    if len(centered) < win * 3:
        return 0.0
    n_wins = len(centered) // win
    rms_windows = np.sqrt(np.mean(centered[: n_wins * win].reshape(n_wins, win) ** 2, axis=1))
    noise_floor = float(np.percentile(rms_windows, 20))
    active_peak = float(np.percentile(rms_windows, 95))
    if noise_floor <= 1e-9 or active_peak <= 1e-9:
        return 0.0
    return round(float(20.0 * np.log10(active_peak / noise_floor)), 2)


def verify_channel_quality(
    signal: np.ndarray,
    info: ChannelInfo,
    powerline_hz: float = 60.0,
) -> ChannelQualityReport:
    """Run automated biomedical quality checks on a single EMG channel."""
    arr = np.asarray(signal, dtype=np.float64)
    nan_count = int(np.isnan(arr).sum() + np.isinf(arr).sum())
    clean = arr[np.isfinite(arr)]

    if clean.size == 0:
        return ChannelQualityReport(
            channel=info.label,
            sample_rate_hz=info.sample_rate_hz,
            num_samples=int(arr.size),
            status="FAIL",
            rms_uv=0.0,
            peak_abs_uv=0.0,
            dc_offset_uv=0.0,
            nan_count=nan_count,
            clipping_ratio_pct=0.0,
            flatline_ratio_pct=100.0,
            powerline_noise_ratio_pct=0.0,
            estimated_snr_db=0.0,
            issues=["Channel contains no finite samples."],
            recommended_actions=["Check EDF recording integrity and re-acquire channel."],
        )

    dc_offset = float(np.mean(clean))
    centered = clean - dc_offset
    rms_uv = float(np.sqrt(np.mean(centered**2)))
    peak_abs = float(np.max(np.abs(clean)))

    # ADC rail saturation check against EDF physical bounds
    span = max(info.physical_max - info.physical_min, 1e-6)
    margin = 0.01 * span
    clipped_mask = (clean <= info.physical_min + margin) | (clean >= info.physical_max - margin)
    clipping_pct = round(float(np.mean(clipped_mask) * 100.0), 2)

    flatline_pct = _compute_flatline_ratio(clean, info.sample_rate_hz)
    powerline_pct = _compute_powerline_ratio(clean, info.sample_rate_hz, powerline_hz)
    snr_db = _estimate_snr_db(clean, info.sample_rate_hz)

    issues: list[str] = []
    actions: list[str] = []
    status: Literal["PASS", "WARN", "FAIL"] = "PASS"

    if nan_count > 0:
        status = "FAIL"
        issues.append(f"Detected {nan_count} NaN/Inf samples.")
        actions.append("Inspect recording corruption before export.")

    if flatline_pct >= 50.0 or rms_uv < 0.5:
        status = "FAIL"
        issues.append(
            f"Flatline / disconnected electrode detected ({flatline_pct}% flat windows, RMS={rms_uv:.2f} uV)."
        )
        actions.append("Verify electrode placement, gel conductivity, and lead connection.")

    if clipping_pct >= 5.0:
        status = "FAIL"
        issues.append(
            f"Severe ADC saturation/clipping ({clipping_pct}% of samples at physical limits)."
        )
        actions.append("Lower amplifier gain and re-record; clipped peaks cannot be recovered.")
    elif clipping_pct >= 1.0:
        if status == "PASS":
            status = "WARN"
        issues.append(f"Minor ADC clipping detected ({clipping_pct}% of samples).")
        actions.append("Review clipped segments prior to spectral analysis.")

    if powerline_pct >= 25.0:
        if status == "PASS":
            status = "WARN"
        issues.append(
            f"Strong {powerline_hz:.0f} Hz powerline interference ({powerline_pct}% of band power)."
        )
        actions.append(f"Apply {powerline_hz:.0f} Hz notch filter before export.")

    if abs(dc_offset) > max(50.0, 1.5 * max(rms_uv, 1.0)):
        if status == "PASS":
            status = "WARN"
        issues.append(f"Significant DC baseline offset ({dc_offset:.2f} uV).")
        actions.append("Enable DC offset removal / high-pass filtering (20 Hz).")

    return ChannelQualityReport(
        channel=info.label,
        sample_rate_hz=info.sample_rate_hz,
        num_samples=int(arr.size),
        status=status,
        rms_uv=round(rms_uv, 2),
        peak_abs_uv=round(peak_abs, 2),
        dc_offset_uv=round(dc_offset, 2),
        nan_count=nan_count,
        clipping_ratio_pct=clipping_pct,
        flatline_ratio_pct=flatline_pct,
        powerline_noise_ratio_pct=powerline_pct,
        estimated_snr_db=snr_db,
        issues=issues,
        recommended_actions=actions,
    )


def verify_recording_quality(recording: EDFRecording, powerline_hz: float = 60.0) -> QualityReport:
    """Verify all channels in an `EDFRecording` and recommend DSP remediation."""
    with telemetry.span(
        "emg.qc.verify_recording",
        {"emg.channels": len(recording.channels), "emg.powerline_hz": powerline_hz},
    ) as span_attrs:
        reports = [
            verify_channel_quality(recording.signals[ch.label], ch, powerline_hz=powerline_hz)
            for ch in recording.channels
        ]

        statuses = {r.status for r in reports}
        if "FAIL" in statuses:
            overall: Literal["PASS", "WARN", "FAIL"] = "FAIL"
        elif "WARN" in statuses:
            overall = "WARN"
        else:
            overall = "PASS"

        span_attrs["emg.qc.status"] = overall
        needs_dc = any("DC baseline offset" in issue for r in reports for issue in r.issues)
        needs_notch = any("powerline interference" in issue for r in reports for issue in r.issues)

        failed_ch = [r.channel for r in reports if r.status == "FAIL"]
        warn_ch = [r.channel for r in reports if r.status == "WARN"]
        if overall == "PASS":
            summary = f"All {len(reports)} channels passed EMG signal quality verification."
        elif overall == "WARN":
            summary = f"Warnings on channel(s) {', '.join(warn_ch)}; DSP remediation recommended before export."
        else:
            summary = (
                f"Quality gate FAILED on channel(s) {', '.join(failed_ch)}; manual review required."
            )

        return QualityReport(
            overall_status=overall,
            duration_sec=recording.duration_sec,
            powerline_hz=powerline_hz,
            channels=reports,
            summary=summary,
            recommended_pipeline={
                "remove_dc": needs_dc,
                "notch_hz": powerline_hz if needs_notch else None,
                "bandpass_filter": needs_dc or needs_notch,
            },
        )


def preprocess_emg(
    signal: np.ndarray,
    sample_rate_hz: float,
    *,
    remove_dc: bool = False,
    bandpass: bool = False,
    lowcut_hz: float = 20.0,
    highcut_hz: float = 450.0,
    notch_hz: float | None = None,
) -> np.ndarray:
    """Apply optional zero-phase EMG DSP preprocessing (DC removal, notch, 20-450 Hz bandpass)."""
    y = np.asarray(signal, dtype=np.float64).copy()
    if remove_dc or bandpass:
        y = y - np.mean(y)

    nyquist = 0.5 * sample_rate_hz
    if notch_hz is not None and 0 < notch_hz < nyquist and len(y) > 18:
        b_n, a_n = iirnotch(notch_hz / nyquist, Q=30.0)
        y = filtfilt(b_n, a_n, y)

    if bandpass and len(y) > 18 and highcut_hz < nyquist and lowcut_hz < highcut_hz:
        b_bp, a_bp = butter(4, [lowcut_hz / nyquist, highcut_hz / nyquist], btype="bandpass")
        y = filtfilt(b_bp, a_bp, y)

    return y


def detect_muscle_activations(
    recording: EDFRecording,
    channel: str,
    *,
    window_ms: float = 100.0,
    threshold_std: float = 2.0,
    min_duration_ms: float = 150.0,
) -> dict:
    """Segment EMG muscle activation bursts using a sliding RMS envelope."""
    if channel not in recording.signals:
        raise KeyError(
            f"Channel '{channel}' not found. Available: {list(recording.signals.keys())}"
        )

    info = next(ch for ch in recording.channels if ch.label == channel)
    fs = info.sample_rate_hz
    sig = recording.signals[channel] - np.mean(recording.signals[channel])

    win = max(5, int(round((window_ms / 1000.0) * fs)))
    kernel = np.ones(win, dtype=np.float64) / win
    rms_env = np.sqrt(np.convolve(sig**2, kernel, mode="same"))

    # Estimate resting baseline from the lowest 30% of envelope samples
    cutoff = float(np.percentile(rms_env, 30))
    rest_samples = rms_env[rms_env <= cutoff]
    base_mean = float(np.mean(rest_samples))
    base_std = max(float(np.std(rest_samples)), 1e-6)
    threshold = base_mean + threshold_std * base_std

    active = rms_env > threshold
    min_samples = max(1, int(round((min_duration_ms / 1000.0) * fs)))

    bursts: list[dict] = []
    in_burst = False
    start_idx = 0
    for idx, flag in enumerate(active):
        if flag and not in_burst:
            in_burst = True
            start_idx = idx
        elif not flag and in_burst:
            in_burst = False
            if idx - start_idx >= min_samples:
                bursts.append(
                    {
                        "burst_index": len(bursts) + 1,
                        "onset_sec": round(start_idx / fs, 4),
                        "offset_sec": round(idx / fs, 4),
                        "duration_sec": round((idx - start_idx) / fs, 4),
                        "peak_rms_uv": round(float(np.max(rms_env[start_idx:idx])), 2),
                    }
                )
    if in_burst and len(active) - start_idx >= min_samples:
        bursts.append(
            {
                "burst_index": len(bursts) + 1,
                "onset_sec": round(start_idx / fs, 4),
                "offset_sec": round(len(active) / fs, 4),
                "duration_sec": round((len(active) - start_idx) / fs, 4),
                "peak_rms_uv": round(float(np.max(rms_env[start_idx:])), 2),
            }
        )

    return {
        "channel": channel,
        "sample_rate_hz": fs,
        "baseline_rms_uv": round(base_mean, 2),
        "threshold_uv": round(threshold, 2),
        "activation_count": len(bursts),
        "activations": bursts,
    }
