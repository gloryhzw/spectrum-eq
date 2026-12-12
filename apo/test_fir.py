"""Offline test of the FIR (room correction) part of afx_apo.dll via test_host.exe. Plays nothing.

Checks: exact impulse response (output = filter delayed by the 256-sample block), per-speaker filters, a
speaker without a filter gets the same delay, FIR + biquads + preamp, 16/24-bit WAVs, a file made for the
wrong sample rate is refused (no FIR, no delay), bypass turns the FIR off, glitch-free switching, CPU cost.
"""
import os
import struct
import subprocess
import sys
import tempfile

import numpy as np
from scipy import signal
from scipy.io import wavfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
FS, B = 48000, 256
tmp = tempfile.mkdtemp(prefix="afx_fir_test_")
CFG, LOG = os.path.join(tmp, "eq.txt"), os.path.join(tmp, "apo.log")
fails = []


def host(*args):
    r = subprocess.run([os.path.join(HERE, "test_host.exe"), os.path.join(HERE, "afx_apo.dll"), CFG, LOG, *args],
                       capture_output=True, text=True, timeout=300)
    if r.returncode:
        sys.exit(f"host failed: {r.stdout}{r.stderr}")
    return r.stdout, r.stderr


def impulse(cfg, n):
    open(CFG, "w").write(cfg)
    out, _ = host("impulse", str(n))
    a = np.array([[float(v) for v in ln.split()] for ln in out.strip().split("\n")])
    return a[:, 0], a[:, 1]


def check(name, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {name} {detail}")
    if not ok:
        fails.append(name)


def write_pcm(path, x, bits):
    if bits == 16:
        wavfile.write(path, FS, np.round(np.clip(x, -1, 1 - 2 ** -15) * 32768).astype(np.int16))
        return
    v = np.round(np.clip(x, -1, 1 - 2 ** -23) * 8388608).astype(np.int32)       # 24-bit by hand
    data = b"".join(struct.pack("<i", int(s))[:3] for s in v)
    hdr = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(data), b"WAVE", b"fmt ", 16, 1, 1, FS, FS * 3, 3, 24,
                      b"data", len(data))
    open(path, "wb").write(hdr + data)


rng = np.random.default_rng(1)
hL = (rng.standard_normal(5000) * np.exp(-np.arange(5000) / 800) * 0.2).astype(np.float32)
hR = (rng.standard_normal(300) * np.exp(-np.arange(300) / 60) * 0.3).astype(np.float32)
for nm, h in (("hL", hL), ("hR", hR)):
    wavfile.write(os.path.join(tmp, f"{nm}_48000.wav"), FS, h)
    wavfile.write(os.path.join(tmp, f"{nm}_44100.wav"), 44100, h)
P = lambda nm: os.path.join(tmp, nm + "_{fs}.wav")          # noqa: E731
N = 8000
delayed = lambda h: np.concatenate([np.zeros(B), h, np.zeros(N)])[:N]   # noqa: E731
unit = np.zeros(N); unit[B] = 1

print("impulse responses (output vs the filter delayed by 256 samples):")
L, R = impulse(f"fir L {P('hL')}\nfir R {P('hR')}\n", N)
eL, eR = np.max(np.abs(L - delayed(hL))), np.max(np.abs(R - delayed(hR)))
check("L 5000 taps, R 300 taps", eL < 2e-6 and eR < 2e-6, f"(max error L {eL:.1e}, R {eR:.1e})")

L, R = impulse(f"fir L {P('hL')}\n", N)
check("L only: R = the same 256-sample delay", np.max(np.abs(R - unit)) < 1e-6 and np.max(np.abs(L - delayed(hL))) < 2e-6)

L, R = impulse(f"fir all {P('hR')}\n", N)
check("'all' = both speakers", np.max(np.abs(L - delayed(hR))) < 2e-6 and np.max(np.abs(R - delayed(hR))) < 2e-6)

sos = signal.butter(4, 45, "highpass", fs=FS, output="sos")
b, a = signal.iirpeak(1000, 2, fs=FS)       # only for a reference shape; the engine uses RBJ, so build RBJ here
w0 = 2 * np.pi * 300 / FS; al = np.sin(w0) / (2 * 2.0); A = 10 ** (-6 / 40)
pk = np.array([[1 + al * A, -2 * np.cos(w0), 1 - al * A, 1 + al / A, -2 * np.cos(w0), 1 - al / A]])
pk = pk / pk[0, 3]
L, R = impulse(f"preamp -3\nhp 45 24\npeak 300 -6 2 L\nfir L {P('hL')}\nfir R {P('hR')}\n", N)
x = np.zeros(N); x[0] = 1
expL = signal.sosfilt(np.vstack([sos, pk]), x) * 10 ** (-3 / 20)
expR = signal.sosfilt(sos, x) * 10 ** (-3 / 20)
expL = np.convolve(expL, hL)[:N]; expR = np.convolve(expR, hR)[:N]
expL = np.concatenate([np.zeros(B), expL])[:N]; expR = np.concatenate([np.zeros(B), expR])[:N]
eL, eR = np.max(np.abs(L - expL)), np.max(np.abs(R - expR))
check("FIR after HP + L peak + preamp", eL < 1e-5 and eR < 1e-5, f"(max error L {eL:.1e}, R {eR:.1e})")

for bits in (16, 24):
    write_pcm(os.path.join(tmp, f"p{bits}_48000.wav"), hR, bits)
    L, R = impulse(f"fir all {P(f'p{bits}')}\n", N)
    e = np.max(np.abs(L - delayed(hR)))
    check(f"{bits}-bit PCM WAV", e < 2 ** -(bits - 2), f"(max error {e:.1e})")

wavfile.write(os.path.join(tmp, "only44.wav"), 44100, hR)          # named without {fs}: really opened
open(LOG, "w").close()
L, R = impulse(f"fir L {os.path.join(tmp, 'only44.wav')}\n", N)
x0 = np.zeros(N); x0[0] = 1
logtxt = open(LOG).read()
check("file for another sample rate: refused, no FIR, no delay",
      np.max(np.abs(L - x0)) < 1e-6 and "made for 44100 Hz, stream is 48000 Hz" in logtxt)

L, R = impulse(f"bypass 1\nfir L {P('hL')}\n", N)
check("bypass turns the FIR off", np.max(np.abs(L - x0)) < 1e-6 and np.max(np.abs(R - x0)) < 1e-6)

L, R = impulse(f"fir L {os.path.join(tmp, 'missing.wav')}\n", N)
check("missing file: ignored", np.max(np.abs(L - x0)) < 1e-6 and "can't open" in open(LOG).read())

print("delay reported to Windows (GetLatency):")
def latency_ms(cfg):
    open(CFG, "w").write(cfg)
    out, _ = host("latency")
    return float(out.split()[1])
lead = np.zeros(2000, np.float32); lead[576] = 1.0; lead[580] = 0.3            # main peak 576 samples in (12 ms)
wavfile.write(os.path.join(tmp, "lead_48000.wav"), FS, lead)
d0 = (0.5 ** np.arange(300)).astype(np.float32)                         # peak at sample 0
wavfile.write(os.path.join(tmp, "d0_48000.wav"), FS, d0)
for name, cfg, want in (("biquads only: 0 ms", "peak 1000 -3 1\n", 0.0),
                        ("FIR with a 12 ms lead: block 256 + 576 samples = 17.333 ms", f"fir all {P('lead')}\n", (256 + 576) / FS * 1000),
                        ("L FIR only: the longest filter counts", f"fir L {P('lead')}\n", (256 + 576) / FS * 1000),
                        ("short FIR (peak at 0): the block only, 5.333 ms", f"fir all {P('d0')}\n", 256 / FS * 1000),
                        ("bypass: 0 ms", f"bypass 1\nfir all {P('lead')}\n", 0.0)):
    got = latency_ms(cfg)
    check(name, abs(got - want) < 0.001, f"(got {got:.3f} ms)")

print("switching while playing (every 100 ms, 100 Hz sine):")
cfgs = {"two FIR setups": (f"fir L {P('hL')}\nfir R {P('hR')}\n", f"fir all {P('hR')}\npreamp -2\n"),
        "FIR on / off": (f"fir L {P('hL')}\nfir R {P('hR')}\n", "preamp 0\n")}
for name, (ca, cb) in cfgs.items():
    fa, fb = os.path.join(tmp, "A.txt"), os.path.join(tmp, "B.txt")
    open(fa, "w").write(ca); open(fb, "w").write(cb)
    out, _ = host("switch", fa, fb)
    step = float(out.split("max sample step=")[1].split()[0]); nan = out.strip().endswith("nan=1")
    gmax = max(np.abs(np.fft.rfft(hL, 1 << 16)).max(), np.abs(np.fft.rfft(hR, 1 << 16)).max(), 1)
    check(name, not nan and step < 0.013 * gmax * 2.5 + 0.05, f"({out.strip()})")

print("CPU (60 s of stereo audio, two 16384-tap filters):")
big = (rng.standard_normal(16384) * np.exp(-np.arange(16384) / 3000) * 0.05).astype(np.float32)
wavfile.write(os.path.join(tmp, "big_48000.wav"), FS, big)
open(CFG, "w").write(f"fir all {P('big')}\nhp 45 24\npeak 100 -6 4\n")
out, _ = host("bench")
print("  " + out.strip())
pct = float(out.split("->")[1].split("%")[0])
check("CPU under 5 % of one core", pct < 5)

print("\nlog tail:\n" + open(LOG).read()[-500:])
print("PASS" if not fails else f"FAIL: {fails}")
sys.exit(1 if fails else 0)
