"""Real (hidden) OpenGL window: does the picture follow a window resize, and survive re-creating the
window (full screen toggle)? Draws a known pattern and reads it back. No window is shown.

    python tests\\gl_window_check.py
"""
import ctypes
import os
import sys

import numpy as np
import pygame

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gpu_render  # noqa: E402

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
pygame.init()
FL = pygame.OPENGL | pygame.DOUBLEBUF | pygame.RESIZABLE | pygame.HIDDEN


def frame(g, size):
    g.begin(size, (16, 17, 20))
    w, h = size
    # a green block exactly in the bottom-right quarter: wrong viewport / stale size moves or cuts it
    g.rects(np.array([[w / 2, h / 2, w, h, 0, 1, 0, 1]], "f4"))
    pixels = np.frombuffer(g.ctx.screen.read(viewport=(0, 0, w, h), components=3), np.uint8).reshape(h, w, 3)[::-1]
    pygame.display.flip()
    green = pixels[:, :, 1] > 200
    ok = green[h * 3 // 4, w * 3 // 4] and not green[h // 4, w // 4] and abs(green.mean() - 0.25) < 0.02
    return ok, green.mean()


results = []
pygame.display.set_mode((800, 500), FL)
g = gpu_render.GpuRenderer()
results.append(("initial 800x500", *frame(g, pygame.display.get_window_size())))

# 1) user drags the window edge: SDL resizes the window, we keep the same context
hwnd = pygame.display.get_wm_info()["window"]
ctypes.windll.user32.SetWindowPos(hwnd, None, 0, 0, 1200, 700, 0x0002 | 0x0004 | 0x0010)   # NOMOVE|NOZORDER|NOACTIVATE
for _ in range(5):
    pygame.event.pump()
size = pygame.display.get_window_size()
results.append((f"resized to {size[0]}x{size[1]}", *frame(g, size)))

# 2) full screen toggle: set_mode again (new flags) -> spectrum.py re-creates the renderer
g.release()
pygame.display.set_mode((640, 400), pygame.OPENGL | pygame.DOUBLEBUF | pygame.NOFRAME | pygame.HIDDEN)
g = gpu_render.GpuRenderer()
results.append(("re-created window 640x400", *frame(g, pygame.display.get_window_size())))
g.release()
pygame.quit()

bad = False
for name, ok, cover in results:
    print(f"{name:<28} {'OK ' if ok else 'BAD'}  green area {cover:.1%} (expect 25%)")
    bad |= not ok
sys.exit(1 if bad else 0)
