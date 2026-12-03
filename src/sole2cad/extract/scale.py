"""Scale: drawings have no inherent scale. Resolution order (first that applies wins):

0. manual   - two points + known distance from the user (explicit input always wins)
1. printed  - an overall length / width dimension found in the callouts
2. size     - size + size system -> target outsole length from the size table
3. vector   - (PDF only) drawing is 1:1 if that gives a plausible outsole length
4. assumed  - default length from config, flagged loudly

The shared-context spec lists (a) printed, (b) size, (c) manual "in priority order"; here an
explicit manual flag is treated as the user's override and goes first. Without it the order
matches the spec.
"""

from __future__ import annotations

import csv
import math
import re
from dataclasses import dataclass
from importlib import resources

import numpy as np

from ..config import Config
from ..spec.schema import ScaleMethod, SizeSpec, SizeSystem, Status, ViewScale

_SIZE_RE = re.compile(
    r"^\s*(?P<sys>US|EU|UK|MM)\s*[-_ ]?\s*(?P<g>M|W|MEN|WOMEN|MENS|WOMENS)?\s*[-_ ]?\s*(?P<v>\d+(?:\.\d+)?)\s*(?:MM)?\s*$",
    re.IGNORECASE,
)


def parse_size(text: str) -> SizeSpec:
    """'US M 9', 'US W 8.5', 'EU 42', 'UK 8', 'MM 290' or '290mm' -> SizeSpec."""
    t = text.strip()
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*mm\s*", t, re.IGNORECASE)
    if m:
        return SizeSpec(system=SizeSystem.MM, value=float(m.group(1)), raw=text)
    m = _SIZE_RE.match(t)
    if not m:
        raise ValueError(
            f"cannot parse size {text!r}; use e.g. 'US M 9', 'US W 8', 'EU 42', 'UK 8', 'MM 290'"
        )
    sys_ = m.group("sys").upper()
    g = (m.group("g") or "").upper()
    v = float(m.group("v"))
    if sys_ == "US":
        system = SizeSystem.US_W if g.startswith("W") else SizeSystem.US_M
    else:
        system = SizeSystem(sys_)
    return SizeSpec(system=system, value=v, raw=text)


def _table() -> dict[str, list[tuple[float, float]]]:
    text = resources.files("sole2cad.data").joinpath("size_table.csv").read_text(encoding="utf-8")
    rows = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    out: dict[str, list[tuple[float, float]]] = {}
    for r in csv.DictReader(rows):
        out.setdefault(r["system"], []).append((float(r["size"]), float(r["last_length_mm"])))
    for v in out.values():
        v.sort()
    return out


def outsole_length_for_size(size: SizeSpec, cfg: Config) -> tuple[float, str]:
    if size.system == SizeSystem.MM:
        return size.value, "size given directly as outsole length (mm)"
    rows = _table().get(size.system.value)
    if not rows:
        raise ValueError(f"no size table for {size.system}")
    xs, ys = zip(*rows, strict=True)
    last = float(np.interp(size.value, xs, ys, left=np.nan, right=np.nan))
    if math.isnan(last):  # extrapolate linearly outside the table
        slope = (ys[-1] - ys[0]) / (xs[-1] - xs[0])
        last = ys[0] + slope * (size.value - xs[0])
    length = last + cfg.size.outsole_allowance_mm
    return length, (
        f"size table {size.system.value} {size.value:g}: last {last:.1f} mm + "
        f"{cfg.size.outsole_allowance_mm:g} mm allowance (approximate, last-dependent)"
    )


@dataclass
class ManualScale:
    p1: tuple[float, float]
    p2: tuple[float, float]
    distance_mm: float

    @property
    def mm_per_px(self) -> float:
        d = math.dist(self.p1, self.p2)
        if d <= 0:
            raise ValueError("manual scale points coincide")
        return self.distance_mm / d


def parse_manual(points: str, distance_mm: float) -> ManualScale:
    vals = [float(v) for v in re.split(r"[,\s;]+", points.strip()) if v]
    if len(vals) != 4:
        raise ValueError("--scale-points needs four numbers: x1,y1,x2,y2 (page pixels)")
    return ManualScale((vals[0], vals[1]), (vals[2], vals[3]), float(distance_mm))


def resolve_plan_scale(
    view_id: str,
    length_units: float,
    width_units: float,
    unit: str,
    cfg: Config,
    *,
    manual: ManualScale | None = None,
    units_per_px: float = 1.0,
    printed_length_mm: tuple[float, str] | None = None,
    printed_width_mm: tuple[float, str] | None = None,
    size: SizeSpec | None = None,
    vector_one_to_one: float | None = None,
) -> tuple[ViewScale, list[str]]:
    """Return the plan-view scale (mm per source unit) and warnings.

    units_per_px converts manual page-pixel input into source units (1 for rasters,
    72/dpi for vector PDFs).
    """
    warnings: list[str] = []
    if manual is not None:
        s = manual.mm_per_px / units_per_px
        return (
            ViewScale(
                view_id=view_id,
                mm_per_unit=s,
                unit=unit,
                method=ScaleMethod.manual,
                reference=f"manual: {manual.distance_mm:g} mm between {manual.p1} and {manual.p2} (page px)",
                status=Status.confirmed,
                confidence=1.0,
            ),
            warnings,
        )
    if printed_length_mm is not None and length_units > 0:
        val, raw = printed_length_mm
        return (
            ViewScale(
                view_id=view_id,
                mm_per_unit=val / length_units,
                unit=unit,
                method=ScaleMethod.known_dimension,
                reference=f"printed overall length {val:g} mm ({raw!r}) matched to outline length",
                status=Status.estimated,
                confidence=0.8,
            ),
            warnings,
        )
    if printed_width_mm is not None and width_units > 0:
        val, raw = printed_width_mm
        return (
            ViewScale(
                view_id=view_id,
                mm_per_unit=val / width_units,
                unit=unit,
                method=ScaleMethod.known_dimension,
                reference=f"printed width {val:g} mm ({raw!r}) matched to max outline width",
                status=Status.estimated,
                confidence=0.7,
            ),
            warnings,
        )
    if size is not None and length_units > 0:
        target, note = outsole_length_for_size(size, cfg)
        return (
            ViewScale(
                view_id=view_id,
                mm_per_unit=target / length_units,
                unit=unit,
                method=ScaleMethod.size_table,
                reference=note,
                status=Status.estimated,
                confidence=0.6 if size.system != SizeSystem.MM else 0.85,
            ),
            warnings,
        )
    if vector_one_to_one is not None and length_units > 0:
        length_mm = length_units * vector_one_to_one
        if 180.0 <= length_mm <= 360.0:
            warnings.append(
                f"scale assumed 1:1 from PDF units (outline {length_mm:.1f} mm); confirm or pass --size"
            )
            return (
                ViewScale(
                    view_id=view_id,
                    mm_per_unit=vector_one_to_one,
                    unit=unit,
                    method=ScaleMethod.assumed,
                    reference="PDF drawn 1:1 (1 pt = 0.3528 mm); plausible outsole length",
                    status=Status.estimated,
                    confidence=0.5,
                ),
                warnings,
            )
    target = cfg.size.default_length_mm
    warnings.append(
        f"NO SCALE REFERENCE: assumed outsole length {target:g} mm. Pass --size or --scale-points/--scale-mm."
    )
    return (
        ViewScale(
            view_id=view_id,
            mm_per_unit=target / max(length_units, 1e-9),
            unit=unit,
            method=ScaleMethod.assumed,
            reference=f"default outsole length {target:g} mm (config size.default_length_mm)",
            status=Status.estimated,
            confidence=0.1,
        ),
        warnings,
    )
