"""Minimise / restore the REAL app window (parked off-screen, temp settings) and check it comes back.

    python tests\\minimize_check.py [gpu|cpu] [tray|taskbar]

tray (default): minimising hides the window (no taskbar button) and adds the tray icon (added with
NIS_HIDDEN in tests, so nothing shows in your tray); restore = a left click on that icon, sent to the
app's tray window. taskbar: the setting off, restored without activation (SW_SHOWNOACTIVATE).
Also checks the saved position (never Windows' minimised (-32000, -32000)) and how many frames the
app drew while minimised (0) and after restoring (from its AFX_FRAMELOG counter), and that the
app never becomes the foreground window (it must not steal the focus from what you're using, e.g. a game).
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
u32 = ctypes.windll.user32
u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))         # same pixel coordinates as the (DPI-aware) app
renderer = sys.argv[1] if len(sys.argv) > 1 else "gpu"
mode = sys.argv[2] if len(sys.argv) > 2 else "tray"
WM_TRAY, WM_LBUTTONUP = 0x8001, 0x0202


def windows_of(pid, visible_only):
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(h, _):
        p = wt.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and (u32.IsWindowVisible(h) or not visible_only):
            cls = ctypes.create_unicode_buffer(64)
            u32.GetClassNameW(h, cls, 64)
            found.append((h, cls.value))
        return True
    u32.EnumWindows(cb, 0)
    return found


def find_hwnd(pid, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        found = windows_of(pid, True)
        if found:
            return found[0][0]
        time.sleep(0.2)
    return None


def state(h):
    c = ctypes.c_int(0)
    ctypes.windll.dwmapi.DwmGetWindowAttribute(wt.HWND(h), 14, ctypes.byref(c), 4)
    r = wt.RECT()
    u32.GetWindowRect(wt.HWND(h), ctypes.byref(r))
    return (f"iconic={bool(u32.IsIconic(wt.HWND(h)))} visible={bool(u32.IsWindowVisible(wt.HWND(h)))} "
            f"hung={bool(u32.IsHungAppWindow(wt.HWND(h)))} cloaked={c.value} "
            f"rect=({r.left},{r.top})-({r.right},{r.bottom})")


tmp = Path(tempfile.mkdtemp(prefix="afx_min_"))
(tmp / "state.json").write_text(json.dumps({"renderer": renderer, "fps": 30, "help_seen": True,
                                            "size": [900, 500], "pos": [-3000, -3000],
                                            "tray": mode == "tray"}))
env = {k: v for k, v in os.environ.items() if k != "SDL_VIDEODRIVER"}
(tmp / "eq.txt").write_text("peak 2000 -3 2\n")                    # the app's EQ file: a temp copy (AFX_CFG)
env.update(AFX_STATE=str(tmp / "state.json"), AFX_FRAMELOG=str(tmp / "frames.txt"), AFX_TEST_OFFSCREEN="1",
           AFX_CFG=str(tmp / "eq.txt"))
sys.path.insert(0, str(ROOT))
import eq_core                                                  # noqa: E402
engine_installed = eq_core.engine_state()["installed"]          # tray presets are only offered with the engine
t_start = time.time()
p = subprocess.Popen([sys.executable, str(ROOT / "spectrum.py")], env=env, creationflags=0x08000000)
phase = {}
took_focus = []                                                 # the app's windows must never be the foreground


def watch_focus():                                              # sampled, so it's fine if you click around meanwhile
    while p.poll() is None:
        q = wt.DWORD()
        u32.GetWindowThreadProcessId(u32.GetForegroundWindow(), ctypes.byref(q))
        if q.value == p.pid and not took_focus:
            took_focus.append(time.time())
        time.sleep(0.05)


import threading                                                # noqa: E402
threading.Thread(target=watch_focus, daemon=True).start()
h = find_hwnd(p.pid)
print("window:", h, state(h) if h else "NOT FOUND")


def window_app_id(h):
    """The taskbar id stored on the window (spectrum.set_window_identity), None without pywin32."""
    try:
        from win32com.propsys import propsys, pscon
        return propsys.SHGetPropertyStoreForWindow(h, propsys.IID_IPropertyStore).GetValue(
            pscon.PKEY_AppUserModel_ID).GetValue()
    except ImportError:
        return "AudioFilterEQ.Spectrum"


app_id = window_app_id(h) if h else None
print("taskbar id:", app_id)


def frames():
    try:
        return int((tmp / "frames.txt").read_text() or 0)
    except (OSError, ValueError):
        return -1


ok = app_id == "AudioFilterEQ.Spectrum"          # own taskbar button / icon, not Python's
try:
    phase["shown"] = time.time()
    time.sleep(2)
    u32.SetWindowPos(wt.HWND(h), None, -2600, -2500, 0, 0, 0x0001 | 0x0004 | 0x0010)   # move (still off-screen)
    time.sleep(6)                                               # > the 5 s settings save
    moved = json.loads((tmp / "state.json").read_text()).get("pos")
    print("moved:     saved pos", moved, "(expect [-2600, -2500])")
    f0 = frames()
    phase["minimise"] = time.time()
    u32.ShowWindow(wt.HWND(h), 7)                               # SW_SHOWMINNOACTIVE: like SW_MINIMIZE, focus stays put
    time.sleep(7)                                               # > the app's 5 s settings save
    f1 = frames()
    saved = json.loads((tmp / "state.json").read_text()).get("pos")
    tray_wins = [w for w, cls in windows_of(p.pid, False) if cls == "AfxSpectrumTray"]
    visible_min = bool(u32.IsWindowVisible(wt.HWND(h)))
    print("minimised:", state(h), f"| frames while minimised: {f1 - f0} (before: {f0}) | saved pos {saved}"
          f" | tray windows: {len(tray_wins)}")
    if mode == "tray":
        ok &= not visible_min and len(tray_wins) == 1          # hidden from the taskbar, tray thread alive
        if engine_installed and tray_wins:
            # tray menu while minimised: "1  Flat" (first item, ID_ITEMS) -> the app thread loads it
            u32.PostMessageW(wt.HWND(tray_wins[0]), 0x8000 + 5, 100, 0)      # WM_TEST_CMD
            t0 = time.time()
            while time.time() - t0 < 3 and "peak 2000" in (tmp / "eq.txt").read_text():
                time.sleep(0.1)
            flat = "peak 2000" not in (tmp / "eq.txt").read_text()
            print("tray menu: preset 1 Flat", "loaded while minimised" if flat else "NOT loaded")
            ok &= flat
        u32.PostMessageW(wt.HWND(tray_wins[0]) if tray_wins else None, WM_TRAY, 1, WM_LBUTTONUP)   # icon click
    else:
        ok &= visible_min                                       # setting off: stays on the taskbar
        u32.ShowWindow(wt.HWND(h), 4)                           # SW_SHOWNOACTIVATE (SC_RESTORE would take the focus)
    phase["restore"] = time.time()
    time.sleep(2.5)
    f2 = frames()
    print("restored: ", state(h), f"| frames after restore: {f2 - f1}")
    ok &= (not u32.IsIconic(wt.HWND(h)) and bool(u32.IsWindowVisible(wt.HWND(h))) and f2 - f1 > 20
           and f1 - f0 <= 1                                     # nothing drawn while minimised
           and not u32.IsHungAppWindow(wt.HWND(h))
           and bool(saved) and saved[0] > -10000                # never the minimised (-32000, -32000)
           and moved == [-2600, -2500])                         # a visible window's position is still saved
    print("focus:     ", f"TAKEN by the test window at {took_focus[0] - t_start:.1f} s" if took_focus else "never taken",
          "| phases (s): " + ", ".join(f"{k} {v - t_start:.1f}" for k, v in phase.items()))
    ok &= not took_focus                                        # a test must never steal your game's focus
finally:
    if h:
        u32.PostMessageW(wt.HWND(h), 0x0010, 0, 0)              # WM_CLOSE: normal quit, removes the icon
    try:
        p.wait(10)
        print("quit:      exit code", p.returncode)
    except subprocess.TimeoutExpired:
        p.terminate()
        p.wait(10)
        ok = False
        print("quit:      did not exit on WM_CLOSE")
print("RESULT:", "OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
