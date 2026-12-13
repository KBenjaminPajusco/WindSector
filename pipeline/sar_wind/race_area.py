#!/usr/bin/env python3
"""America's Cup race area (Castel dell'Ovo -> Posillipo): what Sentinel-1 can tell about the wind field.

Reads DATA_DIR/race/*.json (extract_s1.py --box 14.17,40.795,14.26,40.835 --buffer-km 0.4 --grid 0.004
--scenes-dir race) and DATA_DIR/era5.json. Each 0.004° (~400 m) cell is inverted with CMOD5.N using the
ERA5 direction; the field is then expressed as a ratio to the course median.

Outputs (OUT_DIR): race_metrics.json, fig_race_maps.png, fig_race_spread.png
Questions answered:
  * how much does the wind vary across the course on a given image (spread, left/right gradient)?
  * are these patterns repeatable for a given wind direction (correlation of each image with its sector mean)?
  * how far from the shore is the radar reliable?
"""
from __future__ import annotations

import argparse
import glob
import json
import os

import numpy as np

import cmod5n

SECTORS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
MS2KT = 1.943844


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--min-ws", type=float, default=4.0)
    args = ap.parse_args()
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    era = json.load(open(os.path.join(args.data, "era5.json")))
    scenes = [json.load(open(f)) for f in sorted(glob.glob(os.path.join(args.data, "race", "*.json")))]
    box, step = scenes[0]["box"], scenes[0]["grid_step"]
    ny, nx = len(scenes[0]["grid"]), len(scenes[0]["grid"][0])
    glat = box[1] + step * (np.arange(ny) + 0.5)
    glon = box[0] + step * (np.arange(nx) + 0.5)
    GLON, GLAT = np.meshgrid(glon, glat)
    sub_lon = [box[0] + (box[2] - box[0]) * (i + 0.5) / 3 for j in range(3) for i in range(3)]
    sub_lat = [box[1] + (box[3] - box[1]) * (j + 0.5) / 3 for j in range(3) for i in range(3)]

    recs = []
    for s in scenes:
        e = era.get(s["id"])
        if not e or "ws" not in e or e["ws"] < args.min_ws:
            continue
        g = np.array([[np.nan if v is None else v for v in r] for r in s["grid"]], float)
        inc = np.array([np.nan if x[1] is None else x[1] for x in s["sub"]])
        ok = np.isfinite(inc)
        if ok.sum() >= 3:
            A = np.c_[np.ones(ok.sum()), np.array(sub_lon)[ok], np.array(sub_lat)[ok]]
            coef, *_ = np.linalg.lstsq(A, inc[ok], rcond=None)
            inc_map = coef[0] + coef[1] * GLON + coef[2] * GLAT
        else:
            inc_map = np.full(g.shape, s["inc_mean"])
        phi = cmod5n.relative_dir(e["wdir"], s["look_az"])
        U = cmod5n.invert_fast(g, inc_map, np.full(g.shape, phi))
        if np.isfinite(U).sum() < 30:
            continue
        recs.append(dict(id=s["id"], time=s["time"], orbit=s["orbit_state"], ws=e["ws"], wdir=e["wdir"],
                         sector=SECTORS[int(((e["wdir"] + 22.5) % 360) // 45)], U=U))

    # cells persistently anomalous whatever the wind direction = land / quay / moored-boat contamination
    allr = np.stack([r["U"] / np.nanmedian(r["U"]) for r in recs])
    clim = np.nanmedian(allr, axis=0)
    iqr = np.subtract(*np.nanpercentile(allr, [75, 25], axis=0))
    bad = ~np.isfinite(clim) | (np.abs(clim - 1) > 0.08) | (iqr > 0.3)
    kx = 111.32 * np.cos(np.radians(40.815))
    X, Y = (GLON - GLON.mean()) * kx, (GLAT - GLAT.mean()) * 110.57  # km east / north
    for r in recs:
        U = np.where(bad, np.nan, r["U"])
        med = np.nanmedian(U)
        wd = np.radians(r["wdir"])
        right = X * np.cos(wd) - Y * np.sin(wd)  # to the right of a sailor facing the wind
        along = X * np.sin(wd) + Y * np.cos(wd)  # upwind
        m = np.isfinite(U)
        A = np.c_[np.ones(m.sum()), right[m], along[m]]
        c, *_ = np.linalg.lstsq(A, U[m], rcond=None)
        r.update(med=med, p10=np.nanpercentile(U, 10), p90=np.nanpercentile(U, 90), grad_right=c[1], grad_up=c[2],
                 ratio=U / med)
    clim_clean = np.nanmedian(np.stack([r["ratio"] for r in recs]), axis=0)

    out = {"n_images": len(recs), "min_era5_ws": args.min_ws, "cell_m": round(step * 111000),
           "cells_valid": int((~bad).sum()), "cells_masked_contaminated": int((bad & np.isfinite(clim)).sum())}
    spread_kt = np.array([(r["p90"] - r["p10"]) * MS2KT for r in recs])
    spread_pct = np.array([(r["p90"] - r["p10"]) / r["med"] * 100 for r in recs])
    gr = np.array([r["grad_right"] * MS2KT for r in recs])
    out["spread_p90_p10_kt"] = dict(median=float(np.median(spread_kt)), q25=float(np.percentile(spread_kt, 25)),
                                    q75=float(np.percentile(spread_kt, 75)))
    out["spread_p90_p10_pct"] = dict(median=float(np.median(spread_pct)))
    out["cross_gradient_kt_per_km"] = dict(median_abs=float(np.median(np.abs(gr))),
                                           q75_abs=float(np.percentile(np.abs(gr), 75)))
    # repeatability: correlation of each image's anomaly with the leave-one-out sector mean
    sect = {}
    for s in SECTORS:
        R = [r for r in recs if r["sector"] == s]
        if len(R) < 6:
            continue
        stack = np.stack([r["ratio"] for r in R])
        cors, cors_anom = [], []
        for k in range(len(R)):
            loo = np.nanmean(np.delete(stack, k, axis=0), axis=0)
            m = np.isfinite(loo) & np.isfinite(stack[k])
            if m.sum() > 20:
                cors.append(np.corrcoef(loo[m], stack[k][m])[0, 1])
                cors_anom.append(np.corrcoef(loo[m] - clim_clean[m], stack[k][m] - clim_clean[m])[0, 1])
        gsec = np.array([r["grad_right"] * MS2KT for r in R])
        sect[s] = dict(n=len(R), mean_ws_kt=float(np.mean([r["ws"] for r in R]) * MS2KT),
                       median_pattern_corr=float(np.nanmedian(cors)) if cors else None,
                       median_anomaly_corr=float(np.nanmedian(cors_anom)) if cors_anom else None,
                       share_right_stronger=float(np.mean(gsec > 0)),
                       mean_grad_right_kt_km=float(np.mean(gsec)),
                       ratio=np.nanmedian(stack, axis=0).round(3).tolist())
    out["sectors"] = {k: {kk: vv for kk, vv in v.items() if kk != "ratio"} for k, v in sect.items()}
    # distance to shore effect: ratio as a function of the distance to the nearest masked (land/buffer) cell
    valid = np.isfinite(clim)
    from scipy import ndimage as ndi
    # distance to the masked land/buffer (box edges are padded as water so they do not count)
    dist_km = ndi.distance_transform_edt(np.pad(valid, 1, constant_values=True))[1:-1, 1:-1] * step * 100 + 0.4
    prof = {}
    for d0, d1 in ((0, 0.6), (0.6, 1.0), (1.0, 1.5), (1.5, 2.5), (2.5, 9)):
        m = valid & (dist_km > d0) & (dist_km <= d1)
        if m.sum():
            prof[f"{d0}-{d1}km"] = dict(cells=int(m.sum()), median_ratio=float(np.nanmedian(allr[:, m])),
                                        iqr=float(np.subtract(*np.nanpercentile(allr[:, m], [75, 25]))))
    out["shore_distance_profile"] = prof
    json.dump(out, open(os.path.join(args.out, "race_metrics.json"), "w"), indent=1)
    json.dump(dict(lon=glon.round(4).tolist(), lat=glat.round(4).tolist(), step=step,
                   maps={k: dict(n=v["n"], ratio=v["ratio"]) for k, v in sect.items()}),
              open(os.path.join(args.out, "race_maps.json"), "w"))

    # figures
    land = None
    try:
        from shapely import wkt as swkt
        land = swkt.loads(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "land_naples.wkt")).read())
    except Exception:  # noqa: BLE001
        pass
    shown = [s for s in SECTORS if s in sect]
    fig, axs = plt.subplots(2, 4, figsize=(15, 6.5))
    for ax in axs.ravel():
        ax.set_axis_off()
    im = None
    for ax, s in zip(axs.ravel(), SECTORS):
        if s not in sect:
            continue
        ax.set_axis_on()
        im = ax.pcolormesh(glon, glat, np.array(sect[s]["ratio"], float), cmap="RdBu_r", vmin=0.8, vmax=1.2, shading="auto")
        if land is not None:
            for poly in getattr(land, "geoms", [land]):
                x, y = poly.exterior.xy
                ax.fill(x, y, color="#d9d4c7", lw=0.3, ec="#888")
        ax.set_xlim(box[0] - 0.01, box[2] + 0.01); ax.set_ylim(box[1] - 0.008, box[3] + 0.008)
        ax.set_aspect(1 / np.cos(np.radians(40.8)))
        # wind arrow
        wd = np.radians({"N": 0, "NE": 45, "E": 90, "SE": 135, "S": 180, "SW": 225, "W": 270, "NW": 315}[s])
        ax.annotate("", xy=(box[0] + 0.012 - 0.008 * np.sin(wd), box[3] - 0.004 - 0.006 * np.cos(wd)),
                    xytext=(box[0] + 0.012, box[3] - 0.004), arrowprops=dict(arrowstyle="->", lw=1.5))
        v = sect[s]
        ax.set_title(f"Vent de {s} · n={v['n']} · r={v['median_anomaly_corr']:.2f}", fontsize=9)
        ax.tick_params(labelsize=7)
    if im is not None:
        fig.colorbar(im, ax=axs, shrink=0.7, label="vent local / médiane du plan d'eau")
    fig.savefig(os.path.join(args.out, "fig_race_maps.png"), dpi=130); plt.close(fig)

    fig, axs = plt.subplots(1, 2, figsize=(11, 3.8))
    axs[0].hist(spread_kt, bins=np.arange(0, 12, 0.5), color="#2a6fdb")
    axs[0].set(xlabel="Écart P90 − P10 du vent sur le plan d'eau (kt)", ylabel="images")
    axs[1].hist(gr, bins=np.arange(-6, 6.1, 0.5), color="#e07b39")
    axs[1].set(xlabel="Gradient gauche→droite face au vent (kt/km)", ylabel="images")
    for ax in axs:
        ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout(); fig.savefig(os.path.join(args.out, "fig_race_spread.png"), dpi=150); plt.close(fig)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
