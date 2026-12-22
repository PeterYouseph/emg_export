"""Command-line interface for emg_export (inspect, verify, export, workflow, MCP, API)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from emg_export.agent_tools import AgentToolkit


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="emg-export",
        description="Agent-ready biomedical EMG (.edf) verification, DSP, and export CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Inspect EDF header and channels.")
    p_ins.add_argument("file_path")

    p_ver = sub.add_parser("verify", help="Run biomedical signal quality verification.")
    p_ver.add_argument("file_path")
    p_ver.add_argument("--powerline-hz", type=float, default=60.0)

    p_act = sub.add_parser("activations", help="Detect muscle activation bursts.")
    p_act.add_argument("file_path")
    p_act.add_argument("--channel", required=True)
    p_act.add_argument("--threshold-std", type=float, default=2.0)

    p_exp = sub.add_parser(
        "export", help="Convert EDF to CSV, Excel, or Parquet with optional QC & DSP."
    )
    p_exp.add_argument("file_path")
    p_exp.add_argument("-o", "--output", default=None)
    p_exp.add_argument("--format", choices=["csv", "xlsx", "parquet"], default="csv")
    p_exp.add_argument("--remove-dc", action="store_true")
    p_exp.add_argument("--bandpass", action="store_true")
    p_exp.add_argument("--notch-hz", type=float, default=None)
    p_exp.add_argument("--no-qc-block", action="store_true")

    p_wf = sub.add_parser("workflow", help="Run autonomous agent verification & auto-remediation.")
    p_wf.add_argument("file_path")
    p_wf.add_argument("-o", "--output", default=None)
    p_wf.add_argument("--powerline-hz", type=float, default=60.0)

    p_smp = sub.add_parser("sample", help="Generate a synthetic EMG .edf test file.")
    p_smp.add_argument("output_path")
    p_smp.add_argument(
        "--artifact",
        choices=["none", "powerline_60hz", "clipping", "flatline", "dc_offset"],
        default="none",
    )

    args = parser.parse_args()
    tk = AgentToolkit(workspace_root=Path.cwd())

    if args.command == "inspect":
        result = tk.dispatch("inspect_edf", {"file_path": args.file_path})
    elif args.command == "verify":
        result = tk.dispatch(
            "verify_emg_quality",
            {"file_path": args.file_path, "powerline_hz": args.powerline_hz},
        )
    elif args.command == "activations":
        result = tk.dispatch(
            "detect_muscle_activations",
            {
                "file_path": args.file_path,
                "channel": args.channel,
                "threshold_std": args.threshold_std,
            },
        )
    elif args.command == "export":
        result = tk.dispatch(
            "export_edf",
            {
                "file_path": args.file_path,
                "output_path": args.output,
                "output_format": args.format,
                "remove_dc": args.remove_dc,
                "bandpass": args.bandpass,
                "notch_hz": args.notch_hz,
                "block_on_fail": not args.no_qc_block,
            },
        )
    elif args.command == "workflow":
        result = tk.run_verification_workflow(
            args.file_path,
            output_path=args.output,
            powerline_hz=args.powerline_hz,
        )
    else:
        result = tk.dispatch(
            "generate_sample_edf",
            {"output_path": args.output_path, "artifact": args.artifact},
        )

    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
