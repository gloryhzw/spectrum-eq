"""Fit a parametric EQ that flattens a speaker's measured response (listening window) - output as
AudioFilter EQ presets + a before/after plot.

    python tools\\fit_speaker_eq.py measurement.csv --name "Contour 1.3 SE" --out-dir DIR

CSV columns: freq_hz, deg00_db [, deg15_db, deg30_db, ...] (empty cells allowed), e.g. from
tools\\digitize_arta.py. Method:
  * listening window = power average of the available 0..30 deg curves (missing 15 deg below 5 kHz is
    taken as equal to 0 deg - it hides behind it in the graph because they coincide);
  * 1/3-octave smoothing, so the EQ corrects tonal balance, not narrow angle-dependent notches;
  * target = flat at the 300 Hz - 3 kHz mean; correct 120 Hz - 16 kHz only; boosts <= +3 dB;
  * least-squares fit of N peak / shelf filters with the same maths the plug-in uses (eq_core).
"""
import argparse
import copy
import csv
import json
import sys
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eq_core as E  # noqa: E402

FS = 48000


def load(path):
    rows = list(csv.DictReader(open(path)))
    f = np.array([float(r["freq_hz"]) for r in rows])
    curves = {}
    for k in rows[0]:
        if k.endswith("_db"):
            curves[k[:-3]] = np.array([float(r[k]) if r[k] else np.nan for r in rows])
    return f, curves


def fill(f, y):
    ok = ~np.isnan(y)
    return np.interp(np.log(f), np.log(f[ok]), y[ok]) if ok.sum() > 2 else y


def smooth(f, y, frac=3):
    """1/frac-octave smoothing on a log axis (power average)."""
    lf = np.log2(f)
    p = 10 ** (y / 10)
    out = np.empty_like(y)
    for i, c in enumerate(lf):
        m = np.abs(lf - c) <= 0.5 / frac
        out[i] = 10 * np.log10(p[m].mean())
    return out


def fit(grid, err, n_bands, lo, hi):
    """Least-squares fit of n peak filters (+ a high shelf) to err (dB) on grid within [lo, hi]."""
    w = ((grid >= lo) & (grid <= hi)).astype(float)

    def model(params):
        eq = E.flat()
        k = 0
        for i in range(n_bands):
            f, g, q = params[k:k + 3]
            eq["bands"].append(E._band("peak", f, g, q))
            k += 3
        eq["bands"].append(E._band("highshelf", params[k], params[k + 1], 0.7))
        return E.response_db(eq, grid, FS, with_preamp=False), eq

    # start: peaks at the largest smoothed errors, spread over the range
    x0, lb, ub = [], [], []
    r = err.copy()
    for i in range(n_bands):
        j = int(np.argmax(np.abs(r) * w))
        f0, g0 = grid[j], float(np.clip(r[j], -6, 3))
        x0 += [f0, g0, 1.5]
        lb += [lo, -8, 0.5]
        ub += [hi, 3, 5]
        r -= g0 * np.exp(-((np.log2(grid / f0)) ** 2) / 0.18)
    x0 += [8000, 0.0]
    lb += [4000, -4]
    ub += [16000, 3]

    def resid(p):
        return (model(p)[0] - err) * w
    sol = least_squares(resid, x0, bounds=(lb, ub), x_scale=[100, 1, 1] * n_bands + [1000, 1])
    curve, eq = model(sol.x)
    # tidy: round, drop negligible bands
    for b in eq["bands"]:
        b["f"], b["g"], b["q"] = round(float(b["f"]), 1), round(float(b["g"]), 1), round(float(b["q"]), 2)
    eq["bands"] = [b for b in eq["bands"] if abs(b["g"]) >= 0.3]
    return eq


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--name", default="speaker")
    ap.add_argument("--out-dir", default=".")
    ap.add_argument("--bands", type=int, default=6)
    a = ap.parse_args()
    out = Path(a.out_dir)

    f, c = load(a.csv)
    on = fill(f, c["deg00"])
    angles = [on]
    if "deg15" in c:
        d15 = np.where(np.isnan(c["deg15"]) & (f < 5000), on, c["deg15"])
        angles.append(fill(f, d15))
    if "deg30" in c:
        angles.append(fill(f, c["deg30"]))
    lw = 10 * np.log10(np.mean([10 ** (y / 10) for y in angles], axis=0))
    # below the off-axis data (gated measurement starts ~230 Hz) the listening window = on-axis
    first_off = np.nanmin(np.where(~np.isnan(c.get("deg30", np.full_like(f, np.nan))), f, np.inf))
    lw = np.where(f < first_off, on, lw)

    grid = np.geomspace(20, 20000, 400)
    lw_g = np.interp(np.log(grid), np.log(f), smooth(f, lw, 3))
    on_g = np.interp(np.log(grid), np.log(f), smooth(f, on, 3))
    ref = lw_g[(grid >= 300) & (grid <= 3000)].mean()
    err = ref - lw_g                                   # what the EQ must add
    err = np.clip(err, -8, 3)                           # never boost more than 3 dB
    eq = fit(grid, err, a.bands, 120, 16000)
    eq["auto"] = True

    corr = E.response_db(eq, grid, FS, with_preamp=False)
    band = (grid >= 150) & (grid <= 16000)
    before = np.sqrt(np.mean((lw_g[band] - ref) ** 2))
    after = np.sqrt(np.mean((lw_g[band] + corr[band] - ref) ** 2))
    print(f"listening window, 150 Hz-16 kHz, deviation from flat (RMS): before {before:.2f} dB, after {after:.2f} dB")
    print(f"max |dev| before {np.max(np.abs(lw_g[band]-ref)):.2f} dB, after {np.max(np.abs(lw_g[band]+corr[band]-ref)):.2f} dB")
    print("EQ:")
    for b in eq["bands"]:
        print(f"  {b['type']:<9} {b['f']:>8.1f} Hz  {b['g']:+5.1f} dB  Q {b['q']:.2f}")
    print(f"  preamp (auto) {E.effective_preamp(eq):+.1f} dB")

    # bass extension variant: gentle shelf + protective high-pass, room dependent
    bass = copy.deepcopy(eq)
    bass["bands"].insert(0, E._band("lowshelf", 70.0, 3.0, 0.7))
    bass["hp"] = {"on": True, "f": 28.0, "slope": 24}

    presets = {"flat": eq, "flat_bass": bass}
    (out / f"{a.name}_eq.json").write_text(json.dumps(presets, indent=1))
    (out / f"{a.name}_eq.txt").write_text(E.to_text(eq))
    print("wrote", out / f"{a.name}_eq.json")

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(10, 5.2), dpi=110)
    ax.semilogx(grid, on_g - ref, color="#c0392b", lw=1, alpha=0.5, label="on-axis (1/3 oct)")
    ax.semilogx(grid, lw_g - ref, color="#444", lw=1.6, label="listening window, measured")
    ax.semilogx(grid, corr, color="#e67e22", lw=1.4, ls="--", label="EQ correction")
    ax.semilogx(grid, lw_g + corr - ref, color="#1e8449", lw=2.2, label="listening window + EQ")
    ax.semilogx(grid, E.response_db(bass, grid, FS, with_preamp=False) + lw_g - ref, color="#2471a3", lw=1,
                alpha=0.8, label="+ bass extension variant")
    ax.axvspan(120, 16000, color="#2ecc71", alpha=0.05)
    ax.set_xlim(20, 20000)
    ax.set_ylim(-15, 6)
    ax.set_xticks([20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000])
    ax.set_xticklabels(["20", "50", "100", "200", "500", "1k", "2k", "5k", "10k", "20k"])
    ax.grid(True, which="both", alpha=0.25)
    ax.set_ylabel("dB (0 = 300 Hz-3 kHz mean)")
    ax.set_title(f"{a.name}: correction to a flat listening window  (RMS dev {before:.1f} -> {after:.1f} dB, 150 Hz-16 kHz)")
    ax.legend(loc="lower center", ncol=3, fontsize=8)
    fig.tight_layout()
    fig.savefig(out / f"{a.name}_eq.png")
    print("wrote", out / f"{a.name}_eq.png")


if __name__ == "__main__":
    main()
