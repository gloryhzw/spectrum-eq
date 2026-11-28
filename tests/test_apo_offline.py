"""The plug-in DLL, loaded in-process by apo/test_host.exe (no Windows audio involved): accuracy against
scipy, bypass, CPU cost, glitch-free live changes and COM aggregation - see apo/test_apo.py."""
import subprocess
import sys
from pathlib import Path

import pytest

APO = Path(__file__).resolve().parents[1] / "apo"


@pytest.mark.skipif(not (APO / "test_host.exe").exists(), reason="run apo\\build.cmd first")
def test_apo_offline_suite():
    r = subprocess.run([sys.executable, str(APO / "test_apo.py")], capture_output=True, text=True, timeout=300)
    out = r.stdout + r.stderr
    assert "PASS" in out and "FAIL" not in out, out[-3000:]
    assert "CLASS_E_NOAGGREGATION 80040110" in out and "outer ref back to 1" in out, out[-3000:]
