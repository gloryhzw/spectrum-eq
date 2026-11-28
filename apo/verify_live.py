"""Live check: play a quiet 60 Hz + 1 kHz tone through Windows (shared mode, so it passes the APO),
record the default device's loopback, and compare levels with a flat config vs. a 300 Hz high-pass."""
import os, threading, time
import numpy as np
import pyaudiowpatch as pa

CFG = r"C:\ProgramData\AudioFilterEQ\eq.txt"
LOG = r"C:\ProgramData\AudioFilterEQ\apo.log"


def write_cfg(text):
    tmp = CFG + ".tmp"
    open(tmp, "w").write(text)
    os.replace(tmp, CFG)


p = pa.PyAudio()
wasapi = p.get_host_api_info_by_type(pa.paWASAPI)
out = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
lb = p.get_loopback_device_info_generator()
loop = next(d for d in lb if out["name"] in d["name"])
fs = int(out["defaultSampleRate"])
print("output:", out["name"], fs, "Hz")

t_play = np.arange(fs * 12) / fs
tone = (0.01 * np.sin(2 * np.pi * 60 * t_play) + 0.01 * np.sin(2 * np.pi * 1000 * t_play)).astype(np.float32)
stereo = np.repeat(tone[:, None], 2, axis=1).copy()

rec, recording = [], threading.Event()


def cb(data, frames, ti, status):
    if recording.is_set():
        rec.append(np.frombuffer(data, np.float32).reshape(-1, loop["maxInputChannels"])[:, 0].copy())
    return (None, pa.paContinue)


cap = p.open(format=pa.paFloat32, channels=loop["maxInputChannels"], rate=int(loop["defaultSampleRate"]),
             input=True, input_device_index=loop["index"], frames_per_buffer=1024, stream_callback=cb)
play = p.open(format=pa.paFloat32, channels=2, rate=fs, output=True, output_device_index=out["index"])
pos = 0


def player():
    global pos
    while pos < len(stereo):
        play.write(stereo[pos:pos + 1024].tobytes()); pos += 1024


def level(sig, f):
    n = len(sig); w = np.hanning(n)
    spec = np.abs(np.fft.rfft(sig * w)) / (w.sum() / 2)
    freqs = np.fft.rfftfreq(n, 1 / fs)
    k = np.argmin(np.abs(freqs - f))
    return 20 * np.log10(spec[k - 3:k + 4].max() + 1e-12)


def measure(label, cfg):
    write_cfg(cfg); time.sleep(0.6)
    rec.clear(); recording.set(); time.sleep(2.0); recording.clear()
    sig = np.concatenate(rec)[-fs:]
    print(f"  {label:<22} 60 Hz {level(sig, 60):7.1f} dBFS   1 kHz {level(sig, 1000):7.1f} dBFS")


write_cfg("preamp 0\n")
th = threading.Thread(target=player); th.start()
time.sleep(1.0)
measure("flat", "preamp 0\n")
measure("hp 300 Hz 48 dB/oct", "hp 300 48\n")
measure("bypass", "bypass 1\nhp 300 48\n")
measure("flat again", "preamp 0\n")
th.join(); play.close(); cap.close(); p.terminate()
print("\napo.log tail:")
print("".join(open(LOG, encoding="utf-8", errors="replace").readlines()[-8:]) if os.path.exists(LOG) else "  (no log - APO never ran)")
