// Static configuration: sailing regions (Marseille, Naples), water zones ("plans d'eau"), forecast models.
import zones from './zones.json';

export interface Zone {
  id: string;
  /** Region id (see REGIONS). */
  region: string;
  name: string;
  lat: number;
  lon: number;
  /** Half-size of the sampled square in km. */
  halfKm: number;
  note: string;
}

export interface BBox { west: number; east: number; south: number; north: number }

export interface Region {
  id: string;
  name: string;
  center: { lon: number; lat: number };
  zoom: number;
  /** Box (and grid step, °) of the regional forecast field over the water. */
  field: BBox & { step: number };
  /** Box used to filter OpenWindMap / Pioupiou stations. */
  stationBox: BBox;
  /** METAR airports, with their IEM network. */
  metar: { id: string; name: string; lat: number; lon: number; network: string }[];
  /** Static Météo-France station feed (public/data/mf) — France only. */
  meteofrance: boolean;
  /** Forecast models offered in this region (ids of MODELS). */
  models: string[];
  /** Fine-mesh models tried, in order, for the analog archive. */
  historyModels: string[];
  /** Optional Sentinel-1 radar climatology (public/data/sar/<file>.json), per wind sector. */
  sar?: { file: string; label: string }[];
  /** Local wind names (fallback: generic compass words). */
  windNames?: 'provence' | 'naples';
}

export interface Model {
  id: string;
  name: string;
  res: string;
  days: number;
}

export const MODELS: Model[] = [
  { id: 'meteofrance_arome_france_hd', name: 'AROME HD', res: '1,5 km', days: 2 },
  { id: 'meteofrance_arome_france', name: 'AROME', res: '2,5 km', days: 2 },
  { id: 'italia_meteo_arpae_icon_2i', name: 'ICON-2I', res: '2 km', days: 3 },
  { id: 'meteofrance_arpege_europe', name: 'ARPEGE', res: '11 km', days: 4 },
  { id: 'icon_eu', name: 'ICON-EU', res: '7 km', days: 5 },
  { id: 'ecmwf_ifs025', name: 'ECMWF IFS', res: '25 km', days: 7 },
  { id: 'gfs_seamless', name: 'GFS', res: '25 km', days: 7 },
];

const AROME_HIST = ['meteofrance_arome_france_hd', 'meteofrance_arome_france'];

export const REGIONS: Region[] = [
  {
    id: 'marseille',
    name: 'Marseille',
    center: { lon: 5.33, lat: 43.27 },
    zoom: 10.3,
    field: { west: 4.86, east: 5.98, south: 43.04, north: 43.56, step: 0.04 },
    stationBox: { west: 4.75, east: 6.0, south: 42.95, north: 43.7 },
    metar: [
      { id: 'LFML', name: 'Marseille-Provence (METAR)', lat: 43.4367, lon: 5.215, network: 'FR__ASOS' },
      { id: 'LFMI', name: 'Istres (METAR)', lat: 43.5227, lon: 4.9238, network: 'FR__ASOS' },
      { id: 'LFMQ', name: 'Le Castellet (METAR)', lat: 43.2525, lon: 5.7853, network: 'FR__ASOS' },
      { id: 'LFTH', name: 'Toulon-Hyères (METAR)', lat: 43.0973, lon: 6.146, network: 'FR__ASOS' },
    ],
    meteofrance: true,
    models: ['meteofrance_arome_france_hd', 'meteofrance_arome_france', 'meteofrance_arpege_europe', 'icon_eu', 'ecmwf_ifs025', 'gfs_seamless'],
    historyModels: AROME_HIST,
    windNames: 'provence',
  },
  {
    id: 'naples',
    name: 'Naples',
    center: { lon: 14.2, lat: 40.76 },
    zoom: 10.6,
    // 0.02° ≈ 1.7 km: the AROME HD grid (0.01°) still covers Naples, the gulf is small.
    field: { west: 13.84, east: 14.5, south: 40.54, north: 40.9, step: 0.02 },
    stationBox: { west: 13.7, east: 14.75, south: 40.45, north: 41.05 },
    metar: [
      { id: 'LIRN', name: 'Napoli-Capodichino (METAR)', lat: 40.886, lon: 14.2908, network: 'IT__ASOS' },
    ],
    meteofrance: false,
    models: ['meteofrance_arome_france_hd', 'meteofrance_arome_france', 'italia_meteo_arpae_icon_2i', 'icon_eu', 'ecmwf_ifs025', 'gfs_seamless'],
    // AROME domain = 12°W–16°E / 37.5–55.4°N, Naples included; ICON-EU as a fallback (7 km).
    historyModels: [...AROME_HIST, 'icon_eu'],
    sar: [
      { file: 'naples-race', label: 'zone de course (440 m)' },
      { file: 'naples-gulf', label: 'golfe (1 km)' },
    ],
    windNames: 'naples',
  },
];

export const ZONES: Zone[] = zones;

export function regionById(id: string | null | undefined): Region {
  return REGIONS.find((r) => r.id === id) ?? REGIONS[0];
}

export const zonesOf = (r: Region) => ZONES.filter((z) => z.region === r.id);

export const HISTORY_START = '2023-01-01';
