"""Print each preset's auto preamp and its loudness change vs. the raw sound (pink noise).

    python tools\\preset_levels.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eq_core as E  # noqa: E402

for k, p in sorted(E.load_presets().items(), key=lambda kv: int(kv[0])):
    eq = {**E.flat(), **p["eq"]}
    print(f"{k}  {p['name']:<28} auto preamp {E.effective_preamp(eq):+5.1f} dB   "
          f"loudness vs raw (pink noise) {E.loudness_offset(eq):+5.1f} dB")
