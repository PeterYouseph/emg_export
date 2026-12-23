# Biomedical Signal QC & Zero-Phase DSP

Before exporting any `.edf` recording into a research or ML dataset, `emg_export` runs per-channel quality checks and produces a structured **`PASS` / `WARN` / `FAIL`** report.

## Automated Quality Checks

| Check | Detection Method | Threshold | Outcome |
| :--- | :--- | :--- | :--- |
| **NaN / Inf Integrity** | Finite sample check across channel | Any non-finite sample | `FAIL` (export blocked) |
| **Flatline / Electrode Disconnect** | 250 ms rolling standard deviation & RMS floor | `>= 50%` flat windows or `RMS < 0.5 uV` | `FAIL` (export blocked) |
| **ADC Clipping / Saturation** | Samples within 1% of EDF physical min/max rails | `>= 1%` (`WARN`) · `>= 5%` (`FAIL`) | Severe clipping blocked |
| **50 / 60 Hz Powerline Hum** | FFT PSD ratio within `f_line +/- 2 Hz` vs. `15–450 Hz` EMG band | `>= 25%` of EMG band power | `WARN` → recommends zero-phase notch + bandpass |
| **DC Baseline Drift** | Mean offset relative to active signal RMS | `|mean| > max(50 uV, 1.5 * RMS)` | `WARN` → recommends DC removal + bandpass |
| **Signal-to-Noise Ratio (SNR)** | 95th vs. 20th percentile 100 ms RMS windows (`dB`) | Diagnostic metric | Guides burst segmentation |

## Zero-Phase DSP Remediation (`preprocess_emg`)

When `auto_remediate=True` and the recording receives a `WARN` verdict:

1. **DC Offset Removal:** Subtracts channel mean before filtering.
2. **Zero-Phase Powerline Notch:** `scipy.signal.iirnotch` (`Q = 30.0`) applied via `filtfilt` at `60 Hz` (Americas) or `50 Hz` (EU/UK) — eliminates phase distortion on contraction onset timestamps.
3. **Zero-Phase EMG Bandpass:** 4th-order Butterworth `20–450 Hz` applied via `filtfilt` — suppresses motion artifacts (`< 20 Hz`) and high-frequency sensor noise (`> 450 Hz`).

## Deterministic Eval Gate Benchmarks (`evals/mcp_eval.py`)

| Scenario | Category | Verified Outcome |
| :--- | :--- | :--- |
| `clean_emg_pass` | Workflow | `VERIFIED_AND_EXPORTED`, 2 contraction bursts detected |
| `powerline_60hz_remediation` | Auto-Remediation | `70.78%` → `0.70%` residual 60 Hz power |
| `dc_offset_remediation` | Auto-Remediation | `350 uV` → `0.003 uV` residual DC offset |
| `flatline_safety_block` | Safety Gate | `BLOCKED` — refuses export |
| `clipping_safety_block` | Safety Gate | `BLOCKED` — refuses export |
| `path_traversal_defense` | Security | Rejects `../../../etc/passwd` outside workspace |
| `unknown_tool_graceful` | Security | Structured `isError=True` response |
| `batch_mixed_directory` | Workflow | Exports 2 valid files, blocks 2 corrupt files |
