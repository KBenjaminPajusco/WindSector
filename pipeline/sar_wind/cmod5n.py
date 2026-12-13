"""CMOD5.N geophysical model function (Hersbach 2008, ECMWF Tech. Memo 554): C-band VV sigma0
as a function of 10 m equivalent-neutral wind speed, incidence angle and wind direction relative
to the radar look direction. Vectorised numpy port; coefficients as in xsarsea (MIT licence, Ifremer).

phi convention: 0° = wind blowing towards the radar (upwind look), 180° = downwind, 90° = crosswind.
"""
from __future__ import annotations

import numpy as np

C = np.array([0.0, -0.6878, -0.7957, 0.338, -0.1728, 0.0, 0.004, 0.1103, 0.0159, 6.7329, 2.7713, -2.2885,
              0.4971, -0.725, 0.045, 0.0066, 0.3222, 0.012, 22.7, 2.0813, 3.0, 8.3659, -3.3428, 1.3236,
              6.2437, 2.3893, 0.3249, 4.159, 1.693])


def sigma0(wspd, inc, phi):
    wspd, inc, phi = np.broadcast_arrays(np.asarray(wspd, float), np.asarray(inc, float), np.asarray(phi, float))
    c = C
    y0, pn = c[19], c[20]
    a = y0 - (y0 - 1.0) / pn
    b = 1.0 / (pn * (y0 - 1.0) ** (pn - 1.0))
    cosphi = np.cos(np.radians(phi))
    x = (inc - 40.0) / 25.0
    x2 = x * x
    a0 = c[1] + c[2] * x + c[3] * x2 + c[4] * x * x2
    a1 = c[5] + c[6] * x
    a2 = c[7] + c[8] * x
    gam = c[9] + c[10] * x + c[11] * x2
    s0 = c[12] + c[13] * x
    s = a2 * wspd
    a3 = np.where(s < s0,
                  (1.0 / (1.0 + np.exp(-s0))) * (np.maximum(s, 1e-9) / s0) ** (s0 * (1.0 - 1.0 / (1.0 + np.exp(-s0)))),
                  1.0 / (1.0 + np.exp(-s)))
    b0 = a3 ** gam * 10.0 ** (a0 + a1 * wspd)
    b1 = c[15] * wspd * (0.5 + x - np.tanh(4.0 * (x + c[16] + c[17] * wspd)))
    b1 = (c[14] * (1.0 + x) - b1) / (np.exp(0.34 * (wspd - c[18])) + 1.0)
    v0 = c[21] + c[22] * x + c[23] * x2
    d1 = c[24] + c[25] * x + c[26] * x2
    d2 = c[27] + c[28] * x
    v2 = wspd / v0 + 1.0
    v2 = np.where(v2 < y0, a + b * np.maximum(v2 - 1.0, 0) ** pn, v2)
    b2 = (-d1 + d2 * v2) * np.exp(-v2)
    return b0 * (1.0 + b1 * cosphi + b2 * (2.0 * cosphi ** 2 - 1.0)) ** 1.6


_U = np.arange(0.2, 40.01, 0.05)


def invert(s0_obs, inc, phi):
    """Wind speed (m/s) such that CMOD5.N(U, inc, phi) = s0_obs (monotonic table search per sample)."""
    s0_obs, inc, phi = np.broadcast_arrays(np.atleast_1d(np.asarray(s0_obs, float)),
                                           np.atleast_1d(np.asarray(inc, float)),
                                           np.atleast_1d(np.asarray(phi, float)))
    out = np.full(s0_obs.shape, np.nan)
    for k in np.ndindex(s0_obs.shape):
        if not np.isfinite(s0_obs[k]):
            continue
        tab = 10 * np.log10(sigma0(_U, inc[k], phi[k]))
        tab = np.maximum.accumulate(tab)  # guard tiny non-monotonic wiggles
        out[k] = np.interp(10 * np.log10(s0_obs[k]), tab, _U, left=_U[0], right=_U[-1])
    return out


def relative_dir(wind_from_deg, look_az_deg):
    """phi for CMOD: 0 when the radar looks into the wind (wind comes from the look azimuth, blows towards the radar)."""
    return (np.asarray(wind_from_deg) - np.asarray(look_az_deg)) % 360.0


_INC = np.arange(20.0, 50.01, 0.25)
_PHI = np.arange(0.0, 360.01, 2.0)
_LUT = None


def invert_fast(s0_obs, inc, phi, chunk=20000):
    """Vectorised inversion through a (inc 0.25°, phi 2°, U 0.05 m/s) lookup table (nearest inc/phi)."""
    global _LUT
    if _LUT is None:
        I, P, U = np.meshgrid(_INC, _PHI, _U, indexing="ij")
        _LUT = np.maximum.accumulate(10 * np.log10(sigma0(U, I, P)), axis=-1).astype(np.float32)
    s, i, p = (np.ravel(np.asarray(x, float)) for x in np.broadcast_arrays(s0_obs, inc, phi))
    out = np.full(s.shape, np.nan)
    ok = np.isfinite(s) & np.isfinite(i) & np.isfinite(p) & (s > 0)
    idx = np.flatnonzero(ok)
    for k in range(0, len(idx), chunk):
        j = idx[k:k + chunk]
        ii = np.clip(np.round((i[j] - _INC[0]) / 0.25).astype(int), 0, len(_INC) - 1)
        pp = np.round((p[j] % 360) / 2.0).astype(int) % len(_PHI)
        tab = _LUT[ii, pp]  # (n, nU)
        db = 10 * np.log10(s[j])
        n = (tab < db[:, None]).sum(axis=1)  # first index where tab >= db
        n1 = np.clip(n, 1, len(_U) - 1)
        t0, t1 = tab[np.arange(len(j)), n1 - 1], tab[np.arange(len(j)), n1]
        f = np.clip((db - t0) / np.maximum(t1 - t0, 1e-6), 0, 1)
        out[j] = _U[n1 - 1] + f * (_U[1] - _U[0])
    return out.reshape(np.shape(np.broadcast_arrays(s0_obs, inc, phi)[0]))
