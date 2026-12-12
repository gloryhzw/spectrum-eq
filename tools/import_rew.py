"""Turn a REW / Equalizer APO filter-settings text file into AudioFilter EQ lines (eq.txt).

REW: EQ window > "Save filter settings to file" (any equaliser type that uses PK / LS / HS filters, e.g.
"Generic" or "Equalizer APO"). Equalizer APO config files use the same "Filter n: ON PK Fc ... Gain ... Q ..."
lines, so those work too. One file per speaker, or one for both.

    python tools\\import_rew.py filters.txt                  # print the eq.txt lines (both speakers)
    python tools\\import_rew.py left.txt --ch L right.txt --ch R
    python tools\\import_rew.py filters.txt --apply           # write them into eq.txt (backup: eq.txt.bak)

--apply keeps the file's other settings (preamp, HP / LP, FIR lines, bypass) and replaces its bands; the
Spectrum app picks the change up at once (auto preamp keeps boosts from clipping). Filters that are OFF,
0 dB or of a type the engine doesn't have (notch, all-pass, ...) are skipped with a note.
"""
import argparse
import re
import shutil
import sys
from pathlib import Path

CFG = Path(r"C:\ProgramData\AudioFilterEQ\eq.txt")

_NUM = r"(-?\d+(?:\.\d+)?)"
_LINE = re.compile(r"Filter\s*\d*\s*:\s*(ON|OFF)\s+([A-Z]+)(?:\s+\d+\s*dB)?\s+Fc\s+" + _NUM + r"\s*(k?)Hz"
                   r"(?:\s+Gain\s+" + _NUM + r"\s*dB)?(?:\s+Q\s+" + _NUM + r")?", re.I)
TYPES = {"PK": "peak", "PEQ": "peak", "LS": "lowshelf", "LSC": "lowshelf", "LSQ": "lowshelf",
         "HS": "highshelf", "HSC": "highshelf", "HSQ": "highshelf"}
SHELF_Q = 0.707                                  # REW's fixed-slope shelves: 12 dB/oct ~ Q 0.707


def parse_filters(text, ch=None):
    """[(eq.txt line, None) | (None, why skipped)] for every 'Filter n:' line in a REW / Equalizer APO file."""
    out = []
    for raw in text.splitlines():
        m = _LINE.search(raw)
        if not m:
            continue
        on, typ, fc, khz, gain, q = m.groups()
        f = float(fc) * (1000 if khz else 1)
        g = float(gain) if gain is not None else 0.0
        kind = TYPES.get(typ.upper())
        if on.upper() != "ON":
            out.append((None, f"off: {raw.strip()}"))
        elif kind is None:
            out.append((None, f"type {typ} not supported by the engine: {raw.strip()}"))
        elif abs(g) < 0.05:
            out.append((None, f"0 dB: {raw.strip()}"))
        else:
            qv = float(q) if q is not None else (SHELF_Q if kind != "peak" else 1.0)
            out.append((f"{kind} {f:.1f} {g:.2f} {qv:.3f}" + (f" {ch}" if ch else ""), None))
    return out


def merge(cfg_text, band_lines):
    """eq.txt with its bands replaced by band_lines; every other line (preamp, hp/lp, fir, bypass...) kept."""
    keep = [ln for ln in cfg_text.splitlines()
            if not re.match(r"\s*(peak|lowshelf|highshelf)\s", ln)]
    keep = [ln for ln in keep if not re.match(r"\s*layout\s", ln)] + ["layout 0"]   # parametric bands
    return "\n".join(keep + band_lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="+", help="filter-settings text file(s); put --ch L/R after a file for one speaker")
    ap.add_argument("--apply", action="store_true", help=f"write into {CFG} (backup .bak)")
    ap.add_argument("--cfg", default=str(CFG), help=argparse.SUPPRESS)
    # files and --ch can interleave: file --ch L file --ch R
    pairs, args = [], []
    it = iter(argv if argv is not None else sys.argv[1:])
    for a in it:
        if a == "--ch":
            if not pairs:
                ap.error("--ch must follow a file")
            pairs[-1] = (pairs[-1][0], next(it, "").upper())
        elif a.startswith("--"):
            args.append(a)
            if a == "--cfg":
                args.append(next(it, ""))
        else:
            pairs.append((a, None))
    opts = ap.parse_args(args + [p for p, _ in pairs])
    lines = []
    for path, ch in pairs:
        if ch not in (None, "L", "R"):
            ap.error(f"--ch {ch}: use L or R")
        res = parse_filters(Path(path).read_text(encoding="utf-8", errors="replace"), ch)
        if not res:
            print(f"{path}: no 'Filter n:' lines found", file=sys.stderr)
        for line, why in res:
            if line:
                lines.append(line)
            else:
                print(f"{path}: skipped {why}", file=sys.stderr)
    if not lines:
        sys.exit("nothing to import")
    if not opts.apply:
        print("\n".join(lines))
        return
    cfg = Path(opts.cfg)
    text = cfg.read_text(encoding="utf-8") if cfg.exists() else "autopreamp 1\n"
    if cfg.exists():
        shutil.copy2(cfg, cfg.with_name(cfg.name + ".bak"))
    tmp = cfg.with_name(cfg.name + ".tmp")
    tmp.write_text(merge(text, lines), encoding="utf-8")
    tmp.replace(cfg)                                 # one atomic change: the engine never reads half a file
    print(f"{len(lines)} band(s) written to {cfg} (previous version: {cfg.name}.bak)")


if __name__ == "__main__":
    main()
