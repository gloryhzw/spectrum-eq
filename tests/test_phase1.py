"""Phase 1 optimisations must not change results: band levels, capture ring buffer, upload behaviour."""
import time

import numpy as np
import pygame
import pytest

import spectrum
from harness import run_ui, NotYet


def reference_spectrum_db(x, window, wsum, idx, freqs, centers):
    """The original per-band Python loop (float64 FFT)."""
    mag = np.abs(np.fft.rfft(x.astype(np.float64) * window)) * 2 / wsum
    out = np.empty(len(idx))
    for i, (a, b) in enumerate(idx):
        out[i] = mag[a:b].max() if b > a else np.interp(centers[i], freqs, mag)
    return 20 * np.log10(out + 1e-9)


@pytest.mark.parametrize("rate", [44100, 48000, 96000])
@pytest.mark.parametrize("per_oct", spectrum.RESOLUTIONS)
def test_vectorised_band_levels_match_loop(rate, per_oct):
    rng = np.random.default_rng(1)
    t = np.arange(spectrum.FFT_N) / rate
    x = (0.3 * np.sin(2 * np.pi * 37 * t) + 0.05 * rng.standard_normal(len(t))).astype(np.float32)
    window = np.hanning(spectrum.FFT_N).astype(np.float32)
    centers, idx, freqs = spectrum.band_edges(rate, per_oct)
    new = spectrum.spectrum_db(x, window, window.sum(), idx, freqs, centers)
    ref = reference_spectrum_db(x, window, window.sum(), idx, freqs, centers)
    loud = ref > -100
    assert np.max(np.abs(new[loud] - ref[loud])) < 0.01, "dB difference vs the original loop"


def test_ring_buffer_keeps_order():
    """Feed numbered blocks of odd sizes through the capture callback; snapshot = last FFT_N, oldest first."""
    cap = spectrum.Capture.__new__(spectrum.Capture)
    cap.ch, cap.pos, cap.last_data, cap.got_data = 1, 0, 0.0, False
    cap.ring = np.zeros((spectrum.FFT_N, 1), np.float32)
    cap.zeros = np.zeros_like(cap.ring)
    import threading
    cap.lock = threading.Lock()
    stream = np.arange(200_000, dtype=np.float32)          # more than the 107,110 samples fed below
    i = 0
    for n in [480, 512, 333, 7000, 9000, 1, 4096] * 5:
        cap._cb(stream[i:i + n].tobytes(), n, None, None)
        i += n
    buf, silent = cap.snapshot()
    assert not silent
    assert np.array_equal(buf[:, 0], stream[i - spectrum.FFT_N:i])


def test_minimised_stops_analysis_and_drawing():
    """While out of sight (minimised / other desktop) no FFT runs; after restore it renders again."""
    import os
    calls = {"n": 0}
    real = spectrum.spectrum_db

    def counting(*a, **k):
        calls["n"] += 1
        return real(*a, **k)
    spectrum.spectrum_db = counting
    t = {}

    def minimise(c):
        os.environ["AFX_FORCE_OUT_OF_SIGHT"] = "1"
        t["n0"], t["t0"] = calls["n"], time.perf_counter()

    def check_idle(c):
        if time.perf_counter() - t["t0"] < 1.0:
            raise NotYet("observe 1 s")
        ran = calls["n"] - t["n0"]
        os.environ.pop("AFX_FORCE_OUT_OF_SIGHT", None)
        assert ran <= 1, f"{ran} analyses while minimised (expected none)"
        t["n1"] = calls["n"]

    def restored(c):
        c.expect(calls["n"] - t["n1"] >= 5, "rendering again after restore")

    try:
        run_ui([minimise, check_idle, restored], fake_audio=True, timeout=4)
    finally:
        spectrum.spectrum_db = real
        os.environ.pop("AFX_FORCE_OUT_OF_SIGHT", None)


def test_gpu_ui_not_reuploaded_when_nothing_changes():
    """Frozen + no input: the big UI texture must not be re-uploaded every frame (it used to be 10x/s)."""
    t = {}

    def freeze(c):
        return c.key(pygame.K_SPACE)

    def start(c):
        g = gpu()
        c.expect(g is not None, "gpu renderer")
        t["n0"], t["t0"] = dict(g.upload_count), time.perf_counter()

    def wait(c):
        if time.perf_counter() - t["t0"] < 1.5:
            raise NotYet("observe 1.5 s")
        n1 = gpu().upload_count
        ui = n1.get("ui", 0) - t["n0"].get("ui", 0)
        assert ui <= 2, f"UI layer uploaded {ui}x in 1.5 s with nothing changing"

    def gpu():
        import gc
        import gpu_render
        return next((o for o in gc.get_objects() if isinstance(o, gpu_render.GpuRenderer) and o.fbo is not None), None)

    run_ui([freeze, start, wait], state={"renderer": "gpu"}, fake_audio=True, timeout=4)
