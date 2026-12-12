"""EQ model shared by the spectrum app and the AudioFilter EQ plug-in (apo/afx_apo.dll).

The plug-in reads C:\\ProgramData\\AudioFilterEQ\\eq.txt; this module reads/writes that file and computes
the exact same response (RBJ cookbook biquads, Butterworth HP/LP as cascaded sections).
"""
import copy
import json
import math
import os
import time
from pathlib import Path

import numpy as np

CFG_PATH = Path(os.environ.get("AFX_CFG") or r"C:\ProgramData\AudioFilterEQ\eq.txt")   # AFX_CFG: real-window tests
LOG_PATH = Path(r"C:\ProgramData\AudioFilterEQ\apo.log")
DLL_PATH = Path(r"C:\Program Files\AudioFilterEQ\afx_apo.dll")
PRESET_FILE = Path(__file__).resolve().parent / "eq_presets.json"
BAND_TYPES = ["peak", "lowshelf", "highshelf"]
SLOPES = [12, 24, 36, 48]
MAX_FREE_BANDS = 24          # free (parametric) mode; the plug-in holds 64 filters incl. HP/LP
MAX_BANDS = 31
F_MIN, F_MAX, G_MAX, Q_MIN, Q_MAX = 20.0, 20000.0, 18.0, 0.3, 10.0

# Fixed band layouts (graphic EQ): standard centre frequencies, Q from the band spacing.
# Q for a band b octaves wide = sqrt(2^b) / (2^b - 1).
_Q = lambda octaves: math.sqrt(2 ** octaves) / (2 ** octaves - 1)
LAYOUTS = {
    3: [("lowshelf", 100, 0.7), ("peak", 1000, 0.7), ("highshelf", 8000, 0.7)],
    5: [("peak", f, _Q(2)) for f in (63, 250, 1000, 4000, 16000)],
    10: [("peak", f, _Q(1)) for f in (31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)],
    15: [("peak", f, _Q(2 / 3)) for f in (25, 40, 63, 100, 160, 250, 400, 630, 1000, 1600, 2500, 4000, 6300, 10000, 16000)],
    31: [("peak", f, _Q(1 / 3)) for f in (20, 25, 31.5, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400, 500, 630, 800,
                                          1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500, 16000, 20000)],
}
LAYOUT_ORDER = [0, 3, 5, 10, 15, 31]       # 0 = free


def flat(layout=0):
    eq = {"hp": {"on": False, "f": 45.0, "slope": 24}, "lp": {"on": False, "f": 16000.0, "slope": 24},
          "bands": [], "preamp": 0.0, "auto": True, "bypass": False, "layout": 0,
          "match": False}           # match (opt-in): bypass keeps the EQ's loudness; default = pure bypass
    return with_layout(eq, layout) if layout else eq


def _band(t, f, g, q, ch=None):
    """A band. ch 'L' / 'R' = that speaker only; None (no key stored) = both - the normal case."""
    b = {"type": t, "f": float(f), "g": float(g), "q": float(q)}
    if ch in CHANNELS:
        b["ch"] = ch
    return b


CHANNELS = ("L", "R")


def is_split(eq):
    """True if any band is for one speaker only, or the EQ has room-correction FIR filters (one per speaker)."""
    return any(b.get("ch") in CHANNELS for b in eq["bands"]) or bool(eq.get("fir"))


def curve_channels(eq):
    """The distinct curves this EQ has: [None] (both speakers the same) or ['L', 'R']."""
    return list(CHANNELS) if is_split(eq) else [None]


def with_layout(eq, n, fs=48000):
    """Same EQ with a new band layout. Fixed layouts start from the current curve's level at each
    centre (HP/LP and preamp excluded), so the sound stays close to what it was."""
    out = copy.deepcopy(eq)
    out["layout"] = n
    if n == 0:
        return out                                   # free: keep the bands as they are, now editable freely
    if is_split(eq):                                 # a graphic EQ is one curve for both speakers
        raise ValueError("per-speaker (L/R) bands only work in the parametric layout")
    spec = LAYOUTS[n]
    centres = [f for _, f, _ in spec]
    target = response_db(eq, centres, fs, which="bands") if eq["bands"] else np.zeros(len(spec))
    # Neighbouring bands overlap and add up, so setting each band to the target level overshoots.
    # Fit instead: nudge the gains until the summed curve hits the target at every centre.
    g = target.copy()
    for _ in range(25):
        trial = {**out, "bands": [_band(t, f, gi, q) for (t, f, q), gi in zip(spec, g)]}
        err = target - response_db(trial, centres, fs, which="bands")
        if np.max(np.abs(err)) < 0.05:
            break
        g = np.clip(g + 0.6 * err, -G_MAX, G_MAX)
    out["bands"] = [_band(t, f, float(np.clip(round(gi * 2) / 2, -G_MAX, G_MAX)) + 0.0, round(q, 3))
                    for (t, f, q), gi in zip(spec, g)]
    return out


BUILTIN_PRESETS = {
    "1": {"name": "Flat", "eq": flat()},
    "2": {"name": "HP 45 Hz", "eq": {**flat(), "hp": {"on": True, "f": 45.0, "slope": 24}}},
    "3": {"name": "Bass +", "eq": {**flat(), "hp": {"on": True, "f": 25.0, "slope": 24},
                                   "bands": [_band("lowshelf", 90, 4, 0.7)]}},
    "4": {"name": "Vocal", "eq": {**flat(), "hp": {"on": True, "f": 60.0, "slope": 12},
                                  "bands": [_band("peak", 250, -2, 1.0), _band("peak", 3000, 2.5, 1.2)]}},
    "5": {"name": "Night", "eq": {**flat(), "bands": [_band("lowshelf", 120, -4, 0.7), _band("highshelf", 6000, -3, 0.7)]}},
}


# ------------------------------------------------------------------ file format
def to_text(eq, fs=48000):
    """Level-matched bypass (bypass + match): the plug-in gets no filters, only a gain equal to the EQ's
    loudness offset, so A/B compares tone at equal loudness. The filters stay in the file prefixed with
    'x' (xhp, xpeak, ...): the plug-in ignores those names, the app restores them."""
    matched = eq["bypass"] and eq.get("match", False)
    lines = ["# AudioFilter EQ - written by spectrum.py (hand edits are fine)"]
    lines.append(f"bypass {1 if eq['bypass'] and not matched else 0}")
    lines.append(f"matchlevel {1 if eq.get('match', False) else 0}")   # UI only
    if matched:
        lines.append("matchbypass 1")                                   # UI only: we are in (matched) bypass
        lines.append(f"userpreamp {eq['preamp'] + 0.0:.2f}")            # UI only: the manual preamp, kept
    lines.append(f"autopreamp {1 if eq['auto'] else 0}")
    lines.append(f"layout {eq.get('layout', 0)}")              # UI only; the plug-in ignores it
    pre = loudness_offset(eq, fs) if matched else effective_preamp(eq, fs)
    lines.append(f"preamp {pre + 0.0:.2f}")                    # + 0.0 turns -0.0 into 0.0
    x = "x" if matched else ""
    for k in ("hp", "lp"):
        p = eq[k]
        lines.append(f"{x + k if p['on'] else k + 'off'} {p['f']:.1f} {p['slope']}")
    for b in eq["bands"]:
        ch = f" {b['ch']}" if b.get("ch") in CHANNELS else ""      # one speaker only (engine: channel L / R)
        lines.append(f"{x}{b['type']} {b['f']:.1f} {b['g']:.2f} {b['q']:.3f}{ch}")
    for ch, path in sorted((eq.get("fir") or {}).items()):          # room-correction FIR per speaker
        lines.append(f"{x}fir {ch} {path}")
    return "\n".join(lines) + "\n"


_PINK = np.geomspace(40, 12000, 240)


def loudness_offset(eq, fs=48000):
    """Level change of the whole EQ (filters + preamp) for pink noise - equal energy per octave, a fair
    stand-in for music. Used as the gain during level-matched bypass."""
    db = np.concatenate([response_db(eq, _PINK, fs, ch=c) for c in curve_channels(eq)])   # both speakers
    return float(10 * np.log10(np.mean(10 ** (db / 10))))


def parse(text):
    eq = flat()
    for ln in text.splitlines():
        w = ln.strip().split(None, 2)
        if len(w) == 3 and w[0].lower() in ("fir", "xfir") and w[1].upper() in CHANNELS:
            eq.setdefault("fir", {})[w[1].upper()] = w[2].strip()   # (the path may contain spaces / '#')
            continue
        ln = ln.split("#", 1)[0].split()
        if len(ln) < 2:
            continue
        ch = None
        if len(ln) >= 4 and ln[-1].upper() in CHANNELS:      # 'peak 62 -6 9.8 L': one speaker only
            ch = ln.pop().upper()                             # (a tag on hp / lp is ignored, like the engine does)
        try:
            t, v = ln[0].lower(), [float(x) for x in ln[1:]]
        except ValueError:
            continue
        if t.startswith("x") and t[1:] in ("hp", "lp") + tuple(BAND_TYPES):
            t = t[1:]                        # filter parked during a level-matched bypass
        if t == "bypass":
            eq["bypass"] = eq["bypass"] or v[0] != 0
        elif t == "matchbypass":
            eq["bypass"] = eq["bypass"] or v[0] != 0
        elif t == "matchlevel":
            eq["match"] = v[0] != 0
        elif t == "autopreamp":
            eq["auto"] = v[0] != 0
        elif t == "layout":
            eq["layout"] = int(v[0]) if int(v[0]) in LAYOUTS else 0
        elif t == "preamp" and not any(l.split()[:2] == ["matchbypass", "1"] for l in text.splitlines()):
            eq["preamp"] = v[0]              # (during a matched bypass the preamp line is the matching gain)
        elif t == "userpreamp":
            eq["preamp"] = v[0]
        elif t in ("hp", "lp", "hpoff", "lpoff") and len(v) >= 2:
            k = t[:2]
            slope = int(v[1])
            eq[k] = {"on": t in ("hp", "lp") and slope >= 12, "f": v[0], "slope": slope if slope in SLOPES else 24}
        elif t in BAND_TYPES and len(v) >= 3 and len(eq["bands"]) < MAX_BANDS:
            eq["bands"].append(_band(t, v[0], v[1], v[2], ch))
    if not any(l.split()[:1] == ["autopreamp"] for l in text.splitlines()):
        eq["auto"] = eq["preamp"] == 0       # hand-written file without the flag: auto unless it sets a preamp
    if eq["layout"] and [(b["type"], b["f"]) for b in eq["bands"]] != [(t, float(f)) for t, f, _ in LAYOUTS[eq["layout"]]]:
        eq["layout"] = 0                     # hand-edited bands no longer match the layout: treat as free
    return eq


def load():
    try:
        return parse(CFG_PATH.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return flat()


def save(eq, fs=48000):
    """Atomic write (the plug-in never sees a half-written file). Returns False if the folder isn't there."""
    try:
        tmp = CFG_PATH.with_suffix(".tmp")
        tmp.write_text(to_text(eq, fs), encoding="ascii")
        os.replace(tmp, CFG_PATH)
        return True
    except OSError:
        return False


APO_DIR = Path(__file__).resolve().parent / "apo"
BUILD_DLL = APO_DIR / "afx_apo.dll"
CLSID = "{CCA7328E-7061-402F-8638-ED43D90CA155}"
_hash_cache = {}


def _digest(path):
    """sha1 of a file, cached by (size, mtime)."""
    import hashlib
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, st.st_mtime)
    if key not in _hash_cache:
        _hash_cache[key] = hashlib.sha1(path.read_bytes()).hexdigest()
    return _hash_cache[key]


def engine_state():
    """{'installed': plug-in attached to a playback device AND its DLL present,
        'endpoints': [names], 'outdated': installed DLL differs from the latest build in apo/}"""
    import winreg
    base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
    fx = "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},"
    names = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root:
            i = 0
            while True:
                try:
                    ep = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(root, ep + r"\FxProperties") as k:
                        hit = False
                        for slot in (1, 2, 5, 6, 7):
                            try:
                                if str(winreg.QueryValueEx(k, fx + str(slot))[0]).upper() == CLSID:
                                    hit = True
                            except OSError:
                                pass
                    if hit:
                        try:
                            with winreg.OpenKey(root, ep + r"\Properties") as p:
                                nm = winreg.QueryValueEx(p, "{b3f8fa53-0004-438e-9003-51a46e139bfc},6")[0]
                        except OSError:
                            nm = ep
                        names.append(nm)
                except OSError:
                    pass
    except OSError:
        pass
    installed = bool(names) and DLL_PATH.exists()
    outdated = installed and BUILD_DLL.exists() and _digest(BUILD_DLL) != _digest(DLL_PATH)
    return {"installed": installed, "endpoints": names, "outdated": outdated}


FOOBAR_LOG = CFG_PATH.with_name("foobar.log")      # foo_spectrum_eq (foobar2000 component) writes here
_ver_cache = {}


def dll_version(path, marker=b"AFX_VERSION"):
    """(version, file time) of an engine DLL from its '<marker>=x.y;' string, read from the file itself (works
    whether or not it is running). version '' = a build from before versions were embedded; None = no file."""
    import re
    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        return None, None
    key = (str(path), marker, st.st_mtime, st.st_size)
    if key not in _ver_cache:
        found = re.findall(re.escape(marker) + rb"=([0-9][0-9.]*);", path.read_bytes())
        _ver_cache[key] = found[-1].decode() if found else ""            # a log: the latest line wins
    return _ver_cache[key], st.st_mtime


def engine_versions():
    """{'apo': installed engine version, 'apo_time': its file time, 'build': latest build's version,
        'foobar': foo_spectrum_eq version from its log (None = never used)}"""
    apo, t = dll_version(DLL_PATH)
    build, _ = dll_version(BUILD_DLL)
    foo, _ = dll_version(FOOBAR_LOG, b"FOO_SEQ_VERSION")    # the last session's "loaded" line: wherever foobar lives
    return {"apo": apo, "apo_time": t, "build": build, "foobar": foo}


def engine_installed():
    return engine_state()["installed"]


def read_stats():
    """The engine's clip meter (stats.txt next to eq.txt, written at a stream start and then at most once
    a second when it changes): {'lock': unix ms of the stream start, 'oversout': samples over 0 dBFS after
    the EQ, 'oversin': already over before it, 'peakout': highest level after the EQ in dBFS}, or None."""
    try:
        d = dict(ln.split(None, 1) for ln in CFG_PATH.with_name("stats.txt").read_text().splitlines() if ln.strip())
        return {"lock": int(d["lock"]), "oversout": int(d["oversout"]), "oversin": int(d["oversin"]),
                "peakout": float(d["peakout"])}
    except (OSError, ValueError, KeyError):
        return None


def applied_since(t):
    """True if the plug-in logged a config load after time t (epoch seconds)."""
    try:
        return LOG_PATH.stat().st_mtime >= t - 0.05
    except OSError:
        return False


# ------------------------------------------------------------------ maths (same as the DLL)
def biquad(kind, f, g, q, fs):
    w0 = 2 * np.pi * f / fs
    cw, sw = np.cos(w0), np.sin(w0)
    al = sw / (2 * q)
    A = 10 ** (g / 40)
    sA = np.sqrt(A)
    if kind == "hp":
        b = [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2]; a = [1 + al, -2 * cw, 1 - al]
    elif kind == "lp":
        b = [(1 - cw) / 2, 1 - cw, (1 - cw) / 2]; a = [1 + al, -2 * cw, 1 - al]
    elif kind == "peak":
        b = [1 + al * A, -2 * cw, 1 - al * A]; a = [1 + al / A, -2 * cw, 1 - al / A]
    elif kind == "lowshelf":
        b = [A * ((A + 1) - (A - 1) * cw + 2 * sA * al), 2 * A * ((A - 1) - (A + 1) * cw), A * ((A + 1) - (A - 1) * cw - 2 * sA * al)]
        a = [(A + 1) + (A - 1) * cw + 2 * sA * al, -2 * ((A - 1) + (A + 1) * cw), (A + 1) + (A - 1) * cw - 2 * sA * al]
    else:  # highshelf
        b = [A * ((A + 1) + (A - 1) * cw + 2 * sA * al), -2 * A * ((A - 1) + (A + 1) * cw), A * ((A + 1) + (A - 1) * cw - 2 * sA * al)]
        a = [(A + 1) - (A - 1) * cw + 2 * sA * al, 2 * ((A - 1) - (A + 1) * cw), (A + 1) - (A - 1) * cw - 2 * sA * al]
    return np.array(b) / a[0], np.array(a) / a[0]


def sections(eq, fs, which="all", ch=None):
    """List of (b, a). which = 'all', 'hp', 'lp' or a band index. ch 'L' / 'R' = what that speaker gets
    (bands for the other one left out); None = every band (the same thing unless the EQ is split)."""
    out = []
    for k in ("hp", "lp"):
        p = eq[k]
        if p["on"] and which in ("all", k) and F_MIN / 2 < p["f"] < fs * 0.499:
            order = (p["slope"] // 6) & ~1
            for i in range(order // 2):
                q = 1 / (2 * np.sin((2 * i + 1) * np.pi / (2 * order)))
                out.append(biquad(k, p["f"], 0, q, fs))
    for i, b in enumerate(eq["bands"]):
        if ch and which in ("all", "bands") and b.get("ch") not in (None, ch):
            continue                                     # the other speaker's band
        if which in ("all", "bands", i) and 1 < b["f"] < fs * 0.499 and abs(b["g"]) >= 0.005:   # 0 dB = no-op
            out.append(biquad(b["type"], b["f"], b["g"], b["q"], fs))
    return out


def response_db(eq, freqs, fs, which="all", with_preamp=True, ch=None):
    if ch is None and which in ("all", "bands") and is_split(eq):
        raise ValueError("this EQ is different for each speaker: pass ch='L' or ch='R'")   # never sum both
    z1 = np.exp(-2j * np.pi * np.asarray(freqs, float) / fs)
    h = np.ones(len(z1), complex)
    for b, a in sections(eq, fs, which, ch):
        h *= (b[0] + b[1] * z1 + b[2] * z1 ** 2) / (a[0] + a[1] * z1 + a[2] * z1 ** 2)
    db = 20 * np.log10(np.abs(h) + 1e-12)
    if which in ("all", "bands") and ch and (eq.get("fir") or {}).get(ch):
        db = db + fir_db(eq["fir"][ch], freqs, fs)
    if which == "all" and with_preamp:
        db += effective_preamp(eq, fs)
    return db


_FIR_CACHE = {}


def fir_path(path, fs):
    """The filter file for this sample rate ({fs} in the name), else the 48 kHz one."""
    for r in (int(fs), 48000, 44100):
        pth = Path(str(path).replace("{fs}", str(r)))
        if pth.exists():
            return pth
    return None


def fir_db(path, freqs, fs):
    """Magnitude (dB) of a room-correction FIR file at freqs; 0 dB if the file is missing (the engine skips it too)."""
    pth = fir_path(path, fs)
    if pth is None:
        return np.zeros(len(freqs))
    key = (str(pth), pth.stat().st_mtime)
    if key not in _FIR_CACHE:
        from scipy.io import wavfile
        rate, x = wavfile.read(str(pth))
        h = np.asarray(x, float)
        if x.dtype.kind in "iu":                               # integer PCM: counts -> -1..1
            h = h / 2.0 ** (8 * x.dtype.itemsize - 1)
        if h.ndim > 1:
            h = h[:, 0]
        n = 1 << 16
        H = np.abs(np.fft.rfft(h, n))
        _FIR_CACHE[key] = (np.fft.rfftfreq(n, 1 / rate), 20 * np.log10(H + 1e-12), int(np.argmax(np.abs(h))), rate)
    f, d = _FIR_CACHE[key][:2]
    return np.interp(np.asarray(freqs, float), f, d)


FIR_BLOCK = 256                                   # the engine's FIR block (afx_apo.cpp FIR_B): its fixed delay


def fir_delay_ms(eq, fs=48000):
    """Delay a preset's FIR adds, as the engine reports it to Windows: the 256-sample block + the longest
    filter lead (its main peak = how far it starts early). (0, False) without a FIR or in bypass; the flag
    says whether a filter has a lead (bass timing correction)."""
    if eq.get("bypass") or not eq.get("fir"):
        return 0.0, False
    best, lead_any, any_file = 0.0, False, False
    for path in eq["fir"].values():
        pth = fir_path(path, fs)
        if pth is None:
            continue
        fir_db(path, [1000.0], fs)                # fills the cache
        _, _, pk, rate = _FIR_CACHE[(str(pth), pth.stat().st_mtime)]
        any_file = True
        lead_any |= pk > 0
        best = max(best, (FIR_BLOCK + pk) / rate * 1000)
    return (best, lead_any) if any_file else (0.0, False)


_GRID = np.geomspace(F_MIN, F_MAX, 600)


def effective_preamp(eq, fs=48000):
    """Auto: just enough cut that the curve never goes above 0 dB (no clipping from boosts). One preamp for
    both speakers: a split EQ uses the higher of its two curves."""
    if not eq["auto"]:
        return float(np.clip(eq["preamp"], -30, 12))
    peak = max(float(np.max(response_db(eq, _GRID, fs, with_preamp=False, ch=c))) for c in curve_channels(eq))
    return -round(max(0.0, peak), 1) + 0.0          # + 0.0: never show "-0.0"


# ------------------------------------------------------------------ presets
def load_presets():
    pr = copy.deepcopy(BUILTIN_PRESETS)
    try:
        pr.update(json.loads(PRESET_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return pr


PRESET_NAME_MAX = 40


def _write_presets(pr):
    """Only what differs from the built-ins goes to the file."""
    user = {k: v for k, v in pr.items() if k not in BUILTIN_PRESETS or v != BUILTIN_PRESETS[k]}
    PRESET_FILE.write_text(json.dumps(user, indent=1, ensure_ascii=False), encoding="utf-8")


def save_preset(slot, eq, name=None):
    """Store the EQ in a slot. Replacing one of the user's own presets keeps the name they gave it."""
    pr = load_presets()
    k = str(slot)
    old = pr.get(k)
    if not name and old and old != BUILTIN_PRESETS.get(k):
        name = old["name"]
    pr[k] = {"name": name or f"Preset {slot}", "eq": copy.deepcopy(eq), "saved": time.strftime("%Y-%m-%d %H:%M")}
    _write_presets(pr)
    return pr


def rename_preset(slot, name):
    """Give a stored preset a new name. Empty = the slot's default (a built-in's own name if it still holds
    the built-in EQ, else 'Preset N'). Raises KeyError for an empty slot."""
    pr = load_presets()
    k = str(slot)
    if k not in pr:
        raise KeyError(f"preset {k} is empty")
    name = " ".join(str(name).split())[:PRESET_NAME_MAX]
    if not name:
        b = BUILTIN_PRESETS.get(k)
        name = b["name"] if b and b["eq"] == pr[k]["eq"] else f"Preset {k}"
    pr[k]["name"] = name
    _write_presets(pr)
    return pr


def describe(eq):
    parts = []
    if eq["hp"]["on"]:
        parts.append(f"HP {eq['hp']['f']:.0f} Hz/{eq['hp']['slope']}")
    if eq["lp"]["on"]:
        parts.append(f"LP {fmt_hz(eq['lp']['f'])}/{eq['lp']['slope']}")
    n = eq.get("layout", 0)
    active = sum(abs(b["g"]) >= 0.05 for b in eq["bands"])
    if n:
        parts.append(f"{n}-band" + (f" ({active} set)" if active else " (all 0 dB)"))
    elif eq["bands"]:
        parts.append(f"{len(eq['bands'])} band{'s' if len(eq['bands']) > 1 else ''}")
    if eq.get("fir"):
        ms, timing = fir_delay_ms(eq)
        what = "FIR room + bass timing" if timing else "FIR room correction"
        parts.append(f"{what} ({'+'.join(sorted(eq['fir']))})" + (f" · +{ms:.0f} ms delay" if ms else " · file missing"))
    if any(b.get("ch") in CHANNELS for b in eq["bands"]):
        nl = sum(b.get("ch") == "L" for b in eq["bands"])
        nr = sum(b.get("ch") == "R" for b in eq["bands"])
        parts.append(f"L/R split ({nl} L only, {nr} R only)")
    return " · ".join(parts) or "flat"


def fmt_hz(f):
    return f"{f / 1000:.2f} kHz".replace(".00 ", " ") if f >= 1000 else f"{f:.0f} Hz"
