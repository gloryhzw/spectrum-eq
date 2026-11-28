"""Cost floor: hidden OpenGL window flipping at 30 fps + the loopback capture running, nothing drawn.
Whatever the app costs above this is our code; this part only a native rewrite could remove."""
import ctypes
import os
import sys
import time

import pygame

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["AFX_HIDDEN"] = "1"
import spectrum  # noqa: E402

for capture in (False, True):
    pygame.init()
    pygame.display.set_mode((1407, 840), pygame.OPENGL | pygame.DOUBLEBUF | pygame.HIDDEN)
    cap = spectrum.Capture() if capture else None
    clock = pygame.time.Clock()
    t0, c0 = time.perf_counter(), time.process_time()
    while time.perf_counter() - t0 < 6:
        pygame.event.get()
        if cap:
            cap.snapshot()
        pygame.display.flip()
        clock.tick(30)
    pct = 100 * (time.process_time() - c0) / (time.perf_counter() - t0)
    print(f"{'pygame loop + loopback capture' if capture else 'pygame loop only':<34} {pct:5.1f} % of one core")
    if cap:
        cap.close()
    pygame.quit()
