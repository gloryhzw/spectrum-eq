"""Audio player with a live high-pass filter you can adjust while the music plays.

    python hp_player.py [audio file]      (no file: the newest file in .\\music, or pick one with "Open")

Controls (window):
  Cutoff        20-200 Hz high-pass corner
  Slope         Off / 12 / 24 / 48 dB per octave (Butterworth, no boost, can't clip)
  Dynamic       the cutoff rises by itself while the sub-bass (20-60 Hz) is louder than the threshold and
                relaxes back when it calms down - like a speaker-protection limiter that only touches the bass
  Bypass (B)    A/B the filter instantly;  Space = play/pause;  Left/Right = -/+ 5 s
Plays through the Windows default output device (shared mode, so Windows' volume still applies).
"""
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

import numpy as np
import sounddevice as sd
import soundfile as sf
from scipy import signal

HERE = Path(__file__).resolve().parent
BLOCK = 1024
SLOPES = {"Off": 0, "12 dB/oct": 2, "24 dB/oct": 4, "48 dB/oct": 8}      # Butterworth order


class Engine:
    """Streams a file through the filter. All settings are plain attributes the GUI writes and the audio
    callback reads; the callback never blocks."""

    def __init__(self):
        self.data = None
        self.fs = 48000
        self.pos = 0
        self.playing = False
        self.lock = threading.Lock()
        # settings (GUI writes)
        self.cutoff = 45.0
        self.order = 4
        self.bypass = False
        self.dynamic = False
        self.threshold_db = -24.0      # sub-bass RMS (dBFS) where the dynamic filter starts to act
        self.max_cutoff = 120.0
        self.volume = 1.0
        # live state (GUI reads)
        self.eff_cutoff = self.cutoff
        self.sub_db = -120.0
        self.out_peak = 0.0
        self.clips = 0
        self._sos = None
        self._zi = None
        self._key = None
        self._band = None
        self._band_zi = None
        self.stream = None

    # ---- file / stream ----
    def load(self, path):
        data, fs = sf.read(str(path), dtype="float32", always_2d=True)
        self.stop()
        with self.lock:
            self.data, self.fs, self.pos = data, fs, 0
            self._sos = self._zi = self._key = None
            self._band = signal.butter(4, [20, 60], "bandpass", fs=fs, output="sos")
            self._band_zi = np.zeros((self._band.shape[0], 2, data.shape[1]))
        self.stream = self._open_stream(fs, data.shape[1])

    def _open_stream(self, fs, ch):
        kw = dict(samplerate=fs, channels=ch, blocksize=BLOCK, dtype="float32", callback=self._callback)
        try:                                            # WASAPI shared: low latency, Windows converts the rate
            dev_name = sd.query_devices(kind="output")["name"]
            api = next(i for i, h in enumerate(sd.query_hostapis()) if "WASAPI" in h["name"])
            dev = next(i for i, d in enumerate(sd.query_devices())
                       if d["hostapi"] == api and d["max_output_channels"] >= ch and dev_name[:20] in d["name"])
            s = sd.OutputStream(device=dev, extra_settings=sd.WasapiSettings(auto_convert=True), **kw)
        except Exception:
            s = sd.OutputStream(**kw)                   # fallback: default device (MME)
        s.start()
        return s

    def stop(self):
        if self.stream:
            self.stream.stop()
            self.stream.close()
            self.stream = None
        self.playing = False

    def seek(self, seconds):
        with self.lock:
            if self.data is not None:
                self.pos = int(np.clip(seconds * self.fs, 0, len(self.data) - 1))

    # ---- DSP ----
    def _filter(self, order, fc, ch):
        key = (order, round(fc, 1))
        if key != self._key:
            new = signal.butter(order, fc, "highpass", fs=self.fs, output="sos")
            if self._zi is None or self._sos is None or self._sos.shape != new.shape:
                self._zi = np.zeros((new.shape[0], 2, ch))           # slope changed: fresh state
            self._sos, self._key = new, key                           # same slope: keep state (no click)
        return self._sos

    def _callback(self, out, frames, t, status):
        with self.lock:
            if self.data is None or not self.playing:
                out.fill(0)
                return
            chunk = self.data[self.pos:self.pos + frames]
            self.pos += len(chunk)
            if len(chunk) < frames:
                self.playing = False
                chunk = np.vstack([chunk, np.zeros((frames - len(chunk), self.data.shape[1]), np.float32)])
            # sub-bass level of the music (before the filter): what the dynamic mode reacts to
            band, self._band_zi = signal.sosfilt(self._band, chunk, axis=0, zi=self._band_zi)
            rms = float(np.sqrt(np.mean(band ** 2)) + 1e-12)
            self.sub_db = 20 * np.log10(rms)
            target = self.cutoff
            if self.dynamic and self.sub_db > self.threshold_db:
                over = self.sub_db - self.threshold_db                # every dB over the threshold
                target = min(self.max_cutoff, self.cutoff * 10 ** (over / 20))   # raises the corner ~1:1
            # attack fast (~40 ms), release slow (~600 ms); also smooths manual slider moves
            dt = frames / self.fs
            k = 1 - np.exp(-dt / (0.04 if target > self.eff_cutoff else 0.6))
            self.eff_cutoff += (target - self.eff_cutoff) * k
            y = chunk
            if not self.bypass and self.order:
                sos = self._filter(self.order, self.eff_cutoff, chunk.shape[1])
                y, self._zi = signal.sosfilt(sos, chunk, axis=0, zi=self._zi)
            y = y * self.volume
            peak = float(np.max(np.abs(y))) if len(y) else 0.0
            self.out_peak = max(peak, self.out_peak * 0.9)
            if peak >= 1.0:
                self.clips += 1
            out[:] = np.clip(y, -1, 1)


class App:
    def __init__(self, root, engine, path):
        self.e, self.root = engine, root
        root.title("HP Filter Player")
        root.geometry("560x430")
        root.minsize(480, 400)
        pad = dict(padx=10, pady=4)

        top = ttk.Frame(root); top.pack(fill="x", **pad)
        ttk.Button(top, text="Open…", command=self.open).pack(side="left")
        self.play_btn = ttk.Button(top, text="▶ Play", width=10, command=self.toggle)
        self.play_btn.pack(side="left", padx=6)
        self.title = ttk.Label(top, text="", width=48, anchor="w")
        self.title.pack(side="left", fill="x", expand=True)

        posf = ttk.Frame(root); posf.pack(fill="x", **pad)
        self.pos_var = tk.DoubleVar()
        self.pos_scale = ttk.Scale(posf, from_=0, to=1, variable=self.pos_var, command=self._seek_drag)
        self.pos_scale.pack(side="left", fill="x", expand=True)
        self.pos_lbl = ttk.Label(posf, text="0:00 / 0:00", width=12)
        self.pos_lbl.pack(side="left")
        self.pos_scale.bind("<ButtonRelease-1>", self._seek_release)
        self._dragging = False
        self.pos_scale.bind("<ButtonPress-1>", lambda ev: setattr(self, "_dragging", True))

        f = ttk.LabelFrame(root, text="High-pass filter"); f.pack(fill="x", **pad)
        self.cut = tk.DoubleVar(value=engine.cutoff)
        self._row(f, 0, "Cutoff", ttk.Scale(f, from_=np.log10(20), to=np.log10(200), value=np.log10(engine.cutoff),
                                            command=lambda v: self._set("cutoff", 10 ** float(v))))
        self.cut_lbl = ttk.Label(f, text="", width=10); self.cut_lbl.grid(row=0, column=2, sticky="w")
        ttk.Label(f, text="Slope").grid(row=1, column=0, sticky="w", padx=6)
        self.slope = tk.StringVar(value="24 dB/oct")
        sf_ = ttk.Frame(f); sf_.grid(row=1, column=1, columnspan=2, sticky="w")
        for name in SLOPES:
            ttk.Radiobutton(sf_, text=name, value=name, variable=self.slope,
                            command=lambda: self._set("order", SLOPES[self.slope.get()])).pack(side="left", padx=3)
        self.byp = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Bypass (B) — hear the original", variable=self.byp,
                        command=lambda: self._set("bypass", self.byp.get())).grid(row=2, column=1, sticky="w", pady=2)
        f.columnconfigure(1, weight=1)

        d = ttk.LabelFrame(root, text="Dynamic (cutoff rises while the sub-bass is loud)"); d.pack(fill="x", **pad)
        self.dyn = tk.BooleanVar(value=False)
        ttk.Checkbutton(d, text="Dynamic on", variable=self.dyn,
                        command=lambda: self._set("dynamic", self.dyn.get())).grid(row=0, column=1, sticky="w")
        self._row(d, 1, "Threshold", ttk.Scale(d, from_=-48, to=-6, value=engine.threshold_db,
                                               command=lambda v: self._set("threshold_db", float(v))))
        self.thr_lbl = ttk.Label(d, text="", width=10); self.thr_lbl.grid(row=1, column=2, sticky="w")
        self._row(d, 2, "Max cutoff", ttk.Scale(d, from_=60, to=200, value=engine.max_cutoff,
                                                command=lambda v: self._set("max_cutoff", float(v))))
        self.max_lbl = ttk.Label(d, text="", width=10); self.max_lbl.grid(row=2, column=2, sticky="w")
        d.columnconfigure(1, weight=1)

        m = ttk.LabelFrame(root, text="Now"); m.pack(fill="x", **pad)
        self._row(m, 0, "Volume", ttk.Scale(m, from_=0, to=1, value=engine.volume,
                                            command=lambda v: self._set("volume", float(v))))
        ttk.Label(m, text="Sub-bass 20-60 Hz").grid(row=1, column=0, sticky="w", padx=6)
        self.sub_bar = ttk.Progressbar(m, maximum=60); self.sub_bar.grid(row=1, column=1, sticky="ew", padx=6)
        self.sub_lbl = ttk.Label(m, text="", width=10); self.sub_lbl.grid(row=1, column=2, sticky="w")
        ttk.Label(m, text="Filter now at").grid(row=2, column=0, sticky="w", padx=6)
        self.eff_lbl = ttk.Label(m, text="", font=("Segoe UI", 11, "bold")); self.eff_lbl.grid(row=2, column=1, sticky="w", padx=6)
        self.clip_lbl = ttk.Label(m, text=""); self.clip_lbl.grid(row=2, column=2, sticky="w")
        m.columnconfigure(1, weight=1)

        root.bind("<space>", lambda ev: self.toggle())
        root.bind("<b>", lambda ev: (self.byp.set(not self.byp.get()), self._set("bypass", self.byp.get())))
        root.bind("<Left>", lambda ev: self.e.seek(self.e.pos / self.e.fs - 5))
        root.bind("<Right>", lambda ev: self.e.seek(self.e.pos / self.e.fs + 5))
        root.protocol("WM_DELETE_WINDOW", self.quit)
        if path:
            self.load(path)
        self.tick()

    def _row(self, parent, r, label, widget):
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", padx=6)
        widget.grid(row=r, column=1, sticky="ew", padx=6, pady=2)

    def _set(self, name, value):
        setattr(self.e, name, value)

    def load(self, path):
        self.e.load(path)
        self.title.config(text=Path(path).stem[:60])
        self.pos_scale.config(to=len(self.e.data) / self.e.fs)
        self.e.playing = True
        self.play_btn.config(text="⏸ Pause")

    def open(self):
        p = filedialog.askopenfilename(initialdir=HERE / "music",
                                       filetypes=[("Audio", "*.flac *.wav *.ogg *.mp3"), ("All", "*.*")])
        if p:
            self.load(p)

    def toggle(self):
        if self.e.data is None:
            return self.open()
        if not self.e.playing and self.e.pos >= len(self.e.data) - 1:
            self.e.seek(0)
        self.e.playing = not self.e.playing
        self.play_btn.config(text="⏸ Pause" if self.e.playing else "▶ Play")

    def _seek_drag(self, v):
        pass                                             # seek on release only (no stutter while dragging)

    def _seek_release(self, ev):
        self.e.seek(self.pos_var.get())
        self._dragging = False

    def tick(self):
        e = self.e
        if e.data is not None:
            cur, tot = e.pos / e.fs, len(e.data) / e.fs
            if not self._dragging:
                self.pos_var.set(cur)
            self.pos_lbl.config(text=f"{int(cur // 60)}:{int(cur % 60):02d} / {int(tot // 60)}:{int(tot % 60):02d}")
            if not e.playing:
                self.play_btn.config(text="▶ Play")
        self.cut_lbl.config(text=f"{e.cutoff:.0f} Hz")
        self.thr_lbl.config(text=f"{e.threshold_db:.0f} dBFS")
        self.max_lbl.config(text=f"{e.max_cutoff:.0f} Hz")
        self.sub_bar["value"] = max(0, e.sub_db + 60)
        self.sub_lbl.config(text=f"{e.sub_db:.0f} dBFS")
        if e.bypass or not e.order:
            self.eff_lbl.config(text="OFF (bypass)" if e.bypass else "OFF (slope Off)")
        else:
            self.eff_lbl.config(text=f"{e.eff_cutoff:.0f} Hz" + ("  ↑ dynamic" if e.eff_cutoff > e.cutoff + 2 else ""))
        self.clip_lbl.config(text=f"CLIP ×{e.clips}" if e.clips else "")
        self.root.after(50, self.tick)

    def quit(self):
        self.e.stop()
        self.root.destroy()


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else None
    if not path:
        files = sorted((HERE / "music").glob("*.*"), key=lambda p: p.stat().st_mtime, reverse=True)
        path = str(files[0]) if files else None
    root = tk.Tk()
    App(root, Engine(), path)
    root.mainloop()


if __name__ == "__main__":
    main()
