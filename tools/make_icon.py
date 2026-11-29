"""Write spectrum.ico: the same picture as the tray / window icon (tray.icon_rgba), drawn natively at each
size (sharper than one image scaled down). Used by the desktop shortcut and the taskbar.

    python tools\\make_icon.py            -> spectrum.ico next to spectrum.py
"""
import io
import struct
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import tray  # noqa: E402

SIZES = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]       # 100-200 % scaling: small, taskbar, desktop


def build(path=ROOT / "spectrum.ico"):
    pngs = []
    for n in SIZES:
        buf = io.BytesIO()
        Image.fromarray(tray.icon_rgba(n)).save(buf, "PNG")
        pngs.append(buf.getvalue())
    out = struct.pack("<HHH", 0, 1, len(SIZES))         # ICONDIR: reserved, type 1 = icon, count
    offset = 6 + 16 * len(SIZES)
    for n, data in zip(SIZES, pngs):                    # ICONDIRENTRY (PNG-compressed entries, Vista+)
        out += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(out + b"".join(pngs))
    return path


if __name__ == "__main__":
    print(build())
