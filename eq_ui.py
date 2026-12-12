"""Interactive EQ layer drawn over the spectrum (used by spectrum.py).

Mouse: drag a numbered dot = frequency + gain, drag HP / LP squares = cutoff, wheel = Q (or slope),
       double-click empty space = new band, double-click a dot = cycle type, right-click = delete / off.
Keys:  E show/hide  B bypass  T type  Del delete  arrows nudge  , . Q  A auto preamp  [ ] preamp
       1-9 load preset  Ctrl+1-9 save preset  F2 rename preset  Tab next handle
       L  selected band: both speakers -> L only -> R only (a per-speaker preset; parametric layout only)
"""
import copy
import math
import subprocess
import threading
import time

import numpy as np
import pygame

import eq_core as E

EQ_TOP = 24.0                                # EQ curve scale: +-24 dB over the plot height
AMBER, AMBER_DIM, RED, GREEN = (245, 185, 70), (150, 115, 50), (235, 90, 70), (120, 200, 140)
SPK_COL = {"L": (95, 170, 250), "R": (240, 125, 110)}     # per-speaker curves / bands (L blue, R red)
SPK_NAME = {None: "both speakers", "L": "L speaker only", "R": "R speaker only"}
TYPE_NAME = {"peak": "Peak", "lowshelf": "Low shelf", "highshelf": "High shelf"}


class EqEditor:
    def __init__(self, fs, scale):
        self.fs, self.scale = fs, scale
        self.eq = E.load()
        self.engine = E.engine_state()                     # installed / outdated / endpoints
        self.installed = self.engine["installed"]
        self.job = None            # running / finished engine install-uninstall
        self.engine_changed = False   # tells spectrum.py to reopen its capture (audio service restarted)
        self.confirm_t = 0.0       # "Uninstall? click again" window
        self.presets = E.load_presets()
        self.presets_ver = 0       # bumped on save / reload: the current-preset match is cached by it
        self.presets_mtime = self._presets_mtime()
        self.clip = {"lock": None, "hist": [], "recent": 0, "peak": None, "src": 0, "t": 0.0, "mtime": None,
                     "stats": None, "start": time.time()}
        self.loaded_slot = None    # last preset loaded / saved here: shown as '(edited)' once changed
        self.sel = None            # 'hp' | 'lp' | band index
        self.hover = None
        self.drag = None           # (id, start_mouse, start_values)
        self.dirty = False
        self.last_write = 0.0      # perf_counter of last write
        self.write_epoch = 0.0     # wall clock of last write (compared with the plug-in log)
        self.own_mtime = self._mtime()
        self.last_check = 0.0
        self.last_click = (None, 0.0)
        self.geom = None           # (L, T, pw, ph) from the last draw
        self.eq.setdefault("layout", 0); self.eq.setdefault("match", False)
        self.msg, self.msg_t = "", 0.0
        self.buttons = []          # [(rect, action)] from the last draw: Bands / Reset buttons
        self.menu = None           # menu_ui.Menu shared with spectrum.py (set by it)
        self.undo_eq, self.undo_t = None, 0.0
        self._memo = {}            # name -> (key, value): EQ maths only re-run when the EQ / size changes
        self.rename = None         # {"slot", "text", "comp", "all"} while the rename box is open (F2)
        self.rename_rects = {}     # box / save / cancel from the last draw
        self.rename_ime_rect = None

    # ------------------------------------------------------------ geometry
    def fx(self, f):
        L, T, pw, ph = self.geom
        return L + pw * math.log10(f / E.F_MIN) / math.log10(E.F_MAX / E.F_MIN)

    def fy(self, g):
        L, T, pw, ph = self.geom
        return T + ph * (EQ_TOP - g) / (2 * EQ_TOP)

    def x2f(self, x):
        L, T, pw, ph = self.geom
        return float(np.clip(E.F_MIN * (E.F_MAX / E.F_MIN) ** ((x - L) / pw), E.F_MIN, E.F_MAX))

    def y2g(self, y):
        L, T, pw, ph = self.geom
        return float(np.clip(EQ_TOP - (y - T) / ph * 2 * EQ_TOP, -E.G_MAX, E.G_MAX))

    def handles(self):
        out = []
        for k in ("hp", "lp"):
            out.append((k, self.fx(self.eq[k]["f"]), self.fy(0)))
        for i, b in enumerate(self.eq["bands"]):
            out.append((i, self.fx(b["f"]), self.fy(b["g"])))
        return out

    def hit(self, pos):
        if not self.geom:
            return None
        r = 13 * self.scale
        best, bd = None, r
        for hid, x, y in reversed(self.handles()):     # bands drawn last = on top
            d = math.hypot(pos[0] - x, pos[1] - y)
            if d <= bd:
                best, bd = hid, d
        return best

    def in_plot(self, pos):
        if not self.geom:
            return False
        L, T, pw, ph = self.geom
        return L <= pos[0] <= L + pw and T <= pos[1] <= T + ph

    # ------------------------------------------------------------ editing
    def changed(self, note=None, keep_undo=False):
        """Mark the EQ for writing. A real edit ends the 0 = undo window (reset / layout switch only)."""
        self.dirty = True
        if not keep_undo:
            self.undo_eq = None
        if note:
            self.note(note)

    def note(self, text):
        self.msg, self.msg_t = text, time.perf_counter()

    def obj(self, hid):
        return self.eq[hid] if hid in ("hp", "lp") else self.eq["bands"][hid]

    def memo(self, name, key, fn):
        hit = self._memo.get(name)
        if hit is not None and hit[0] == key:
            return hit[1]
        val = fn()
        self._memo[name] = (key, val)
        return val

    def device_name(self):
        """The playback device the engine is attached to (from the registry), for messages."""
        eps = self.engine.get("endpoints") or []
        return eps[0] if eps else "the output device"

    def ui_key(self):
        """Everything that changes how the EQ part of the window looks (incl. timed messages / buttons)."""
        t = time.perf_counter()
        return (repr(self.eq), self.sel, self.hover, self.drag is not None, self.installed, repr(self.engine),
                self.job_running(), int(t * 2) if self.job_running() else 0, self.undo_open(),
                t - self.confirm_t < 4.0, self.msg if t - self.msg_t < 2.0 else "", self.msg if t - self.msg_t < 6.0 else "",
                self.status()[0], self.fs, repr(self.rename))

    def eq_key(self):
        return repr(self.eq), self.fs

    def fixed(self):
        return self.eq.get("layout", 0) != 0

    def delete(self, hid):
        if isinstance(hid, int) and self.fixed():
            self.eq["bands"][hid]["g"] = 0.0          # fixed layout: bands can't be removed, only zeroed
            self.changed(f"band {hid + 1} -> 0 dB")
            return
        if hid in ("hp", "lp"):
            self.eq[hid]["on"] = False
            self.changed(f"{hid.upper()} off")
        else:
            self.eq["bands"].pop(hid)
            self.sel = None
            self.changed("band deleted")

    def cycle_type(self, hid):
        if isinstance(hid, int) and self.fixed():
            self.delete(hid)                          # double-click in a fixed layout = back to 0 dB
            return
        if isinstance(hid, int):
            b = self.eq["bands"][hid]
            b["type"] = E.BAND_TYPES[(E.BAND_TYPES.index(b["type"]) + 1) % len(E.BAND_TYPES)]
            if b["type"] != "peak":
                b["q"] = min(b["q"], 2.0)
            self.changed(TYPE_NAME[b["type"]])
        else:
            self.eq[hid]["on"] = not self.eq[hid]["on"]
            self.changed(f"{hid.upper()} {'on' if self.eq[hid]['on'] else 'off'}")

    def cycle_speaker(self, hid):
        """Selected band: both speakers -> L only -> R only -> both. Parametric layout only."""
        if not isinstance(hid, int) or hid >= len(self.eq["bands"]):
            self.note("select a band first (click a dot), then L = which speaker")
            return
        if self.fixed():
            self.note("per-speaker bands need the parametric layout (N)")
            return
        b = self.eq["bands"][hid]
        nxt = {None: "L", "L": "R", "R": None}[b.get("ch")]
        if nxt:
            b["ch"] = nxt
        else:
            b.pop("ch", None)
        self.changed(f"band {hid + 1}: {SPK_NAME[nxt]}")

    def set_speaker(self, hid, ch):
        if isinstance(hid, int) and hid < len(self.eq["bands"]) and not self.fixed():
            b = self.eq["bands"][hid]
            if ch:
                b["ch"] = ch
            else:
                b.pop("ch", None)
            self.changed(f"band {hid + 1}: {SPK_NAME[ch]}")

    def wheel(self, hid, steps):
        if hid in ("hp", "lp"):
            p = self.eq[hid]
            i = E.SLOPES.index(p["slope"]) if p["slope"] in E.SLOPES else 1
            p["slope"] = E.SLOPES[int(np.clip(i + steps, 0, len(E.SLOPES) - 1))]
            p["on"] = True
            self.changed(f"{hid.upper()} {p['slope']} dB/oct")
        else:
            b = self.eq["bands"][hid]
            b["q"] = float(np.clip(b["q"] * 1.15 ** steps, E.Q_MIN, E.Q_MAX))
            self.changed()

    def load_preset(self, slot):
        p = self.presets.get(str(slot))
        if not p:
            self.note(f"preset {slot} is empty (Ctrl+{slot} saves the current EQ there)")
            return
        self.eq = copy.deepcopy(p["eq"])
        self.eq.setdefault("layout", 0); self.eq.setdefault("match", False)
        self.sel = None
        self.loaded_slot = str(slot)
        self.changed(f"preset {slot}: {p['name']}")

    @staticmethod
    def _norm(eq):
        """What a preset is about, as the file stores it (rounded like eq.txt, so an EQ read back from the
        file after a restart still matches); bypass is a switch, not part of the sound settings."""
        d = E.parse(E.to_text({**eq, "bypass": False, "match": False}))
        return repr({k: v for k, v in sorted(d.items()) if k not in ("bypass", "match")})

    def current_preset(self):
        """(slot, name, edited) of the preset in use, or None. A preset is in use when the EQ equals it;
        the last one loaded, changed since, is 'edited'. Cached: only re-checked when the EQ changes."""
        def find():
            mine = self._norm(self.eq)
            same = [k for k, p in self.presets.items() if self._norm(p["eq"]) == mine]
            if same:
                k = self.loaded_slot if self.loaded_slot in same else sorted(same, key=int)[0]
                return k, self.presets[k]["name"], False
            if self.loaded_slot in self.presets:
                return self.loaded_slot, self.presets[self.loaded_slot]["name"], True
            return None
        return self.memo("preset", (repr(self.eq), self.loaded_slot, self.presets_ver), find)

    def preset_label(self):
        cur = self.current_preset()
        if not cur:
            return ""
        k, name, edited = cur
        named = name and name != f"Preset {k}"            # unnamed slots: just the number
        return f"preset {k}" + (f" {name}" if named else "") + (" (edited)" if edited else "")

    UNDO_S = 6.0

    def undo_open(self):
        return self.undo_eq is not None and time.perf_counter() - self.undo_t < self.UNDO_S

    def reset(self):
        """Flat EQ. Pressing again (0 or the button) within 6 s undoes it."""
        if self.undo_open():
            self.eq, self.undo_eq = self.undo_eq, None
            self.sel = None
            self.changed("reset undone", keep_undo=True)
            return
        target = E.flat(self.eq.get("layout", 0))
        if self.eq == target:
            self.note("already flat")
            return
        self.undo_eq, self.undo_t = copy.deepcopy(self.eq), time.perf_counter()
        self.eq = target
        self.sel = None
        self.changed("EQ reset to flat · 0 again = undo", keep_undo=True)

    MENU = [(0, "Parametric", "place your own bands - double-click to add"),
            (3, "3 bands", "bass shelf · mid · treble shelf"),
            (5, "5 bands", "2 octaves apart"),
            (10, "10 bands", "1 octave apart"),
            (15, "15 bands", "2/3 octave apart"),
            (31, "31 bands", "1/3 octave - classic graphic EQ")]

    def band_items(self):
        cur = self.eq.get("layout", 0)
        return [{"label": title, "hint": desc, "checked": n == cur, "action": (lambda n=n: self.choose_layout(n))}
                for n, title, desc in self.MENU]

    def open_menu(self, at=None):
        """Band-count picker (the shared menu), under the Bands button unless a position is given."""
        if self.menu is None:
            return
        anchor = at or next((r for r, a in self.buttons if a == "layout"), None) or (40, 40)
        self.menu.open(anchor, self.band_items(), tag="bands")

    def choose_layout(self, n):
        """Switch to band layout n (0 = parametric). The new bands are fitted to the current curve.
        0 undoes for 6 s; trying several layouts in a row always converts from where you started."""
        if n == self.eq.get("layout", 0):
            return
        if n and E.is_split(self.eq):
            self.note("this EQ has per-speaker (L/R) bands: graphic layouts are one curve for both - keep parametric")
            return
        if not self.undo_open():
            self.undo_eq = copy.deepcopy(self.eq)
        self.undo_t = time.perf_counter()
        origin = self.undo_eq
        eq = copy.deepcopy(origin) if n == origin.get("layout", 0) else E.with_layout(origin, n, self.fs)
        if n == 0 and len(eq["bands"]) > E.MAX_FREE_BANDS:   # e.g. from 31-band: keep the bands in use
            eq["bands"] = [b for b in eq["bands"] if abs(b["g"]) >= 0.05][:E.MAX_FREE_BANDS]
        self.eq = eq
        self.sel = None
        if n:
            sp = E.LAYOUTS[n]
            self.changed(f"{n}-band EQ, {E.fmt_hz(sp[0][1])} - {E.fmt_hz(sp[-1][1])} · 0 = undo", keep_undo=True)
        else:
            self.changed("Parametric: double-click to add bands (up to %d) · 0 = undo" % E.MAX_FREE_BANDS, keep_undo=True)

    def layout_label(self):
        n = self.eq.get("layout", 0)
        return f"Bands: {n}" if n else "Bands: parametric"


    # ------------------------------------------------------------ engine (the plug-in)
    def job_running(self):
        return bool(self.job and self.job.get("running"))

    def engine_button(self):
        """(label, colour style) for the engine button. style: 'hot' amber, 'warn' red, 'busy', 'ok'."""
        if self.job_running():
            dots = "." * (1 + int(time.perf_counter() * 2) % 3)
            what = {"install": "Installing", "uninstall": "Uninstalling"}[self.job["action"]]
            return f"{what}{dots} approve the UAC prompt", "busy"
        if not self.installed:
            return "Install EQ engine", "hot"
        if time.perf_counter() - self.confirm_t < 4.0:
            return "Uninstall? click again", "warn"
        v = E.engine_versions()
        if self.engine["outdated"]:
            return "Update engine" + (f" to v{v['build']}" if v["build"] else ""), "hot"
        return f"Engine v{v['apo']}" if v["apo"] else "Engine on", "ok"

    def version_line(self):
        """'Engine v1.5 · built 12-12 16:46 · foobar v1.1' for the menu."""
        v = E.engine_versions()
        parts = [f"Engine v{v['apo']}" if v["apo"] else "Engine (version not embedded - update it)"]
        if v["apo_time"]:
            parts.append("built " + time.strftime("%m-%d %H:%M", time.localtime(v["apo_time"])))
        if self.engine["outdated"] and v["build"]:
            parts.append(f"v{v['build']} ready")
        if v["foobar"] is not None:
            parts.append(f"foobar v{v['foobar']}" if v["foobar"] else "foobar component")
        return "  ·  ".join(parts)

    def engine_click(self):
        if self.job_running():
            return
        if not self.installed:
            self.run_engine("install")
        elif time.perf_counter() - self.confirm_t < 4.0:
            self.confirm_t = 0.0
            self.run_engine("uninstall")
        elif self.engine["outdated"]:
            self.run_engine("install")                # install.ps1 over an existing install = update
        else:
            self.confirm_t = time.perf_counter()
            self.note("click again within 4 s to uninstall the EQ engine (sound goes back to unprocessed)")

    def run_engine(self, action):
        """Run apo/try_apo.ps1 (install/update, with automatic rollback) or apo/uninstall.ps1 in a thread.
        Both elevate with one UAC prompt and restart the Windows audio service (~2 s of silence)."""
        script = E.APO_DIR / ("try_apo.ps1" if action == "install" else "uninstall.ps1")
        self.job = {"running": True, "action": action}
        self.note(f"{action}: approve the Windows UAC prompt · audio restarts for ~2 s")

        def work():
            try:
                r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                                   capture_output=True, timeout=300, creationflags=0x08000000)   # CREATE_NO_WINDOW
                out = (r.stdout + r.stderr).decode("utf-8", "replace")
                code = r.returncode
            except Exception as e:                    # timeout, powershell missing ...
                out, code = str(e), -1
            if "CANCELLED" in out:
                ok, msg = False, f"{action} cancelled (UAC prompt declined)"
            elif action == "install":
                ok = "RESULT: WORKING" in out
                msg = "EQ engine installed" if ok else (
                    f"install failed - {self.device_name()} stopped working, so it was rolled back automatically (see apo/try.log)"
                    if "FAILED (restored)" in out else f"install failed (exit {code}, see apo/try.log)")
            else:
                ok = code == 0 and "OK" in out
                msg = "EQ engine uninstalled - sound is unprocessed" if ok else f"uninstall failed (exit {code}, see apo/uninstall.log)"
            self.job = {"running": False, "action": action, "ok": ok, "msg": msg, "log": out[-2000:]}
            self.engine_changed = ok or "FAILED (restored)" in out   # the audio service was restarted
            self.last_check = 0.0                                     # refresh engine state on the next tick
            self.note(msg)

        threading.Thread(target=work, daemon=True).start()

    def toggle_bypass(self):
        self.eq["bypass"] = not self.eq["bypass"]
        self.changed("EQ bypassed" if self.eq["bypass"] else "EQ on")

    def tray_items(self):
        """Tray menu (window minimised to the tray): the presets and bypass, nothing that needs the window."""
        if not self.installed:
            return [{"label": "EQ engine not installed (open Spectrum)", "enabled": False}]
        ok = not self.job_running()
        cur = self.current_preset()
        items = [{"label": f"{k}  {p['name']}" + ("  (edited)" if cur and cur[0] == k and cur[2] else ""),
                  "checked": bool(cur and cur[0] == k), "enabled": ok,
                  "action": (lambda k=k: self.load_preset(int(k)))}
                 for k, p in sorted(self.presets.items(), key=lambda kv: int(kv[0]))]
        items += [{"kind": "sep"},
                  {"label": "Bypass EQ", "checked": self.eq["bypass"], "enabled": ok, "action": self.toggle_bypass}]
        return items

    def tray_tip(self):
        """One-line state for the tray icon's tooltip."""
        if not self.installed:
            return "Spectrum - EQ engine not installed"
        clip = self.clip_label()
        state = "EQ BYPASS" if self.eq["bypass"] else (self.preset_label() or E.describe(self.eq))
        return f"Spectrum - {state}" + (f"\n{clip}" if clip else "")

    def menu_items(self, eq_vis, toggle_vis):
        """EQ part of the main menu."""
        ok = self.installed and not self.job_running()
        elabel, _ = self.engine_button()
        items = [{"kind": "head", "label": "EQ"}]
        eng = []                       # engine items: first when it's missing, otherwise last (away from daily use)
        if self.job_running():
            eng.append({"label": elabel, "enabled": False})
        elif not self.installed:
            eng.append({"label": "Install EQ engine", "hint": "UAC prompt", "action": lambda: self.run_engine("install")})
        else:
            if self.engine["outdated"]:
                eng.append({"label": "Update EQ engine", "hint": "UAC prompt", "action": lambda: self.run_engine("install")})
            eng.append({"label": "Uninstall EQ engine", "hint": "UAC prompt", "action": lambda: self.run_engine("uninstall")})
            eng.append({"label": self.version_line(), "enabled": False})
        if not ok:
            items += eng
        presets = self.presets

        cur = self.current_preset()

        def load_items():
            return [{"label": (f"{k}  {presets[str(k)]['name']}" + ("  (edited)" if cur and cur[0] == str(k) and cur[2] else ""))
                     if str(k) in presets else f"{k}  (empty)", "hint": str(k),
                     "checked": bool(cur and cur[0] == str(k)),
                     "enabled": str(k) in presets, "action": (lambda k=k: self.load_preset(k))} for k in range(1, 10)]

        def rename_items():
            return [{"label": f"{k}  {presets[str(k)]['name']}", "checked": bool(cur and cur[0] == str(k)),
                     "action": (lambda k=k: self.start_rename(k))} for k in range(1, 10) if str(k) in presets]

        def save_items():
            return [{"label": f"{k}  " + (f"replace '{presets[str(k)]['name']}'" if str(k) in presets else "(empty)"),
                     "hint": f"Ctrl+{k}", "action": (lambda k=k: self.save_preset(k))} for k in range(1, 10)]

        bypass = self.toggle_bypass

        def match():
            self.eq["match"] = not self.eq.get("match", False)
            self.changed("bypass keeps the EQ's loudness" if self.eq["match"] else "pure bypass: raw sound and level")

        def auto():
            self.eq["auto"] = not self.eq["auto"]
            if not self.eq["auto"]:
                self.eq["preamp"] = E.effective_preamp({**self.eq, "auto": True}, self.fs)
            self.changed("auto preamp " + ("on" if self.eq["auto"] else "off"))

        sel_band = isinstance(self.sel, int) and self.sel < len(self.eq["bands"]) and not self.fixed()

        def speaker_items():
            cur_ch = self.eq["bands"][self.sel].get("ch") if sel_band else None
            return [{"label": SPK_NAME[c].capitalize(), "checked": sel_band and cur_ch == c,
                     "action": (lambda c=c: self.set_speaker(self.sel, c))} for c in (None, "L", "R")]

        items += [
            {"label": "Bypass EQ", "hint": "B", "checked": self.eq["bypass"], "enabled": ok, "action": bypass},
            {"label": "Level-matched bypass (off = pure bypass)", "checked": self.eq.get("match", False), "enabled": ok,
             "action": match},
            {"label": "Undo" if self.undo_open() else "Reset to flat", "hint": "0", "enabled": ok, "action": self.reset},
            {"label": "Bands", "sub": self.band_items, "enabled": ok},
            {"label": f"Selected band {self.sel + 1}: speaker" if sel_band else "Selected band: speaker (click a dot first)",
             "hint": "L", "sub": speaker_items, "enabled": ok and sel_band},
            {"label": "Load preset", "sub": load_items, "enabled": ok},
            {"label": "Save EQ as preset", "sub": save_items, "enabled": ok},
            {"label": "Rename preset", "hint": "F2", "sub": rename_items, "enabled": ok},
            {"label": "Auto preamp (no clipping)", "hint": "A", "checked": self.eq["auto"], "enabled": ok, "action": auto},
            {"label": "Show EQ curve", "hint": "E", "checked": eq_vis, "action": toggle_vis},
        ]
        if ok:
            items += [{"kind": "sep"}] + eng
        return items

    def locked_note(self):
        self.note("install the EQ engine first (button at the top)" if not self.job_running()
                  else "wait for the engine install to finish")

    def buttons_width(self, font):
        return (font.size("Bands: parametric     ")[0] + font.size("Undo (0)")[0]
                + font.size("Uninstall? click again")[0] + 66 * self.scale)

    def draw_buttons(self, screen, x, y, h, font):
        """[Bands: n (N)] [Reset (0)] at (x, y), height h. Returns the total width."""
        s = self.scale
        undo = self.undo_open()
        self.buttons = []
        x0 = x
        elabel, estyle = self.engine_button()
        row = [("engine", elabel, estyle)]
        if self.installed and not self.job_running():          # EQ controls only exist with the engine
            # the spaces after the layout label leave room for the drawn dropdown arrow
            row += [("layout", self.layout_label() + "     ", "hot" if (self.menu and self.menu.tag == "bands") else "ok"),
                    ("reset", "Undo (0)" if undo else "Reset (0)", "hot" if undo else "ok")]
        for action, label, style in row:
            hot = style in ("hot", "warn")
            t = font.render(label, True, (20, 20, 20) if hot else ((160, 160, 165) if style == "busy" else (230, 230, 232)))
            rect = pygame.Rect(int(x), int(y), int(t.get_width() + 16 * s), int(h))
            hov = rect.collidepoint(pygame.mouse.get_pos()) and style != "busy"
            fill = (RED if style == "warn" else AMBER) if hot else ((70, 72, 80) if hov else (44, 46, 52))
            pygame.draw.rect(screen, fill, rect, border_radius=int(4 * s))
            pygame.draw.rect(screen, AMBER if (hov or hot) else (90, 92, 100), rect, 1, border_radius=int(4 * s))
            screen.blit(t, (rect.x + 8 * s, rect.centery - t.get_height() / 2))
            if action == "layout":                       # dropdown arrow, drawn (the font has no ▾ glyph)
                ax, ay, a = rect.right - 14 * s, rect.centery, 4 * s
                pygame.draw.polygon(screen, (20, 20, 20) if hot else (200, 200, 205),
                                    [(ax - a, ay - a / 2), (ax + a, ay - a / 2), (ax, ay + a / 2 + 1)])
            self.buttons.append((rect, action))
            x = rect.right + 6 * s
        return x - x0

    @staticmethod
    def _presets_mtime():
        try:
            return E.PRESET_FILE.stat().st_mtime
        except OSError:
            return None

    def save_preset(self, slot):
        try:
            self.presets = E.save_preset(slot, self.eq)
            self.presets_mtime = self._presets_mtime()
            self.presets_ver += 1
            self.loaded_slot = str(slot)
            self.note(f"saved as preset {slot}")
        except OSError as e:
            self.note(f"couldn't save preset: {e}")

    # ------------------------------------------------------------ rename a preset (small modal text box)
    def start_rename(self, slot=None):
        """Open the rename box for a slot (default: the preset in use). Typing works with an IME (Chinese)."""
        if slot is None:
            cur = self.current_preset()
            slot = cur[0] if cur else None
        k = str(slot) if slot is not None else None
        if k not in self.presets:
            self.note("no preset in use - Menu > Rename preset to pick one")
            return
        name = self.presets[k]["name"]
        # the default 'Preset N' starts empty; a real name starts selected (typing replaces it)
        self.rename = {"slot": k, "text": "" if name == f"Preset {k}" else name, "comp": "",
                       "all": name != f"Preset {k}"}
        self.rename_rects = {}
        self.rename_ime_rect = None
        pygame.key.start_text_input()

    def end_rename(self, save):
        r, self.rename = self.rename, None
        pygame.key.stop_text_input()                    # back to plain keys (shortcuts, not IME text)
        if not r or not save:
            return
        try:
            self.presets = E.rename_preset(r["slot"], r["text"])
            self.presets_mtime = self._presets_mtime()
            self.presets_ver += 1
            self.note(f"preset {r['slot']} renamed: {self.presets[r['slot']]['name']}")
        except (OSError, KeyError) as e:
            self.note(f"couldn't rename preset: {e}")

    def handle_rename(self, ev):
        """While the box is open it takes every key, text and mouse event. Returns True if used."""
        r = self.rename
        if r is None:
            return False
        if ev.type == pygame.TEXTINPUT:
            r["text"] = ("" if r["all"] else r["text"]) + ev.text
            r["text"] = r["text"][:E.PRESET_NAME_MAX]
            r["comp"], r["all"] = "", False
            return True
        if ev.type == pygame.TEXTEDITING:                 # IME composition (not typed in yet)
            r["comp"] = ev.text
            return True
        if ev.type == pygame.KEYDOWN:
            if r["comp"]:                                 # the IME owns Enter / Esc / Backspace while composing
                return True
            k, ctrl = ev.key, ev.mod & pygame.KMOD_CTRL
            if k in (pygame.K_RETURN, pygame.K_KP_ENTER):
                self.end_rename(True)
            elif k == pygame.K_ESCAPE:
                self.end_rename(False)
            elif k == pygame.K_BACKSPACE:
                r["text"] = "" if (r["all"] or ctrl) else r["text"][:-1]
                r["all"] = False
            elif k == pygame.K_DELETE and r["all"]:
                r["text"], r["all"] = "", False
            elif k == pygame.K_a and ctrl:
                r["all"] = bool(r["text"])
            elif k in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_END, pygame.K_HOME):
                r["all"] = False
            return True
        if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
            rects = self.rename_rects
            if rects.get("save") and rects["save"].collidepoint(ev.pos):
                self.end_rename(True)
            elif rects.get("cancel") and rects["cancel"].collidepoint(ev.pos):
                self.end_rename(False)
            elif rects.get("box") and not rects["box"].collidepoint(ev.pos):
                self.end_rename(False)                    # click outside = cancel
            return True
        return ev.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP, pygame.MOUSEMOTION, pygame.MOUSEWHEEL,
                           pygame.KEYUP)

    def draw_rename(self, screen, font, big):
        r = self.rename
        if r is None:
            return
        s = self.scale
        W, H = screen.get_size()
        shade = pygame.Surface((W, H), pygame.SRCALPHA)
        shade.fill((0, 0, 0, 110))
        screen.blit(shade, (0, 0))
        bw = int(min(W - 20 * s, 460 * s))
        lh = font.get_height()
        bh = int(big.get_height() + lh * 3 + 70 * s)
        box = pygame.Rect((W - bw) // 2, (H - bh) // 2, bw, bh)
        pygame.draw.rect(screen, (28, 30, 36), box, border_radius=int(6 * s))
        pygame.draw.rect(screen, AMBER, box, 1, border_radius=int(6 * s))
        x, y = box.x + 14 * s, box.y + 12 * s
        screen.blit(big.render(f"Rename preset {r['slot']}", True, AMBER), (x, y))
        y += big.get_height() + 10 * s
        field = pygame.Rect(int(x), int(y), int(bw - 28 * s), int(lh + 12 * s))
        pygame.draw.rect(screen, (16, 17, 20), field, border_radius=int(3 * s))
        pygame.draw.rect(screen, (120, 122, 130), field, 1, border_radius=int(3 * s))
        tx, ty = field.x + 6 * s, field.centery - lh / 2
        if r["all"] and r["text"]:                        # selected: typing replaces it
            t = font.render(r["text"], True, (20, 20, 20))
            pygame.draw.rect(screen, AMBER, (tx - 1, ty, t.get_width() + 2, lh))
        else:
            t = font.render(r["text"], True, (235, 235, 238))
        screen.blit(t, (tx, ty), area=pygame.Rect(0, 0, field.w - 12 * s, lh + 4))
        cx = tx + t.get_width()
        if r["comp"]:                                     # IME text being composed, underlined
            c = font.render(r["comp"], True, (200, 200, 205))
            screen.blit(c, (cx + 1, ty))
            pygame.draw.line(screen, (200, 200, 205), (cx + 1, ty + lh - 1), (cx + c.get_width(), ty + lh - 1))
            cx += c.get_width() + 1
        if not r["all"]:
            pygame.draw.line(screen, AMBER, (cx + 1, ty + 1), (cx + 1, ty + lh - 2), max(1, int(1.5 * s)))
        ime = (field.x, field.bottom, field.w, 4)
        if ime != self.rename_ime_rect:                   # IME candidate list just under the field
            self.rename_ime_rect = ime
            pygame.key.set_text_input_rect(pygame.Rect(ime))
        y = field.bottom + 8 * s
        hint = font.render("Enter = save · Esc = cancel · empty = default name", True, (150, 152, 160))
        screen.blit(hint, (x, y))
        y += lh + 10 * s
        rects = {"box": box}
        bx = box.right - 14 * s
        for action, label in (("cancel", "Cancel"), ("save", "Save")):
            t = font.render(label, True, (20, 20, 20) if action == "save" else (230, 230, 232))
            br = pygame.Rect(0, int(y), int(t.get_width() + 24 * s), int(lh + 8 * s))
            br.right = int(bx)
            hov = br.collidepoint(pygame.mouse.get_pos())
            pygame.draw.rect(screen, AMBER if action == "save" else ((70, 72, 80) if hov else (44, 46, 52)), br,
                             border_radius=int(4 * s))
            pygame.draw.rect(screen, AMBER if hov else (90, 92, 100), br, 1, border_radius=int(4 * s))
            screen.blit(t, (br.centerx - t.get_width() / 2, br.centery - t.get_height() / 2))
            rects[action] = br
            bx = br.x - 8 * s
        self.rename_rects = rects

    # ------------------------------------------------------------ events
    def handle(self, ev, visible):
        """Returns True if the event was used."""
        if ev.type == pygame.KEYDOWN:
            return self.key(ev, visible)
        if ev.type == pygame.MOUSEBUTTONDOWN and ev.button in (1, 3):   # buttons work with the curve shown or hidden
            for rect, action in self.buttons:
                if rect.collidepoint(ev.pos):
                    if action == "engine":
                        if ev.button == 1:
                            self.engine_click()
                    elif action == "reset":
                        self.reset()
                    else:
                        self.open_menu()
                    return True
        if not visible or not self.geom:
            return False
        if not self.installed or self.job_running():           # no engine = nothing to edit
            self.hover, self.drag = None, None
            if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1 and self.in_plot(ev.pos):
                self.locked_note()
                return True
            return False
        now = time.perf_counter()
        if ev.type == pygame.MOUSEMOTION:
            if self.drag:
                self.drag_to(ev.pos, pygame.key.get_mods() & pygame.KMOD_SHIFT)
            else:
                self.hover = self.hit(ev.pos)
            return bool(self.drag)
        if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
            hid = self.hit(ev.pos)
            dbl = self.last_click[0] == (hid if hid is not None else "empty") and now - self.last_click[1] < 0.35
            self.last_click = (hid if hid is not None else "empty", now)
            if hid is not None:
                self.sel = hid
                if dbl:
                    self.cycle_type(hid)
                else:
                    o = self.obj(hid)
                    self.drag = (hid, ev.pos, dict(o))
                return True
            if self.in_plot(ev.pos):
                if dbl and self.fixed():
                    self.note(f"fixed {self.eq['layout']}-band layout · N until 'Bands: free' to add your own")
                elif dbl:
                    if len(self.eq["bands"]) >= E.MAX_FREE_BANDS:
                        self.note(f"max {E.MAX_FREE_BANDS} bands")
                    else:
                        g = self.y2g(ev.pos[1])
                        self.eq["bands"].append(E._band("peak", round(self.x2f(ev.pos[0]), 1), round(g * 2) / 2, 1.0))
                        self.sel = len(self.eq["bands"]) - 1
                        self.changed("band added")
                else:
                    self.sel = None
                return True
            return False
        if ev.type == pygame.MOUSEBUTTONUP and ev.button == 1 and self.drag:
            self.drag = None
            self.dirty = True
            return True
        if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 3:
            hid = self.hit(ev.pos)
            if hid is not None:
                self.delete(hid)
                return True
            return False
        if ev.type == pygame.MOUSEWHEEL:
            hid = self.hover if self.hover is not None else self.sel
            if hid is not None and (hid in ("hp", "lp") or hid < len(self.eq["bands"])):
                self.wheel(hid, ev.y)
                return True
        return False

    def drag_to(self, pos, fine):
        hid, start, orig = self.drag
        o = self.obj(hid)
        k = 0.15 if fine else 1.0
        x = start[0] + (pos[0] - start[0]) * k
        y = start[1] + (pos[1] - start[1]) * k
        x0, y0 = self.fx(orig["f"]), self.fy(orig.get("g", 0))
        if not (isinstance(hid, int) and self.fixed()):        # fixed layouts: gain only
            o["f"] = round(self.x2f(x0 + (x - start[0])), 1)
        if hid in ("hp", "lp"):
            o["on"] = True
        else:
            o["g"] = round(self.y2g(y0 + (y - start[1])) * 10) / 10
        self.changed()

    def key(self, ev, visible):
        k, mods = ev.key, ev.mod
        ctrl = mods & pygame.KMOD_CTRL
        if k == pygame.K_e:
            return "toggle"                       # spectrum.py owns visibility
        if not self.installed or self.job_running():
            if k in (pygame.K_b, pygame.K_n, pygame.K_0, pygame.K_KP0, pygame.K_a, pygame.K_F2) or pygame.K_1 <= k <= pygame.K_9:
                self.locked_note()
                return True
            return False
        if k == pygame.K_b:
            self.eq["bypass"] = not self.eq["bypass"]
            self.changed("EQ bypassed" if self.eq["bypass"] else "EQ on")
            return True
        if k in (pygame.K_0, pygame.K_KP0):
            self.reset()
            return True
        if k == pygame.K_n:
            self.open_menu()
            return True
        if k == pygame.K_F2:
            self.start_rename()
            return True
        if pygame.K_1 <= k <= pygame.K_9:
            slot = k - pygame.K_0
            self.save_preset(slot) if ctrl else self.load_preset(slot)
            return True
        if not visible:
            return False
        if k == pygame.K_a:
            self.eq["auto"] = not self.eq["auto"]
            if not self.eq["auto"]:
                self.eq["preamp"] = E.effective_preamp({**self.eq, "auto": True}, self.fs)
            self.changed("auto preamp " + ("on" if self.eq["auto"] else "off"))
            return True
        if k in (pygame.K_LEFTBRACKET, pygame.K_RIGHTBRACKET):
            if self.eq["auto"]:
                self.eq["preamp"] = E.effective_preamp(self.eq, self.fs)
                self.eq["auto"] = False
            self.eq["preamp"] = float(np.clip(self.eq["preamp"] + (0.5 if k == pygame.K_RIGHTBRACKET else -0.5), -30, 12))
            self.changed(f"preamp {self.eq['preamp']:+.1f} dB (manual)")
            return True
        if k == pygame.K_l:
            self.cycle_speaker(self.sel)
            return True
        if k == pygame.K_TAB:
            ids = ["hp", "lp"] + list(range(len(self.eq["bands"])))
            i = ids.index(self.sel) if self.sel in ids else -1
            self.sel = ids[(i + (-1 if mods & pygame.KMOD_SHIFT else 1)) % len(ids)]
            return True
        if self.sel is None:
            return False
        if self.sel not in ("hp", "lp") and self.sel >= len(self.eq["bands"]):
            self.sel = None
            return False
        if k in (pygame.K_LEFT, pygame.K_RIGHT) and isinstance(self.sel, int) and self.fixed():
            self.sel = int(np.clip(self.sel + (1 if k == pygame.K_RIGHT else -1), 0, len(self.eq["bands"]) - 1))
            return True                                        # fixed layout: arrows walk the bands
        if k == pygame.K_t:
            if isinstance(self.sel, int) and self.fixed():
                self.note("band types are fixed in a layout")
                return True
            self.cycle_type(self.sel)
        elif k in (pygame.K_DELETE, pygame.K_BACKSPACE):
            self.delete(self.sel)
        elif k in (pygame.K_LEFT, pygame.K_RIGHT):
            o = self.obj(self.sel)
            step = 2 ** ((1 / 3 if mods & pygame.KMOD_SHIFT else 1 / 24) * (1 if k == pygame.K_RIGHT else -1))
            o["f"] = round(float(np.clip(o["f"] * step, E.F_MIN, E.F_MAX)), 1)
            self.changed()
        elif k in (pygame.K_UP, pygame.K_DOWN) and self.sel not in ("hp", "lp"):
            o = self.obj(self.sel)
            o["g"] = round(float(np.clip(o["g"] + (2 if mods & pygame.KMOD_SHIFT else 0.5) * (1 if k == pygame.K_UP else -1),
                                         -E.G_MAX, E.G_MAX)), 1)
            self.changed()
        elif k in (pygame.K_COMMA, pygame.K_PERIOD):
            self.wheel(self.sel, 1 if k == pygame.K_PERIOD else -1)
        else:
            return False
        return True

    # ------------------------------------------------------------ file sync
    def _mtime(self):
        try:
            return E.CFG_PATH.stat().st_mtime
        except OSError:
            return 0.0

    CLIP_WINDOW_S = 60

    def clip_tick(self):
        """Clip meter: samples over 0 dBFS after the EQ in the last minute, from the engine's stats.txt
        (checked once a second; the file only changes while something clips)."""
        c = self.clip
        wall = time.time()
        if wall - c["t"] < 1.0:
            return
        c["t"] = wall
        try:
            m = E.CFG_PATH.with_name("stats.txt").stat().st_mtime
        except OSError:
            m = None
        if m != c["mtime"]:
            c["mtime"], c["stats"] = m, E.read_stats()
        st = c["stats"]
        if not st:
            c["recent"] = 0
            return
        if st["lock"] != c["lock"]:                     # a new stream: its counts start at 0
            c["lock"] = st["lock"]
            started = st["lock"] / 1000
            c["hist"] = [(started, 0, 0)] if started >= c["start"] - 1 else []
        c["hist"].append((wall, st["oversout"], st["oversin"]))
        old = [h for h in c["hist"] if h[0] <= wall - self.CLIP_WINDOW_S]
        base = old[-1] if old else c["hist"][0]          # the count a minute ago (or when we first saw it)
        c["hist"] = ([old[-1]] if old else []) + [h for h in c["hist"] if h[0] > wall - self.CLIP_WINDOW_S]
        c["recent"] = st["oversout"] - base[1]
        c["src"] = st["oversin"] - base[2]
        c["peak"] = st["peakout"]

    def clip_label(self):
        c = self.clip
        if c["recent"] <= 0:
            return ""
        src = "  (source already over)" if c["src"] >= c["recent"] else ""
        pk = c["peak"] or 0.0                        # how far over 0 dBFS the highest peak went
        over = "< 0.01 dB" if pk < 0.01 else f"{pk:.2f} dB" if pk < 1 else f"{pk:.1f} dB"
        return f"CLIPPING {c['recent']}x in 1 min, peak {over} over{src}"

    def tick(self, now):
        self.clip_tick()
        if self.dirty and now - self.last_write > 0.03:          # ~30 writes/s max while dragging
            if E.save(self.eq, self.fs):
                self.write_epoch = time.time()
                self.own_mtime = self._mtime()
            elif self.installed:
                self.note("can't write the EQ file")
            self.dirty, self.last_write = False, now
        if now - self.last_check > 1.0 and not self.drag and not self.dirty and not self.job_running():
            forced = self.last_check == 0                          # 0 = refresh now (e.g. right after an install)
            self.last_check = now                                  # hand edits in Notepad: every second
            if forced or now - getattr(self, "last_engine_check", -99) > 3.0:
                self.last_engine_check = now                       # engine state (registry): every 3 s
                self.engine = E.engine_state()
                self.installed = self.engine["installed"]
            m = self._mtime()
            if m and abs(m - self.own_mtime) > 1e-6:
                self.eq, self.own_mtime = E.load(), m
                self.sel = None
                self.loaded_slot = None              # not loaded from here: only an exact match is shown
                self.note("eq.txt changed on disk - reloaded")
            pm = self._presets_mtime()                             # presets edited elsewhere (another
            if pm != self.presets_mtime:                           # instance, by hand): never load stale ones
                self.presets, self.presets_mtime = E.load_presets(), pm
                self.presets_ver += 1

    # ------------------------------------------------------------ drawing
    def status(self):
        if self.job_running():
            return "EQ engine: working…", AMBER
        if not self.installed:
            return "EQ engine not installed", RED
        if self.eq["bypass"]:
            if self.eq.get("match", False):          # opt-in only; normal bypass is pure
                lvl = self.memo("loud", self.eq_key(), lambda: E.loudness_offset({**self.eq, "bypass": False}, self.fs))
                return f"EQ BYPASS (B)  ·  level-matched {lvl:+.1f} dB" + (f"  ·  {pre}" if (pre := self.preset_label()) else ""), AMBER
            return "EQ BYPASS (B)" + (f"  ·  {pre}" if (pre := self.preset_label()) else ""), AMBER
        pre = self.memo("pre", self.eq_key(), lambda: E.effective_preamp(self.eq, self.fs))
        live = ""
        if self.write_epoch:
            age = time.time() - self.write_epoch
            if E.applied_since(self.write_epoch):
                live = "  ·  live"
            elif age > 1.5:
                live = f"  · applies when {self.device_name()} plays"
        if E.is_split(self.eq) and self.engine.get("outdated"):   # an old engine ignores the L/R tags
            return "Update the EQ engine (Menu): this one plays L/R bands on BOTH speakers", RED
        auto = "auto" if self.eq["auto"] else "manual"
        name = self.preset_label()
        text = f"EQ  {name + '  ·  ' if name else ''}{E.describe(self.eq)}  ·  preamp {pre:+.1f} dB ({auto}){live}"
        clip = self.clip_label()
        if clip:                                     # first, so a narrow window still shows it
            return f"{clip}  ·  {text.replace('EQ  ', '', 1)}", RED
        return text, AMBER

    def _overlay(self, size, L, T, pw, ph, font):
        """EQ layer (right scale, 0 dB line, fill, curves, handles) on a transparent surface.
        Cached by draw(): only re-rendered when the EQ, the window, the selection or the hover changes."""
        s = self.scale
        surf = pygame.Surface(size, pygame.SRCALPHA)
        byp = self.eq["bypass"]
        col = (130, 130, 135) if byp else AMBER
        # EQ dB scale on the right + 0 dB reference
        for g in (-24, -12, 0, 12, 24):
            y = self.fy(g)
            t = font.render(f"{g:+d}" if g else "0", True, AMBER_DIM)
            yy = min(max(y - t.get_height() / 2, T), T + ph - t.get_height())
            surf.blit(t, (L + pw + 6 * s, yy))
        y0 = self.fy(0)
        for x in range(int(L), int(L + pw), int(10 * s)):
            pygame.draw.line(surf, AMBER_DIM, (x, y0), (x + 5 * s, y0))

        n = max(80, int(pw / 3))
        xs = np.linspace(L, L + pw, n)
        fr = E.F_MIN * (E.F_MAX / E.F_MIN) ** ((xs - L) / pw)
        chans = E.curve_channels(self.eq)               # [None] = one curve; ['L', 'R'] = per-speaker preset
        curves = {}
        for c in chans:                                 # shape only; preamp is in the status
            db = self.memo(f"curve{c}", (self.eq_key(), n, L, pw),
                           lambda c=c: E.response_db(self.eq, fr, self.fs, with_preamp=False, ch=c))
            curves[c] = list(zip(xs, np.clip(self.fy(db), T, T + ph)))
        # soft fill between curve and 0 dB
        fill = pygame.Surface((pw + 2, ph + 2), pygame.SRCALPHA)
        for c, pts in curves.items():
            poly = [(x - L, y - T) for x, y in pts] + [(pw, y0 - T), (0, y0 - T)]
            pygame.draw.polygon(fill, (*(col if c is None or byp else SPK_COL[c]), 34 if c is None else 22), poly)
        surf.blit(fill, (L, T))
        # selected band's own curve
        if self.sel is not None and (self.sel in ("hp", "lp") or self.sel < len(self.eq["bands"])):
            own = self.memo("own", (self.eq_key(), n, L, pw, self.sel),
                            lambda: E.response_db(self.eq, fr, self.fs, which=self.sel))
            pygame.draw.aalines(surf, AMBER_DIM, False, list(zip(xs, np.clip(self.fy(own), T, T + ph))))
        for c, pts in curves.items():                   # L wide underneath, R thin on top: where they are the
            w = max(2, int(2 * s)) if c != "L" else max(4, int(4.5 * s))    # same, both colours still show
            pygame.draw.lines(surf, col if c is None or byp else SPK_COL[c], False, pts, w)
        if len(curves) > 1:                             # direct labels where the two curves differ most
            yl, yr = np.array([p[1] for p in curves["L"]]), np.array([p[1] for p in curves["R"]])
            k = int(np.argmax(np.abs(yl - yr)))
            for c, ys_ in (("L", yl), ("R", yr)):
                lab = font.render(f"{c} speaker", True, (130, 130, 135) if byp else SPK_COL[c])
                below = ys_[k] >= (yr if c == "L" else yl)[k]
                ly = ys_[k] + 6 * s if below else ys_[k] - lab.get_height() - 6 * s
                surf.blit(lab, (min(xs[k] + 8 * s, L + pw - lab.get_width()), min(max(ly, T), T + ph - lab.get_height())))

        # handles (smaller when bands are dense, e.g. 31-band)
        bx = sorted(self.fx(b["f"]) for b in self.eq["bands"])
        gap = min((b - a for a, b in zip(bx, bx[1:])), default=99 * s)
        r = max(5 * s, min(8 * s, gap * 0.45))
        for hid, x, y in self.handles():
            o = self.obj(hid)
            on = o.get("on", True)
            selected, hov = hid == self.sel, hid == self.hover
            if hid in ("hp", "lp"):
                rect = pygame.Rect(0, 0, 2 * r, 2 * r); rect.center = (x, y)
                if on:
                    pygame.draw.rect(surf, col if (selected or hov) else (60, 50, 30), rect, border_radius=int(3 * s))
                pygame.draw.rect(surf, col if on else (90, 90, 95), rect, max(1, int(2 * s)), border_radius=int(3 * s))
                t = font.render(hid.upper(), True, col if on else (110, 110, 115))
                surf.blit(t, (x - t.get_width() / 2, y + r + 2 * s))
            else:
                bch = self.eq["bands"][hid].get("ch")
                bc = SPK_COL[bch] if bch and not byp else col             # one speaker only: its colour
                pygame.draw.circle(surf, bc if (selected or hov) else (60, 50, 30), (x, y), r)
                pygame.draw.circle(surf, bc, (x, y), r, max(1, int(2 * s)))
                if not self.fixed():                                    # parametric: number the bands
                    t = font.render(str(hid + 1), True, (20, 20, 20) if (selected or hov) else bc)
                    surf.blit(t, (x - t.get_width() / 2, y - t.get_height() / 2))
                    if bch:                                             # + which speaker, beside the dot
                        tc = font.render(bch, True, bc)
                        surf.blit(tc, (x + r + 2 * s, y - r - tc.get_height() / 2))
                elif selected or hov:                                   # graphic EQ: frequency is what matters
                    b = self.eq["bands"][hid]
                    t = font.render(f"{E.fmt_hz(b['f'])}  {b['g']:+.1f} dB", True, (235, 235, 238))
                    tx = min(max(x - t.get_width() / 2, L), L + pw - t.get_width())
                    ty = y - r - t.get_height() - 4 * s if y - r - t.get_height() - 4 * s > T else y + r + 4 * s
                    bgl = pygame.Surface((t.get_width() + 8 * s, t.get_height() + 2 * s), pygame.SRCALPHA)
                    bgl.fill((16, 17, 20, 220))
                    surf.blit(bgl, (tx - 4 * s, ty - s)); surf.blit(t, (tx, ty))

        return surf

    def draw(self, screen, L, T, pw, ph, font, big):
        self.geom = (L, T, pw, ph)
        s = self.scale
        if not self.installed or self.job_running():
            self.draw_locked(screen, L, T, pw, ph, font, big)
            return
        W, H = screen.get_size()
        key = (self.eq_key(), L, T, pw, ph, W, H, self.sel, self.hover)
        layer = self.memo("overlay", key, lambda: self._overlay((W, H), L, T, pw, ph, font))
        top, bottom = max(0, int(T - 12 * s)), min(H, int(T + ph + 30 * s))
        screen.blit(layer, (0, top), area=pygame.Rect(0, top, W, bottom - top))

        # status (top-left of the plot) and selected-handle details (bottom-left)
        txt, c = self.status()
        room = pw - 24 * s - self.buttons_width(font) - 8 * s
        if big.size(txt)[0] > room:                                    # narrow window: compact form
            txt = txt.replace("EQ  ", "").replace(" (auto)", "").replace(" (manual)", "").replace("preamp ", "")
        while len(txt) > 4 and big.size(txt)[0] > room:
            txt = txt[:-2].rstrip() + "…"
        st = big.render(txt, True, c)
        bg = pygame.Surface((st.get_width() + 12 * s, st.get_height() + 6 * s), pygame.SRCALPHA)
        bg.fill((16, 17, 20, 200))
        screen.blit(bg, (L + 6 * s, T + 6 * s)); screen.blit(st, (L + 12 * s, T + 9 * s))
        self.draw_buttons(screen, L + 6 * s + bg.get_width() + 8 * s, T + 6 * s, bg.get_height(), font)
        info = self.detail()
        if time.perf_counter() - self.msg_t < 2.0 and self.msg:
            info = (info + "   ·   " if info else "") + self.msg
        if info:
            t = font.render(info, True, (230, 230, 232))
            bg = pygame.Surface((min(pw - 12 * s, t.get_width() + 12 * s), t.get_height() + 6 * s), pygame.SRCALPHA)
            bg.fill((16, 17, 20, 210))
            yb = T + ph - bg.get_height() - 6 * s
            screen.blit(bg, (L + 6 * s, yb)); screen.blit(t, (L + 12 * s, yb + 3 * s), area=pygame.Rect(0, 0, pw - 24 * s, 999))

    def draw_locked(self, screen, L, T, pw, ph, font, big):
        """No engine: status + Install button, and a short explanation in the middle of the plot."""
        s = self.scale
        txt, c = self.status()
        room = pw - 24 * s - self.buttons_width(font)
        while len(txt) > 4 and big.size(txt)[0] > room:
            txt = txt[:-2].rstrip() + "…"
        st = big.render(txt, True, c)
        bg = pygame.Surface((st.get_width() + 12 * s, st.get_height() + 6 * s), pygame.SRCALPHA)
        bg.fill((16, 17, 20, 200))
        screen.blit(bg, (L + 6 * s, T + 6 * s)); screen.blit(st, (L + 12 * s, T + 9 * s))
        self.draw_buttons(screen, L + 6 * s + bg.get_width() + 8 * s, T + 6 * s, bg.get_height(), font)
        lines = (["Installing the EQ engine…", "Approve the Windows UAC prompt. Audio restarts for about 2 seconds."]
                 if self.job_running() and self.job["action"] == "install" else
                 ["Uninstalling the EQ engine…", "Approve the Windows UAC prompt. Audio restarts for about 2 seconds."]
                 if self.job_running() else
                 ["The EQ needs its engine: a small plug-in inside Windows audio.",
                  "Click 'Install EQ engine' (one UAC prompt, ~2 s audio restart, automatic rollback if anything fails).",
                  "The spectrum works without it."])
        msg = self.msg if time.perf_counter() - self.msg_t < 6.0 else ""
        if msg:
            lines = lines + ["", msg]
        y = T + ph / 2 - len(lines) * font.get_height() * 0.7
        for i, ln in enumerate(lines):
            t = (big if i == 0 else font).render(ln, True, AMBER if i == 0 else (215, 215, 220))
            if t.get_width() > pw - 20 * s:
                t = pygame.transform.smoothscale(t, (int(pw - 20 * s), int(t.get_height() * (pw - 20 * s) / t.get_width())))
            panel = pygame.Surface((t.get_width() + 16 * s, t.get_height() + 4 * s), pygame.SRCALPHA)
            panel.fill((16, 17, 20, 210))
            screen.blit(panel, (L + (pw - panel.get_width()) / 2, y - 2 * s))
            screen.blit(t, (L + (pw - t.get_width()) / 2, y))
            y += t.get_height() + 6 * s

    def detail(self):
        h = self.sel
        if h is None:
            return "double-click to add a band · drag dots · wheel = Q / slope · right-click = delete" if self.geom and not self.eq["bands"] else ""
        if h in ("hp", "lp"):
            p = self.eq[h]
            state = f"{E.fmt_hz(p['f'])}  {p['slope']} dB/oct" if p["on"] else "off (drag or double-click to turn on)"
            return f"{'High-pass' if h == 'hp' else 'Low-pass'}  {state}   ·  wheel = slope · right-click = off"
        if h >= len(self.eq["bands"]):
            return ""
        b = self.eq["bands"][h]
        if self.fixed():
            return (f"{h + 1}/{len(self.eq['bands'])}  {TYPE_NAME[b['type']]}  {E.fmt_hz(b['f'])}  {b['g']:+.1f} dB  Q {b['q']:.2f}"
                    f"   ·  drag up/down · ←→ next band · wheel = Q · right-click = 0 dB")
        return (f"{h + 1}  {TYPE_NAME[b['type']]}  {E.fmt_hz(b['f'])}  {b['g']:+.1f} dB  Q {b['q']:.2f}  ·  {SPK_NAME[b.get('ch')]}"
                f"   ·  wheel = Q · T = type · L = speaker · Del = delete · Shift = fine")
