"""tools/import_rew.py: REW / Equalizer APO filter files -> eq.txt bands (temporary files only)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import eq_core as E          # noqa: E402
import import_rew as R       # noqa: E402

REW = """Filter Settings file

Room EQ V5.40
Dated: 12-Dec-2026 17:00:00

Equaliser: Generic
Filter  1: ON  PK       Fc   62.00 Hz  Gain  -6.00 dB  Q  9.800
Filter  2: ON  PK       Fc   1.250 kHz Gain  -3.50 dB  Q  2.000
Filter  3: ON  LS       Fc   100.0 Hz  Gain   4.00 dB
Filter  4: ON  HSC 12 dB Fc  8000 Hz   Gain  -2.0 dB
Filter  5: OFF PK       Fc   1000 Hz   Gain  -3.0 dB  Q  1.000
Filter  6: ON  PK       Fc   500 Hz    Gain   0.0 dB  Q  1.000
Filter  7: ON  NO       Fc   50.0 Hz
Filter  8: ON  None
"""
APO = "Preamp: -6 dB\nFilter 1: ON PK Fc 174 Hz Gain -10.0 dB Q 5.21\n"


def test_parse_rew_file():
    res = R.parse_filters(REW, "L")
    lines = [ln for ln, _ in res if ln]
    assert lines == ["peak 62.0 -6.00 9.800 L", "peak 1250.0 -3.50 2.000 L",
                     "lowshelf 100.0 4.00 0.707 L", "highshelf 8000.0 -2.00 0.707 L"]
    whys = " | ".join(w for _, w in res if w)
    assert "off:" in whys and "0 dB:" in whys and "type NO" in whys
    assert R.parse_filters(APO) == [("peak 174.0 -10.00 5.210", None)]


def test_apply_keeps_other_settings(tmp_path):
    cfg = tmp_path / "eq.txt"
    cfg.write_text("bypass 0\nautopreamp 1\nlayout 10\npreamp -3.00\nhp 30.0 24\npeak 1000 3 1\n"
                   "fir L C:\\f\\room_L_{fs}.wav\n", encoding="utf-8")
    left, right = tmp_path / "l.txt", tmp_path / "r.txt"
    left.write_text(REW, encoding="utf-8")
    right.write_text(APO, encoding="utf-8")
    R.main([str(left), "--ch", "L", str(right), "--ch", "R", "--apply", "--cfg", str(cfg)])
    eq = E.parse(cfg.read_text(encoding="utf-8"))
    assert eq["hp"]["on"] and eq["hp"]["f"] == 30.0 and eq.get("fir", {}).get("L")
    assert eq.get("layout", 0) == 0                                      # imported bands are parametric
    assert [(b["f"], b["g"], b.get("ch")) for b in eq["bands"]] == [
        (62.0, -6.0, "L"), (1250.0, -3.5, "L"), (100.0, 4.0, "L"), (8000.0, -2.0, "L"), (174.0, -10.0, "R")]
    assert (tmp_path / "eq.txt.bak").read_text(encoding="utf-8").startswith("bypass 0")   # backup of the old one
