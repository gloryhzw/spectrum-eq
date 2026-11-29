"""Visible vs minimised CPU cost of the real app (hidden window, temp settings), both renderers.

    python tests\\perf_minimised.py [seconds]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import perf  # noqa: E402

secs = float(sys.argv[1]) if len(sys.argv) > 1 else 8
for r in ("gpu", "cpu"):
    vis = perf.run(r, 30, secs)
    mini = perf.run(r, 30, secs, minimised=True)
    print(f"{r}: visible 30 fps {vis['cpu_pct']:5.1f} %  (audio playing: {vis['playing']})"
          f"   ->   minimised {mini['cpu_pct']:4.1f} %  of one core")
