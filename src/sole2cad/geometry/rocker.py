"""Rocker: the ground-contact curve z_g(x) under the outsole (toe spring, heel lift).

The side view's bottom edge includes lug teeth, so the rocker is its *lower envelope*:
a 10 mm grey opening followed by light Gaussian smoothing (2 mm), shifted so min = 0.
Toe spring / heel lift overrides rescale the rise in front of the rocker apex / behind the
heel contact so the end height equals the requested value.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import gaussian_filter1d, grey_opening

from ..spec import Spec


@dataclass
class Rocker:
    xs: np.ndarray
    zs: np.ndarray
    source: str
    apex_x: float  # forefoot point where the sole leaves the ground
    heel_contact_x: float

    def z(self, x) -> np.ndarray:
        return np.interp(x, self.xs, self.zs)

    def stations(self, n: int, x0: float, x1: float) -> np.ndarray:
        """n stations, denser towards toe and heel (cosine spacing)."""
        i = np.arange(n)
        return x0 + (x1 - x0) * (1 - np.cos(np.pi * i / (n - 1))) / 2

    @property
    def toe_spring(self) -> float:
        return float(self.zs[-1])

    @property
    def heel_lift(self) -> float:
        return float(self.zs[0])


def _contact_range(xs: np.ndarray, zs: np.ndarray, tol: float = 0.3) -> tuple[float, float]:
    on = np.nonzero(zs <= tol)[0]
    if len(on) == 0:
        k = int(np.argmin(zs))
        return float(xs[k]), float(xs[k])
    return float(xs[on[0]]), float(xs[on[-1]])


def build_rocker(
    spec: Spec, length: float, toe_spring: float | None = None, heel_lift: float | None = None
) -> Rocker:
    step = 0.5
    xs = np.arange(-2.0, length + 2.0 + step, step)
    sp = spec.side_profile
    if sp is not None and len(sp.bottom_curve) >= 10:
        b = np.asarray(sp.bottom_curve, dtype=np.float64)
        b = b[np.argsort(b[:, 0])]
        z = np.interp(xs, b[:, 0], b[:, 1])
        # grey opening (min then max) removes the narrow upward gaps between lug teeth while
        # keeping monotone slopes - and so the toe / heel end heights - unchanged
        w = max(3, int(round(10.0 / step)))
        # pad by linear extrapolation so filters do not flatten a ramp at the array ends
        k = 2 * w
        s0 = (z[min(4, len(z) - 1)] - z[0]) / 4.0
        s1 = (z[-1] - z[max(-5, -len(z))]) / 4.0
        zp = np.concatenate([z[0] - s0 * np.arange(k, 0, -1), z, z[-1] + s1 * np.arange(1, k + 1)])
        zp = grey_opening(zp, size=w, mode="nearest")
        zp = gaussian_filter1d(zp, 2.0 / step, mode="nearest")
        z = zp[k:-k]
        z = z - z.min()
        source = "side profile lower envelope (10 mm grey opening, 2 mm smoothing)"
    else:
        z = np.zeros_like(xs)
        source = "flat (no side profile)"
    heel_x, apex_x = _contact_range(xs, z)
    if toe_spring is not None:
        sel = xs > apex_x
        end = z[-1] if z[-1] > 1e-6 else None
        if end:
            z[sel] *= toe_spring / end
        else:  # flat input: add a parabolic toe rise over the last 25 %
            apex_x = 0.75 * length
            f = np.clip((xs - apex_x) / (length - apex_x), 0, None)
            z = z + toe_spring * f**2
        source += f"; toe spring set to {toe_spring:g} mm"
    if heel_lift is not None:
        sel = xs < heel_x
        start = z[0] if z[0] > 1e-6 else None
        if start:
            z[sel] *= heel_lift / start
        else:
            heel_x = 0.1 * length
            f = np.clip((heel_x - xs) / heel_x, 0, None)
            z = z + heel_lift * f**2
        source += f"; heel lift set to {heel_lift:g} mm"
    return Rocker(xs, z, source, apex_x, heel_x)
