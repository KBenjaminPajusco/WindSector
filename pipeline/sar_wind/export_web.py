#!/usr/bin/env python3
"""Export the Sentinel-1 climatology maps to the web app (public/data/sar/*.json).

Input: OUT_DIR of analyze.py (speedup_maps.json) and race_area.py (race_maps.json).
Schema: {step, lon[], lat[], sectors: {N|NE|…: {n, ratio[lat][lon] (null = no data)}}, source}
Usage: python3 pipeline/sar_wind/export_web.py --results OUT_DIR
"""
import argparse
import json
import math
import os

PUBLIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "public", "data", "sar")
SOURCE = "Copernicus Sentinel-1 (ESA) 2015-2021, CMOD5.N, direction ERA5 ; voir docs/sar_naples"


def clean(ratio, valid=None, min_valid=5):
    out = []
    for j, row in enumerate(ratio):
        r2 = []
        for i, v in enumerate(row):
            ok = v is not None and not (isinstance(v, float) and math.isnan(v))
            if ok and valid is not None and valid[j][i] < min_valid:
                ok = False
            r2.append(round(v, 3) if ok else None)
        out.append(r2)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", required=True)
    args = ap.parse_args()
    os.makedirs(PUBLIC, exist_ok=True)
    g = json.load(open(os.path.join(args.results, "speedup_maps.json")))
    step = round(g["lon"][1] - g["lon"][0], 4)
    gulf = dict(step=step, lon=g["lon"], lat=g["lat"], source=SOURCE,
                sectors={k: dict(n=v["n"], ratio=clean(v["ratio"], v.get("valid"))) for k, v in g["maps"].items()})
    json.dump(gulf, open(os.path.join(PUBLIC, "naples-gulf.json"), "w"), separators=(",", ":"))
    r = json.load(open(os.path.join(args.results, "race_maps.json")))
    race = dict(step=r["step"], lon=r["lon"], lat=r["lat"], source=SOURCE,
                sectors={k: dict(n=v["n"], ratio=clean(v["ratio"])) for k, v in r["maps"].items()})
    json.dump(race, open(os.path.join(PUBLIC, "naples-race.json"), "w"), separators=(",", ":"))
    print("ok", list(gulf["sectors"]), list(race["sectors"]))


if __name__ == "__main__":
    main()
