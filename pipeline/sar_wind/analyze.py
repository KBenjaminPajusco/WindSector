#!/usr/bin/env python3
"""Correlate Sentinel-1 radar backscatter over the Gulf of Naples with historical wind.

Inputs (from extract_s1.py and fetch_wind.py): DATA_DIR/scenes/*.json, era5.json, metar_lirn.csv
Outputs in OUT_DIR: dataset.csv, metrics.json, fig_*.png, speedup_maps.json

Models compared (cross-validated by year, target = ERA5 10 m wind at the pass):
  A. CMOD5.N physical GMF inverted with the ERA5 direction  (needs a direction, standard L2 approach)
  B. CMOD5.N inverted with no direction (azimuth-averaged GMF)  -> image-only
  C. Empirical Naples model: log U = linear(sigma0_dB, incidence, cos φ, cos 2φ)        (with direction)
  D. Empirical image-only model: log U = linear(sigma0_dB, incidence, sigma0_dB·incidence, texture)
  E. Gradient boosting on image features only (non-linear upper bound)
Plus: wind-streak orientation vs ERA5 direction, and the mean local wind speed-up map per wind sector.
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import os
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

import cmod5n

BOX = (14.05, 40.64, 14.35, 40.78)
GRID_STEP = 0.01
SECTORS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def load(data):
    scenes = [json.load(open(f)) for f in glob.glob(os.path.join(data, "scenes", "*.json"))]
    era = json.load(open(os.path.join(data, "era5.json")))
    rows, grids = [], {}
    for s in scenes:
        e = era.get(s["id"], {})
        if "ws" not in e:
            continue
        t = pd.Timestamp(s["time"]).tz_convert("UTC")
        rows.append(dict(id=s["id"], time=t, platform=s["platform"], orbit=s["orbit_state"], rel_orbit=s["rel_orbit"],
                         look_az=s["look_az"], inc=s["inc_mean"], s0=s["s0_mean"], s0_med=s["s0_median"],
                         s0_p10=s["s0_p10"], s0_p90=s["s0_p90"], cv=s["cv"], nesz=s["nesz_mean"],
                         streak=s["streak_deg"], coh=s["streak_coh"], era_ws=e["ws"], era_dir=e["wdir"],
                         sub=s["sub"]))
        grids[s["id"]] = np.array([[np.nan if v is None else v for v in r] for r in s["grid"]], float)
    df = pd.DataFrame(rows).sort_values("time").reset_index(drop=True)

    # METAR LIRN: nearest obs within 35 min + afternoon (11-15 UTC) mean of the same day
    m = pd.read_csv(os.path.join(data, "metar_lirn.csv"), na_values=["M"])
    m["valid"] = pd.to_datetime(m["valid"], utc=True)
    m = m.dropna(subset=["sknt"]).sort_values("valid")
    m["ws"] = m["sknt"] * 0.514444
    near = pd.merge_asof(df[["time"]].reset_index(), m[["valid", "ws", "drct"]], left_on="time", right_on="valid",
                         direction="nearest", tolerance=pd.Timedelta("35min"))
    df["metar_ws"] = near["ws"].values
    df["metar_dir"] = near["drct"].values
    m["day"] = m["valid"].dt.floor("D")
    aft = m[(m["valid"].dt.hour >= 11) & (m["valid"].dt.hour <= 15)].groupby("day")["ws"].agg(["mean", "max"])
    day = df["time"].dt.floor("D")
    df["metar_aft_mean"] = aft["mean"].reindex(day).values
    df["metar_aft_max"] = aft["max"].reindex(day).values
    return df, grids


def circ_diff(a, b, period=360.0):
    return (np.asarray(a) - np.asarray(b) + period / 2) % period - period / 2


def scores(pred, obs):
    ok = np.isfinite(pred) & np.isfinite(obs)
    p, o = pred[ok], obs[ok]
    return dict(n=int(ok.sum()), bias=float(np.mean(p - o)), rmse=float(np.sqrt(np.mean((p - o) ** 2))),
                mae=float(np.mean(np.abs(p - o))), r=float(np.corrcoef(p, o)[0, 1]),
                r2=float(1 - np.sum((p - o) ** 2) / np.sum((o - o.mean()) ** 2)))


def iso_gmf_invert(s0, inc):
    """Invert the azimuth-averaged CMOD5.N (unknown direction)."""
    U = cmod5n._U
    out = np.full(len(s0), np.nan)
    phis = np.arange(0, 360, 10.0)
    for k, (s, i) in enumerate(zip(s0, inc)):
        if not (np.isfinite(s) and s > 0):
            continue
        tab = 10 * np.log10(cmod5n.sigma0(U[:, None], i, phis[None, :]).mean(axis=1))
        out[k] = np.interp(10 * np.log10(s), np.maximum.accumulate(tab), U)
    return out


def cv_by_year(df, feats, target, model_factory, transform=np.log, inverse=np.exp):
    from sklearn.model_selection import GroupKFold
    X = df[feats].values
    y = transform(df[target].values)
    pred = np.full(len(df), np.nan)
    groups = df["time"].dt.year.values
    for tr, te in GroupKFold(n_splits=min(5, len(set(groups)))).split(X, y, groups):
        mdl = model_factory().fit(X[tr], y[tr])
        pred[te] = inverse(mdl.predict(X[te]))
    full = model_factory().fit(X, y)
    return pred, full


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.linear_model import LinearRegression

    df, grids = load(args.data)
    df["phi"] = cmod5n.relative_dir(df["era_dir"], df["look_az"])
    df["s0_db"] = 10 * np.log10(df["s0"])
    df["sector"] = [SECTORS[int(((d + 22.5) % 360) // 45)] for d in df["era_dir"]]
    df["year"] = df["time"].dt.year
    df["hour_local"] = (df["time"].dt.hour + 1)  # CET (approx.)
    df["month"] = df["time"].dt.month
    # quality: drop the ERA5 calms (< 1 m/s) from the target log-fits but keep them in plots
    base = df[(df["era_ws"] >= 1.0) & df["s0"].gt(0)].copy()

    # ---------------- A/B physical
    df["U_cmod_dir"] = cmod5n.invert(df["s0"].values, df["inc"].values, df["phi"].values)
    df["U_cmod_iso"] = iso_gmf_invert(df["s0"].values, df["inc"].values)
    base = df.loc[base.index].copy()

    # ---------------- C/D/E empirical (CV by year)
    base["cos1"] = np.cos(np.radians(base["phi"]))
    base["cos2"] = np.cos(np.radians(2 * base["phi"]))
    base["sxi"] = base["s0_db"] * (base["inc"] - 37)
    base["p90p10"] = 10 * np.log10(base["s0_p90"] / base["s0_p10"])
    featsC = ["s0_db", "inc", "sxi", "cos1", "cos2"]
    featsD = ["s0_db", "inc", "sxi", "p90p10", "cv"]
    base["U_emp_dir"], mC = cv_by_year(base, featsC, "era_ws", LinearRegression)
    base["U_emp_img"], mD = cv_by_year(base, featsD, "era_ws", LinearRegression)
    base["U_gbm_img"], _ = cv_by_year(base, featsD + ["look_az"], "era_ws",
                                      lambda: HistGradientBoostingRegressor(max_depth=3, learning_rate=0.05, max_iter=300))
    # calibrated CMOD (linear rescale fitted by CV)
    base["U_cmod_cal"], mA = cv_by_year(base.assign(u=base["U_cmod_dir"]), ["u"], "era_ws", LinearRegression,
                                        transform=lambda x: x, inverse=lambda x: x)

    models = {
        "A_cmod5n_avec_direction": "U_cmod_dir",
        "A2_cmod5n_recalibre": "U_cmod_cal",
        "B_cmod5n_sans_direction": "U_cmod_iso",
        "C_empirique_avec_direction": "U_emp_dir",
        "D_empirique_image_seule": "U_emp_img",
        "E_boosting_image_seule": "U_gbm_img",
    }
    metrics = {"n_scenes_total": int(len(df)), "n_used": int(len(base)),
               "period": [str(df["time"].min().date()), str(df["time"].max().date())],
               "per_orbit": {f"{k[0]}-{k[1]}": int(v) for k, v in df.groupby(["orbit", "rel_orbit"]).size().items()}}
    metrics["vs_era5"] = {k: scores(base[v].values, base["era_ws"].values) for k, v in models.items()}
    mm = base.dropna(subset=["metar_ws"])
    metrics["vs_metar_lirn"] = {k: scores(mm[v].values, mm["metar_ws"].values) for k, v in models.items()}
    metrics["vs_metar_lirn"]["ERA5"] = scores(mm["era_ws"].values, mm["metar_ws"].values)
    ma = base.dropna(subset=["metar_aft_mean"])
    desc = ma[ma["orbit"] == "descending"]  # morning pass -> afternoon of the same day
    metrics["morning_pass_vs_afternoon_metar"] = {
        "sar_A2": scores(desc["U_cmod_cal"].values, desc["metar_aft_mean"].values),
        "era5_at_pass": scores(desc["era_ws"].values, desc["metar_aft_mean"].values),
        "metar_at_pass": scores(desc["metar_ws"].values, desc["metar_aft_mean"].values),
    }
    corr = {}
    for v in ["s0_db", "U_cmod_dir", "U_cmod_iso"]:
        corr[v] = float(np.corrcoef(base[v], base["era_ws"])[0, 1])
    metrics["pearson_vs_era5"] = corr
    metrics["coef_C"] = dict(zip(["intercept"] + featsC, [float(mC.intercept_)] + [float(c) for c in mC.coef_]))
    metrics["coef_D"] = dict(zip(["intercept"] + featsD, [float(mD.intercept_)] + [float(c) for c in mD.coef_]))
    metrics["coef_A2"] = {"intercept": float(mA.intercept_), "slope": float(mA.coef_[0])}

    # by wind class / orbit
    bins = [1, 3, 5, 8, 12, 30]
    base["cls"] = pd.cut(base["era_ws"], bins)
    metrics["A2_by_wind_class"] = {str(k): scores(g["U_cmod_cal"].values, g["era_ws"].values)
                                   for k, g in base.groupby("cls", observed=True) if len(g) > 10}
    metrics["A2_by_orbit"] = {f"{k[0]}-{k[1]}": scores(g["U_cmod_cal"].values, g["era_ws"].values)
                              for k, g in base.groupby(["orbit", "rel_orbit"])}

    # ---------------- direction from streaks (mod 180°)
    st = base[(base["era_ws"] >= 4) & base["streak"].notna()].copy()
    st["dir_err"] = circ_diff(st["streak"], st["era_dir"], 180)
    dirres = {}
    for thr in [0.0, 0.1, 0.2, 0.3]:
        g = st[st["coh"] >= thr]
        if len(g) > 10:
            dirres[f"coh>={thr}"] = dict(n=int(len(g)), median_abs_err=float(np.median(np.abs(g["dir_err"]))),
                                         within_30deg=float(np.mean(np.abs(g["dir_err"]) <= 30)))
    dirres["random_expectation_median_abs_err"] = 45.0
    metrics["streak_direction"] = dirres

    # ---------------- speed-up maps per sector (CMOD5.N per 0.01° cell, ERA5 direction)
    ny, nx = int(round((BOX[3] - BOX[1]) / GRID_STEP)), int(round((BOX[2] - BOX[0]) / GRID_STEP))
    glat = BOX[1] + GRID_STEP * (np.arange(ny) + 0.5)
    glon = BOX[0] + GRID_STEP * (np.arange(nx) + 0.5)
    GLON, GLAT = np.meshgrid(glon, glat)
    sub_lon = [BOX[0] + (BOX[2] - BOX[0]) * (i + 0.5) / 3 for j in range(3) for i in range(3)]
    sub_lat = [BOX[1] + (BOX[3] - BOX[1]) * (j + 0.5) / 3 for j in range(3) for i in range(3)]
    acc = {s: [] for s in SECTORS}
    for _, r in base[base["era_ws"] >= 4].iterrows():
        g = grids.get(r["id"])
        sub_inc = np.array([np.nan if x[1] is None else x[1] for x in r["sub"]])
        ok = np.isfinite(sub_inc)
        if g is None or ok.sum() < 6:
            continue
        A = np.c_[np.ones(ok.sum()), np.array(sub_lon)[ok], np.array(sub_lat)[ok]]
        coef, *_ = np.linalg.lstsq(A, sub_inc[ok], rcond=None)
        inc_map = coef[0] + coef[1] * GLON + coef[2] * GLAT
        U = cmod5n.invert_fast(g, inc_map, np.full(g.shape, r["phi"]))
        if np.isfinite(U).sum() < 100:
            continue
        acc[r["sector"]].append(U / np.nanmedian(U))
    maps = {}
    for s, L in acc.items():
        if len(L) >= 5:
            st_ = np.stack(L)
            maps[s] = dict(n=len(L), ratio=np.nanmedian(st_, axis=0).round(3).tolist(),
                           valid=np.isfinite(st_).sum(axis=0).tolist())
    json.dump(dict(lon=glon.round(3).tolist(), lat=glat.round(3).tolist(), maps=maps),
              open(os.path.join(args.out, "speedup_maps.json"), "w"))
    metrics["speedup_sectors"] = {s: v["n"] for s, v in maps.items()}

    json.dump(metrics, open(os.path.join(args.out, "metrics.json"), "w"), indent=1, default=float)
    cols = ["id", "time", "platform", "orbit", "rel_orbit", "look_az", "inc", "s0", "s0_db", "cv", "nesz", "streak", "coh",
            "era_ws", "era_dir", "phi", "metar_ws", "metar_dir", "metar_aft_mean", "metar_aft_max"]
    out = df[cols].join(base[["U_cmod_dir", "U_cmod_cal", "U_cmod_iso", "U_emp_dir", "U_emp_img", "U_gbm_img"]]
                        .drop(columns=["U_cmod_dir"]), how="left")
    out["U_cmod_dir"] = df["U_cmod_dir"]
    out.to_csv(os.path.join(args.out, "dataset.csv"), index=False, float_format="%.5g")

    # ---------------- figures
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
    c1, c2 = "#2a6fdb", "#e07b39"
    # 1. sigma0 vs ERA5 wind with CMOD5.N curves
    fig, ax = plt.subplots(figsize=(7, 4.5))
    for orb, col in (("descending", c1), ("ascending", c2)):
        g = base[base["orbit"] == orb]
        ax.scatter(g["era_ws"], g["s0_db"], s=8, alpha=0.5, color=col, label=f"{orb} ({len(g)})")
    u = np.linspace(0.5, 18, 100)
    for ph, ls in ((0, "-"), (90, ":"), (180, "--")):
        ax.plot(u, 10 * np.log10(cmod5n.sigma0(u, base["inc"].median(), ph)), "k", ls=ls, lw=1,
                label=f"CMOD5.N θ={base['inc'].median():.0f}° φ={ph}°")
    ax.set(xlabel="Vent ERA5 à 10 m (m/s)", ylabel="σ0 VV moyen baie (dB)", ylim=(-32, -2))
    ax.legend(fontsize=8, frameon=False)
    fig.tight_layout(); fig.savefig(os.path.join(args.out, "fig_sigma0_vs_wind.png"), dpi=150); plt.close(fig)

    # 2. predicted vs ERA5 for A2 and D
    fig, axs = plt.subplots(1, 3, figsize=(12, 4), sharex=True, sharey=True)
    for ax, (name, col) in zip(axs, [("A2_cmod5n_recalibre", "U_cmod_cal"), ("D_empirique_image_seule", "U_emp_img"),
                                     ("E_boosting_image_seule", "U_gbm_img")]):
        sc = metrics["vs_era5"][name]
        ax.scatter(base["era_ws"], base[col], s=6, alpha=0.4, color=c1)
        ax.plot([0, 18], [0, 18], "k", lw=0.8)
        ax.set_title(f"{name}\nRMSE {sc['rmse']:.2f} m/s · r={sc['r']:.2f}", fontsize=9)
        ax.set_xlabel("ERA5 (m/s)")
    axs[0].set_ylabel("Vent déduit de l'image (m/s)")
    axs[0].set_xlim(0, 18); axs[0].set_ylim(0, 18)
    fig.tight_layout(); fig.savefig(os.path.join(args.out, "fig_pred_vs_era5.png"), dpi=150); plt.close(fig)

    # 3. streak direction error histogram
    fig, ax = plt.subplots(figsize=(6, 3.5))
    for thr, col in ((0.0, "#bbb"), (0.2, c1)):
        g = st[st["coh"] >= thr]
        ax.hist(g["dir_err"], bins=np.arange(-90, 91, 10), color=col, alpha=0.8, label=f"cohérence ≥ {thr} (n={len(g)})")
    ax.set(xlabel="Orientation des stries − direction ERA5 (°, modulo 180)", ylabel="scènes")
    ax.legend(frameon=False, fontsize=8)
    fig.tight_layout(); fig.savefig(os.path.join(args.out, "fig_streak_dir.png"), dpi=150); plt.close(fig)

    # 4. speed-up maps
    land = None
    try:
        from shapely import wkt as swkt
        land = swkt.loads(open(os.path.join(os.path.dirname(__file__), "land_naples.wkt")).read())
    except Exception:  # noqa: BLE001
        pass
    secs = [s for s in SECTORS if s in maps]
    if secs:
        fig, axs = plt.subplots(2, 4, figsize=(14, 6.2))
        for ax in axs.ravel():
            ax.set_axis_off()
        for ax, s in zip(axs.ravel(), SECTORS):
            if s not in maps:
                continue
            ax.set_axis_on()
            R = np.array(maps[s]["ratio"], float)
            im = ax.pcolormesh(glon, glat, R, cmap="RdBu_r", vmin=0.75, vmax=1.25, shading="auto")
            if land is not None:
                for poly in getattr(land, "geoms", [land]):
                    x, y = poly.exterior.xy
                    ax.fill(x, y, color="#d9d4c7", lw=0.3, ec="#888")
            ax.set_xlim(BOX[0] - 0.03, BOX[2] + 0.03); ax.set_ylim(BOX[1] - 0.03, BOX[3] + 0.04)
            ax.set_aspect(1 / np.cos(np.radians(40.7)))
            ax.set_title(f"Vent de {s} (n={maps[s]['n']})", fontsize=9)
            ax.tick_params(labelsize=7)
        fig.colorbar(im, ax=axs, shrink=0.7, label="vent local / médiane baie")
        fig.savefig(os.path.join(args.out, "fig_speedup_maps.png"), dpi=130); plt.close(fig)

    print(json.dumps({k: metrics[k] for k in ["n_scenes_total", "n_used", "vs_era5", "vs_metar_lirn",
                                                "morning_pass_vs_afternoon_metar", "streak_direction", "pearson_vs_era5"]},
                     indent=1, default=float))


if __name__ == "__main__":
    main()
