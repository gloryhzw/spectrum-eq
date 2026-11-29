"""System-tray icon for the spectrum window (Windows, plain ctypes, no extra packages).

The icon lives on its own thread with a hidden message window, so it answers clicks while the app
sleeps. The app calls show(hwnd) after hiding its minimised window; a left click (or "Show" in the
right-click menu) restores that window and removes the icon, "Quit" closes the app (WM_CLOSE -> the
normal pygame QUIT path, so settings are saved).

hidden=True adds the icon with NIS_HIDDEN (the real Shell_NotifyIcon calls, nothing visible):
the tests use it so they never put an icon in your tray.
"""
import ctypes
import ctypes.wintypes as wt
import queue
import threading

import numpy as np

u32 = ctypes.windll.user32
gdi = ctypes.windll.gdi32
shell = ctypes.windll.shell32
k32 = ctypes.windll.kernel32

CLASS_NAME = "AfxSpectrumTray"
WM_TRAY = 0x8000 + 1          # WM_APP + 1: icon callback
WM_DO_SHOW = 0x8000 + 2       # app -> tray thread
WM_DO_HIDE = 0x8000 + 3
WM_DO_TIP = 0x8000 + 4        # tooltip text changed
WM_TEST_CMD = 0x8000 + 5      # tests: choose menu command wParam, as if clicked (TrackPopupMenu is modal)
ID_ITEMS = 100                # app items (presets, bypass) get ID_ITEMS + index
NIF_SHOWTIP = 0x80
WM_CLOSE, WM_DESTROY, WM_NULL, WM_COMMAND = 0x0010, 0x0002, 0x0000, 0x0111
WM_LBUTTONUP, WM_LBUTTONDBLCLK, WM_RBUTTONUP = 0x0202, 0x0203, 0x0205
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_STATE = 1, 2, 4, 8
NIS_HIDDEN = 1
SW_HIDE, SW_SHOWNOACTIVATE, SW_RESTORE = 0, 4, 9
ID_SHOW, ID_QUIT = 1, 2

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.DefWindowProcW.restype = LRESULT
u32.CreateWindowExW.restype = wt.HWND
u32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.CreatePopupMenu.restype = wt.HMENU
u32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID]
u32.CreateIconIndirect.restype = wt.HICON
gdi.CreateDIBSection.restype = wt.HBITMAP
gdi.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                 wt.HANDLE, wt.DWORD]
gdi.CreateBitmap.restype = wt.HBITMAP
k32.GetModuleHandleW.restype = wt.HMODULE
# every handle argument typed: an untyped 64-bit handle overflows ctypes' default int conversion
gdi.DeleteObject.argtypes = [wt.HGDIOBJ]
u32.DestroyIcon.argtypes = [wt.HICON]
u32.DestroyWindow.argtypes = [wt.HWND]
u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
u32.SetForegroundWindow.argtypes = [wt.HWND]
u32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
u32.SetMenuDefaultItem.argtypes = [wt.HMENU, wt.UINT, wt.UINT]
u32.DestroyMenu.argtypes = [wt.HMENU]
u32.CreateIconIndirect.argtypes = [ctypes.c_void_p]
u32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
u32.RegisterClassW.argtypes = [ctypes.c_void_p]
gdi.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, ctypes.c_void_p]
shell.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.c_void_p]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


class GUID(ctypes.Structure):
    _fields_ = [("a", wt.DWORD), ("b", wt.WORD), ("c", wt.WORD), ("d", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", wt.HICON)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


def icon_rgba(n):
    """n x n RGBA picture: dark rounded tile with four spectrum bars (the app's bar colours)."""
    img = np.zeros((n, n, 4), np.uint8)
    yy, xx = np.mgrid[0:n, 0:n] + 0.5
    r = n * 0.2                                               # rounded corners
    cx = np.clip(xx, r, n - r)
    cy = np.clip(yy, r, n - r)
    inside = (xx - cx) ** 2 + (yy - cy) ** 2 <= r * r
    img[inside] = (16, 17, 20, 255)
    cols = [(40, 150, 170), (70, 200, 120), (235, 190, 60), (70, 200, 120)]
    heights = [0.45, 0.75, 0.9, 0.55]
    pad, gap = n * 0.16, max(1.0, n * 0.06)
    bw = (n - 2 * pad - 3 * gap) / 4
    bottom = n - pad
    for i, (c, h) in enumerate(zip(cols, heights)):
        x0 = pad + i * (bw + gap)
        top = bottom - h * (n - 2 * pad)
        m = (xx >= x0) & (xx < x0 + bw) & (yy >= top) & (yy < bottom) & inside
        img[m] = (*c, 255)
    return img


def make_hicon(n):
    rgba = icon_rgba(n)
    bgra = np.ascontiguousarray(rgba[:, :, [2, 1, 0, 3]])
    bih = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), n, -n, 1, 32, 0, 0, 0, 0, 0, 0)   # top-down
    bits = ctypes.c_void_p()
    color = gdi.CreateDIBSection(None, ctypes.byref(bih), 0, ctypes.byref(bits), None, 0)
    ctypes.memmove(bits, bgra.ctypes.data, bgra.nbytes)
    mask = gdi.CreateBitmap(n, n, 1, 1, ctypes.create_string_buffer(((n + 15) // 16) * 2 * n))
    hicon = u32.CreateIconIndirect(ctypes.byref(ICONINFO(True, 0, 0, mask, color)))
    gdi.DeleteObject(color)
    gdi.DeleteObject(mask)
    return hicon


class Tray:
    def __init__(self, tip="Spectrum", hidden=False, activate=True, log=None, wake=None):
        self.tip = tip
        self.items = []                      # app menu items (set_menu): {"label", "checked", "enabled", "action"}
        self.commands = queue.SimpleQueue()  # chosen actions, run by the app thread (run_commands)
        self.wake = wake or (lambda: None)   # optional callback (tray thread!) when a command is queued;
                                             # must be thread-safe - pygame calls are not
        self.hidden = hidden                 # tests: real icon calls, NIS_HIDDEN
        self.activate = activate             # tests: restore without stealing the focus
        self.log = log or (lambda msg: None)
        self.app_hwnd = None
        self.shown = False                   # icon is in the tray (window hidden)
        self.hwnd = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._thread.start()
        self._ready.wait(3)

    # ---- called from the app thread ----
    def show(self, app_hwnd):
        """The app window was minimised: hide it from the taskbar and show the tray icon."""
        self.app_hwnd = int(app_hwnd.value if hasattr(app_hwnd, "value") else app_hwnd)
        u32.ShowWindow(wt.HWND(self.app_hwnd), SW_HIDE)
        first = not self.shown
        self.shown = True                    # before the post: the tray thread checks it
        if first and self.hwnd:
            u32.PostMessageW(self.hwnd, WM_DO_SHOW, 0, 0)

    def hide(self):
        """Window is back (restored some other way): remove the icon."""
        self.shown = False
        if self.hwnd:
            u32.PostMessageW(self.hwnd, WM_DO_HIDE, 0, 0)

    def set_menu(self, items):
        """Items shown between "Show Spectrum" and "Quit" (menu_ui format: label / checked / enabled /
        action, or {"kind": "sep"}). Swapped in whole; the tray thread only reads the list."""
        self.items = list(items)

    def set_tip(self, text):
        text = text[:127]
        if text != self.tip:
            self.tip = text
            if self.hwnd and self.shown:
                u32.PostMessageW(self.hwnd, WM_DO_TIP, 0, 0)

    def pending(self):
        return not self.commands.empty()

    def run_commands(self):
        """App thread: run the actions chosen in the tray menu. Returns how many ran."""
        n = 0
        while True:
            try:
                action = self.commands.get_nowait()
            except queue.Empty:
                return n
            action()
            n += 1

    def menu_spec(self):
        """[(id, label, flags)] of the whole tray menu; flags 0x800 = separator, 0x8 = checked, 0x1 = grey."""
        spec = [(ID_SHOW, "Show Spectrum", 0)]
        items = self.items
        if items:
            spec.append((0, None, 0x800))
            for i, it in enumerate(items):
                if it.get("kind") == "sep":
                    spec.append((0, None, 0x800))
                    continue
                flags = (0x8 if it.get("checked") else 0) | (0 if it.get("enabled", True) else 0x1)
                spec.append((ID_ITEMS + i, it["label"], flags))
        spec += [(0, None, 0x800), (ID_QUIT, "Quit", 0)]
        return spec

    def close(self):
        if self.hwnd:
            u32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self._thread.join(2)

    # ---- tray thread ----
    def _nid(self):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        return nid

    def _add(self):
        nid = self._nid()
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_STATE
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self.hicon
        nid.szTip = self.tip[:127]
        nid.dwState = NIS_HIDDEN if self.hidden else 0
        nid.dwStateMask = NIS_HIDDEN
        shell.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))          # never two icons
        ok = shell.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        self.log(f"tray icon {'added' if ok else 'add FAILED'}{' (hidden, test)' if self.hidden else ''}")

    def _remove(self):
        shell.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))

    def _restore(self):
        self._remove()
        self.shown = False
        if self.app_hwnd:
            h = wt.HWND(self.app_hwnd)
            if self.activate:
                u32.ShowWindow(h, SW_RESTORE)                  # back to normal (or maximised, if it was)
                u32.SetForegroundWindow(h)
            else:
                u32.ShowWindow(h, SW_SHOWNOACTIVATE)

    def _menu(self):
        m = u32.CreatePopupMenu()
        for cid, label, flags in self.menu_spec():
            u32.AppendMenuW(m, flags, cid, label)
        u32.SetMenuDefaultItem(m, ID_SHOW, False)
        pt = wt.POINT()
        u32.GetCursorPos(ctypes.byref(pt))
        u32.SetForegroundWindow(self.hwnd)                     # so the menu closes when you click elsewhere
        cmd = u32.TrackPopupMenu(m, 0x0100 | 0x0002, pt.x, pt.y, 0, self.hwnd, None)   # RETURNCMD|RIGHTBUTTON
        u32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        u32.DestroyMenu(m)
        self._choose(cmd)

    def _choose(self, cmd):
        items = self.items
        if ID_ITEMS <= cmd < ID_ITEMS + len(items):
            it = items[cmd - ID_ITEMS]
            if it.get("enabled", True) and it.get("action"):
                self.commands.put(it["action"])               # runs on the app thread, not here
                self.wake()
            return
        if cmd == ID_SHOW:
            self._restore()
        elif cmd == ID_QUIT:
            self._remove()
            self.shown = False
            if self.app_hwnd:
                u32.PostMessageW(wt.HWND(self.app_hwnd), WM_CLOSE, 0, 0)    # -> pygame QUIT, settings saved

    def _wndproc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_TRAY:
                ev = lp & 0xFFFF
                if ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._restore()
                elif ev == WM_RBUTTONUP:
                    self._menu()
                return 0
            if msg == WM_DO_SHOW:
                if self.shown:
                    self._add()
                return 0
            if msg == WM_DO_HIDE:
                self._remove()
                return 0
            if msg == WM_DO_TIP:
                nid = self._nid()
                nid.uFlags = NIF_TIP
                nid.szTip = self.tip[:127]
                shell.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
                return 0
            if msg == WM_TEST_CMD:
                self._choose(wp)
                return 0
            if msg == self._taskbar_created and self.shown:       # Explorer restarted: icons are gone
                self._add()
                return 0
            if msg == WM_CLOSE:
                self._remove()
                u32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                u32.PostQuitMessage(0)
                return 0
        except Exception as e:                                    # never let a callback kill the thread
            self.log(f"tray: {e!r}")
        return u32.DefWindowProcW(hwnd, msg, wp, lp)

    def _run(self):
        try:
            self._taskbar_created = u32.RegisterWindowMessageW("TaskbarCreated")
            self._proc = WNDPROC(self._wndproc)                    # keep a reference
            hinst = k32.GetModuleHandleW(None)
            wc = WNDCLASSW(0, self._proc, 0, 0, hinst, None, None, None, None, CLASS_NAME)
            u32.RegisterClassW(ctypes.byref(wc))                  # fails harmlessly if already registered
            self.hwnd = u32.CreateWindowExW(0, CLASS_NAME, "Spectrum tray", 0, 0, 0, 0, 0,
                                            None, None, hinst, None)
            self.hicon = make_hicon(max(16, u32.GetSystemMetrics(49)))     # SM_CXSMICON (DPI-aware size)
        finally:
            self._ready.set()
        msg = wt.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        u32.DestroyIcon(self.hicon)
        u32.UnregisterClassW(CLASS_NAME, k32.GetModuleHandleW(None))   # a later Tray gets its own window proc
        self.hwnd = None
