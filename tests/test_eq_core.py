"""EQ model: maths, file format, layouts, presets."""
import sys
from pathlib import Path

import numpy as np
from scipy import signal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eq_core as E  # noqa: E402

FS = 48000
F = np.array([20, 45, 100, 1000, 3000, 8000, 15000, 18000.0])


def test_response_matches_scipy():
    eq = E.flat()
    eq["hp"] = {"on": True, "f": 45.0, "slope": 48}
    eq["lp"] = {"on": True, "f": 15000.0, "slope": 24}
    eq["bands"] = [E._band("peak", 1000, -4, 2), E._band("lowshelf", 100, 6, 0.707), E._band("highshelf", 8000, 3, 0.707)]
    sos = [signal.butter(8, 45, "highpass", fs=FS, output="sos"), signal.butter(4, 15000, "lowpass", fs=FS, output="sos")]
    for b in eq["bands"]:
        bb, aa = E.biquad(b["type"], b["f"], b["g"], b["q"], FS)
        sos.append(np.hstack([bb, aa])[None])
    _, h = signal.sosfreqz(np.vstack(sos), worN=F, fs=FS)
    assert np.max(np.abs(E.response_db(eq, F, FS, with_preamp=False) - 20 * np.log10(abs(h)))) < 1e-6


def test_hp_minus_3db_at_cutoff():
    eq = {**E.flat(), "hp": {"on": True, "f": 45.0, "slope": 24}}
    assert abs(E.response_db(eq, [45.0], FS, with_preamp=False)[0] + 3.01) < 0.02


def test_auto_preamp_prevents_boost_and_never_minus_zero():
    eq = {**E.flat(), "bands": [E._band("peak", 100, 6, 1)]}
    assert -6.1 < E.effective_preamp(eq) < -5.9
    assert E.effective_preamp(E.flat()) == 0.0 and str(E.effective_preamp(E.flat())) == "0.0"
    assert "preamp 0.00" in E.to_text(E.flat())


def test_file_roundtrip_all_fields():
    eq = E.with_layout({**E.flat(), "bands": [E._band("peak", 1000, 3, 1)]}, 10)
    eq["hp"] = {"on": False, "f": 30.0, "slope": 36}
    eq["lp"] = {"on": True, "f": 16000.0, "slope": 12}
    eq["bypass"], eq["auto"] = True, False
    eq["preamp"] = -2.5
    back = E.parse(E.to_text(eq))
    for k in ("hp", "lp", "bypass", "auto", "layout", "preamp"):
        assert back[k] == eq[k], k
    assert [(b["type"], b["f"], b["g"]) for b in back["bands"]] == [(b["type"], b["f"], round(b["g"], 2)) for b in eq["bands"]]


def test_hand_edited_layout_falls_back_to_parametric():
    t = E.to_text(E.flat(10)).replace("peak 1000.0", "peak 1100.0")
    assert E.parse(t)["layout"] == 0


def test_layout_fit_accuracy():
    src = {**E.flat(), "bands": [E._band("lowshelf", 80, 5, 0.7), E._band("peak", 3000, -4, 1.5), E._band("peak", 1000, 6, 2)]}
    for n in (3, 5, 10, 15, 31):
        e = E.with_layout(src, n)
        c = [f for _, f, _ in E.LAYOUTS[n]]
        err = np.abs(E.response_db(e, c, FS, which="bands") - E.response_db(src, c, FS, which="bands")).max()
        assert err < 0.3, (n, err)


def test_zero_db_bands_cost_nothing():
    assert E.sections(E.flat(31), FS) == []


def engine_view(text):
    """What the plug-in uses from eq.txt (same rules as afx_apo.cpp's parser)."""
    bypass, pre, filters = False, 0.0, []
    for ln in text.splitlines():
        t = ln.split("#", 1)[0].split()
        if len(t) < 2:
            continue
        if t[0] == "bypass":
            bypass = float(t[1]) != 0
        elif t[0] == "preamp":
            pre = float(t[1])
        elif t[0] in ("hp", "lp") and len(t) >= 3 and int(float(t[2])) >= 12:
            filters.append(t[0])
        elif t[0] in E.BAND_TYPES and len(t) >= 4 and abs(float(t[2])) >= 0.005:
            filters.append(t[0])
    return bypass, pre, filters


def test_level_matched_bypass():
    eq = {**E.flat(), "hp": {"on": True, "f": 30.0, "slope": 24},
          "bands": [E._band("peak", 650, -1.7, 3), E._band("peak", 16000, 3, 1.4)]}
    # normal: filters + auto preamp
    b, pre, filt = engine_view(E.to_text(eq))
    assert not b and len(filt) == 3 and pre < -2.5
    # default bypass is PURE: the plug-in bypasses everything (raw sound, raw level)
    b, pre, filt = engine_view(E.to_text({**eq, "bypass": True}))
    assert b, "default bypass must be the plug-in's own bypass"
    # opt-in matched bypass: engine gets NO filters, only the EQ's pink-noise loudness as gain
    eq_b = {**eq, "bypass": True, "match": True}
    t = E.to_text(eq_b)
    b, pre, filt = engine_view(t)
    assert not b and filt == [] and abs(pre - E.loudness_offset(eq)) < 0.01
    assert -4 < pre < 0, pre
    # the app gets everything back (restart during a comparison loses nothing)
    back = E.parse(t)
    assert back["bypass"] and back["match"] and back["hp"] == eq["hp"]
    assert [(x["type"], x["f"], x["g"]) for x in back["bands"]] == [(x["type"], x["f"], x["g"]) for x in eq["bands"]]
    # matching off: classic bypass = raw sound
    b, pre, filt = engine_view(E.to_text({**eq_b, "match": False}))
    assert b


def test_loudness_offset_of_flat_is_zero():
    assert abs(E.loudness_offset(E.flat())) < 1e-9


def test_plugin_ignores_ui_only_lines():
    # the DLL parses "type a b q"; lines it must ignore: layout / autopreamp / hpoff / lpoff
    t = E.to_text(E.flat())
    for line in ("layout 0", "autopreamp 1", "hpoff 45.0 24", "lpoff 16000.0 24"):
        assert line in t
