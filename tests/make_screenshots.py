"""Regenerate the README screenshots in docs/screenshots/ (headless, no window, settings untouched).

    python tests\\make_screenshots.py

Uses synthetic music-like audio (pink noise + a few tones, fixed seed) and a neutral device name, so the
pictures are reproducible and show nothing about the machine they were made on.
"""
import os
import sys
import time
from pathlib import Path

os.environ["SDL_VIDEODRIVER"] = "dummy"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import numpy as np  # noqa: E402
import pygame  # noqa: E402
from harness import run_ui, NotYet  # noqa: E402
import spectrum  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
RNG = np.random.default_rng(7)


def music_like(self):
    """Pink-ish noise with a bass hump and a few tonal peaks; changes a little every frame."""
    n = spectrum.FFT_N
    f = np.fft.rfftfreq(n, 1 / self.rate)
    shape = 1 / np.sqrt(np.maximum(f, 20)) * (1 + 2.5 * np.exp(-((np.log2(np.maximum(f, 1) / 70)) ** 2) / 0.8))
    shape *= np.where(f > 14000, np.exp(-(f - 14000) / 2500), 1)          # gentle top-end roll-off
    spec = shape * (RNG.standard_normal(len(f)) + 1j * RNG.standard_normal(len(f)))
    x = np.fft.irfft(spec, n)
    t = np.arange(n) / self.rate
    for fr, a in ((110, 0.6), (220, 0.35), (440, 0.25), (880, 0.15), (2640, 0.06)):
        x += a * np.std(x) * np.sin(2 * np.pi * fr * t + RNG.uniform(0, 6.28)) * 3
    x *= 0.22 / np.max(np.abs(x))
    return np.repeat(x.astype(np.float32)[:, None], self.ch, axis=1), False


def scene(name, eq_text, steps_after, state=None):
    t = {}

    def settle(c):
        t.setdefault("t", time.perf_counter())
        if time.perf_counter() - t["t"] < 1.6:
            raise NotYet("bars settle")

    def save(c):
        OUT.mkdir(parents=True, exist_ok=True)
        pygame.image.save(pygame.display.get_surface(), str(OUT / name))
        print("wrote", OUT / name)

    def pause(c):
        t.setdefault("p", time.perf_counter())
        if time.perf_counter() - t["p"] < 0.35:                            # GPU UI layer refresh
            raise NotYet("render")

    run_ui([settle] + steps_after + [pause, save], eq_text=eq_text, timeout=5,
           engine={"installed": True, "endpoints": ["USB DAC"], "outdated": False},
           state={"renderer": "gpu", "res_i": 1, "peaks_on": True, "mode_line": False, **(state or {})})


if __name__ == "__main__":
    real_init = spectrum.Capture.__init__

    def init(self, *a, **k):
        real_init(self, *a, **k)
        self.name = "Speakers (USB DAC)"
    spectrum.Capture.__init__ = init
    spectrum.Capture.snapshot = music_like

    parametric = "hp 28 24\nlowshelf 90 3 0.7\npeak 320 -2.5 1.4\npeak 3000 -2 2\nhighshelf 9000 1.5 0.7\n"
    scene("main.png", parametric, [lambda c: c.click(c.band_pos(2))])
    scene("menu.png", parametric, [lambda c: c.click(c.menu_button()), lambda c: c.move(c.menu_row("Bands"))])
    graphic = open(Path(__file__).resolve().parents[1] / "eq_core.py").read() and None   # noqa: F841
    import eq_core as E
    g31 = E.with_layout({**E.flat(), "bands": [E._band("lowshelf", 80, 4, 0.7), E._band("peak", 2500, -3, 1.2),
                                                E._band("highshelf", 10000, 2, 0.7)]}, 31)
    scene("graphic31.png", E.to_text(g31), [lambda c: c.move(c.band_pos(18))])
    scene("line.png", parametric, [lambda c: c.key(pygame.K_n)], state={"mode_line": True, "res_i": 2})
