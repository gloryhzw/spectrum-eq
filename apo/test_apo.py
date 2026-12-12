"""Offline test of afx_apo.dll via test_host.exe: measured gain vs. the exact design maths."""
import os, subprocess, sys, tempfile
import numpy as np
from scipy import signal

HERE = os.path.dirname(os.path.abspath(__file__))
FS = 48000
tmp = tempfile.mkdtemp(prefix="afx_test_")
CFG, LOG = os.path.join(tmp, "eq.txt"), os.path.join(tmp, "apo.log")


def host(*args):
    r = subprocess.run([os.path.join(HERE, "test_host.exe"), os.path.join(HERE, "afx_apo.dll"), CFG, LOG, *args],
                       capture_output=True, text=True, timeout=120)
    if r.returncode:
        sys.exit(f"host failed: {r.stdout}{r.stderr}")
    return r.stdout, r.stderr


def rbj(kind, f, g, q):
    w0 = 2 * np.pi * f / FS; cw, sw = np.cos(w0), np.sin(w0); al = sw / (2 * q)
    A = 10 ** (g / 40); sA = np.sqrt(A)
    if kind == "peak":
        b = [1 + al * A, -2 * cw, 1 - al * A]; a = [1 + al / A, -2 * cw, 1 - al / A]
    elif kind == "lowshelf":
        b = [A * ((A + 1) - (A - 1) * cw + 2 * sA * al), 2 * A * ((A - 1) - (A + 1) * cw), A * ((A + 1) - (A - 1) * cw - 2 * sA * al)]
        a = [(A + 1) + (A - 1) * cw + 2 * sA * al, -2 * ((A - 1) + (A + 1) * cw), (A + 1) + (A - 1) * cw - 2 * sA * al]
    elif kind == "highshelf":
        b = [A * ((A + 1) + (A - 1) * cw + 2 * sA * al), -2 * A * ((A - 1) + (A + 1) * cw), A * ((A + 1) + (A - 1) * cw - 2 * sA * al)]
        a = [(A + 1) - (A - 1) * cw + 2 * sA * al, 2 * ((A - 1) - (A + 1) * cw), (A + 1) - (A - 1) * cw - 2 * sA * al]
    return np.hstack([np.array(b) / a[0], np.array(a) / a[0]])


def expected(cfg_lines, freqs, ch="L"):
    sos, gain = [], 0.0
    for ln in cfg_lines:
        t = ln.split()
        if len(t) >= 5 and t[4].upper() != ch:
            continue                                  # a band for the other speaker
        if t[0] == "preamp": gain = float(t[1])
        elif t[0] in ("hp", "lp"):
            order = int(t[2]) // 6
            if order >= 2:
                sos.append(signal.butter(order, float(t[1]), "highpass" if t[0] == "hp" else "lowpass", fs=FS, output="sos"))
        else:
            sos.append(rbj(t[0], float(t[1]), float(t[2]), float(t[3]))[None, :])
    h = np.ones(len(freqs), complex)
    if sos:
        _, h = signal.sosfreqz(np.vstack(sos), worN=np.array(freqs), fs=FS)
    return 20 * np.log10(np.abs(h)) + gain


CASES = {
    "HP 45 Hz 24 dB/oct": ["hp 45 24"],
    "HP 45 Hz 12 + LP 15 kHz 48": ["hp 45 12", "lp 15000 48"],
    "EQ mix + preamp": ["preamp -6", "lowshelf 100 6 0.707", "peak 1000 -4 2", "highshelf 8000 3 0.707", "peak 3500 5 4"],
    "per speaker: L / R / both": ["preamp -2", "peak 60 -6 4 L", "peak 100 5 2 R", "peak 1000 -4 2", "highshelf 8000 3 0.707 r"],
}
FREQS = [20, 30, 45, 60, 100, 250, 1000, 3500, 8000, 12000, 15000, 18000]

worst_all = 0
for name, lines in CASES.items():
    open(CFG, "w").write("\n".join(lines) + "\n")
    out, err = host("sweep", *map(str, FREQS))
    rows = [l.split() for l in out.split("\n") if l.strip()]
    print(f"\n{name}:")
    print("     Hz   " + " ".join(f"{f:>7}" for f in FREQS))
    for col, ch in ((1, "L"), (2, "R")):
        meas = np.array([float(r[col]) for r in rows])
        exp = expected(lines, FREQS, ch)
        worst = np.max(np.abs(meas - exp)[exp > -60])
        worst_all = max(worst_all, worst)
        print(f"  {ch} meas  " + " ".join(f"{v:7.2f}" for v in meas) + f"   worst error {worst:.3f} dB")
        print(f"  {ch} exact " + " ".join(f"{v:7.2f}" for v in exp))

open(CFG, "w").write("bypass 1\nhp 200 48\npreamp -10\n")
out, _ = host("sweep", "50", "1000")
print("\nbypass:", out.replace("\n", "  "))
open(CFG, "w").write("hp 45 24\npeak 100 6 1\nlowshelf 60 6 0.7\nhighshelf 9000 4 0.7\npreamp -6\n")
out, err = host("bench"); print(out.strip())
open(CFG, "w").write("preamp -6\n")          # stream start: EQ in effect from the first buffer (no raw audio)
out, _ = host("start")
print(out.strip())
gains = [float(t) for ln in out.strip().split("\n") for t in ln.split() if t.lstrip("-").replace(".", "").isdigit()
         and "." in t]
start_ok = len(gains) == 9 and all(abs(v + 6.0) < 0.01 for v in gains)
print("stream start:", "OK - filtered from the first sample" if start_ok else "FAIL - unfiltered audio at stream start")
open(CFG, "w").write("preamp 6\n")           # clip meter: a 0.75 sine pushed to +3.5 dBFS
host("clip")
st = dict(ln.split() for ln in open(os.path.join(tmp, "stats.txt")).read().split("\n") if ln.strip())
x = (0.75 * np.sin(2 * np.pi * 1000 / FS * np.arange(100 * 480))).astype(np.float32)
y = x * np.float32(10 ** (6 / 20))
want = 2 * int(np.sum(np.abs(y) > 1))                    # both channels
clip_ok = (int(st["oversout"]) == want and int(st["oversin"]) == 0
           and abs(float(st["peakout"]) - 20 * np.log10(np.abs(y).max())) < 0.05)
print(f"clip meter: {st}  expected oversout {want} -> {'OK' if clip_ok else 'FAIL'}")
out, err = host("switch"); print(out.strip())
print(err.strip())
print("\nlog:\n" + open(LOG).read()[-600:])
print("PASS" if worst_all < 0.1 and start_ok and clip_ok else "FAIL",
      f"(worst {worst_all:.3f} dB, stream start {'ok' if start_ok else 'BAD'}, clip meter {'ok' if clip_ok else 'BAD'})")
