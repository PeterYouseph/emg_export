"""Optional Tkinter desktop GUI wrapping the verified `emg_export` engine."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

from emg_export.exporter import batch_export_directory


def run_gui() -> None:
    app = tk.Tk()
    app.title("emg_export — Verified EDF to CSV / Excel Converter")
    app.geometry("460x260")

    input_var = tk.StringVar()
    output_var = tk.StringVar()
    apply_dsp_var = tk.BooleanVar(value=False)

    def choose_input() -> None:
        selected = filedialog.askdirectory()
        if selected:
            input_var.set(selected)

    def choose_output() -> None:
        selected = filedialog.askdirectory()
        if selected:
            output_var.set(selected)

    def run_export(fmt: str) -> None:
        in_dir = input_var.get().strip()
        out_dir = output_var.get().strip() or in_dir
        if not in_dir:
            messagebox.showwarning("Missing folder", "Select an input directory with .edf files.")
            return
        summary = batch_export_directory(
            Path(in_dir),
            Path(out_dir),
            output_format=fmt,  # type: ignore[arg-type]
            remove_dc=apply_dsp_var.get(),
            bandpass=apply_dsp_var.get(),
            verify_before_export=True,
            block_on_fail=True,
        )
        messagebox.showinfo(
            "Export Complete",
            f"Processed: {summary['total_files']} file(s)\n"
            f"Exported: {summary['exported_count']}\n"
            f"Blocked by QC: {summary['blocked_count']}",
        )

    tk.Label(app, text="Input Directory (.edf files):").pack(pady=(10, 2))
    tk.Entry(app, textvariable=input_var, width=52).pack()
    tk.Button(app, text="Browse Input", command=choose_input).pack(pady=4)

    tk.Label(app, text="Output Directory (optional):").pack(pady=(8, 2))
    tk.Entry(app, textvariable=output_var, width=52).pack()
    tk.Button(app, text="Browse Output", command=choose_output).pack(pady=4)

    tk.Checkbutton(
        app,
        text="Apply EMG DSP preprocessing (DC removal + 20-450 Hz bandpass)",
        variable=apply_dsp_var,
    ).pack(pady=6)

    btn_frame = tk.Frame(app)
    btn_frame.pack(pady=8)
    tk.Button(btn_frame, text="Verify & Export CSV", command=lambda: run_export("csv")).pack(
        side=tk.LEFT, padx=8
    )
    tk.Button(btn_frame, text="Verify & Export XLSX", command=lambda: run_export("xlsx")).pack(
        side=tk.LEFT, padx=8
    )

    app.mainloop()


if __name__ == "__main__":
    run_gui()
