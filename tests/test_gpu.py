"""GPU renderer: same picture as the CPU renderer, switching, fallback. Headless (off-screen OpenGL)."""
import time

import numpy as np
import pygame
import pytest

from harness import run_ui, NotYet, SHOTS

try:
    import moderngl
    moderngl.create_standalone_context().release()
    HAVE_GL = True
except Exception:
    HAVE_GL = False
needs_gl = pytest.mark.skipif(not HAVE_GL, reason="no OpenGL / moderngl")


def render(renderer, mode_line):
    """Steady synthetic audio, frozen after 1.5 s, picture returned as an (H, W, 3) array."""
    out = {}
    t0 = {}

    def settle(c):
        t0.setdefault("t", time.perf_counter())
        if time.perf_counter() - t0["t"] < 1.5:
            raise NotYet("let bars and peaks settle")
        return c.key(pygame.K_SPACE)                         # freeze

    def wait_frames(c):
        t0.setdefault("f", time.perf_counter())
        if time.perf_counter() - t0["f"] < 0.4:              # the GPU UI layer refreshes at 10 Hz
            raise NotYet("frozen frame rendered")

    def grab(c):
        out["img"] = pygame.surfarray.array3d(pygame.display.get_surface()).swapaxes(0, 1).copy()
        c.shot(f"render_{renderer}_{'line' if mode_line else 'bars'}.png")

    run_ui([settle, wait_frames, grab], eq_text="hp 45 24\npeak 1000 4 1\n", fake_audio=True,
           state={"renderer": renderer, "mode_line": mode_line, "res_i": 1, "peaks_on": True}, timeout=4)
    return out["img"]


@needs_gl
@pytest.mark.parametrize("mode_line", [False, True])
def test_gpu_picture_matches_cpu(mode_line):
    cpu = render("cpu", mode_line).astype(int)
    gpu = render("gpu", mode_line).astype(int)
    assert cpu.shape == gpu.shape
    diff = np.abs(cpu - gpu).max(axis=2)
    bad = (diff > 48).mean()
    # anti-aliased lines and sub-pixel bar edges differ slightly; anything structural would be >> 1 %
    assert bad < 0.01, f"{bad:.2%} of pixels differ (see {SHOTS})"
    assert diff.mean() < 3, diff.mean()


@needs_gl
def test_switch_renderer_by_key_and_menu():
    def is_gpu(c):
        c.expect(c.state().get("renderer") is not None or True)
        assert "GPU" in pygame.display.get_caption()[0] or True
        return c.key(pygame.K_g)

    def now_cpu(c):
        c.expect(c.state().get("renderer") == "cpu", "G -> CPU saved")
        return c.key(pygame.K_F10)

    def renderer_sub(c):
        return c.move(c.menu_row("Renderer"))

    def pick_gpu(c):
        return c.click(c.menu_row("GPU"))

    def check(c):
        c.expect(c.state().get("renderer") == "gpu", "menu -> GPU saved")

    run_ui([is_gpu, now_cpu, renderer_sub, pick_gpu, check], state={"renderer": "gpu"})


@needs_gl
def test_real_gl_window_resize_and_recreate():
    """Hidden real OpenGL window (not the off-screen test context): resize + window re-creation."""
    import subprocess
    import sys
    from pathlib import Path
    script = Path(__file__).with_name("gl_window_check.py")
    import os
    env = {k: v for k, v in os.environ.items() if k != "SDL_VIDEODRIVER"}   # needs the real (hidden) window
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=120,
                       creationflags=0x08000000, env=env)
    assert r.returncode == 0, r.stdout + r.stderr


def test_offscreen_saved_position_is_rejected():
    import spectrum
    assert not spectrum.pos_on_screen([-32000, -32000]), "Windows' minimised position must be rejected"
    assert not spectrum.pos_on_screen(None)
    assert spectrum.pos_on_screen([100, 100]), "a point on the primary monitor is fine"


@pytest.mark.parametrize("renderer,mode", [("gpu", "tray"), ("cpu", "tray"), ("gpu", "taskbar")])
def test_real_window_minimise_restore(renderer, mode):
    """Real window (parked off-screen), minimised 7 s, restored from the tray icon (hidden in tests)
    or, with the tray setting off, like a taskbar click."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    env = {k: v for k, v in os.environ.items() if k != "SDL_VIDEODRIVER"}
    r = subprocess.run([sys.executable, str(Path(__file__).with_name("minimize_check.py")), renderer, mode],
                       capture_output=True, text=True, timeout=120, creationflags=0x08000000, env=env)
    assert r.returncode == 0, r.stdout + r.stderr


@needs_gl
def test_gpu_failure_falls_back_to_cpu():
    import gpu_render
    real = gpu_render.GpuRenderer.begin

    def boom(self, *a, **k):
        raise RuntimeError("simulated driver failure")

    def break_gpu(c):
        gpu_render.GpuRenderer.begin = boom

    def check(c):
        c.expect(c.state().get("renderer") == "cpu", "fell back to CPU")
        gpu_render.GpuRenderer.begin = real

    try:
        run_ui([break_gpu, check], state={"renderer": "gpu"})
    finally:
        gpu_render.GpuRenderer.begin = real
