"""Tray icon plumbing (tray.py) on its real thread + hidden window; the icon is added hidden (NIS_HIDDEN),
so nothing appears in your tray. Menu choices are simulated with WM_TEST_CMD (the real menu is modal)."""
import ctypes
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows tray")


def wait_for(cond, timeout=2.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_menu_commands_run_on_the_app_thread():
    import tray
    woken, ran = [], []
    t = tray.Tray("test", hidden=True, activate=False, wake=lambda: woken.append(1))
    try:
        assert t.hwnd, "tray window created"
        t.set_menu([{"label": "1  Flat", "checked": True, "action": lambda: ran.append("flat")},
                    {"kind": "sep"},
                    {"label": "Bypass EQ", "action": lambda: ran.append("bypass")},
                    {"label": "greyed", "enabled": False, "action": lambda: ran.append("never")}])
        spec = t.menu_spec()
        assert [s[1] for s in spec] == ["Show Spectrum", None, "1  Flat", None, "Bypass EQ", "greyed", None, "Quit"]
        assert spec[2][2] & 0x8 and spec[5][2] & 0x1 and not spec[4][2] & 0x9     # checked / greyed / plain
        post = ctypes.windll.user32.PostMessageW
        post(t.hwnd, tray.WM_TEST_CMD, tray.ID_ITEMS + 2, 0)                    # "Bypass EQ"
        post(t.hwnd, tray.WM_TEST_CMD, tray.ID_ITEMS + 3, 0)                    # greyed: ignored
        post(t.hwnd, tray.WM_TEST_CMD, tray.ID_ITEMS + 0, 0)                    # "1  Flat"
        assert wait_for(lambda: len(woken) == 2), woken
        assert ran == [], "nothing runs on the tray thread"
        assert t.run_commands() == 2 and ran == ["bypass", "flat"], ran
        t.set_tip("Spectrum - preset 8")
        assert t.tip == "Spectrum - preset 8"
    finally:
        t.close()
    assert t.hwnd is None, "tray thread ended"
