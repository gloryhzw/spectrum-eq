"""Where does the time go? cProfile of the real app (hidden window, temp settings) for N seconds.

    python tests\\profile_frame.py [gpu|cpu] [seconds]
"""
import cProfile
import json
import os
import pstats
import sys
import tempfile
from pathlib import Path

renderer = sys.argv[1] if len(sys.argv) > 1 else "gpu"
secs = sys.argv[2] if len(sys.argv) > 2 else "8"
tmp = Path(tempfile.mkdtemp(prefix="afx_prof_"))
(tmp / "state.json").write_text(json.dumps({"renderer": renderer, "fps": 30, "help_seen": True,
                                            "size": [1407, 840], "res_i": 1}))
os.environ.update(AFX_HIDDEN="1", AFX_STATE=str(tmp / "state.json"), AFX_PERF=f"{secs},{tmp / 'perf.json'}")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import spectrum  # noqa: E402

prof = cProfile.Profile()
prof.runcall(spectrum.main)
print(json.loads((tmp / "perf.json").read_text()))
st = pstats.Stats(prof)
st.sort_stats("cumulative").print_stats(r"spectrum.py|eq_ui.py|eq_core.py|menu_ui.py|gpu_render.py", 22)
st.sort_stats("tottime").print_stats(14)
