#!/usr/bin/env python3
"""Reference wind at each Sentinel-1 acquisition over the Gulf of Naples.

* ERA5 (ECMWF reanalysis, hourly, 0.25°) from Google's public ARCO-ERA5 Zarr store
  (gs://gcp-public-data-arco-era5, one global chunk per hour): u10/v10 bilinearly interpolated at the
  centre of the analysis box. Sentinel-1 passes at ≈ 05:05 and 16:57 UTC, so the nearest hour is used.
* METAR LIRN (Napoli-Capodichino airport, inland, 72 m) from the Iowa Environmental Mesonet.

Usage: python3 pipeline/sar_wind/fetch_wind.py --out DATA_DIR  (reads DATA_DIR/scenes/*.json)
Writes DATA_DIR/era5.json and DATA_DIR/metar_lirn.csv
"""
from __future__ import annotations

import argparse
import csv
import glob
import io
import json
import os
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import numcodecs
import numpy as np

ZARR = "https://storage.googleapis.com/gcp-public-data-arco-era5/ar/full_37-1h-0p25deg-chunk-1.zarr-v3/"
T0 = datetime(1900, 1, 1, tzinfo=timezone.utc)
LAT_C, LON_C = 40.71, 14.20  # centre of the analysis box
# grid: lat 90 -> -90 (0.25°), lon 0 -> 359.75
I0, J0 = int((90 - 40.75) / 0.25), int(14.0 / 0.25)


def get(url, tries=5):
    for k in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                return r.read()
        except Exception:  # noqa: BLE001
            if k == tries - 1:
                raise
            time.sleep(3 * (k + 1))


def era5_at(hour_idx):
    out = {}
    for var, short in (("10m_u_component_of_wind", "u"), ("10m_v_component_of_wind", "v")):
        raw = numcodecs.Blosc().decode(get(f"{ZARR}{var}/{hour_idx}.0.0"))
        a = np.frombuffer(raw, "<f4").reshape(721, 1440)
        out[short] = a[I0:I0 + 2, J0:J0 + 2].astype(float)  # [[40.75/14.0, 40.75/14.25], [40.5/…]]
    # bilinear weights
    fy = (40.75 - LAT_C) / 0.25
    fx = (LON_C - 14.0) / 0.25
    w = np.array([[(1 - fy) * (1 - fx), (1 - fy) * fx], [fy * (1 - fx), fy * fx]])
    u, v = float((out["u"] * w).sum()), float((out["v"] * w).sum())
    return dict(u10=u, v10=v, ws=float(np.hypot(u, v)), wdir=float((np.degrees(np.arctan2(-u, -v))) % 360),
                u_grid=out["u"].round(3).tolist(), v_grid=out["v"].round(3).tolist())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    files = glob.glob(os.path.join(args.out, "scenes", "*.json")) + glob.glob(os.path.join(args.out, "race", "*.json"))
    scenes = list({s["id"]: s for s in (json.load(open(f)) for f in files)}.values())
    era_path = os.path.join(args.out, "era5.json")
    era = json.load(open(era_path)) if os.path.exists(era_path) else {}

    def job(s):
        t = datetime.fromisoformat(s["time"].replace("Z", "+00:00"))
        h = round((t - T0).total_seconds() / 3600)
        try:
            return s["id"], dict(hour=h, **era5_at(h))
        except Exception as e:  # noqa: BLE001  (hour not yet in the store)
            return s["id"], dict(hour=h, error=str(e)[:100])

    todo = [s for s in scenes if s["id"] not in era or "error" in era[s["id"]]]
    print(f"ERA5: {len(todo)} scenes to fetch", flush=True)
    with ThreadPoolExecutor(8) as ex:
        for n, (sid, r) in enumerate(ex.map(job, todo), 1):
            era[sid] = r
            if n % 100 == 0:
                print(n, flush=True)
                json.dump(era, open(era_path, "w"))
    json.dump(era, open(era_path, "w"))

    # METAR Napoli-Capodichino
    rows = []
    for y in range(2015, datetime.now().year + 1):
        url = ("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station=LIRN&data=sknt&data=drct&data=gust"
               f"&year1={y}&month1=1&day1=1&year2={y + 1}&month2=1&day2=1&tz=Etc/UTC&format=onlycomma"
               "&latlon=no&missing=M&report_type=3")
        txt = get(url).decode()
        rows += list(csv.DictReader(io.StringIO(txt)))
        time.sleep(1)
    with open(os.path.join(args.out, "metar_lirn.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["valid", "sknt", "drct", "gust"])
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in w.fieldnames})
    print(f"METAR LIRN: {len(rows)} obs")


if __name__ == "__main__":
    main()
