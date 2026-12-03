"""Small constructors so extraction code never builds a SpecValue by hand."""

from __future__ import annotations

from collections.abc import Sequence

from .schema import Method, Provenance, SpecValue, Status


def prov(
    source_file: str,
    method: Method | str,
    *,
    page: int | None = None,
    location: Sequence[float] | None = None,
    units: str = "px",
    confidence: float = 0.5,
    note: str | None = None,
) -> Provenance:
    return Provenance(
        source_file=source_file,
        page=page,
        location=[float(x) for x in location] if location is not None else None,
        location_units=units,
        method=Method(method),
        confidence=_clip(confidence),
        note=note,
    )


def estimated(
    value: float | None,
    provenance: Provenance | Sequence[Provenance] = (),
    *,
    confidence: float = 0.5,
    unit: str = "mm",
    raw: str | None = None,
) -> SpecValue:
    if value is None:
        return missing(provenance, unit=unit, raw=raw)
    return SpecValue(
        value=round(float(value), 4),
        unit=unit,
        status=Status.estimated,
        confidence=_clip(confidence),
        provenance=_as_list(provenance),
        raw=raw,
    )


def missing(
    provenance: Provenance | Sequence[Provenance] = (),
    *,
    unit: str = "mm",
    raw: str | None = None,
    confidence: float = 0.0,
) -> SpecValue:
    return SpecValue(
        value=None,
        unit=unit,
        status=Status.missing,
        confidence=_clip(confidence),
        provenance=_as_list(provenance),
        raw=raw,
    )


def confirmed(value: float, *, unit: str = "mm", note: str = "set by user") -> SpecValue:
    return SpecValue(
        value=float(value),
        unit=unit,
        status=Status.confirmed,
        confidence=1.0,
        provenance=[
            Provenance(source_file="user", method=Method.manual, confidence=1.0, note=note)
        ],
    )


def better(a: SpecValue, b: SpecValue) -> SpecValue:
    """Pick the more trustworthy of two values (confirmed > estimated > missing, then confidence)."""
    rank = {Status.confirmed: 2, Status.estimated: 1, Status.missing: 0}
    ka = (rank[a.status], a.confidence)
    kb = (rank[b.status], b.confidence)
    return a if ka >= kb else b


def _as_list(p: Provenance | Sequence[Provenance]) -> list[Provenance]:
    if isinstance(p, Provenance):
        return [p]
    return list(p)


def _clip(c: float) -> float:
    return float(min(1.0, max(0.0, c)))
