# Golfe de Naples : images satellite × vent historique

**Question.** Peut-on relier mathématiquement les images satellite du plan d'eau de Naples
aux conditions de vent du jour ? Et sur la zone de course de la Coupe de l'America
(Castel dell'Ovo → Posillipo), les données sont-elles assez précises pour une régate ?

**Réponse courte.**
- **Oui pour la force du vent.** Le radar Sentinel-1 voit la rugosité de l'eau. Un modèle physique
  (CMOD5.N) recalé sur Naples redonne le vent ERA5 à **±1,5 m/s (≈ 3 kt) RMSE, r = 0,80**,
  sur 783 images de 2015 à 2021.
- **Non pour la direction fine.** L'orientation des stries de vent donne la direction à
  ±27–30° près (médiane), avec une ambiguïté de 180°.
- **Pour une régate : utile en climatologie, insuffisant en tactique.** Il n'y a que 2 images
  par jour, vers 6 h et 18 h, jamais pendant les courses. La maille fiable fait environ 400 m,
  la bande côtière de moins de 1 km est contaminée, et la précision (≈ 3 kt, ±30°) reste loin
  du besoin d'un tacticien (< 1 kt, quelques degrés). En revanche, les cartes moyennes montrent
  des structures récurrentes exploitables, comme la **dévente de 10 à 15 % le long de Posillipo
  par vent d'ouest à sud-ouest**.

## Données

| | Source | Détail |
|---|---|---|
| Images | Sentinel-1 IW GRDH, VV, 10 m (Microsoft Planetary Computer, accès anonyme) | 856 passages du 11/01/2015 au 25/10/2021 (orbites 22 et 124 descendantes vers 05:05 UTC, orbite 44 ascendante vers 16:57 UTC) |
| Vent de référence | ERA5 horaire 0,25° (ARCO-ERA5, Google Cloud public) | u10/v10 interpolés au centre du golfe (40,71 N, 14,20 E), heure la plus proche du passage |
| Vent mesuré | METAR LIRN (Capodichino), Iowa Environmental Mesonet | Observation la plus proche à ± 35 min, plus la moyenne de l'après-midi (11 h à 15 h UTC) |

Les images après octobre 2021 n'ont pas pu être téléchargées : le service de jetons d'accès du
Planetary Computer a renvoyé une erreur 403 sur toutes les requêtes en cours d'extraction.
Relancer `extract_s1.py` reprend là où le traitement s'est arrêté (les scènes déjà faites sont
mises en cache).

## Méthode

1. **Image → σ0.** Fenêtre VV autour du golfe localisée par les GCP. On moyenne le DN² par blocs
   de 100 m, on retire le bruit thermique (LUT distance × azimut), puis on calibre avec la LUT
   sigmaNought. On masque la terre (Natural Earth 10 m, tampon de 1,5 km) ainsi que les navires
   (blocs plus de 6 fois au-dessus de la médiane).
2. **Modèles.** Tous sont validés en croisé par année : on entraîne sur certaines années et on
   teste sur les autres.
   - A : CMOD5.N (fonction physique ESA/ECMWF) inversée avec la direction ERA5.
   - A2 : A recalé linéairement sur Naples, `U = 0,70 · U_CMOD + 0,45`.
   - B : CMOD5.N sans direction (moyenne azimutale), à partir de l'image seule.
   - C et D : régression empirique de log U sur σ0 (dB), l'incidence et, selon le cas,
     cos φ / cos 2φ (C) ou la texture de l'image (D).
   - E : gradient boosting sur les seules variables image.
3. **Direction.** Orientation des stries de vent (tenseur de structure des gradients), comparée
   à la direction ERA5 modulo 180°.
4. **Cartes.** Inversion CMOD5.N par maille (0,01° sur le golfe, 0,004° ≈ 440 m sur la zone de
   course), rapportée à la médiane de l'image, puis médiane par secteur de vent (ERA5 ≥ 4 m/s).

## Résultats

![σ0 vs vent](fig_sigma0_vs_wind.png)

| Modèle (vs ERA5, n = 783) | Biais m/s | RMSE m/s | r |
|---|---|---|---|
| A : CMOD5.N + direction | +1,13 | 2,07 | 0,80 |
| **A2 : CMOD5.N recalé Naples** | **0,01** | **1,52** | **0,80** |
| B : CMOD5.N sans direction | +0,98 | 1,94 | 0,81 |
| C : empirique + direction | −0,42 | 1,73 | 0,78 |
| D : empirique, image seule | −0,40 | 1,74 | 0,76 |
| E : boosting, image seule | −0,21 | 1,55 | 0,79 |

![prédiction vs ERA5](fig_pred_vs_era5.png)

- **Erreur selon la force du vent (A2).** Elle vaut 1,15 m/s entre 3 et 5 m/s et 1,5 m/s entre
  5 et 8 m/s. Au-dessus de 8 m/s, le modèle sous-estime de 1,8 m/s ; c'est aussi la zone où
  ERA5 est le moins fiable.
- **Sous 3 m/s,** le radar sature au plancher de bruit et le lien devient faible (r = 0,16).
- **CMOD5.N brut donne +1,1 m/s de plus qu'ERA5.** ERA5, avec sa maille de 0,25°, sous-estime
  connu le vent près des côtes. Une partie de l'« erreur » vient donc de la référence elle-même.
- **Face aux mesures de Capodichino** (aéroport à l'intérieur des terres, abrité), tout est
  biaisé, ERA5 compris (RMSE 2,5 m/s). L'image seule (modèle D) fait mieux qu'ERA5 : RMSE
  1,9 m/s.
- **Prévision de l'après-midi.** L'image de 6 h prédit mal le vent moyen de 13 h à 17 h
  (r ≈ 0,4). Elle ne fait pas mieux qu'ERA5 ou le METAR du matin : le régime de brise de mer
  n'est pas encore installé.
- **Direction par les stries.** Erreur absolue médiane de 27° (cohérence ≥ 0,2) contre 45° pour
  un tirage au hasard ; 56 % des cas sont à moins de 30°.

![stries](fig_streak_dir.png)

### Cartes du golfe : vent local / médiane, par secteur

![speed-up golfe](fig_speedup_maps.png)

Par vent de nord-est (le plus fréquent dans l'échantillon), le vent est fortement déventé le
long de la côte napolitaine et accélère au large, vers Sorrente et Castellammare (+20 à 25 %).
C'est un effet de fetch et de sortie de vallée.

## Zone de course de la Coupe de l'America (Castel dell'Ovo → Posillipo)

Extraction dédiée : boîte 14,17–14,26 E / 40,795–40,835 N, tampon côtier de 0,4 km, maille de
440 m, 403 images avec un vent ERA5 ≥ 4 m/s. 22 mailles, toujours anormales quelle que soit la
direction du vent, ont été retirées : quais et port de Santa Lucia, Nisida/Bagnoli, côte mal
résolue.

![zone de course](fig_race_maps.png)

| Indicateur | Valeur |
|---|---|
| Écart P90 − P10 du vent sur le plan d'eau, par image | médiane 3,3 kt (≈ 30 %) |
| Gradient gauche/droite face au vent | médiane \|0,45\| kt/km |
| Bande côtière 0,6–1 km | dispersion ×2,8 par rapport au large (IQR 0,36 contre 0,13) : peu fiable |
| Répétabilité du motif d'une image à l'autre, même secteur | r = 0,2 à 0,35 (anomalie) |
| Vent de S / SW : côté gauche (est, large) plus fort | 74 % des images, −0,4 à −0,6 kt/km |
| Vent d'W / NW : dévente le long de Posillipo | −10 à −15 % dans les 1 à 1,5 km de la côte |

![dispersion](fig_race_spread.png)

**Lecture pour la régate.**
- **Ce que le satellite apporte :** une climatologie des zones de pression et de dévente par
  secteur de vent. Par exemple, un vent de SW/W est plus faible sous Posillipo et plus fort côté
  large et Castel dell'Ovo. Cela sert à préparer un plan de course ou à valider un modèle
  numérique haute résolution.
- **Ce qu'il n'apporte pas :**
  - aucune image pendant les courses (6 h et 18 h seulement, et un passage tous les 2 à 3 jours
    par orbite) ;
  - des mailles inexploitables à moins d'environ 1 km de la côte, alors que le parcours est
    serré le long du front de mer ;
  - une précision de 3 kt et ±30°, insuffisante pour la tactique ;
  - une répétabilité modeste des motifs (r ≈ 0,3) : la variabilité du jour domine.
- **Pour de la donnée « régate » précise,** il faut combiner des anémomètres et bouées sur zone,
  un LiDAR côtier et un modèle à 100–300 m (type WRF/LES), puis utiliser ces cartes SAR pour
  valider ou recaler ce modèle.

## Reproduire

```bash
pip install rasterio pystac-client planetary-computer shapely numpy scipy scikit-learn matplotlib numcodecs pandas
python3 pipeline/sar_wind/extract_s1.py --out DATA --workers 6                    # golfe
python3 pipeline/sar_wind/extract_s1.py --out DATA --box 14.17,40.795,14.26,40.835 \
        --buffer-km 0.4 --grid 0.004 --scenes-dir race                            # zone de course
python3 pipeline/sar_wind/fetch_wind.py --out DATA                                # ERA5 + METAR
cd pipeline/sar_wind && python3 analyze.py --data DATA --out OUT && python3 race_area.py --data DATA --out OUT
```

Fichiers : `dataset.csv` (une ligne par image : σ0, incidence, vents ERA5/METAR, prédictions),
`metrics.json`, `race_metrics.json`, `speedup_maps.json` (cartes de ratio par secteur, prêtes
pour la carte web).

Sources et licences : Copernicus Sentinel-1 (données modifiées, ESA), ERA5 (Copernicus C3S),
METAR (IEM), Natural Earth, coefficients CMOD5.N repris de xsarsea (Ifremer, MIT).
