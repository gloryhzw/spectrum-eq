"""Make 88.2 / 96 / 176.4 / 192 kHz copies of the room-correction FIR files (for foobar2000 in exclusive /
ASIO mode, which plays hi-res tracks at their own rate; foo_spectrum_eq picks the file by {fs}).
Windowed-sinc upsampling of the 44.1 / 48 kHz filter (x2, x4), scaled by 1/factor so the response is the same
(a few ms of zeros in front so a filter starting at sample 0 keeps its interpolated start);
above the source Nyquist the filter is ~0 (ultrasonic). Longer than foo_spectrum_eq's 131072 taps -> faded tail (doesn't happen with 16k-tap sources).
Checks the magnitude against the source (20 Hz - 20 kHz) and refuses to write if it differs > 0.05 dB.

    python tools\fir_hires.py [folder]     # every *_44100.wav / *_48000.wav in the folder
                                           # (default C:\ProgramData\AudioFilterEQ\fir)
"""
import glob
import os
import sys

import numpy as np
from scipy import signal
from scipy.io import wavfile

DIR = r"C:\ProgramData\AudioFilterEQ\fir"
MAXTAPS = 131072     # foo_spectrum_eq limit (the system APO only ever loads the 44.1 / 48 kHz files)
FADE = 2048


PERIODS = 256      # interpolation filter half-length, in source samples (sharp: flat to 20 kHz at 44.1 kHz)
PAD = PERIODS + 8  # zeros in front, so a filter that starts at sample 0 keeps its whole interpolated start


def upsample(h, rate, k):
    """h at rate -> rate*k with the same frequency response: zero-stuff, low-pass (gain 1 -> response /k),
    drop the low-pass delay. PAD source samples of extra lead (same for every channel: L/R stay aligned)."""
    x = np.zeros((len(h) + PAD) * k)
    x[PAD * k::k] = h
    g = signal.firwin(2 * PERIODS * k + 1, 0.4835 * rate, window=("kaiser", 9.0), fs=rate * k)
    g /= g.sum()
    y = np.convolve(x, g)[PERIODS * k:]
    return y[: len(x)]


def mag_db(h, fs, f):
    w, H = signal.freqz(h, worN=f, fs=fs)
    return 20 * np.log10(np.abs(H) + 1e-12)


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else DIR
    f = np.geomspace(20, 20000, 400)
    bad = 0
    for src in sorted(glob.glob(os.path.join(folder, "*_44100.wav")) + glob.glob(os.path.join(folder, "*_48000.wav"))):
        rate, h = wavfile.read(src)
        h = h.astype(np.float64)
        base = src.rsplit("_", 1)[0]
        for k in (2, 4):
            out = upsample(h, rate, k)
            if len(out) > MAXTAPS:
                out = out[:MAXTAPS].copy()
                out[-FADE:] *= np.hanning(2 * FADE)[FADE:]
            err = np.max(np.abs(mag_db(out, rate * k, f) - mag_db(h, rate, f)))
            dst = f"{base}_{rate * k}.wav"
            ok = err <= 0.05
            print(f"{os.path.basename(dst):34s} {len(out):6d} taps  max diff {err:.3f} dB  {'ok' if ok else 'NOT WRITTEN'}")
            if ok:
                wavfile.write(dst, rate * k, out.astype(np.float32))
            else:
                bad += 1
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
