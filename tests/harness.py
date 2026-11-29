"""Headless driver for spectrum.py + the EQ UI.

Runs the real app with SDL's dummy video driver (no window appears), temporary EQ / preset / state files
(your real eq.txt and settings are never touched) and a faked engine state (no UAC, no audio restarts).

A test is a list of steps. Each step gets the context `c` and may return a list of pygame events to inject.
A step that isn't satisfied yet raises NotYet (use c.expect(...)); it is retried every frame for up to 3 s.
"""
import os

os.environ["SDL_VIDEODRIVER"] = "dummy"          # must be set before pygame is imported anywhere

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pygame  # noqa: E402
import eq_core  # noqa: E402
import eq_ui  # noqa: E402
import spectrum  # noqa: E402

SHOTS = Path(tempfile.gettempdir()) / "afx_ui_shots"


class NotYet(Exception):
    pass


class Ctx:
    D, U, M = pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEMOTION

    def __init__(self, tmp, engine):
        self.tmp, self.engine = tmp, engine
        self.ed = None
        self.runs = []                      # engine actions the UI asked for (faked)

    # ---- state
    @property
    def menu(self):
        return self.ed.menu

    def expect(self, cond, what=""):
        if not cond:
            raise NotYet(what)

    def cfg(self):
        """eq.txt as the plug-in would read it (pending UI writes flushed first)."""
        if self.ed.dirty:
            eq_core.save(self.ed.eq, self.ed.fs)
            self.ed.dirty = False
        return eq_core.CFG_PATH.read_text()

    def state(self):
        return json.loads(spectrum.STATE_FILE.read_text())

    def shot(self, name):
        SHOTS.mkdir(exist_ok=True)
        pygame.image.save(pygame.display.get_surface(), str(SHOTS / name))

    # ---- input
    def _mouse(self, t, pos, button=1):
        d = {"pos": tuple(int(v) for v in pos)}
        d.update({"rel": (0, 0), "buttons": (0, 0, 0)} if t == self.M else {"button": button})
        return pygame.event.Event(t, d)

    def click(self, pos, button=1):
        return [self._mouse(self.D, pos, button), self._mouse(self.U, pos, button)]

    def dblclick(self, pos):
        return self.click(pos) + self.click(pos)

    def move(self, pos):
        return [self._mouse(self.M, pos)]

    def drag(self, a, b):
        m = self._mouse(self.M, b)
        m.buttons = (1, 0, 0)
        return [self._mouse(self.D, a), self._mouse(self.M, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)), m, self._mouse(self.U, b)]

    def wheel(self, pos, steps):
        return self.move(pos) + [pygame.event.Event(pygame.MOUSEWHEEL, {"x": 0, "y": steps, "flipped": False})]

    def key(self, k, mod=0):
        return [pygame.event.Event(pygame.KEYDOWN, {"key": k, "mod": mod, "unicode": "", "scancode": 0})]

    # ---- where things are
    def band_pos(self, i):
        b = self.ed.eq["bands"][i]
        return self.ed.fx(b["f"]), self.ed.fy(b["g"])

    def button(self, action):
        r = next((r for r, a in self.ed.buttons if a == action), None)
        if r is None:
            raise NotYet(f"button {action} not drawn")
        return r.center

    def menu_row(self, label):
        """Centre of the row starting with `label` in the deepest open menu level."""
        if not self.menu.is_open or not self.menu.levels[-1]["rows"]:
            raise NotYet("menu not drawn yet")
        lv = self.menu.levels[-1]
        for r, ri in lv["rows"]:
            if lv["items"][ri].get("label", "").startswith(label):
                return r.center
        raise AssertionError(f"menu has no item {label!r}: {[it.get('label') for it in lv['items']]}")

    def menu_button(self):
        H = pygame.display.get_surface().get_height()
        return 30, H - 15


def fake_audio_snapshot(self):
    """Deterministic 'loopback' audio: steady tones at 100 Hz, 1 kHz and 5 kHz (same picture every run)."""
    import numpy as np
    n = spectrum.FFT_N
    t = np.arange(n) / self.rate
    x = 0.3 * np.sin(2 * np.pi * 100 * t) + 0.1 * np.sin(2 * np.pi * 1000 * t) + 0.03 * np.sin(2 * np.pi * 5000 * t)
    return np.repeat(x.astype(np.float32)[:, None], self.ch, axis=1), False


def run_ui(steps, eq_text="preamp 0\n", engine=None, state=None, timeout=3.0, fake_audio=False):
    """Run spectrum.main() headless and play `steps`. Raises the first failure."""
    tmp = Path(tempfile.mkdtemp(prefix="afx_ui_"))
    real_snapshot = spectrum.Capture.snapshot
    if fake_audio:
        spectrum.Capture.snapshot = fake_audio_snapshot
    engine = dict(engine or {"installed": True, "endpoints": ["Test DAC"], "outdated": False})
    c = Ctx(tmp, engine)
    saved = {"cfg": eq_core.CFG_PATH, "pre": eq_core.PRESET_FILE, "log": eq_core.LOG_PATH,
             "eng": eq_core.engine_state, "st": spectrum.STATE_FILE, "run": eq_ui.EqEditor.run_engine,
             "init": eq_ui.EqEditor.__init__, "get": pygame.event.get}
    eq_core.CFG_PATH, eq_core.PRESET_FILE, eq_core.LOG_PATH = tmp / "eq.txt", tmp / "presets.json", tmp / "apo.log"
    eq_core.CFG_PATH.write_text(eq_text)
    eq_core.engine_state = lambda: dict(c.engine)
    spectrum.STATE_FILE = tmp / "state.json"
    spectrum.STATE_FILE.write_text(json.dumps({"help_seen": True, "size": [1300, 720], "fps": 60, **(state or {})}))

    def fake_run(self, action):
        c.runs.append(action)
        self.job = {"running": False, "action": action, "ok": True, "msg": "fake"}
    eq_ui.EqEditor.run_engine = fake_run

    def init(self, *a, **k):
        saved["init"](self, *a, **k)
        c.ed = self
    eq_ui.EqEditor.__init__ = init

    queue = list(steps)
    err = [None]
    t_step = [None]
    real_get = saved["get"]

    t_start = time.perf_counter()

    def get():
        evs = real_get()
        if err[0]:
            return evs
        if c.ed is None or c.ed.geom is None or c.ed.menu is None:
            if time.perf_counter() - t_start > 30:       # never hang the suite: no drawn editor to drive
                err[0] = AssertionError("no drawn EQ editor after 30 s (did a step create another EqEditor?)")
                return evs + [pygame.event.Event(pygame.QUIT)]
            return evs
        if not queue:
            return evs + [pygame.event.Event(pygame.QUIT)]
        if t_step[0] is None:
            t_step[0] = time.perf_counter()
        try:
            out = queue[0](c) or []
            queue.pop(0)
            t_step[0] = None
            return evs + out
        except NotYet as e:
            if time.perf_counter() - t_step[0] > timeout:
                err[0] = AssertionError(f"step {queue[0].__name__} timed out: {e}")
        except Exception as e:                       # assertion failed inside a step
            err[0] = e
        return evs + ([pygame.event.Event(pygame.QUIT)] if err[0] else [])

    pygame.event.get = get
    try:
        spectrum.main()
    finally:
        eq_core.CFG_PATH, eq_core.PRESET_FILE, eq_core.LOG_PATH = saved["cfg"], saved["pre"], saved["log"]
        eq_core.engine_state, spectrum.STATE_FILE = saved["eng"], saved["st"]
        eq_ui.EqEditor.run_engine, eq_ui.EqEditor.__init__ = saved["run"], saved["init"]
        pygame.event.get = saved["get"]
        spectrum.Capture.snapshot = real_snapshot
    if err[0]:
        raise err[0]
    return c
