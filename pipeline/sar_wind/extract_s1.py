#!/usr/bin/env python3
"""Extract calibrated Sentinel-1 radar backscatter (sigma0 VV) over the Gulf of Naples.

Why radar: a C-band SAR "sees" the centimetric capillary waves raised by the wind on the water.
Their roughness drives the backscatter sigma0, so each Sentinel-1 image is an indirect wind
measurement on the whole plan d'eau (the physics behind ESA's own Level-2 OCN wind product).

Source: Microsoft Planetary Computer, collection `sentinel-1-grd` (anonymous STAC + SAS token),
IW GRDH, 10 m pixels, 2015 -> today, 4 relative orbits over Naples (≈ 05:00 and 17:00 UTC).

For each acquisition the script:
  1. reads the VV window covering the analysis box (radar geometry, located with the GCPs);
  2. averages DN² over 10×10 pixel blocks (≈ 100 m), removes thermal noise (range × azimuth noise LUT),
     calibrates with the sigmaNought LUT -> sigma0 (linear);
  3. masks land (Natural Earth 10 m, buffered 1.5 km) and keeps sea blocks inside the box;
  4. writes per-scene statistics: mean / median sigma0, incidence, radar look azimuth,
     3×3 sub-box means, wind-streak orientation (structure tensor) and a 0.01° gridded sigma0 map.

Usage: python3 pipeline/sar_wind/extract_s1.py --out DATA_DIR [--workers 6] [--limit N]
Needs: rasterio pystac-client planetary-computer shapely numpy scipy pyshp
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np

# Analysis box: open water of the Gulf of Naples (Posillipo / Sorrento / Capri / Procida).
BOX = (14.05, 40.64, 14.35, 40.78)  # lon_min, lat_min, lon_max, lat_max
SEARCH_BBOX = [14.10, 40.66, 14.30, 40.78]
BLOCK = 10  # 10 px × 10 m = 100 m blocks
COAST_BUFFER_KM = 1.5
GRID_STEP = 0.01  # degrees, for the stored sigma0 map
SCENES_DIR = "scenes"
HERE = os.path.dirname(os.path.abspath(__file__))


# ---------------------------------------------------------------- land mask
def build_sea_mask(land_wkt: str):
    """Boolean lookup raster (0.002°) of sea at > COAST_BUFFER_KM from the coast."""
    import shapely
    from shapely import wkt as swkt
    from shapely.affinity import scale

    land = swkt.loads(open(land_wkt).read())
    k = np.cos(np.radians(40.7))
    # buffer in a locally isotropic frame (x = lon·cos(lat))
    land_iso = scale(land, xfact=k, yfact=1.0, origin=(0, 0))
    land_buf = land_iso.buffer(COAST_BUFFER_KM / 111.0)
    step = 0.002
    lons = np.arange(BOX[0] - 0.05, BOX[2] + 0.05, step)
    lats = np.arange(BOX[1] - 0.05, BOX[3] + 0.05, step)
    LON, LAT = np.meshgrid(lons, lats)
    inland = shapely.contains_xy(land_buf, LON.ravel() * k, LAT.ravel()).reshape(LON.shape)
    return dict(lon0=lons[0], lat0=lats[0], step=step, sea=~inland)


def sea_lookup(mask, lon, lat):
    i = np.round((lat - mask["lat0"]) / mask["step"]).astype(int)
    j = np.round((lon - mask["lon0"]) / mask["step"]).astype(int)
    ok = (i >= 0) & (i < mask["sea"].shape[0]) & (j >= 0) & (j < mask["sea"].shape[1])
    out = np.zeros(lon.shape, bool)
    out[ok] = mask["sea"][i[ok], j[ok]]
    return out


# ---------------------------------------------------------------- XML helpers
def fetch(url, tries=4):
    for k in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                data = r.read()
            if b"<Error>" in data[:200]:
                raise RuntimeError(data[:200].decode(errors="replace"))
            return data
        except Exception:  # noqa: BLE001
            if k == tries - 1:
                raise
            time.sleep(5 * (k + 1))


def nums(el, cast=float):
    return np.array([cast(v) for v in el.text.split()])


def interp_vectors(vectors, rows, cols):
    """vectors: list of (line, pixels[], values[]) -> 2-D array on (rows × cols)."""
    vectors = sorted(vectors, key=lambda v: v[0])
    lines = np.array([v[0] for v in vectors], float)
    per_line = np.stack([np.interp(cols, v[1], v[2]) for v in vectors])  # (nl, ncols)
    out = np.empty((len(rows), len(cols)))
    for j in range(len(cols)):
        out[:, j] = np.interp(rows, lines, per_line[:, j])
    return out


def calibration_lut(xml, rows, cols):
    root = ET.fromstring(xml)
    vecs = []
    for v in root.iter("calibrationVector"):
        vecs.append((int(v.find("line").text), nums(v.find("pixel")), nums(v.find("sigmaNought"))))
    return interp_vectors(vecs, rows, cols)


def noise_lut(xml, rows, cols):
    root = ET.fromstring(xml)
    vecs = []
    for v in list(root.iter("noiseRangeVector")) + list(root.iter("noiseVector")):
        lut = v.find("noiseRangeLut")
        if lut is None:
            lut = v.find("noiseLut")
        vecs.append((int(v.find("line").text), nums(v.find("pixel")), nums(lut)))
    if not vecs:
        return np.zeros((len(rows), len(cols)))
    rng = interp_vectors(vecs, rows, cols)
    az = np.ones_like(rng)
    for v in root.iter("noiseAzimuthVector"):  # IPF >= 2.9 only
        c0, c1 = int(v.find("firstRangeSample").text), int(v.find("lastRangeSample").text)
        l0, l1 = int(v.find("firstAzimuthLine").text), int(v.find("lastAzimuthLine").text)
        lines, lut = nums(v.find("line")), nums(v.find("noiseAzimuthLut"))
        sel_c = (cols >= c0) & (cols <= c1)
        sel_r = (rows >= l0) & (rows <= l1)
        if sel_c.any() and sel_r.any():
            prof = np.interp(rows[sel_r], lines, lut) if len(lines) > 1 else np.full(sel_r.sum(), lut[0])
            az[np.ix_(sel_r, sel_c)] = prof[:, None]
    return rng * az


def product_info(xml, rows, cols):
    root = ET.fromstring(xml)
    heading = float(root.find(".//platformHeading").text)
    pts = [(int(p.find("line").text), int(p.find("pixel").text), float(p.find("incidenceAngle").text))
           for p in root.iter("geolocationGridPoint")]
    from scipy.interpolate import griddata
    pts = np.array(pts)
    R, C = np.meshgrid(rows, cols, indexing="ij")
    inc = griddata(pts[:, :2], pts[:, 2], (R, C), method="linear")
    ipf = root.find(".//productInformation")
    return heading, inc


# ---------------------------------------------------------------- streaks
def streak_orientation(logs, sea, jac):
    """Dominant wind-streak orientation (deg from north, modulo 180) via the gradient structure tensor.

    logs: log10 sigma0 on 100 m blocks (radar geometry); sea: bool mask; jac: 2×2 matrix mapping
    (d_row, d_col) in blocks to (east_km, north_km).
    """
    from scipy import ndimage as ndi

    x = np.where(sea, logs, np.nan)
    m = np.nanmedian(x)
    x = np.where(sea, x, m)
    w = ndi.gaussian_filter(sea.astype(float), 15)
    hp = x - ndi.gaussian_filter(x, 15) / np.maximum(w, 1e-3) * (w > 0)  # remove ≥ 1.5 km trends
    hp = np.where(sea, hp, 0)
    gr = ndi.gaussian_filter(hp, 2, order=(1, 0))
    gc = ndi.gaussian_filter(hp, 2, order=(0, 1))
    core = ndi.binary_erosion(sea, iterations=6)
    if core.sum() < 200:
        return np.nan, np.nan
    g = np.stack([gr[core], gc[core]])  # gradient in (row, col) per block
    # map gradients to geographic: a gradient is a covector -> transform with inverse transpose
    jinv_t = np.linalg.inv(jac).T
    ge = jinv_t @ g  # (d/d_east, d/d_north)
    mag = np.hypot(*ge)
    keep = mag < np.percentile(mag, 98)  # drop ships / slicks edges
    ex, ny = ge[0, keep], ge[1, keep]
    jxx, jyy, jxy = (ex * ex).sum(), (ny * ny).sum(), (ex * ny).sum()
    ang = 0.5 * np.arctan2(2 * jxy, jxx - jyy)  # gradient direction (math angle from east)
    coh = np.hypot(jxx - jyy, 2 * jxy) / (jxx + jyy)
    grad_bearing = (90 - np.degrees(ang)) % 180
    return float((grad_bearing + 90) % 180), float(coh)  # streaks ⟂ gradient


# ---------------------------------------------------------------- one scene
def process(item, mask, outdir):
    """Wrapper: retries with a fresh SAS token (they expire after ~1 h) and returns errors as text."""
    import planetary_computer as pc
    for attempt in range(3):
        try:
            return _process(item, mask, outdir)
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {str(e)[:150]}"
            try:
                pc.sas.TOKEN_CACHE.clear()  # force a new token
            except Exception:  # noqa: BLE001
                pass
            time.sleep(10 * (attempt + 1))
    return item["id"], "error:" + err


def _process(item, mask, outdir):
    import planetary_computer as pc
    import rasterio
    from rasterio.transform import GCPTransformer
    from rasterio.windows import Window

    sid = item["id"]
    out_json = os.path.join(outdir, SCENES_DIR, sid + ".json")
    if os.path.exists(out_json):
        return sid, "cached"
    a = {k: pc.sign(v["href"]) for k, v in item["assets"].items()}
    if "vv" not in a:
        return sid, "no-vv"
    with rasterio.open(a["vv"]) as ds:
        gcps, _ = ds.gcps
        with GCPTransformer(gcps) as t:
            lo = np.linspace(BOX[0], BOX[2], 9)
            la = np.linspace(BOX[1], BOX[3], 9)
            LO, LA = np.meshgrid(lo, la)
            r, c = t.rowcol(LO.ravel(), LA.ravel())
            r, c = np.array(r), np.array(c)
            r0, r1 = max(r.min() - 50, 0), min(r.max() + 50, ds.height)
            c0, c1 = max(c.min() - 50, 0), min(c.max() + 50, ds.width)
            if r1 - r0 < 200 or c1 - c0 < 200:
                return sid, "outside"
            r0 -= r0 % BLOCK
            c0 -= c0 % BLOCK
            h = (r1 - r0) // BLOCK * BLOCK
            w = (c1 - c0) // BLOCK * BLOCK
            dn = ds.read(1, window=Window(c0, r0, w, h)).astype(np.float64)
            nb_r, nb_c = h // BLOCK, w // BLOCK
            rows = r0 + BLOCK * np.arange(nb_r) + BLOCK / 2
            cols = c0 + BLOCK * np.arange(nb_c) + BLOCK / 2
            RR, CC = np.meshgrid(rows, cols, indexing="ij")
            xs, ys = t.xy(RR.ravel(), CC.ravel())
            lon = np.array(xs).reshape(RR.shape)
            lat = np.array(ys).reshape(RR.shape)
            # Jacobian (d_row, d_col in blocks) -> km east/north at the box centre
            rc, cc = t.rowcol([(BOX[0] + BOX[2]) / 2], [(BOX[1] + BOX[3]) / 2])
            rc, cc = rc[0], cc[0]
            (x0, x1, x2), (y0, y1, y2) = t.xy([rc, rc + BLOCK, rc], [cc, cc, cc + BLOCK])
    kx = 111.32 * np.cos(np.radians(40.72))
    jac = np.array([[(x1 - x0) * kx, (x2 - x0) * kx], [(y1 - y0) * 110.57, (y2 - y0) * 110.57]])

    valid = (dn > 0).reshape(nb_r, BLOCK, nb_c, BLOCK)
    p2 = (dn ** 2).reshape(nb_r, BLOCK, nb_c, BLOCK)
    nvalid = valid.sum(axis=(1, 3))
    dn2 = np.where(nvalid > BLOCK * BLOCK * 0.8, (p2 * valid).sum(axis=(1, 3)) / np.maximum(nvalid, 1), np.nan)

    cal = calibration_lut(fetch(a["schema-calibration-vv"]), rows, cols)
    noi = noise_lut(fetch(a["schema-noise-vv"]), rows, cols)
    heading, inc = product_info(fetch(a["schema-product-vv"]), rows, cols)
    s0_raw = dn2 / cal ** 2
    s0 = (dn2 - noi) / cal ** 2
    nesz = noi / cal ** 2

    inbox = (lon >= BOX[0]) & (lon <= BOX[2]) & (lat >= BOX[1]) & (lat <= BOX[3])
    sea = sea_lookup(mask, lon, lat) & inbox & np.isfinite(s0_raw)
    if sea.sum() < 150:
        return sid, f"too-few-sea({sea.sum()})"
    s0f = np.clip(s0, 1e-6, None)
    # ships, platforms and their sidelobes: very bright isolated blocks
    med = np.median(s0f[sea])
    sea &= s0f < 6 * med

    # 3×3 sub-boxes (row-major from south-west, like zone_grid in pipeline/zones.py)
    sub = []
    for j in range(3):
        for i in range(3):
            la0 = BOX[1] + (BOX[3] - BOX[1]) * j / 3
            lo0 = BOX[0] + (BOX[2] - BOX[0]) * i / 3
            m = sea & (lat >= la0) & (lat < la0 + (BOX[3] - BOX[1]) / 3) & (lon >= lo0) & (lon < lo0 + (BOX[2] - BOX[0]) / 3)
            sub.append([float(np.mean(s0f[m])) if m.sum() > 10 else None,
                        float(np.mean(inc[m])) if m.sum() > 10 else None, int(m.sum())])

    # gridded map 0.01°
    gi = np.floor((lat - BOX[1]) / GRID_STEP).astype(int)
    gj = np.floor((lon - BOX[0]) / GRID_STEP).astype(int)
    ny, nx = int(round((BOX[3] - BOX[1]) / GRID_STEP)), int(round((BOX[2] - BOX[0]) / GRID_STEP))
    acc = np.zeros((ny, nx)); cnt = np.zeros((ny, nx))
    ok = sea & (gi >= 0) & (gi < ny) & (gj >= 0) & (gj < nx)
    np.add.at(acc, (gi[ok], gj[ok]), s0f[ok]); np.add.at(cnt, (gi[ok], gj[ok]), 1)
    min_cnt = max(4, 0.25 * (GRID_STEP * 1110) * (GRID_STEP * 843))
    grid = np.where(cnt >= min_cnt, acc / np.maximum(cnt, 1), np.nan)

    orient, coh = streak_orientation(np.log10(s0f), sea, jac)
    look_az = (heading + 90) % 360  # right-looking SAR: azimuth from satellite to target
    p = item["properties"]
    res = dict(
        id=sid, time=p["datetime"], platform=p["platform"], orbit_state=p["sat:orbit_state"],
        rel_orbit=p["sat:relative_orbit"], heading=heading, look_az=look_az,
        n_sea=int(sea.sum()), inc_mean=float(np.mean(inc[sea])),
        s0_mean=float(np.mean(s0f[sea])), s0_median=float(np.median(s0f[sea])),
        s0_raw_mean=float(np.mean(s0_raw[sea])), nesz_mean=float(np.mean(nesz[sea])),
        s0_p10=float(np.percentile(s0f[sea], 10)), s0_p90=float(np.percentile(s0f[sea], 90)),
        cv=float(np.std(s0f[sea]) / np.mean(s0f[sea])),
        sub=sub, streak_deg=orient, streak_coh=coh, box=BOX, grid_step=GRID_STEP,
        grid=[[None if not np.isfinite(v) else round(float(v), 6) for v in row] for row in grid],
    )
    json.dump(res, open(out_json, "w"))
    if os.environ.get("S1_DEBUG"):
        np.savez_compressed(out_json[:-5] + ".npz", s0=s0f, sea=sea, lon=lon, lat=lat, inc=inc)
    return sid, "ok"


def main():
    global BOX, COAST_BUFFER_KM, GRID_STEP, SCENES_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--start", default="2015-01-01")
    ap.add_argument("--end", default="2026-12-31")
    ap.add_argument("--box", default="", help="lon_min,lat_min,lon_max,lat_max (default: central gulf)")
    ap.add_argument("--buffer-km", type=float, default=COAST_BUFFER_KM)
    ap.add_argument("--grid", type=float, default=GRID_STEP)
    ap.add_argument("--scenes-dir", default="scenes")
    args = ap.parse_args()
    if args.box:
        BOX = tuple(float(v) for v in args.box.split(","))
    COAST_BUFFER_KM, GRID_STEP, SCENES_DIR = args.buffer_km, args.grid, args.scenes_dir
    os.makedirs(os.path.join(args.out, SCENES_DIR), exist_ok=True)

    items_path = os.path.join(args.out, "s1_items.json")
    if not os.path.exists(items_path):
        import pystac_client
        cat = pystac_client.Client.open("https://planetarycomputer.microsoft.com/api/stac/v1")
        s = cat.search(collections=["sentinel-1-grd"], bbox=SEARCH_BBOX, datetime=f"{args.start}/{args.end}",
                       query={"sar:instrument_mode": {"eq": "IW"}})
        json.dump([i.to_dict() for i in s.items()], open(items_path, "w"))
    items = json.load(open(items_path))

    # keep, per pass, the slice whose footprint contains the whole box
    from shapely.geometry import box, shape
    b = box(*BOX)
    keep = {}
    for it in items:
        if "VV" not in it["properties"].get("sar:polarizations", []):
            continue
        if not shape(it["geometry"]).contains(b):
            continue
        key = (it["properties"]["datetime"][:13], it["properties"]["sat:relative_orbit"], it["properties"]["platform"])
        keep.setdefault(key, it)
    todo = sorted(keep.values(), key=lambda i: i["properties"]["datetime"])
    if args.limit:
        todo = todo[: args.limit]
    print(f"{len(items)} items, {len(todo)} passes fully covering the box", flush=True)

    mask = build_sea_mask(os.path.join(HERE, "land_naples.wkt"))
    stats = {}
    with ProcessPoolExecutor(args.workers) as ex:
        futs = {ex.submit(process, it, mask, args.out): it["id"] for it in todo}
        for n, f in enumerate(as_completed(futs), 1):
            try:
                sid, st = f.result()
            except Exception as e:  # noqa: BLE001
                sid, st = futs[f], "error"
                print(futs[f], "".join(traceback.format_exception_only(e)).strip(), file=sys.stderr, flush=True)
            if st.startswith("error:"):
                print(sid, st, file=sys.stderr, flush=True)
                st = "error"
            stats[st.split("(")[0]] = stats.get(st.split("(")[0], 0) + 1
            if n % 25 == 0 or n == len(todo):
                print(f"{n}/{len(todo)} {stats}", flush=True)


if __name__ == "__main__":
    main()
