Cache d'extraction Sentinel-1 (Naples, 2015-01 → 2021-10) pour reprendre sans tout retélécharger :

    mkdir -p DATA && tar xzf pipeline/sar_wind/cache/naples_s1_2015-2021.tgz -C DATA

Contient `scenes/` (golfe), `race/` (zone de course), `era5.json`, `s1_items.json`.
`extract_s1.py --out DATA` ne traite ensuite que les passages manquants.
