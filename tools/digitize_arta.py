"""Digitise frequency-response curves from an ARTA-style graph image (log f axis, linear dB axis).

    python tools\\digitize_arta.py graph.png out.csv --f 20 20000 --db 50 100 --curve deg00=255,0,0 ...

Axis calibration comes from the plot frame (first / last vertical grid line = --f range, first / last
horizontal grid line = --db range). For every pixel column the centre of the pixels matching a curve's
colour (within a tolerance) is taken; columns where the curve is hidden or ambiguous are left empty and
interpolated later by the user of the CSV. Accuracy is about +-0.2 dB on a 50 dB / 420 px axis.
"""
import argparse
import csv

import numpy as np
from PIL import Image


def grid_lines(mask, axis, min_frac):
    """Indices of rows (axis=1) / columns (axis=0) that are mostly grid-coloured."""
    frac = mask.mean(axis=axis)
    idx = np.nonzero(frac > min_frac)[0]
    groups, cur = [], [idx[0]] if len(idx) else []
    for i in idx[1:]:
        if i - cur[-1] <= 1:
            cur.append(i)
        else:
            groups.append(int(round(np.mean(cur))))
            cur = [i]
    if cur:
        groups.append(int(round(np.mean(cur))))
    return groups


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("out")
    ap.add_argument("--f", nargs=2, type=float, default=(20, 20000))
    ap.add_argument("--db", nargs=2, type=float, default=(50, 100))
    ap.add_argument("--curve", action="append", required=True, help="name=R,G,B")
    ap.add_argument("--tol", type=float, default=40)
    ap.add_argument("--exclude", action="append", default=[], help="x0,y0,x1,y1 pixel box to ignore (legend)")
    a = ap.parse_args()

    im = np.asarray(Image.open(a.image).convert("RGB")).astype(int)
    H, W, _ = im.shape
    dark = (im.sum(axis=2) < 600) & ~((im[:, :, 0] > 200) & (im[:, :, 1] < 80))      # grid + frame, not red
    # plot frame: the longest vertical / horizontal dark runs
    cols = grid_lines(dark[int(H * 0.1):int(H * 0.85), :], 0, 0.55)
    rows = grid_lines(dark[:, int(W * 0.15):int(W * 0.85)], 1, 0.55)
    x0, x1 = cols[0], cols[-1]
    y_top, y_bot = rows[0], rows[-1]
    (f0, f1), (db_lo, db_hi) = a.f, a.db
    print(f"frame x {x0}..{x1}  y {y_top}..{y_bot}  ({len(cols)} v-lines, {len(rows)} h-lines)")

    excl = [tuple(int(v) for v in e.split(",")) for e in a.exclude]
    names, data = [], {}
    for spec in a.curve:
        name, rgb = spec.split("=")
        col = np.array([int(v) for v in rgb.split(",")])
        hit = np.sqrt(((im - col) ** 2).sum(axis=2)) < a.tol
        for ex0, ey0, ex1, ey1 in excl:
            hit[ey0:ey1, ex0:ex1] = False
        hit[:y_top + 1, :] = False
        hit[y_bot:, :] = False
        ys = {}
        for x in range(x0 + 1, x1):
            yy = np.nonzero(hit[:, x])[0]
            if len(yy) and yy.max() - yy.min() < 12:          # one coherent trace in this column
                ys[x] = float(yy.mean())
        names.append(name)
        data[name] = ys
        print(f"{name}: {len(ys)} of {x1 - x0 - 1} columns")

    with open(a.out, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["freq_hz"] + [f"{n}_db" for n in names])
        for x in range(x0 + 1, x1):
            f = f0 * (f1 / f0) ** ((x - x0) / (x1 - x0))
            row = [f"{f:.2f}"]
            for n in names:
                y = data[n].get(x)
                row.append("" if y is None else f"{db_hi - (y - y_top) / (y_bot - y_top) * (db_hi - db_lo):.2f}")
            w.writerow(row)
    print("wrote", a.out)


if __name__ == "__main__":
    main()
