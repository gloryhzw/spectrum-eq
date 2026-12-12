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


def test_rename_preset_keeps_eq_and_default_names(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "PRESET_FILE", tmp_path / "presets.json")
    eq = E.parse("peak 174 -10 5.21\n")
    E.save_preset(2, eq)
    pr = E.rename_preset(2, "  Room   房間 ")
    assert pr["2"]["name"] == "Room 房間" and pr["2"]["eq"] == eq
    assert E.load_presets()["2"]["name"] == "Room 房間"                 # on disk (UTF-8)
    assert E.save_preset(2, eq)["2"]["name"] == "Room 房間"             # replacing keeps the user's name
    assert E.rename_preset(2, "")["2"]["name"] == "Preset 2"            # empty = default
    assert E.rename_preset(3, "My bass")["3"]["name"] == "My bass"      # a built-in can be renamed ...
    assert E.rename_preset(3, "")["3"]["name"] == E.BUILTIN_PRESETS["3"]["name"]   # ... and back
    assert "3" not in __import__("json").loads((tmp_path / "presets.json").read_text(encoding="utf-8"))
    assert len(E.rename_preset(2, "x" * 99)["2"]["name"]) == E.PRESET_NAME_MAX
    try:
        E.rename_preset(9, "nope")
        assert False, "empty slot"
    except KeyError:
        pass


def test_per_speaker_bands():
    eq = E.flat()
    eq["bands"] = [E._band("peak", 174, -10, 5.21), E._band("peak", 62, -6, 9.8, "L"), E._band("peak", 100, 6, 1, "R")]
    assert E.is_split(eq) and E.curve_channels(eq) == ["L", "R"]
    assert not E.is_split(E.BUILTIN_PRESETS["3"]["eq"]) and "ch" not in E._band("peak", 1, 1, 1)
    text = E.to_text(eq)
    assert "peak 62.0 -6.00 9.800 L\n" in text and "peak 100.0 6.00 1.000 R\n" in text and "peak 174.0 -10.00 5.210\n" in text
    back = E.parse(text)
    assert [b.get("ch") for b in back["bands"]] == [None, "L", "R"]
    assert E.parse("peak 62 -6 9.8 l\n")["bands"][0]["ch"] == "L"          # hand-written, lower case
    l, r = (E.response_db(eq, [62.0, 100.0], FS, with_preamp=False, ch=c) for c in "LR")
    assert l[0] < -5.9 and l[1] < 0    # L: no R boost
    assert r[1] > 5 and r[0] > -1                                                          # R: no L cut
    assert -6.1 < E.effective_preamp(eq) < -4.5          # the R boost sets the shared preamp
    assert "L/R split (1 L only, 1 R only)" in E.describe(eq)
    import pytest
    with pytest.raises(ValueError):
        E.with_layout(eq, 10)


def test_split_edge_cases():
    import pytest
    eq = E.parse("hp 45 24 L\npeak 62 -6 9.8 L\npeak 62 -3 9.8 R\n")
    assert eq["hp"]["on"] and eq["hp"]["f"] == 45, "a tag on hp is ignored (the engine applies it to both)"
    with pytest.raises(ValueError):
        E.response_db(eq, [62.0], FS)                  # never silently sum both speakers' bands
    assert abs(E.response_db(eq, [62.0], FS, which=0)[0] + 6) < 0.05   # one band's own curve still works
    assert abs(E.response_db(E.flat(), [62.0], FS)[0]) < 1e-6               # single-curve EQs: unchanged API


def test_fir_room_correction(tmp_path):
    """'fir L|R <path>' lines: kept through parse / to_text (also parked as xfir in a matched bypass), the
    curve includes the filter's magnitude per speaker, {fs} picks the file for the rate."""
    from scipy.io import wavfile
    h = signal.firwin(255, 1000, fs=FS) * 0.5                     # -6 dB in the pass band
    wavfile.write(str(tmp_path / "rc_L_48000.wav"), FS, h.astype(np.float32))
    wavfile.write(str(tmp_path / "rc_R_48000.wav"), FS, (h * 0.25).astype(np.float32))
    path = str(tmp_path / "rc_{ch}_{fs}.wav")
    eq = {**E.flat(), "fir": {c: path.replace("{ch}", c) for c in E.CHANNELS}}
    text = E.to_text(eq)
    assert f"fir L {eq['fir']['L']}" in text and E.parse(text) == eq
    assert E.is_split(eq) and E.curve_channels(eq) == ["L", "R"]
    assert abs(E.response_db(eq, [100], FS, ch="L")[0] + 6.02) < 0.1
    assert abs(E.response_db(eq, [100], FS, ch="R")[0] + 18.06) < 0.1
    assert E.response_db(eq, [100], FS, which=0, ch="L").size == 1          # band-only curves ignore the FIR
    matched = E.to_text({**eq, "bypass": True, "match": True})
    assert "xfir L" in matched and E.parse(matched)["fir"] == eq["fir"]
    gone = {**E.flat(), "fir": {"L": str(tmp_path / "missing_{fs}.wav")}}
    assert abs(E.response_db(gone, [100], FS, ch="L")[0]) < 1e-6               # missing file: no effect, like the engine
    # status line: kind + delay (block 256 + main peak, as the engine's GetLatency); firwin(255) peaks at 127
    ms, timing = E.fir_delay_ms(eq)
    assert timing and abs(ms - (256 + 127) / FS * 1000) < 1e-6
    assert "FIR room + bass timing (L+R) · +8 ms delay" in E.describe(eq)
    d0 = np.zeros(64, np.float32); d0[0] = 1
    wavfile.write(str(tmp_path / "mp_48000.wav"), FS, d0)
    mp = {**E.flat(), "fir": {"L": str(tmp_path / "mp_{fs}.wav")}}
    assert E.fir_delay_ms(mp) == (256 / FS * 1000, False) and "FIR room correction (L) · +5 ms delay" in E.describe(mp)
    assert E.fir_delay_ms({**eq, "bypass": True}) == (0.0, False)
    assert "file missing" in E.describe(gone)


def test_dll_version(tmp_path):
    """Engine / foobar component versions are read from the 'MARKER=x.y;' string inside the DLL file."""
    new = tmp_path / "new.dll"
    new.write_bytes(b"MZ\x00junk DLL loaded into %s (AFX_VERSION=1.5;) more\x00")
    old = tmp_path / "old.dll"
    old.write_bytes(b"MZ\x00no marker here\x00")
    foo = tmp_path / "foo.dll"
    foo.write_bytes(b"MZ FOO_SEQ_VERSION=1.1; engine AFX_VERSION=1.5;\x00")
    assert E.dll_version(new)[0] == "1.5" and E.dll_version(new)[1] > 0
    assert E.dll_version(old)[0] == ""                                  # built before versions were embedded
    assert E.dll_version(tmp_path / "missing.dll") == (None, None)
    assert E.dll_version(foo, b"FOO_SEQ_VERSION")[0] == "1.1" and E.dll_version(foo)[0] == "1.5"
    log = tmp_path / "foobar.log"                                        # the component's log: latest session wins
    log.write_text("x foo_spectrum_eq FOO_SEQ_VERSION=1.0; loaded\ny\nz foo_spectrum_eq FOO_SEQ_VERSION=1.1; loaded\n")
    assert E.dll_version(log, b"FOO_SEQ_VERSION")[0] == "1.1"
