"""CPU cost of the spectrum window: CPU vs GPU renderer x frame rates, measured on the REAL app.

    python tests\\perf.py [seconds]

Each run starts spectrum.py as its own process with a hidden window (AFX_HIDDEN), a temporary settings
file (AFX_STATE - your settings are untouched) and AFX_PERF (2 s warm-up, then measure, then quit).
It measures whatever is playing right now; the 'audio' column says whether sound was playing.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(renderer, fps, secs, mode_line=False, silent=False, minimised=False):
    tmp = Path(tempfile.mkdtemp(prefix="afx_perf_"))
    state, out = tmp / "state.json", tmp / "perf.json"
    state.write_text(json.dumps({"renderer": renderer, "fps": fps, "help_seen": True, "size": [1407, 840],
                                 "mode_line": mode_line, "res_i": 1}))
    env = {**os.environ, "AFX_HIDDEN": "1", "AFX_STATE": str(state), "AFX_PERF": f"{secs},{out}"}
    env.pop("SDL_VIDEODRIVER", None)
    if silent:
        env["AFX_SILENT"] = "1"
    if minimised:
        env["AFX_FORCE_OUT_OF_SIGHT"] = "1"
    subprocess.run([sys.executable, str(ROOT / "spectrum.py")], env=env, timeout=secs + 60,
                   capture_output=True, creationflags=0x08000000)
    return json.loads(out.read_text()) if out.exists() else None


if __name__ == "__main__":
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 6
    print(f"{'renderer':<10}{'setting':>9}{'real fps':>10}{'CPU (one core)':>16}{'audio':>8}")
    for renderer in ("cpu", "gpu"):
        for fps in (60, 30, 15):
            r = run(renderer, fps, secs)
            if r is None:
                print(f"{renderer:<10}{fps:>9}   (run failed)")
                continue
            print(f"{r['renderer']:<10}{fps:>9}{r['fps_real']:>10.1f}{r['cpu_pct']:>15.1f}%{'yes' if r['playing'] else 'no':>8}")
        r = run(renderer, 30, secs + 4, silent=True)        # +4 s: bars fall, then the app goes to rest
        if r:
            print(f"{r['renderer']:<10}{'idle':>9}{r['fps_real']:>10.1f}{r['cpu_pct']:>15.1f}%{'no':>8}")
        r = run(renderer, 30, secs, minimised=True)         # music may play: minimised must still rest
        if r:
            print(f"{r['renderer']:<10}{'minimised':>9}{r['fps_real']:>10.1f}{r['cpu_pct']:>15.1f}%{'-':>8}")
