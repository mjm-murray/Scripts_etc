"""Meeting Tool - record your microphone and/or system audio (what's playing on your
speakers) to a single .m4a, then transcribe it (or any existing file / whole folder).

- System audio is captured with WASAPI loopback (PyAudioWPatch), so you can mute
  your speakers/headphones and it still records.
- Mic and system audio are mixed to one mono 16 kHz track (ideal for Whisper).
- While recording, audio goes to a temp .wav. On Stop it is encoded to .m4a with
  ffmpeg and moved into the output folder (default: Documents\\Meetings).
- After saving it asks whether to transcribe. The Transcribe section can also run
  on a chosen file or on every un-transcribed file in a folder (see transcriber.py).
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import wave
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import numpy as np
import pyaudiowpatch as pyaudio

import transcriber as tr

APP_TITLE = "Meeting Tool"
OUT_RATE = 16000
MIX_LATENCY = 0.5            # seconds the mixer lags real time so slow sources can catch up
NONE_LABEL = "(none)"
SETTINGS = Path(os.environ.get("APPDATA", str(Path.home()))) / "MeetingRecorder" / "settings.json"
DEFAULT_OUT = Path.home() / "Documents" / "Meetings"


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_settings(d: dict) -> None:
    try:
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(d, indent=2), encoding="utf-8")
    except Exception:
        pass


def find_ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if p and Path(p).exists():
            return p
    except Exception:
        pass
    return shutil.which("ffmpeg")


# ---------------------------------------------------------------- audio capture
class Resampler:
    """Stateful linear resampler (mono float32) so chunk boundaries stay smooth."""

    def __init__(self, in_rate: float, out_rate: float):
        self.step = in_rate / out_rate
        self.pos = 0.0
        self.buf = np.zeros(0, dtype=np.float32)

    def process(self, x: np.ndarray) -> np.ndarray:
        buf = np.concatenate((self.buf, x))
        n = len(buf)
        if n < 2:
            self.buf = buf
            return np.zeros(0, dtype=np.float32)
        idx = np.arange(self.pos, n - 1, self.step)
        out = np.interp(idx, np.arange(n), buf).astype(np.float32)
        nxt = (idx[-1] + self.step) if len(idx) else self.pos
        k = max(0, min(int(nxt), n - 1))
        self.buf = buf[k:]
        self.pos = nxt - k
        return out


class Source:
    def __init__(self, pa: pyaudio.PyAudio, dev: dict):
        self.dev = dev
        self.channels = int(dev["maxInputChannels"])
        self.rate = int(dev["defaultSampleRate"])
        self.rs = Resampler(self.rate, OUT_RATE)
        self.lock = threading.Lock()
        self.chunks: list[np.ndarray] = []
        self.level = 0.0
        self.stream = pa.open(
            format=pyaudio.paInt16,
            channels=self.channels,
            rate=self.rate,
            input=True,
            input_device_index=int(dev["index"]),
            frames_per_buffer=1024,
            stream_callback=self._cb,
        )

    def _cb(self, in_data, frame_count, time_info, status):
        x = np.frombuffer(in_data, dtype=np.int16).astype(np.float32) / 32768.0
        if self.channels > 1:
            x = x[: len(x) // self.channels * self.channels].reshape(-1, self.channels).mean(axis=1)
        y = self.rs.process(x)
        if len(y):
            with self.lock:
                self.chunks.append(y)
                self.level = float(np.sqrt(np.mean(y * y)))
        return (None, pyaudio.paContinue)

    def take(self, n: int) -> np.ndarray:
        """Return exactly n samples; zero-pad if the source hasn't produced enough
        (loopback sources deliver nothing while the system is silent)."""
        with self.lock:
            if self.chunks:
                data = np.concatenate(self.chunks)
            else:
                data = np.zeros(0, dtype=np.float32)
            if len(data) >= n:
                out, rest = data[:n], data[n:]
                self.chunks = [rest] if len(rest) else []
            else:
                out = np.concatenate((data, np.zeros(n - len(data), dtype=np.float32)))
                self.chunks = []
        return out

    def close(self) -> None:
        try:
            self.stream.stop_stream()
            self.stream.close()
        except Exception:
            pass


class Recorder:
    def __init__(self, pa: pyaudio.PyAudio, devices: list[dict], wav_path: Path):
        self.sources = [Source(pa, d) for d in devices]
        self.wav_path = wav_path
        self.stop_evt = threading.Event()
        self.wf = wave.open(str(wav_path), "wb")
        self.wf.setnchannels(1)
        self.wf.setsampwidth(2)
        self.wf.setframerate(OUT_RATE)
        self.t0 = time.monotonic()
        self.written = 0
        self.thread = threading.Thread(target=self._mix_loop, daemon=True)
        self.thread.start()

    def _tick(self, latency: float) -> None:
        target = int((time.monotonic() - self.t0 - latency) * OUT_RATE)
        n = target - self.written
        if n <= 0:
            return
        mix = np.zeros(n, dtype=np.float32)
        for s in self.sources:
            mix += s.take(n)
        if len(self.sources) > 1:
            mix *= 0.8
        pcm = (np.clip(mix, -1.0, 1.0) * 32767).astype(np.int16)
        self.wf.writeframes(pcm.tobytes())
        self.written += n

    def _mix_loop(self) -> None:
        while not self.stop_evt.wait(0.1):
            self._tick(MIX_LATENCY)

    def stop(self) -> None:
        for s in self.sources:
            s.close()
        self.stop_evt.set()
        self.thread.join()
        self._tick(0.0)
        self.wf.close()

    def levels(self) -> list[float]:
        return [s.level for s in self.sources]


# ------------------------------------------------------------------------ GUI
def device_label(d: dict) -> str:
    return d["name"]


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("680x700")
        self.minsize(600, 620)
        self.pa = pyaudio.PyAudio()
        self.settings = load_settings()
        self.rec: Recorder | None = None
        self.started_at = 0.0
        self.stem = ""
        self.ui_q: "queue.Queue" = queue.Queue()
        self.encode_thread: threading.Thread | None = None
        self.mics: list[dict] = []
        self.loops: list[dict] = []

        self.runner = tr.Runner(
            log=lambda s: self.ui_q.put(lambda s=s: self._log(s)),
            on_state=lambda cur, n: self.ui_q.put(lambda: self._set_tstate(cur, n)),
        )
        self._build()
        self._refresh_devices()
        for m in tr.environment_report():
            self._log(m)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(200, self._tick)

    # -- layout
    def _build(self) -> None:
        pad = {"padx": 10, "pady": 4}
        f = ttk.Frame(self)
        f.pack(fill="both", expand=True, padx=6, pady=6)
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="Microphone:").grid(row=0, column=0, sticky="w", **pad)
        self.mic_var = tk.StringVar()
        self.mic_cb = ttk.Combobox(f, textvariable=self.mic_var, state="readonly")
        self.mic_cb.grid(row=0, column=1, sticky="ew", **pad)
        self.mic_bar = ttk.Progressbar(f, maximum=100, length=70)
        self.mic_bar.grid(row=0, column=2, **pad)

        ttk.Label(f, text="System audio:").grid(row=1, column=0, sticky="w", **pad)
        self.sys_var = tk.StringVar()
        self.sys_cb = ttk.Combobox(f, textvariable=self.sys_var, state="readonly")
        self.sys_cb.grid(row=1, column=1, sticky="ew", **pad)
        self.sys_bar = ttk.Progressbar(f, maximum=100, length=70)
        self.sys_bar.grid(row=1, column=2, **pad)

        ttk.Label(f, text="Save to:").grid(row=2, column=0, sticky="w", **pad)
        self.out_var = tk.StringVar(value=self.settings.get("out_dir", str(DEFAULT_OUT)))
        ttk.Entry(f, textvariable=self.out_var).grid(row=2, column=1, sticky="ew", **pad)
        ttk.Button(f, text="Browse...", command=self._browse).grid(row=2, column=2, **pad)

        btns = ttk.Frame(f)
        btns.grid(row=3, column=0, columnspan=3, pady=(14, 4))
        self.rec_btn = ttk.Button(btns, text="Start recording", width=18, command=self._toggle)
        self.rec_btn.pack(side="left", padx=4)
        self.refresh_btn = ttk.Button(btns, text="Refresh devices", command=self._refresh_devices)
        self.refresh_btn.pack(side="left", padx=4)
        ttk.Button(btns, text="Open folder", command=self._open_folder).pack(side="left", padx=4)

        self.time_var = tk.StringVar(value="00:00:00")
        ttk.Label(f, textvariable=self.time_var, font=("Segoe UI", 22)).grid(row=4, column=0, columnspan=3, pady=(10, 0))
        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(f, textvariable=self.status_var, wraplength=620, foreground="#555").grid(
            row=5, column=0, columnspan=3, pady=4)

        # ---- Transcribe section
        tf = ttk.LabelFrame(self, text="Transcribe")
        tf.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        tf.columnconfigure(0, weight=1)
        tf.rowconfigure(3, weight=1)

        opts = ttk.Frame(tf)
        opts.grid(row=0, column=0, columnspan=2, sticky="ew", padx=8, pady=(6, 2))
        ttk.Label(opts, text="Whisper model:").pack(side="left")
        self.model_var = tk.StringVar(value=self.settings.get("model", "turbo"))
        ttk.Combobox(opts, textvariable=self.model_var, values=tr.MODELS, state="readonly",
                     width=9).pack(side="left", padx=(4, 14))
        self.fmt_var = tk.BooleanVar(value=self.settings.get("format", True))
        self.docx_var = tk.BooleanVar(value=self.settings.get("docx", True))
        self.notes_var = tk.BooleanVar(value=self.settings.get("notes", True))
        ttk.Checkbutton(opts, text="Speaker labels", variable=self.fmt_var).pack(side="left", padx=4)
        ttk.Checkbutton(opts, text="Word doc", variable=self.docx_var).pack(side="left", padx=4)
        ttk.Checkbutton(opts, text="Meeting notes", variable=self.notes_var).pack(side="left", padx=4)

        tb = ttk.Frame(tf)
        tb.grid(row=1, column=0, columnspan=2, sticky="w", padx=8, pady=4)
        ttk.Button(tb, text="Transcribe a file...", command=self._pick_file).pack(side="left", padx=(0, 6))
        ttk.Button(tb, text="Transcribe folder...", command=self._pick_folder).pack(side="left", padx=6)
        self.cancel_btn = ttk.Button(tb, text="Cancel", command=self.runner.cancel, state="disabled")
        self.cancel_btn.pack(side="left", padx=6)

        self.tstatus_var = tk.StringVar(value="Idle.")
        ttk.Label(tf, textvariable=self.tstatus_var, foreground="#555").grid(
            row=2, column=0, columnspan=2, sticky="w", padx=8)

        self.log_txt = tk.Text(tf, height=10, wrap="word", state="disabled", font=("Consolas", 9))
        self.log_txt.grid(row=3, column=0, sticky="nsew", padx=(8, 0), pady=(2, 8))
        sb = ttk.Scrollbar(tf, command=self.log_txt.yview)
        sb.grid(row=3, column=1, sticky="ns", pady=(2, 8), padx=(0, 8))
        self.log_txt.configure(yscrollcommand=sb.set)

    # -- devices
    def _refresh_devices(self) -> None:
        if self.rec:
            return
        try:
            self.pa.terminate()
        except Exception:
            pass
        self.pa = pyaudio.PyAudio()
        wasapi = self.pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        self.mics, self.loops = [], []
        for i in range(self.pa.get_device_count()):
            d = self.pa.get_device_info_by_index(i)
            if d["hostApi"] == wasapi["index"] and d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice"):
                self.mics.append(d)
        self.loops = list(self.pa.get_loopback_device_info_generator())

        mic_names = [NONE_LABEL] + [device_label(d) for d in self.mics]
        sys_names = [NONE_LABEL] + [device_label(d) for d in self.loops]
        self.mic_cb["values"] = mic_names
        self.sys_cb["values"] = sys_names

        def_mic = None
        try:
            def_mic = self.pa.get_device_info_by_index(wasapi["defaultInputDevice"])["name"]
        except Exception:
            pass
        def_loop = None
        try:
            def_loop = self.pa.get_default_wasapi_loopback()["name"]
        except Exception:
            pass

        want_mic = self.settings.get("mic") or def_mic
        want_sys = self.settings.get("system") or def_loop
        self.mic_var.set(want_mic if want_mic in mic_names else (def_mic if def_mic in mic_names else NONE_LABEL))
        self.sys_var.set(want_sys if want_sys in sys_names else (def_loop if def_loop in sys_names else NONE_LABEL))
        self.status_var.set(f"Found {len(self.mics)} microphone(s) and {len(self.loops)} system-audio device(s).")

    def _selected(self) -> list[dict]:
        out = []
        for name, pool in ((self.mic_var.get(), self.mics), (self.sys_var.get(), self.loops)):
            if name and name != NONE_LABEL:
                for d in pool:
                    if device_label(d) == name:
                        out.append(d)
                        break
        return out

    def _browse(self) -> None:
        p = filedialog.askdirectory(initialdir=self.out_var.get() or str(DEFAULT_OUT))
        if p:
            self.out_var.set(p)

    def _open_folder(self) -> None:
        p = self.out_var.get()
        Path(p).mkdir(parents=True, exist_ok=True)
        os.startfile(p)  # type: ignore[attr-defined]

    # -- recording
    def _toggle(self) -> None:
        if self.rec:
            self._stop()
        else:
            self._start()

    def _start(self) -> None:
        devs = self._selected()
        if not devs:
            messagebox.showwarning(APP_TITLE, "Pick a microphone and/or a system-audio source first.")
            return
        out_dir = Path(self.out_var.get())
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            messagebox.showerror(APP_TITLE, f"Can't use output folder:\n{e}")
            return
        self.stem = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
        tmp_dir = Path(tempfile.gettempdir()) / "MeetingRecorder"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        wav = tmp_dir / f"{self.stem}.wav"
        try:
            self.rec = Recorder(self.pa, devs, wav)
        except Exception as e:
            self.rec = None
            messagebox.showerror(APP_TITLE, f"Could not open audio device:\n{e}")
            return
        self.settings.update(mic=self.mic_var.get(), system=self.sys_var.get(), out_dir=str(out_dir))
        save_settings(self.settings)
        self.started_at = time.monotonic()
        self.rec_btn.configure(text="Stop recording")
        for w in (self.mic_cb, self.sys_cb, self.refresh_btn):
            w.configure(state="disabled")
        self.status_var.set("Recording... (you can mute your speakers; system audio is still captured)")

    def _stop(self) -> None:
        rec, self.rec = self.rec, None
        if not rec:
            return
        self.rec_btn.configure(state="disabled", text="Encoding...")
        self.status_var.set("Stopping and encoding...")
        out_dir = Path(self.out_var.get())
        stem = self.stem
        self.encode_thread = threading.Thread(target=self._finish, args=(rec, out_dir, stem), daemon=True)
        self.encode_thread.start()

    def _finish(self, rec: Recorder, out_dir: Path, stem: str) -> None:
        msg = ""
        saved: Path | None = None
        try:
            rec.stop()
            wav = rec.wav_path
            ff = find_ffmpeg()
            if ff:
                m4a = wav.with_suffix(".m4a")
                r = subprocess.run(
                    [ff, "-y", "-loglevel", "error", "-i", str(wav), "-c:a", "aac", "-b:a", "64k", str(m4a)],
                    capture_output=True, text=True, creationflags=0x08000000)
                if r.returncode != 0 or not m4a.exists():
                    raise RuntimeError(r.stderr.strip() or "ffmpeg failed")
                final = out_dir / m4a.name
                shutil.move(str(m4a), str(final))
                wav.unlink(missing_ok=True)
                msg = f"Saved: {final}"
                saved = final
            else:
                final = out_dir / wav.name
                shutil.move(str(wav), str(final))
                msg = f"ffmpeg not found; saved uncompressed WAV: {final}"
                saved = final
        except Exception as e:
            msg = f"ERROR: {e}  (raw audio may remain in {tempfile.gettempdir()}\\MeetingRecorder)"
        self.ui_q.put(lambda: self._done(msg, saved))

    def _done(self, msg: str, saved: Path | None = None) -> None:
        self.status_var.set(msg)
        self.rec_btn.configure(state="normal", text="Start recording")
        for w in (self.mic_cb, self.sys_cb):
            w.configure(state="readonly")
        self.refresh_btn.configure(state="normal")
        self.time_var.set("00:00:00")
        if saved is not None and messagebox.askyesno(APP_TITLE, f"Saved {saved.name}.\n\nTranscribe it now?"):
            self._queue([saved])

    # -- transcription
    def _stages(self) -> dict:
        return {"format": self.fmt_var.get(), "docx": self.docx_var.get(), "notes": self.notes_var.get()}

    def _log(self, s: str) -> None:
        t = self.log_txt
        t.configure(state="normal")
        t.insert("end", s + "\n")
        n = int(t.index("end-1c").split(".")[0])
        if n > 3000:
            t.delete("1.0", f"{n - 3000}.0")
        t.see("end")
        t.configure(state="disabled")

    def _set_tstate(self, cur: str | None, queued: int) -> None:
        if cur:
            self.tstatus_var.set(f"Transcribing: {cur}" + (f"   (+{queued} queued)" if queued else ""))
            self.cancel_btn.configure(state="normal")
        else:
            self.tstatus_var.set("Idle.")
            self.cancel_btn.configure(state="disabled")

    def _queue(self, paths: list[Path]) -> None:
        self.settings.update(model=self.model_var.get(), **self._stages())
        save_settings(self.settings)
        self.runner.add(paths, self.model_var.get(), self._stages())

    def _pick_file(self) -> None:
        exts = " ".join(f"*{e}" for e in tr.MEDIA_EXTS)
        files = filedialog.askopenfilenames(
            title="Choose recording(s) to transcribe",
            initialdir=self.out_var.get() if Path(self.out_var.get()).exists() else str(Path.home()),
            filetypes=[("Audio / video", exts), ("All files", "*.*")])
        if files:
            self._queue([Path(f) for f in files])

    def _pick_folder(self) -> None:
        start = self.out_var.get() if Path(self.out_var.get()).exists() else str(Path.home())
        folder = filedialog.askdirectory(title="Folder to transcribe", initialdir=start)
        if not folder:
            return
        allm = tr.media_in(Path(folder))
        todo = [p for p in allm if tr.needs_work(p, self._stages())]
        if not allm:
            messagebox.showinfo(APP_TITLE, "No audio/video files found in that folder.")
            return
        if not todo:
            messagebox.showinfo(APP_TITLE, f"All {len(allm)} file(s) in that folder are already transcribed.")
            return
        names = "\n".join(p.name for p in todo[:12]) + (f"\n... and {len(todo) - 12} more" if len(todo) > 12 else "")
        if messagebox.askyesno(APP_TITLE, f"{len(todo)} of {len(allm)} file(s) need transcribing:\n\n{names}\n\nStart?"):
            self._queue(todo)

    # -- periodic UI
    def _tick(self) -> None:
        while True:
            try:
                self.ui_q.get_nowait()()
            except queue.Empty:
                break
        if self.rec:
            el = int(time.monotonic() - self.started_at)
            self.time_var.set(f"{el // 3600:02d}:{el // 60 % 60:02d}:{el % 60:02d}")
            for s in self.rec.sources:
                bar = self.sys_bar if s.dev.get("isLoopbackDevice") else self.mic_bar
                bar["value"] = min(100, s.level * 400)
        else:
            self.mic_bar["value"] = 0
            self.sys_bar["value"] = 0
        self.after(200, self._tick)

    def _on_close(self) -> None:
        if self.rec:
            if not messagebox.askyesno(APP_TITLE, "A recording is in progress. Stop and save it, then quit?"):
                return
            self._stop()
        if self.encode_thread and self.encode_thread.is_alive():
            self.encode_thread.join()
        if self.runner.busy:
            if not messagebox.askyesno(APP_TITLE, "Transcription is still running. Cancel it and quit?"):
                return
            self.runner.cancel()
        self.destroy()


if __name__ == "__main__":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    App().mainloop()
