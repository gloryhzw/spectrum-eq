"""Live spectrum analyzer of whatever Windows is playing (WASAPI loopback of the default output device),
with the system-wide EQ (AudioFilter EQ plug-in, see apo/) drawn on top and editable with the mouse.

    python spectrum.py

Keys:  H / F1 / ? help   Space freeze   C channel (Mix / Left / Right)   R resolution (1/3, 1/6, 1/12 octave)
       M mode (bars / line)   P peak hold on/off   F full screen (borderless)   Esc / Q close help or quit
       E show/hide EQ   B EQ bypass   1-9 presets (Ctrl = save)   mouse: see eq_ui.py
Settings, window size and position are saved in spectrum_state.json and restored on the next start.
Levels are dBFS: a full-scale sine reads 0 dB. Loopback hears the Windows mix before the master volume,
so the display doesn't change when you turn the volume down.
"""
import collections
import json
import os
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pyaudiowpatch as pyaudio
import pygame

import eq_ui
import menu_ui

FFT_N = 8192                     # 5.9 Hz per bin at 48 kHz: enough to resolve 20-40 Hz
F_LO, F_HI = 20.0, 20000.0
DB_FLOOR, DB_TOP = -90.0, 0.0
RESOLUTIONS = [3, 6, 12]
FPS_CHOICES = [60, 30, 15]       # V cycles; 10 fps while idle (no sound, no input for 3 s)         # bands per octave
RELEASE_DB_S = 40.0              # bars fall this fast (they rise instantly)
PEAK_HOLD_S, PEAK_FALL_DB_S = 0.8, 20.0
BG, GRID, TEXT, DIM = (16, 17, 20), (44, 46, 52), (220, 222, 226), (120, 124, 132)
# AFX_STATE: settings file override (tests / perf runs must not touch your real settings)
STATE_FILE = Path(os.environ.get("AFX_STATE") or Path(__file__).resolve().parent / "spectrum_state.json")
HIDDEN_FLAG = pygame.HIDDEN if os.environ.get("AFX_HIDDEN") else 0
# AFX_TEST_OFFSCREEN: real-window tests park the window off-screen; it is also created hidden and turned
# into a tool window (no taskbar button, not in Alt+Tab) then shown without activation, so a test run
# never shows up or takes the focus from what you are doing (e.g. a game)
APP_ID = "AudioFilterEQ.Spectrum"                     # Windows AppUserModelID (tools/make_shortcut.py uses it too)
TEST_WINDOW = bool(os.environ.get("AFX_TEST_OFFSCREEN"))
CREATE_FLAGS = HIDDEN_FLAG | (pygame.HIDDEN if TEST_WINDOW else 0)
FRAMELOG = os.environ.get("AFX_FRAMELOG")                # tests: write the drawn-frame count here     # perf runs: real window, not shown
DEFAULT_STATE = {"res_i": 1, "chan": 0, "mode_line": False, "peaks_on": True, "full": False,
                 "size": None, "pos": None, "help_seen": False, "eq_vis": True, "fps": 30, "renderer": "gpu",
                 "spectrum_on": True, "tray": True}
HELP = [
    ("Spectrum", ""),
    ("Menu", "Everything is in the menu: Menu button, right-click or F10"),
    ("Space", "Freeze / unfreeze the display"),
    ("C", "Channel: Mix -> Left -> Right"),
    ("R", "Resolution: 1/3 -> 1/6 -> 1/12 octave bands"),
    ("M", "Bars or filled line"),
    ("P", "Peak-hold markers on / off"),
    ("F", "Full screen on / off"),
    ("V", "Display speed 60 / 30 / 15 fps (10 when idle) - less CPU"),
    ("S", "Live spectrum on / off (off: no capture at all, EQ still works)"),
    ("G", "Renderer: GPU (OpenGL) or CPU (software)"),
    ("H, F1, ?", "Show / hide this help"),
    ("Esc, Q", "Close help, or quit"),
    ("Bars", "Band level in dBFS (left scale) - the sound AFTER the EQ"),
    ("Dashes", "Peak hold: highest level of the last 0.8 s"),
    ("Source", "Default device loopback, before the volume slider"),
    ("", ""),
    ("EQ", "(whole system, amber curve, right scale +-24 dB)"),
    ("Drag dot", "Band frequency + gain   (hold Shift = fine)"),
    ("Drag HP/LP", "High-pass / low-pass cutoff"),
    ("Wheel", "Q of a band, or slope of HP / LP (12-48 dB/oct)"),
    ("Dbl-click", "Empty space: new band   Dot: peak/shelf type"),
    ("Right-click", "Delete band, or turn HP / LP off"),
    ("Arrows , .", "Nudge selected: freq, gain, Q   Tab: next"),
    ("T  Del", "Type of selected band / delete it"),
    ("L", "Selected band: both speakers -> L only -> R only"),
    ("B", "Bypass the EQ (instant A/B)"),
    ("A  [ ]", "Auto preamp (no clipping) / manual preamp"),
    ("1-9", "Load preset   Ctrl+1-9: save current EQ"),
    ("F2", "Rename the preset in use"),
    ("0", "Reset EQ to flat (press again within 6 s = undo)"),
    ("N", "Choose the bands: parametric, 3, 5, 10, 15 or 31 (list)"),
    ("E", "Show / hide the EQ curve (it keeps working)"),
]


def load_state():
    st = dict(DEFAULT_STATE)
    try:
        st.update(json.loads(STATE_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    st["res_i"] = int(st["res_i"]) % len(RESOLUTIONS)
    st["chan"] = int(st["chan"]) % 3
    return st


def save_state(st):
    try:
        STATE_FILE.write_text(json.dumps(st, indent=1), encoding="utf-8")
    except OSError:
        pass


# Window position via the plain Win32 API (outer window rectangle). Not pygame._sdl2's Window wrapper:
# creating that wrapper every few seconds crashed SDL's event pump (access violation after ~30 s).
def _hwnd():
    import ctypes.wintypes as wt
    return wt.HWND(pygame.display.get_wm_info()["window"])


def window_out_of_sight():
    """True while the window is minimised or on another virtual desktop (DWM 'cloaked').
    Covered-by-other-windows can't be detected cheaply, so that still counts as visible.
    AFX_FORCE_OUT_OF_SIGHT=1 simulates it (perf runs use hidden windows, which must still render)."""
    if os.environ.get("AFX_FORCE_OUT_OF_SIGHT"):
        return True
    if HIDDEN_FLAG or HEADLESS:
        return False
    try:
        import ctypes
        hwnd = _hwnd()
        if ctypes.windll.user32.IsIconic(hwnd):
            return True
        cloaked = ctypes.c_int(0)
        ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)   # DWMWA_CLOAKED
        return cloaked.value != 0
    except Exception:
        return False


def window_pos():
    """Outer top-left of the window, or None while minimised: Windows then reports (-32000, -32000),
    and saving that put the window off-screen at the next start (bug fixed 2026-11-28)."""
    try:
        import ctypes
        import ctypes.wintypes as wt
        hwnd = _hwnd()
        if ctypes.windll.user32.IsIconic(hwnd):
            return None
        r = wt.RECT()
        if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return [r.left, r.top]
    except Exception:
        pass
    return None


def pos_on_screen(pos):
    """True if the window's title-bar area at pos would be on some monitor."""
    if not pos:
        return False
    try:
        import ctypes
        import ctypes.wintypes as wt
        x, y = int(pos[0]), int(pos[1])
        for px, py in ((x + 60, y + 15), (x + 200, y + 15)):
            if ctypes.windll.user32.MonitorFromPoint(wt.POINT(px, py), 0):    # MONITOR_DEFAULTTONULL
                return True
        return False
    except Exception:
        return True                                   # can't tell: trust the saved value


def set_window_pos(pos):
    try:
        import ctypes
        ctypes.windll.user32.SetWindowPos(_hwnd(), None, int(pos[0]), int(pos[1]), 0, 0,
                                          0x0001 | 0x0004 | 0x0010)   # NOSIZE | NOZORDER | NOACTIVATE
    except Exception:
        pass


def monitor_rect():
    """(x, y, w, h) of the monitor the window is on (Windows API; physical pixels)."""
    import ctypes
    import ctypes.wintypes as wt

    class MI(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("rc", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]
    u = ctypes.windll.user32
    hwnd = pygame.display.get_wm_info()["window"]
    mon = u.MonitorFromWindow(wt.HWND(hwnd), 2)          # MONITOR_DEFAULTTONEAREST
    mi = MI(); mi.cb = ctypes.sizeof(MI)
    u.GetMonitorInfoW(mon, ctypes.byref(mi))
    r = mi.rc
    return r.left, r.top, r.right - r.left, r.bottom - r.top


HEADLESS = os.environ.get("SDL_VIDEODRIVER") == "dummy"     # test suite: no window, GPU renders off-screen


def set_window_identity():
    """Taskbar identity on the window itself (AppUserModelID + relaunch icon / command / name). The
    process-wide id isn't enough: Microsoft Store Python is a packaged app, and the taskbar then shows the
    package's Python icon for every window that doesn't carry its own id. Needs pywin32; skipped without."""
    if HEADLESS:
        return
    try:
        import pythoncom
        from win32com.propsys import propsys, pscon
        here = Path(__file__).resolve().parent
        pyw = Path(sys.executable).with_name("pythonw.exe")
        st = propsys.SHGetPropertyStoreForWindow(_hwnd().value, propsys.IID_IPropertyStore)
        val = lambda s: propsys.PROPVARIANTType(s, pythoncom.VT_LPWSTR)        # noqa: E731
        st.SetValue(pscon.PKEY_AppUserModel_RelaunchIconResource, val(f"{here / 'spectrum.ico'},0"))
        st.SetValue(pscon.PKEY_AppUserModel_RelaunchCommand,
                    val(f'"{pyw if pyw.exists() else sys.executable}" "{here / "spectrum.py"}"'))
        st.SetValue(pscon.PKEY_AppUserModel_RelaunchDisplayNameResource, val("Spectrum"))
        st.SetValue(pscon.PKEY_AppUserModel_ID, val(APP_ID))   # last: the taskbar regroups on this one
        st.Commit()
    except Exception:
        pass


def show_test_window():
    """TEST_WINDOW only: the hidden window becomes a tool window, then is shown without activation."""
    if not TEST_WINDOW or HEADLESS:
        return
    try:
        import ctypes
        u = ctypes.windll.user32
        h = _hwnd()
        u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        ex = u.GetWindowLongPtrW(h.value, -20)                     # GWL_EXSTYLE
        u.SetWindowLongPtrW(h.value, -20, (ex | 0x80) & ~0x40000)  # + WS_EX_TOOLWINDOW, - WS_EX_APPWINDOW
        import ctypes.wintypes as wt

        class WP(ctypes.Structure):
            _fields_ = [("length", wt.UINT), ("flags", wt.UINT), ("showCmd", wt.UINT), ("ptMin", wt.POINT),
                        ("ptMax", wt.POINT), ("rcNormal", wt.RECT)]
        wp = WP(); wp.length = ctypes.sizeof(WP)
        u.GetWindowPlacement(h, ctypes.byref(wp))
        wp.flags |= 1                                              # WPF_SETMINPOSITION: a minimised tool window
        wp.ptMin = wt.POINT(-4000, -4000)                          # would sit at the screen's bottom-left
        wp.showCmd = 8                                             # SW_SHOWNA: shown, not activated
        u.SetWindowPlacement(h, ctypes.byref(wp))
    except Exception:
        pass


def set_full(on, size, pos, gl=False):
    """Borderless window covering the current monitor (no display-mode switch, so it always comes back).
    gl: OpenGL window for the GPU renderer."""
    extra = ((pygame.OPENGL | pygame.DOUBLEBUF) if gl and not HEADLESS else 0) | CREATE_FLAGS
    if on:
        x, y, w, h = monitor_rect()
        screen = pygame.display.set_mode((w, h), pygame.NOFRAME | extra)
        set_window_pos((x, y))
    else:
        screen = pygame.display.set_mode(size, pygame.RESIZABLE | extra)
        if pos:
            set_window_pos(pos)
    set_window_identity()                            # every (re)created window: own taskbar icon
    show_test_window()
    return screen


def draw_help(screen, font, big, scale):
    """Rendered at natural size (columns sized from the text), then shrunk to fit small windows."""
    W, H = screen.get_size()
    lh = font.get_height() + int(6 * scale)
    pad, gap = int(20 * scale), int(14 * scale)
    split = HELP.index(("", ""))
    one_col_h = lh * len(HELP) + 70 * scale
    cols = [HELP] if one_col_h <= H - 20 * scale or W < H else [HELP[:split], HELP[split + 1:]]
    geo = []                                         # (key column width, total column width)
    for rows in cols:
        heads = [(k, v) for k, v in rows if k in ("Spectrum", "EQ")]
        body = [(k, v) for k, v in rows if (k, v) not in heads]
        kw = max((big.size(k)[0] for k, v in body if k), default=0)
        vw = max((font.size(v)[0] for k, v in body if v), default=0)
        hw = max((big.size(k)[0] + gap + font.size(v)[0] for k, v in heads), default=0)
        geo.append((kw + gap, max(kw + gap + vw, hw)))
    pw = pad * 2 + sum(w for _, w in geo) + pad * (len(cols) - 1)
    ph = int(lh * max(len(c) for c in cols) + 70 * scale)
    panel = pygame.Surface((pw, ph), pygame.SRCALPHA)
    panel.fill((24, 26, 31, 242))
    pygame.draw.rect(panel, (70, 74, 82), (0, 0, pw, ph), 1)
    panel.blit(big.render("Spectrum + EQ - help", True, TEXT), (pad, 16 * scale))
    cx = pad
    for rows, (kcol, colw) in zip(cols, geo):
        y = 50 * scale
        for k, v in rows:
            head = k in ("Spectrum", "EQ")
            if head:
                t = big.render(k, True, TEXT)
                panel.blit(t, (cx, y))
                if v:
                    panel.blit(font.render(v, True, DIM), (cx + t.get_width() + gap, y + 1))
            else:
                if k:
                    panel.blit(big.render(k, True, (235, 190, 60)), (cx, y))
                if v:
                    panel.blit(font.render(v, True, TEXT if k else DIM), (cx + kcol, y + 1))
            y += lh
        cx += colw + pad
    k = min(1.0, (W - 8) / pw, (H - 8) / ph)
    if k < 1.0:
        panel = pygame.transform.smoothscale(panel, (int(pw * k), int(ph * k)))
    screen.blit(panel, ((W - panel.get_width()) // 2, (H - panel.get_height()) // 2))


class Capture:
    """Loopback capture into a ring buffer of the last FFT_N frames (per channel)."""

    def __init__(self):
        self.pa = pyaudio.PyAudio()
        dev = self.pa.get_default_wasapi_loopback()
        self.name = dev["name"].replace(" [Loopback]", "")
        self.rate = int(dev["defaultSampleRate"])
        self.ch = max(1, int(dev["maxInputChannels"]))
        self.ring = np.zeros((FFT_N, self.ch), np.float32)   # ring buffer, self.pos = next write position
        self.pos = 0
        self.zeros = np.zeros((FFT_N, self.ch), np.float32)
        self.lock = threading.Lock()
        self.last_data = 0.0
        self.got_data = False
        self.opened_wall = time.time()
        try:
            self.stream = self.pa.open(format=pyaudio.paFloat32, channels=self.ch, rate=self.rate, input=True,
                                       input_device_index=dev["index"], frames_per_buffer=512,
                                       stream_callback=self._cb)
        except Exception:
            self.pa.terminate()           # never leave PortAudio initialised (see close())
            raise

    def _cb(self, data, frames, info, status):
        x = np.frombuffer(data, np.float32).reshape(-1, self.ch)
        with self.lock:
            n = len(x)
            if n >= FFT_N:
                self.ring[:] = x[-FFT_N:]
                self.pos = 0
            else:
                end = self.pos + n
                if end <= FFT_N:
                    self.ring[self.pos:end] = x
                else:                                     # wraps around
                    k = FFT_N - self.pos
                    self.ring[self.pos:] = x[:k]
                    self.ring[:n - k] = x[k:]
                self.pos = end % FFT_N
            self.last_data = time.perf_counter()
            self.got_data = True
        return (None, pyaudio.paContinue)

    def alive(self):
        try:
            return self.stream.is_active()
        except Exception:
            return False

    def snapshot(self):
        with self.lock:
            silent = time.perf_counter() - self.last_data > 0.15   # loopback sends nothing while nothing plays
            if silent:
                return self.zeros, True
            return np.concatenate((self.ring[self.pos:], self.ring[:self.pos])), False   # oldest first

    def close(self):
        """Every step runs even if an earlier one fails. PortAudio lists devices only when it is first
        initialised, so a skipped terminate() makes the next Capture reuse the stale, pre-restart device
        list and open a dead stream (the spectrum froze after an engine update because of this)."""
        for step in (self.stream.stop_stream, self.stream.close, self.pa.terminate):
            try:
                step()
            except Exception:
                pass


class NoCapture:
    """Stand-in while the live spectrum is switched off: no audio stream at all, always silent."""

    def __init__(self, name, rate, ch):
        self.name, self.rate, self.ch = name, rate, ch
        self.zeros = np.zeros((FFT_N, ch), np.float32)
        self.got_data, self.opened_wall = False, time.time()

    def snapshot(self):
        return self.zeros, True

    def alive(self):
        return True

    def close(self):
        pass


def audio_engine_restarted_since(t_wall):
    """True if the EQ plug-in log shows audiodg (the Windows audio engine) loading it after t_wall,
    i.e. the audio service restarted, which silently kills loopback streams."""
    try:
        p = eq_ui.E.LOG_PATH
        if p.stat().st_mtime < t_wall:
            return False
        with open(p, "rb") as f:
            f.seek(max(0, p.stat().st_size - 4096))
            tail = f.read().decode("utf-8", "replace")
        for line in reversed(tail.splitlines()):
            if "DLL loaded into" in line and "AUDIODG" in line.upper():
                stamp = time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
                return stamp >= int(t_wall)
    except (OSError, ValueError):
        pass
    return False


def band_edges(rate, per_oct):
    k = np.arange(int(np.ceil(np.log2(F_LO / 1000) * per_oct)), int(np.floor(np.log2(F_HI / 1000) * per_oct)) + 1)
    centers = 1000.0 * 2 ** (k / per_oct)                     # standard band centres anchored at 1 kHz
    centers = centers[centers < rate / 2]
    lo, hi = centers * 2 ** (-0.5 / per_oct), centers * 2 ** (0.5 / per_oct)
    freqs = np.fft.rfftfreq(FFT_N, 1 / rate)
    idx = [(int(np.searchsorted(freqs, a)), int(np.searchsorted(freqs, b))) for a, b in zip(lo, hi)]
    return centers, idx, freqs


try:
    from scipy import fft as _fft                    # single-precision FFT for float32 input
except ImportError:
    _fft = np.fft
_PLANS = {}


def _band_plan(idx, centers):
    """Pre-computed index arrays for spectrum_db (cached per band layout)."""
    key = (id(idx), len(idx))
    plan = _PLANS.get(key)
    if plan is None:
        a = np.array([p[0] for p in idx])
        b = np.array([p[1] for p in idx])
        full = b > a
        st, en = a[full], b[full]
        contiguous = len(st) > 0 and bool(np.all(en[:-1] == st[1:]))
        plan = {"full": full, "starts": st, "ends": en, "end": int(en[-1]) if len(en) else 0,
                "contig": contiguous, "interp_at": np.asarray(centers)[~full], "obj": idx}
        _PLANS.clear()
        _PLANS[key] = plan
    return plan


def spectrum_db(x, window, wsum, idx, freqs, centers):
    """Band levels in dBFS. Each band takes the strongest bin inside it (so a tone reads its true level);
    narrow low bands with no bin of their own are interpolated from the nearest bins."""
    mag = np.abs(_fft.rfft(x * window)) * (2 / wsum)
    plan = _band_plan(idx, centers)
    out = np.empty(len(idx))
    full = plan["full"]
    if plan["contig"]:                               # adjacent bands: one reduceat for all of them
        out[full] = np.maximum.reduceat(mag[:plan["end"]], plan["starts"])
    else:
        out[full] = [mag[a:b].max() for a, b in zip(plan["starts"], plan["ends"])]
    if (~full).any():
        out[~full] = np.interp(plan["interp_at"], freqs, mag)
    return 20 * np.log10(out + 1e-9)


def color_for(t):
    """t 0..1 (bar height) -> teal -> green -> amber -> red."""
    stops = [(0.0, (40, 150, 170)), (0.55, (70, 200, 120)), (0.8, (235, 190, 60)), (1.0, (235, 80, 60))]
    for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
        if t <= t1:
            k = (t - t0) / (t1 - t0)
            return tuple(int(c0[j] + (c1[j] - c0[j]) * k) for j in range(3))
    return stops[-1][1]


def colors_for(t):
    """Vectorised color_for(): t array 0..1 -> (n, 3) RGB 0..255."""
    t = np.clip(t, 0, 1)
    xp = [0.0, 0.55, 0.8, 1.0]
    return np.stack([np.interp(t, xp, [40, 70, 235, 235]), np.interp(t, xp, [150, 200, 190, 80]),
                     np.interp(t, xp, [170, 120, 60, 60])], axis=1)


def gpu_spectrum(gpu, centers, shown, peak, fx, fy, L, R, W, T, ph, mode_line, peaks_on, scale):
    """The per-frame part of the picture, drawn by the GPU (same geometry as the CPU code)."""
    import moderngl
    xs = fx(centers)
    base = T + ph
    if mode_line:
        ys = fy(shown)
        if len(xs) > 1:
            strip = np.empty((2 * len(xs), 2), "f4")
            strip[0::2, 0], strip[0::2, 1] = xs, ys
            strip[1::2, 0], strip[1::2, 1] = xs, base
            gpu.shape(strip, (30, 70, 80), moderngl.TRIANGLE_STRIP)
            gpu.shape(np.column_stack([xs, ys]), (90, 210, 200), moderngl.LINE_STRIP)
    elif len(xs) > 1:
        pw = W - L - R
        n = len(xs)
        gap = 2 if n < 80 and pw / n > 6 else 1 if pw / n > 3 else 0
        mids = (xs[:-1] + xs[1:]) / 2
        xl = np.maximum(L, np.concatenate([[xs[0] - (xs[1] - xs[0]) / 2], mids]))
        xr = np.minimum(W - R, np.concatenate([mids, [xs[-1] + (xs[-1] - xs[-2]) / 2]]))
        y = fy(shown)
        keep = y < base
        c = colors_for((shown - DB_FLOOR) / (DB_TOP - DB_FLOOR)) / 255
        x0 = xl + gap / 2
        data = np.column_stack([x0, y, x0 + np.maximum(1, xr - xl - gap), np.full(n, base), c, np.ones(n)])
        gpu.rects(data[keep])
    if peaks_on and len(xs) > 1:
        n = len(xs)
        half = np.maximum(2, (xs[np.minimum(np.arange(n) + 1, n - 1)] - xs[np.maximum(np.arange(n) - 1, 0)]) / 4)
        yv = fy(peak)
        th = max(2, int(2 * scale))
        sel = peak > DB_FLOOR + 1
        data = np.column_stack([xs - half, yv - th / 2, xs + half, yv + th / 2,
                                np.full(n, 235 / 255), np.full(n, 235 / 255), np.full(n, 240 / 255), np.ones(n)])
        gpu.rects(data[sel])


def main():
    import faulthandler                             # a native crash writes the Python stack here
    crash_log = open(Path(__file__).resolve().parent / "spectrum_crash.log", "a", encoding="utf-8")
    crash_log.write(f"\n--- start {time.strftime('%Y-%m-%d %H:%M:%S')}\n"); crash_log.flush()
    faulthandler.enable(crash_log)

    def log_event(msg):                              # capture reconnects etc. go to the same log
        crash_log.write(f"{time.strftime('%H:%M:%S')} {msg}\n"); crash_log.flush()
    try:
        cap = Capture()
    except Exception as e:
        sys.exit(f"Can't open loopback capture of the default output device: {e}")
    import ctypes
    try:                                            # draw at native resolution (sharp on 4K / 150 % scaling)
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        scale = ctypes.windll.user32.GetDpiForSystem() / 96
    except Exception:
        scale = 1.0
    st = load_state()
    if st["pos"] and not pos_on_screen(st["pos"]) and not os.environ.get("AFX_TEST_OFFSCREEN"):
        # off every monitor (old minimised save, unplugged screen); tests park windows off-screen on purpose
        st["pos"] = None                             # -> let Windows place it on the main screen
    size = tuple(st["size"]) if st["size"] else (int(1100 * scale), int(560 * scale))
    try:                                             # own taskbar button + icon, not grouped under pythonw.exe;
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)   # the shortcut carries the same id
    except Exception:
        pass
    if os.environ.get("AFX_TEST_OFFSCREEN"):         # real-window tests: never take the focus from your game
        os.environ["SDL_WINDOW_NO_ACTIVATION_WHEN_SHOWN"] = "1"
    pygame.init()
    pygame.display.set_caption(f"Spectrum - {cap.name}")
    try:                                             # same picture as the tray icon (not Python's)
        import tray as tray_mod
        n = max(32, round(32 * scale))               # SM_CXICON: the taskbar's size, no scaling blur
        pic = tray_mod.icon_rgba(n)
        pygame.display.set_icon(pygame.image.frombuffer(pic.tobytes(), (n, n), "RGBA"))
    except Exception:
        tray_mod = None
    full = bool(st["full"])
    renderer = st.get("renderer") if st.get("renderer") in ("cpu", "gpu") else "gpu"
    gpu = None
    gpu_state = {"bg": None, "ui_key": None, "stats_key": None, "stats_t": 0.0}
    frame_key = [None]
    drawn_frames = [0]
    want_gl = renderer == "gpu"
    screen = pygame.display.set_mode(size, pygame.RESIZABLE | CREATE_FLAGS | ((pygame.OPENGL | pygame.DOUBLEBUF) if want_gl and not HEADLESS else 0))
    if st["pos"]:
        set_window_pos(st["pos"])                    # same outer-rectangle coordinates window_pos() saves
    set_window_identity()                            # every (re)created window: own taskbar icon
    show_test_window()
    if full:
        screen = set_full(True, size, st["pos"], gl=want_gl)
    pygame.key.stop_text_input()                     # keys go to the app, not to a Chinese IME composing text
    tray = None                                      # minimise -> system tray (real windows only)
    tray_refresh = [0.0]
    tray_on = bool(st.get("tray", True))
    if tray_mod is not None and not HEADLESS and not HIDDEN_FLAG:
        test = bool(os.environ.get("AFX_TEST_OFFSCREEN"))     # tests: hidden icon, never take the focus
        try:
            # no wake callback: pygame must not be called from the tray thread (it corrupted memory and
            # crashed); the loop's idle sleeps check tray.pending() every 30 ms instead
            tray = tray_mod.Tray(f"Spectrum - {cap.name}", hidden=test, activate=not test, log=log_event)
        except Exception as e:
            log_event(f"tray unavailable: {e!r}")
    face = "microsoftjhengheiui" if "microsoftjhengheiui" in pygame.font.get_fonts() else "segoeui"   # has CJK
    font = pygame.font.SysFont(face, int(13 * scale))
    big = pygame.font.SysFont(face, int(15 * scale), bold=True)
    clock = pygame.time.Clock()

    window = np.hanning(FFT_N).astype(np.float32)
    wsum = window.sum()
    res_i, mode_line, chan, peaks_on = st["res_i"], bool(st["mode_line"]), st["chan"], bool(st["peaks_on"])
    if cap.ch < 2:
        chan = 0
    frozen = False
    show_help = not st["help_seen"]                 # first launch: show the help once
    eq_vis = bool(st["eq_vis"])
    spectrum_on = bool(st.get("spectrum_on", True))
    if not spectrum_on:                              # remembered as off: keep the device name / rate, close the stream
        cap.close()
        cap = NoCapture(cap.name, cap.rate, cap.ch)
    ed = eq_ui.EqEditor(cap.rate, scale)
    menu = menu_ui.Menu(scale)
    ed.menu = menu
    menu_btn = [None]                               # Menu button rect from the last draw

    def start_gpu():
        try:
            import gpu_render
            r = gpu_render.GpuRenderer(headless=HEADLESS)
            log_event(f"GPU renderer: {r.info}")
            return r
        except Exception as e:
            log_event(f"GPU renderer unavailable: {e!r}")
            ed.note(f"GPU renderer unavailable ({e.__class__.__name__}) - using CPU")
            return None

    def set_renderer(name, note=None):
        """Switch CPU <-> GPU: the window is re-created with / without OpenGL."""
        nonlocal renderer, gpu, screen
        if gpu is not None:
            gpu.release()
            gpu = None
        renderer = name
        screen = set_full(full, size, st.get("pos"), gl=(name == "gpu"))
        if name == "gpu":
            gpu = start_gpu()
            if gpu is None:
                renderer = "cpu"
                screen = set_full(full, size, st.get("pos"), gl=False)
        gpu_state.update(bg=None, ui_key=None, stats_key=None, stats_t=0.0)
        frame_key[0] = None
        ed.note(note or f"renderer: {'GPU (OpenGL)' if gpu is not None else 'CPU (software)'}")
        remember(quiet=True)                         # a fallback to CPU must survive a restart

    if renderer == "gpu":
        gpu = start_gpu()
        if gpu is None:
            renderer = "cpu"
            screen = set_full(full, size, st["pos"], gl=False)
    cursor_hand = False

    saved_json, toast = [None], [0.0]

    def remember(quiet=False):
        nonlocal size
        if not full:
            size = screen.get_size()
            pos = window_pos()
            if pos:
                st["pos"] = pos
            st["size"] = list(size)
        st.update(res_i=res_i, chan=chan, mode_line=mode_line, peaks_on=peaks_on, full=full, help_seen=True,
                  eq_vis=eq_vis, fps=fps, renderer=renderer, spectrum_on=spectrum_on, tray=tray_on)
        new = json.dumps(st, sort_keys=True)
        if new != saved_json[0]:
            save_state(st)
            if saved_json[0] is not None and not quiet:
                toast[0] = time.perf_counter()
            saved_json[0] = new

    centers, idx, freqs = band_edges(cap.rate, RESOLUTIONS[res_i])
    shown = np.full(len(centers), DB_FLOOR)
    peak = np.full(len(centers), DB_FLOOR)
    peak_t = np.zeros(len(centers))
    level_hist = collections.deque(maxlen=30)
    last = last_save = time.perf_counter()
    last_watch = last_reopen = 0.0
    last_activity = time.perf_counter()
    fps = st["fps"] if st.get("fps") in FPS_CHOICES else 30
    data_logged = True                               # only log "data flowing" after a reconnect

    def set_res(i):
        nonlocal res_i, centers, idx, freqs, shown, peak, peak_t
        res_i = i % len(RESOLUTIONS)
        centers, idx, freqs = band_edges(cap.rate, RESOLUTIONS[res_i])
        shown = np.full(len(centers), DB_FLOOR)
        peak = np.full(len(centers), DB_FLOOR)
        peak_t = np.zeros(len(centers))

    def do(cmd, arg=None):
        """Every display command, used by both the keys and the menu."""
        nonlocal running, show_help, frozen, fps, chan, mode_line, peaks_on, full, screen, eq_vis
        nonlocal spectrum_on, cap, data_logged, shown, peak, tray_on
        if cmd == "help":
            show_help = not show_help
        elif cmd == "quit":
            running = False
        elif cmd == "freeze":
            frozen = not frozen
        elif cmd == "fps":
            fps = arg if arg in FPS_CHOICES else FPS_CHOICES[(FPS_CHOICES.index(fps) + 1) % len(FPS_CHOICES)]
            ed.note(f"display {fps} fps (10 when idle)")
        elif cmd == "chan":
            chan = arg if arg is not None else (chan + 1) % (3 if cap.ch >= 2 else 1)
        elif cmd == "line":
            mode_line = not mode_line
        elif cmd == "peaks":
            peaks_on = not peaks_on
        elif cmd == "full":
            if not full:
                remember()                          # keep the windowed size / position to come back to
            full = not full
            if gpu is not None:
                set_renderer("gpu", note="full screen" if full else "windowed")
            else:
                screen = set_full(full, size, st.get("pos"))
        elif cmd == "res":
            set_res(arg if arg is not None else res_i + 1)
        elif cmd == "spectrum":
            spectrum_on = not spectrum_on if arg is None else bool(arg)
            if not spectrum_on and not isinstance(cap, NoCapture):
                cap.close()                          # stream closed: no capture thread, no analysis
                cap = NoCapture(cap.name, cap.rate, cap.ch)
                shown = np.full(len(centers), DB_FLOOR)
                peak = np.full(len(centers), DB_FLOOR)
                log_event("live spectrum off")
                ed.note("live spectrum off - the EQ keeps working (S turns it back on)")
            elif spectrum_on and isinstance(cap, NoCapture):
                try:
                    cap = Capture()
                    data_logged = False
                    log_event(f"live spectrum on: {cap.name!r}")
                    ed.note("live spectrum on")
                except Exception as e:
                    spectrum_on = False
                    log_event(f"live spectrum: can't open capture: {e}")
                    ed.note(f"can't open the loopback capture: {e}")
        elif cmd == "renderer":
            set_renderer(arg if arg in ("cpu", "gpu") else ("cpu" if renderer == "gpu" else "gpu"))
        elif cmd == "eqvis":
            eq_vis = not eq_vis
            ed.note("EQ curve shown" if eq_vis else "EQ curve hidden (still active)")
        elif cmd == "tray":
            tray_on = not tray_on
            ed.note("minimise: to the system tray (click the icon to bring it back)" if tray_on
                    else "minimise: to the taskbar")
        if cmd in ("fps", "chan", "line", "peaks", "full", "res", "eqvis", "renderer", "spectrum", "tray"):
            remember()

    def build_menu():
        stereo = cap.ch >= 2
        items = ed.menu_items(eq_vis, lambda: do("eqvis"))
        items += [
            {"kind": "sep"}, {"kind": "head", "label": "Display"},
            {"label": "Frame rate", "hint": "V", "sub": [
                {"label": f"{f} fps" + {60: "  (smoothest)", 15: "  (lightest)"}.get(f, ""), "checked": f == fps,
                 "action": (lambda f=f: do("fps", f))} for f in FPS_CHOICES]},
            {"label": "Renderer", "hint": "G", "sub": [
                {"label": "GPU (OpenGL)" + (f"  {gpu.info}" if gpu is not None else ""), "checked": gpu is not None,
                 "action": lambda: do("renderer", "gpu")},
                {"label": "CPU (software)", "checked": gpu is None, "action": lambda: do("renderer", "cpu")}]},
            {"label": "Channel", "hint": "C", "sub": [
                {"label": name, "checked": i == chan, "enabled": stereo or i == 0, "action": (lambda i=i: do("chan", i))}
                for i, name in enumerate(["Mix (L+R)", "Left", "Right"])]},
            {"label": "Resolution", "hint": "R", "sub": [
                {"label": f"1/{n} octave bands", "checked": i == res_i, "action": (lambda i=i: do("res", i))}
                for i, n in enumerate(RESOLUTIONS)]},
            {"label": "Live spectrum", "hint": "S", "checked": spectrum_on, "action": lambda: do("spectrum")},
            {"label": "Line graph (instead of bars)", "hint": "M", "checked": mode_line, "action": lambda: do("line")},
            {"label": "Peak hold", "hint": "P", "checked": peaks_on, "action": lambda: do("peaks")},
            {"label": "Freeze", "hint": "Space", "checked": frozen, "action": lambda: do("freeze")},
            {"label": "Full screen", "hint": "F", "checked": full, "action": lambda: do("full")},
            {"label": "Minimise to system tray", "checked": tray_on, "enabled": tray is not None,
             "action": lambda: do("tray")},
            {"kind": "sep"},
            {"label": "Help", "hint": "H", "action": lambda: do("help")},
            {"label": "Quit", "hint": "Esc", "action": lambda: do("quit")},
        ]
        return items

    def open_main_menu(at):
        nonlocal show_help
        show_help = False
        menu.open(at, build_menu(), tag="main")

    remember(quiet=True)                             # baseline, so the first real change shows 'saved'
    perf_run = None
    if os.environ.get("AFX_SILENT"):                 # perf runs: measure the idle case regardless of playback
        spectrum_silent = lambda self: (self.zeros, True)          # noqa: E731
        Capture.snapshot = spectrum_silent
    if os.environ.get("AFX_PERF"):
        secs, out = os.environ["AFX_PERF"].split(",", 1)
        perf_run = {"secs": float(secs), "out": out, "start": time.perf_counter(), "t0": None}
    running = True
    while running:
        events = pygame.event.get()
        if events:
            last_activity = time.perf_counter()
        for ev in events:
            if ev.type == pygame.QUIT:
                running = False
                continue
            if ev.type == pygame.VIDEORESIZE and not full:
                screen = pygame.display.get_surface()       # maximise / drag-resize
                menu.close()
                continue
            if ed.rename is not None and ed.handle_rename(ev):   # the rename box takes keys / text / clicks
                continue
            if menu.is_open and menu.handle(ev):            # an open menu takes every event
                continue
            if ev.type == pygame.KEYDOWN and ev.key == pygame.K_F10:
                open_main_menu(menu_btn[0] or (20, 20))
                continue
            if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1 and menu_btn[0] and menu_btn[0].collidepoint(ev.pos):
                open_main_menu(menu_btn[0])
                continue
            if ev.type in (pygame.MOUSEMOTION, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEWHEEL):
                if not show_help:
                    used = ed.handle(ev, eq_vis)
                    if not used and ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 3:
                        open_main_menu(ev.pos)              # right-click on empty space = context menu
                elif ev.type == pygame.MOUSEBUTTONDOWN:
                    show_help = False                       # click anywhere closes help
            elif ev.type == pygame.KEYDOWN and not show_help and ev.key not in (
                    pygame.K_h, pygame.K_F1, pygame.K_SLASH, pygame.K_ESCAPE, pygame.K_q, pygame.K_SPACE,
                    pygame.K_c, pygame.K_m, pygame.K_p, pygame.K_f, pygame.K_r, pygame.K_v, pygame.K_g,
                    pygame.K_s) and ev.unicode != "?":
                r = ed.handle(ev, eq_vis)
                if r == "toggle":
                    do("eqvis")
            elif ev.type == pygame.KEYDOWN:
                if ev.key in (pygame.K_h, pygame.K_F1, pygame.K_SLASH) or ev.unicode == "?":
                    do("help")
                elif ev.key in (pygame.K_ESCAPE, pygame.K_q):
                    if show_help:
                        show_help = False
                    else:
                        do("quit")
                else:
                    cmd = {pygame.K_SPACE: "freeze", pygame.K_v: "fps", pygame.K_c: "chan", pygame.K_m: "line",
                           pygame.K_p: "peaks", pygame.K_f: "full", pygame.K_r: "res", pygame.K_g: "renderer", pygame.K_s: "spectrum"}.get(ev.key)
                    if cmd:
                        do(cmd)
        now = time.perf_counter()
        dt, last = now - last, now
        tray_refresh_due = False
        if tray is not None and tray.run_commands():     # presets / bypass chosen in the tray menu
            tray_refresh_due = True
        ed.tick(now)
        if tray is not None and tray.shown and (tray_refresh_due or now - tray_refresh[0] > 0.5):
            tray_refresh[0] = now                    # menu + tooltip follow the EQ while in the tray
            tray.set_menu(ed.tray_items())
            tray.set_tip(ed.tray_tip())
        # Loopback watchdog: reconnect after an engine install/update, a Windows audio-service restart
        # (seen in the plug-in log) or a stream that died. At most one attempt every 3 s.
        reason = None
        if not spectrum_on:
            ed.engine_changed = False                # the stream is closed on purpose
        elif ed.engine_changed and not ed.job_running():
            reason = "engine install/uninstall"
        elif now - last_watch > 1.0:
            last_watch = now
            if not cap.alive():
                reason = "capture stream stopped"
            elif audio_engine_restarted_since(cap.opened_wall + 0.5):
                reason = "Windows audio engine restarted"
        if reason and now - last_reopen > 3.0 and not ed.job_running():
            ed.engine_changed = False
            last_reopen = now
            log_event(f"reconnecting loopback: {reason}")
            cap.close()
            for attempt in range(8):
                try:
                    time.sleep(0.25)
                    cap = Capture()
                    log_event(f"reconnected to {cap.name!r} ({cap.rate} Hz, attempt {attempt + 1})")
                    data_logged = False
                    break
                except Exception as e:
                    log_event(f"reconnect attempt {attempt + 1} failed: {e}")
            pygame.display.set_caption(f"Spectrum - {cap.name}")
            if cap.rate != ed.fs:
                ed.fs = cap.rate
                centers, idx, freqs = band_edges(cap.rate, RESOLUTIONS[res_i])
                shown = np.full(len(centers), DB_FLOOR)
                peak = np.full(len(centers), DB_FLOOR)
                peak_t = np.zeros(len(centers))
        want_hand = eq_vis and not show_help and (ed.hover is not None or ed.drag is not None)
        if want_hand != cursor_hand:
            cursor_hand = want_hand
            try:                                     # cosmetic: never let a cursor problem stop the app
                pygame.mouse.set_system_cursor(pygame.SYSTEM_CURSOR_HAND if want_hand else pygame.SYSTEM_CURSOR_ARROW)
            except pygame.error:
                pass
        if now - last_save > 5:                     # also catches window moves / resizes
            last_save = now
            remember(quiet=True)

        # minimised / on another desktop: no analysis, no drawing - sleep until restored (checked 4x/s;
        # input or restore events wake it at once). Capture, EQ file sync and the watchdog keep running.
        if tray is not None and tray.shown and not window_out_of_sight():
            tray.hide()                              # came back some other way: no stale icon
        if window_out_of_sight():                    # (events were handled above; nothing to draw)
            if tray is not None and tray_on:
                try:
                    h = _hwnd()
                    u = ctypes.windll.user32
                    # minimised (not just on another desktop) and still on the taskbar. Checked every pass:
                    # a minimise still in progress can show the window again right after it was hidden.
                    if u.IsIconic(h) and u.IsWindowVisible(h):
                        if not tray.shown:
                            log_event("minimised to the tray")
                            tray.set_menu(ed.tray_items())
                            tray.set_tip(ed.tray_tip())
                        tray.show(h)                 # hide the taskbar button, icon in the tray
                except Exception as e:
                    log_event(f"tray: {e!r}")
            if perf_run is not None:
                perf_run["frames"] = perf_run.get("frames", 0) + (1 if perf_run.get("t0") is not None else 0)
                perf_run["out_of_sight"] = perf_run.get("out_of_sight", 0) + 1
            for _ in range(8):
                time.sleep(0.03)
                if pygame.event.peek() or (tray is not None and tray.pending()):
                    break
            last = time.perf_counter()               # no huge dt on restore
            frame_key[0] = None                      # restore: redraw everything
            gpu_state.update(ui_key=None, stats_key=None)
            if perf_run and perf_run.get("t0") is None and time.perf_counter() - perf_run["start"] > 2.0:
                perf_run.update(t0=time.perf_counter(), c0=time.process_time(), frames=0)
            elif perf_run and perf_run.get("t0") is not None and time.perf_counter() - perf_run["t0"] >= perf_run["secs"]:
                wall = time.perf_counter() - perf_run["t0"]
                Path(perf_run["out"]).write_text(json.dumps({
                    "renderer": "gpu" if gpu is not None else "cpu", "fps_setting": fps,
                    "cpu_pct": 100 * (time.process_time() - perf_run["c0"]) / wall,
                    "fps_real": perf_run["frames"] / wall, "playing": None, "out_of_sight": True}))
                running = False
            continue

        buf, silent = cap.snapshot()
        if not data_logged and cap.got_data:
            data_logged = True
            log_event("loopback data flowing again")
        x = buf.mean(axis=1) if chan == 0 else buf[:, min(chan - 1, cap.ch - 1)]
        if not frozen and spectrum_on:
            db = np.clip(spectrum_db(x, window, wsum, idx, freqs, centers), DB_FLOOR, DB_TOP)
            shown = np.maximum(db, shown - RELEASE_DB_S * dt)              # instant rise, steady fall
            hit = shown >= peak
            peak[hit], peak_t[hit] = shown[hit], now
            fall = (~hit) & (now - peak_t > PEAK_HOLD_S)
            peak[fall] = np.maximum(shown[fall], peak[fall] - PEAK_FALL_DB_S * dt)
            pk = float(np.max(np.abs(buf))) if buf.size else 0.0
            rms = float(np.sqrt(np.mean(buf ** 2))) if buf.size else 0.0
            level_hist.append((pk, rms))

        # ---- draw ----
        W, H = pygame.display.get_window_size() if gpu is not None else screen.get_size()
        L, R, B = int(52 * scale), int((44 if eq_vis else 16) * scale), int(54 * scale)

        # header layout first: it decides how tall the top area is
        pk = max((p for p, _ in level_hist), default=0.0)
        rms = np.mean([r for _, r in level_hist]) if level_hist else 0.0
        to_db = lambda v: 20 * np.log10(v) if v > 1e-9 else -np.inf
        top_i = int(np.argmax(shown))
        dash = "–"
        fields = [("peak", dash if silent else f"{to_db(pk):.1f} dBFS", "-99.9 dBFS"),
                  ("RMS", dash if silent else f"{to_db(rms):.1f} dBFS", "-99.9 dBFS"),
                  ("loudest", dash if silent else f"{centers[top_i]:,.0f} Hz", "20,000 Hz")]
        gap_lv, gap_f = 6 * scale, 22 * scale
        # each field = label + fixed-width value slot, so the numbers never move while they change
        fw = [font.size(lab)[0] + gap_lv + big.size(widest)[0] for lab, _, widest in fields]
        tag_w = max(big.size("FROZEN")[0], big.size("silent")[0], big.size("spectrum off")[0])
        avail = W - L - R
        line_h = big.get_height() + 4 * scale
        top_pad = 10 * scale
        tail = f"  ·  {cap.rate / 1000:g} kHz  ·  {['Mix', 'Left', 'Right'][chan]}  ·  1/{RESOLUTIONS[res_i]} oct  ·  {'GPU' if gpu is not None else 'CPU'}"

        def fit_head(width):
            """Device name shortened with … so the whole title fits in width."""
            name = cap.name
            while name and big.size(name + tail)[0] > width:
                name = name[:-2] if len(name) > 2 else ""
                name = name.rstrip() + "…" if name else ""
            return (name + tail) if name else tail.lstrip(" ·")

        stats_w = sum(fw) + gap_f * (len(fw) - 1)
        one_row = big.size(cap.name + tail)[0] + gap_f + tag_w + gap_f + stats_w <= avail
        if one_row:
            head_rows = [fit_head(avail)]
            stat_rows = [list(range(len(fields)))]
            stats_y0 = top_pad
        else:                                          # stats go below the title, wrapping if needed
            head_rows = [fit_head(avail)]
            stat_rows, row, w = [], [], 0
            for i, wi in enumerate(fw):
                need = wi + (gap_f if row else 0)
                if row and w + need > avail - tag_w - gap_f:
                    stat_rows.append(row)
                    row, w = [], 0
                    need = wi
                row.append(i)
                w += need
            stat_rows.append(row)
            stats_y0 = top_pad + line_h
        T = int(stats_y0 + line_h * len(stat_rows) + 8 * scale)

        # plot
        pw, ph = W - L - R, max(10, H - T - B)
        fx = lambda f: L + pw * np.log10(f / F_LO) / np.log10(F_HI / F_LO)
        fy = lambda d: T + ph * (DB_TOP - d) / (DB_TOP - DB_FLOOR)
        t_h = font.get_height()
        step = 10 if ph > 12 * t_h else 20 if ph > 6 * t_h else 30        # fewer dB labels when short

        def draw_bg(surf):                           # background: colour, grid, axis labels
            surf.fill(BG)
            for d in range(int(DB_TOP), int(DB_FLOOR) - 1, -10):
                y = fy(d)
                pygame.draw.line(surf, GRID, (L, y), (W - R, y))
                if d % step == 0:
                    surf.blit(font.render(f"{d}", True, DIM), (8 * scale, y - t_h / 2))
            last_right = -1e9
            for f, lab in [(20, "20"), (50, "50"), (100, "100"), (200, "200"), (500, "500"), (1000, "1k"),
                           (2000, "2k"), (5000, "5k"), (10000, "10k"), (20000, "20k")]:
                x0 = fx(f)
                pygame.draw.line(surf, GRID, (x0, T), (x0, T + ph))
                t = font.render(lab, True, DIM)
                left = x0 - t.get_width() / 2
                if left > last_right + 6 * scale:                              # skip labels that would collide
                    surf.blit(t, (left, T + ph + 6 * scale))
                    last_right = left + t.get_width()

        def draw_spectrum(surf):                     # CPU renderer: bars / line / peak marks
            xs = [fx(c) for c in centers]
            if mode_line:
                pts = [(x0, fy(v)) for x0, v in zip(xs, shown)]
                if len(pts) > 1:
                    pygame.draw.polygon(surf, (30, 70, 80), pts + [(pts[-1][0], T + ph), (pts[0][0], T + ph)])
                    pygame.draw.aalines(surf, (90, 210, 200), False, pts)
            else:
                gap = 2 if len(centers) < 80 and pw / max(1, len(centers)) > 6 else 1 if pw / max(1, len(centers)) > 3 else 0
                for i, (x0, v) in enumerate(zip(xs, shown)):
                    xl = (xs[i - 1] + x0) / 2 if i else x0 - (xs[1] - xs[0]) / 2
                    xr = (x0 + xs[i + 1]) / 2 if i + 1 < len(xs) else x0 + (xs[-1] - xs[-2]) / 2
                    xl, xr = max(L, xl), min(W - R, xr)
                    y = fy(v)
                    if y < T + ph:
                        pygame.draw.rect(surf, color_for((v - DB_FLOOR) / (DB_TOP - DB_FLOOR)),
                                         (xl + gap / 2, y, max(1, xr - xl - gap), T + ph - y))
            if peaks_on:
                for i, (x0, v) in enumerate(zip(xs, peak)):
                    if v > DB_FLOOR + 1:
                        half = max(2, (xs[min(i + 1, len(xs) - 1)] - xs[max(i - 1, 0)]) / 4)
                        pygame.draw.line(surf, (235, 235, 240), (x0 - half, fy(v)), (x0 + half, fy(v)), max(2, int(2 * scale)))

        stats_x0 = int(max(0, W - R - stats_w - tag_w - 2 * gap_f)) if one_row else int(L)
        stats_rect = pygame.Rect(stats_x0, int(stats_y0), int(W - R - stats_x0 + 2), int(line_h * len(stat_rows) + 2))

        def draw_stats(surf, ox=0, oy=0):            # peak / RMS / loudest (+ FROZEN / silent tag)
            col = (235, 190, 60) if frozen else TEXT
            for r_i, row in enumerate(stat_rows):
                y = stats_y0 + r_i * line_h - oy
                x = W - R - ox
                for i in reversed(row):
                    label, val, widest = fields[i]
                    tv = big.render(val, True, col)
                    surf.blit(tv, (x - tv.get_width(), y))                    # right-aligned in its slot
                    x -= big.size(widest)[0] + gap_lv
                    tl = font.render(label, True, DIM)
                    surf.blit(tl, (x - tl.get_width(), y + (big.get_height() - font.get_height()) / 2))
                    x -= tl.get_width() + gap_f
                if r_i == 0 and (frozen or silent):
                    tag = big.render("FROZEN" if frozen else "silent" if spectrum_on else "spectrum off", True,
                                     (235, 190, 60) if frozen else DIM)
                    surf.blit(tag, (x - tag.get_width(), y))

        def draw_ui(surf, stats=True):               # header, EQ, buttons, bottom bar, help, menus
            surf.blit(big.render(head_rows[0], True, TEXT), (L, top_pad))
            if stats:
                draw_stats(surf)
            if eq_vis:
                ed.draw(surf, L, T, pw, ph, font, big)
            else:                                        # curve hidden: still say what the EQ is doing
                txt, c = ed.status()
                t = font.render(txt + "   (E shows the curve)", True, c)
                surf.blit(t, (L + 6 * scale, T + 6 * scale))
                ed.draw_buttons(surf, L + 6 * scale + t.get_width() + 10 * scale, T + 3 * scale,
                               t.get_height() + 6 * scale, font)

            # bottom bar: [Menu] button, 'settings saved' note, then as many key hints as fit
            bh = font.get_height() + 6 * scale
            mt = font.render("Menu", True, TEXT)
            mb = pygame.Rect(int(8 * scale), int(H - bh - 3 * scale), int(mt.get_width() + 34 * scale), int(bh))
            hot = mb.collidepoint(pygame.mouse.get_pos()) or menu.tag == "main"
            pygame.draw.rect(surf, (70, 72, 80) if hot else (44, 46, 52), mb, border_radius=int(4 * scale))
            pygame.draw.rect(surf, (245, 185, 70) if hot else (90, 92, 100), mb, 1, border_radius=int(4 * scale))
            for k in (-1, 0, 1):                          # drawn "hamburger" icon
                yk = mb.centery + k * 4 * scale
                pygame.draw.line(surf, TEXT, (mb.x + 8 * scale, yk), (mb.x + 18 * scale, yk), max(1, int(1.5 * scale)))
            surf.blit(mt, (mb.x + 24 * scale, mb.centery - mt.get_height() / 2))
            menu_btn[0] = mb
            left = mb.right + 12 * scale
            if now - toast[0] < 1.2:                      # brief confirmation after a setting change
                tt = font.render("settings saved", True, (120, 200, 140))
                surf.blit(tt, (left, mb.centery - tt.get_height() / 2))
                left += tt.get_width() + 12 * scale
            for txt in ("right-click or F10 = menu · H help · B bypass · 0 reset · N bands · 1-9 presets · Space freeze · F full · Esc quit",
                        "right-click or F10 = menu · H help · B bypass · Esc quit", "F10 = menu · H help", ""):
                if font.size(txt)[0] <= W - R - left:
                    if txt:
                        hint = font.render(txt, True, DIM)
                        surf.blit(hint, (W - R - hint.get_width(), mb.centery - hint.get_height() / 2))
                    break
            if show_help:
                draw_help(surf, font, big, scale)
            menu.draw(surf, font)                       # menus on top of everything
            ed.draw_rename(surf, font, big)             # the rename box above even the menu

        stats_key = (tuple(v for _, v, _ in fields), frozen, silent, spectrum_on, tuple(stats_rect))
        ui_key = (W, H, T, L, R, B, head_rows[0], one_row, len(stat_rows), frozen, silent, eq_vis, show_help,
                  now - toast[0] < 1.2, menu.ui_key(), ed.ui_key())
        if not silent:
            last_activity = now
        busy = (now - last_activity < 3.0 or ed.drag is not None or ed.job_running() or show_help or menu.is_open
                or ed.rename is not None)
        # nothing can have changed: bars at rest (silent and fallen, or frozen), no input, same UI and numbers
        settled = frozen or (silent and float(shown.max()) <= DB_FLOOR and
                             (not peaks_on or float(peak.max()) <= DB_FLOOR + 1))
        skip = settled and not events and frame_key[0] == (ui_key, stats_key, mode_line, peaks_on)
        frame_key[0] = (ui_key, stats_key, mode_line, peaks_on)

        if skip:
            pass                                     # the window keeps showing the last frame
        elif gpu is not None:
            try:
                bg_key = (W, H, T, L, R, B, step)
                if gpu_state["bg"] != bg_key:                # grid + labels: only when the layout changes
                    layer = pygame.Surface((W, H))
                    draw_bg(layer)
                    gpu.upload("bg", layer)
                    gpu_state["bg"] = bg_key
                if events or gpu_state["ui_key"] != ui_key:  # text & UI: only when something on it changed
                    layer = pygame.Surface((W, H), pygame.SRCALPHA)
                    draw_ui(layer, stats=False)
                    gpu.upload("ui", layer)
                    gpu_state["ui_key"] = ui_key
                if gpu_state["stats_key"] != stats_key and (now - gpu_state["stats_t"] >= 0.1 or
                                                            gpu_state["stats_key"] is None or frozen or silent):
                    layer = pygame.Surface(stats_rect.size, pygame.SRCALPHA)   # live numbers: small strip, <= 10x/s
                    draw_stats(layer, stats_rect.x, stats_rect.y)
                    gpu.upload("stats", layer)
                    gpu_state["stats_key"], gpu_state["stats_t"] = stats_key, now
                gpu.begin((W, H), BG)
                gpu.draw_texture("bg")
                if spectrum_on:
                    gpu_spectrum(gpu, np.asarray(centers), shown, peak, fx, fy, L, R, W, T, ph, mode_line, peaks_on, scale)
                gpu.draw_texture("ui")
                gpu.draw_texture("stats", stats_rect)
                gpu.present(screen)
            except Exception as e:                           # never lose the display: fall back to CPU
                log_event(f"GPU renderer failed, switching to CPU: {e!r}")
                set_renderer("cpu", note=f"GPU renderer failed ({e.__class__.__name__}) - using CPU")
        else:
            draw_bg(screen)
            if spectrum_on:
                draw_spectrum(screen)
            draw_ui(screen)
        if gpu is None and not skip:
            pygame.display.flip()
        if FRAMELOG and not skip:                    # tests: frames actually drawn (AFX_FRAMELOG)
            drawn_frames[0] += 1
            if drawn_frames[0] % 5 == 0:
                Path(FRAMELOG).write_text(str(drawn_frames[0]))
        # pace: full speed while sound plays or you interact; 10 fps while bars fall after the sound stops;
        # at rest, sleep until input arrives (checks every 250 ms for files / engine / messages)
        if busy:
            clock.tick(fps)
        elif not settled:
            clock.tick(min(fps, 10))
        else:
            # SDL's event.wait() polls internally (measured ~1 % of a core); short sleeps + peek cost ~0 %
            # and still react to input within 30 ms
            for _ in range(8):                       # up to ~250 ms
                time.sleep(0.03)
                if pygame.event.peek() or (tray is not None and tray.pending()):
                    if perf_run is not None:
                        perf_run["woken"] = perf_run.get("woken", 0) + 1
                    break
        if perf_run is not None and skip:
            perf_run["skipped"] = perf_run.get("skipped", 0) + 1
            clock.tick()
        if perf_run:                                 # AFX_PERF="seconds,out.json": measure, write, quit
            if perf_run.get("t0") is None and now - perf_run["start"] > 2.0:          # 2 s warm-up
                perf_run.update(t0=now, c0=time.process_time(), frames=0)
            elif perf_run.get("t0") is not None:
                perf_run["frames"] += 1
                if now - perf_run["t0"] >= perf_run["secs"]:
                    wall = now - perf_run["t0"]
                    Path(perf_run["out"]).write_text(json.dumps({
                        "renderer": "gpu" if gpu is not None else "cpu", "fps_setting": fps,
                        "cpu_pct": 100 * (time.process_time() - perf_run["c0"]) / wall,
                        "fps_real": perf_run["frames"] / wall, "playing": not silent,
                        "skipped": perf_run.get("skipped", 0), "woken": perf_run.get("woken", 0)}))
                    running = False

    remember()
    cap.close()
    if tray is not None:
        tray.close()                                 # no ghost icon left in the tray
    if gpu is not None:
        gpu.release()
    pygame.quit()


if __name__ == "__main__":
    main()
