"""Desktop shell that launches xrai-worker and tails its stderr progress."""

from __future__ import annotations

import json
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("XRAIENHANCE")
        self.geometry("760x480")
        self.process: subprocess.Popen[str] | None = None
        self.job_path = Path.cwd() / "xrai-job.json"

        form = ttk.Frame(self, padding=12)
        form.pack(fill="x")
        self.input_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.encoder_var = tk.StringVar(value="h264_nvenc")
        self.tile_var = tk.StringVar(value="768")
        self.scale_var = tk.StringVar(value="2")
        self.style_var = tk.StringVar(value="detail")
        self.backend_var = tk.StringVar(value="auto")
        self.device_var = tk.StringVar(value="CPU")
        self._row(form, 0, "Input", self.input_var, self._pick_input)
        self._row(form, 1, "Output", self.output_var, self._pick_output)
        ttk.Label(form, text="Encoder").grid(row=2, column=0, sticky="w")
        ttk.Combobox(
            form,
            textvariable=self.encoder_var,
            values=["h264_nvenc", "hevc_nvenc", "h264_qsv", "hevc_qsv", "h264_amf", "hevc_amf", "libx264"],
            state="readonly",
            width=24,
        ).grid(row=2, column=1, sticky="w")
        ttk.Label(form, text="Tile").grid(row=2, column=2, sticky="e")
        ttk.Entry(form, textvariable=self.tile_var, width=8).grid(row=2, column=3, sticky="w")
        ttk.Label(form, text="Scale").grid(row=2, column=4, sticky="e")
        ttk.Combobox(form, textvariable=self.scale_var, values=["1", "2", "3", "4"], width=4, state="readonly").grid(
            row=2, column=5, sticky="w"
        )
        ttk.Label(form, text="Style").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Combobox(
            form,
            textvariable=self.style_var,
            values=["detail", "smooth", "anime", "copy"],
            state="readonly",
            width=24,
        ).grid(row=3, column=1, sticky="w")
        ttk.Label(form, text="Backend").grid(row=4, column=0, sticky="w", pady=4)
        ttk.Combobox(
            form,
            textvariable=self.backend_var,
            values=["auto", "onnx", "openvino"],
            state="readonly",
            width=24,
        ).grid(row=4, column=1, sticky="w")
        ttk.Label(form, text="OpenVINO").grid(row=4, column=2, sticky="e")
        ttk.Combobox(
            form,
            textvariable=self.device_var,
            values=["CPU", "GPU", "NPU", "AUTO"],
            state="readonly",
            width=8,
        ).grid(row=4, column=3, sticky="w")

        buttons = ttk.Frame(self, padding=(12, 0))
        buttons.pack(fill="x")
        self.start_button = ttk.Button(buttons, text="Start job", command=self.start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(buttons, text="Stop", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=8)

        self.log = tk.Text(self, height=18, wrap="word")
        self.log.pack(fill="both", expand=True, padx=12, pady=12)

    def _row(self, parent, row: int, label: str, variable: tk.StringVar, browse) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(parent, textvariable=variable, width=64).grid(row=row, column=1, columnspan=4, sticky="ew")
        ttk.Button(parent, text="Browse", command=browse).grid(row=row, column=5, padx=6)

    def _pick_input(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("Video", "*.mp4 *.mkv *.mov *.avi"), ("All", "*.*")])
        if path:
            self.input_var.set(path)
            if not self.output_var.get():
                source = Path(path)
                self.output_var.set(str(source.with_name(source.stem + "-xrai.mp4")))

    def _pick_output(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".mp4", filetypes=[("MP4", "*.mp4")])
        if path:
            self.output_var.set(path)

    def write(self, line: str) -> None:
        self.log.insert("end", line + "\n")
        self.log.see("end")

    def start(self) -> None:
        if self.process is not None:
            return
        source = self.input_var.get().strip()
        destination = self.output_var.get().strip()
        if not source or not destination:
            self.write("Choose an input and an output.")
            return
        job = {
            "input": source,
            "output": destination,
            "tile": int(self.tile_var.get() or "768"),
            "scale": int(self.scale_var.get() or "1"),
            "encoder": self.encoder_var.get(),
            "backend": self.backend_var.get(),
            "openvino_device": self.device_var.get(),
            "style": self.style_var.get(),
        }
        self.job_path.write_text(json.dumps(job), encoding="utf-8")
        command = [sys.executable, "-m", "xraienhance", "--job", str(self.job_path)]
        self.write(" ".join(command))
        self.process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(Path(__file__).resolve().parents[1]),
        )
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.after(100, self.poll)

    def poll(self) -> None:
        process = self.process
        if process is None or process.stderr is None:
            return
        line = process.stderr.readline()
        if line:
            self.write(line.rstrip())
        if process.poll() is None:
            self.after(100, self.poll)
            return
        rest = process.stderr.read()
        if rest:
            self.write(rest.rstrip())
        self.write(f"worker exited {process.returncode}")
        self.process = None
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")

    def stop(self) -> None:
        if self.process is not None:
            self.process.terminate()


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
