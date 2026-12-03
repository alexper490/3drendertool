"""sole2cad design spec, pydantic v2, versioned and JSON-serialisable.

Conventions (see docs/EXTRACTION.md):
- Units are millimetres unless a field says otherwise.
- Plan frame: X = heel->toe length (heel back point at X=0), Y = medial/lateral width
  (+Y lateral, left foot unless meta.foot_side says otherwise), Z = up, ground plane Z=0.
- Every measured value is a SpecValue carrying provenance and a status:
  confirmed (user said so), estimated (machine-derived), missing (not found).
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.1.0"

Point2 = tuple[float, float]
Polyline = list[Point2]
Confidence = Annotated[float, Field(ge=0.0, le=1.0)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# --------------------------------------------------------------------------- provenance


class Method(StrEnum):
    vector = "vector"  # read from PDF paths / text layer
    ocr = "ocr"  # read by local OCR
    llm = "llm"  # read by a vision LLM (opt-in, never for confidential files)
    manual = "manual"  # typed or clicked by the user
    derived = "derived"  # computed from other values / geometry
    estimate = "estimate"  # rule-of-thumb fill-in ("estimate missing dimensions")


class Status(StrEnum):
    confirmed = "confirmed"
    estimated = "estimated"
    missing = "missing"


class Provenance(_Model):
    source_file: str  # file name (not full path) of the input
    page: int | None = None  # 0-based page index for PDFs / multi-page TIFFs
    location: list[float] | None = None  # [x, y] or [x0, y0, x1, y1]
    location_units: Literal["px", "pt", "mm"] = "px"
    method: Method
    confidence: Confidence = 0.5
    note: str | None = None


class SpecValue(_Model):
    value: float | None = None
    unit: str = "mm"
    status: Status = Status.missing
    confidence: Confidence = 0.0
    provenance: list[Provenance] = Field(default_factory=list)
    raw: str | None = None  # raw text it came from, if any


# --------------------------------------------------------------------------- meta


class SizeSystem(StrEnum):
    US_M = "US_M"
    US_W = "US_W"
    EU = "EU"
    UK = "UK"
    MM = "MM"  # target outsole length given directly in mm


class SizeSpec(_Model):
    system: SizeSystem
    value: float
    raw: str | None = None


class SourceFile(_Model):
    name: str
    sha256: str
    bytes: int
    kind: Literal["pdf", "tiff", "png", "jpg", "heic", "unknown"]
    pages: int = 1
    confidential: bool = False
    page_classes: list[Literal["vector", "raster", "mixed", "empty"]] = Field(default_factory=list)


class Meta(_Model):
    project_name: str = "untitled"
    sources: list[SourceFile] = Field(default_factory=list)
    size: SizeSpec | None = None
    last_code: str | None = None
    topline: str | None = None
    gender: Literal["men", "women", "unisex", "kids"] | None = None
    foot_side: Literal["left", "right"] = "left"
    notes: list[str] = Field(default_factory=list)
    confidential: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    tool_version: str = "0.1.0"


# --------------------------------------------------------------------------- scale + views


class ScaleMethod(StrEnum):
    known_dimension = "known_dimension"  # printed dimension on the drawing
    size_table = "size_table"  # size + size system -> target outsole length
    manual = "manual"  # two points + known distance from the user
    derived = "derived"  # matched to another view (e.g. side view length = outline length)
    assumed = "assumed"  # fallback guess (e.g. vector drawn 1:1); always flagged


class ViewScale(_Model):
    view_id: str
    mm_per_unit: float = Field(gt=0)
    unit: Literal["px", "pt"] = "px"
    method: ScaleMethod
    reference: str = ""  # human-readable: what the scale was derived from
    status: Status = Status.estimated
    confidence: Confidence = 0.5


class ViewType(StrEnum):
    bottom = "bottom"
    side_medial = "side_medial"
    side_lateral = "side_lateral"
    side = "side"  # side view, medial/lateral not determined
    section = "section"
    top = "top"
    detail = "detail"
    annotation = "annotation"  # text-only / callout cluster
    unknown = "unknown"


class Affine2D(_Model):
    """Maps source units (px or pt) to mm in the view's own frame.

    out_x = a*u + b*v + c ; out_y = d*u + e*v + f
    For bottom views the frame is plan XY; for side views XZ; for sections the local (s, z).
    """

    a: float = 1.0
    b: float = 0.0
    c: float = 0.0
    d: float = 0.0
    e: float = 1.0
    f: float = 0.0

    def apply(self, u: float, v: float) -> Point2:
        return (self.a * u + self.b * v + self.c, self.d * u + self.e * v + self.f)


class View(_Model):
    id: str
    type: ViewType = ViewType.unknown
    label: str | None = None  # e.g. "AA" for a section view
    source_file: str
    page: int | None = None
    bbox: list[float]  # [x0, y0, x1, y1] in source units
    units: Literal["px", "pt"] = "px"
    transform: Affine2D | None = None  # source units -> mm in the view frame
    classification_confidence: Confidence = 0.5
    user_override: bool = False
    notes: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- geometry


class OutlineMeasures(_Model):
    overall_length: SpecValue = Field(default_factory=SpecValue)
    ball_width: SpecValue = Field(default_factory=SpecValue)
    ball_x: SpecValue = Field(default_factory=SpecValue)
    waist_width: SpecValue = Field(default_factory=SpecValue)
    waist_x: SpecValue = Field(default_factory=SpecValue)
    heel_width: SpecValue = Field(default_factory=SpecValue)
    heel_x: SpecValue = Field(default_factory=SpecValue)


class Outline(_Model):
    view_id: str
    points: Polyline  # closed (first point not repeated), CCW, mm, plan frame
    corner_indices: list[int] = Field(default_factory=list)  # keep sharp in NURBS fit
    measures: OutlineMeasures = Field(default_factory=OutlineMeasures)
    status: Status = Status.estimated
    confidence: Confidence = 0.5
    provenance: list[Provenance] = Field(default_factory=list)


class SideProfile(_Model):
    view_id: str
    bottom_curve: Polyline  # (X, Z) mm, heel->toe, ground contact at Z=0
    top_curve: Polyline | None = None  # (X, Z) mm, upper edge / topline if drawn
    toe_spring: SpecValue = Field(default_factory=SpecValue)
    heel_lift: SpecValue = Field(default_factory=SpecValue)  # bottom Z at X=0 (heel bevel)
    heel_stack: SpecValue = Field(default_factory=SpecValue)
    forefoot_stack: SpecValue = Field(default_factory=SpecValue)
    drop: SpecValue = Field(default_factory=SpecValue)
    heel_pitch_deg: SpecValue = Field(default_factory=lambda: SpecValue(unit="deg"))
    rocker_apex_x: SpecValue = Field(default_factory=SpecValue)
    ground_side: Literal["auto", "left", "right", "top", "bottom"] = "auto"
    status: Status = Status.estimated
    provenance: list[Provenance] = Field(default_factory=list)


class Dimension(_Model):
    kind: str  # base_thickness | lug_depth | shank_lug_depth | wall | flare_out | feature | unknown
    value: SpecValue
    location: Point2 | None = None  # in the section's local frame (mm) if known
    callout_id: str | None = None


class Section(_Model):
    label: str  # "AA", "BB", ...
    orientation: Literal["longitudinal", "transverse", "unknown"] = "unknown"
    line_start: Point2 | None = None  # plan frame mm
    line_end: Point2 | None = None
    line_path: Polyline = Field(default_factory=list)  # full (possibly jogged) path in plan mm
    view_id: str | None = None  # the section view this profile came from
    profile: Polyline = Field(default_factory=list)  # local frame (s, z) mm, closed
    profile_closed: bool = True
    measured: dict[str, SpecValue] = Field(default_factory=dict)  # derived from profile geometry
    dimensions: list[Dimension] = Field(default_factory=list)  # from callouts
    status: Status = Status.estimated
    provenance: list[Provenance] = Field(default_factory=list)


class Thicknesses(_Model):
    base_thickness: SpecValue = Field(default_factory=SpecValue)
    lug_depth: SpecValue = Field(default_factory=SpecValue)
    shank_lug_depth: SpecValue = Field(default_factory=SpecValue)
    wall_thickness: SpecValue = Field(default_factory=SpecValue)
    sidewall_thickness: SpecValue = Field(default_factory=SpecValue)
    flare_out: SpecValue = Field(default_factory=SpecValue)
    typical_feature_size: SpecValue = Field(default_factory=SpecValue)
    recess_depth: SpecValue = Field(default_factory=SpecValue)  # e.g. "-1mm (TYP)"
    extras: dict[str, SpecValue] = Field(default_factory=dict)


class LugRegion(_Model):
    id: str
    polygon: Polyline  # outer contour (lug wall footprint), plan mm
    inner_polygon: Polyline | None = None  # top face, if a double-line lug
    kind: Literal["lug", "pocket", "region"] = "region"
    depth: SpecValue = Field(
        default_factory=SpecValue
    )  # +down from base for lugs, negative for recesses
    draft_angle_deg: SpecValue | None = None
    zone: Literal["heel", "midfoot", "forefoot"] | None = None
    group: str | None = None
    area_mm2: float = 0.0
    nesting_depth: int = 1
    status: Status = Status.estimated
    confidence: Confidence = 0.5


class Tread(_Model):
    lugs: list[LugRegion] = Field(default_factory=list)  # raised lugs (double-line / nested)
    recesses: list[LugRegion] = Field(default_factory=list)  # negative-depth pockets
    regions: list[LugRegion] = Field(default_factory=list)  # closed regions, role undetermined
    method: str = ""
    notes: list[str] = Field(default_factory=list)


class MaterialZone(_Model):
    id: str
    polygon: Polyline  # plan mm (empty if only a location is known)
    material: str  # rubber | eva_exposed | tpu | ...
    label: str | None = None
    location: Point2 | None = None  # plan mm point the callout pointed at
    status: Status = Status.estimated
    provenance: list[Provenance] = Field(default_factory=list)


class Logo(_Model):
    name: str = "logo"
    position: Point2 | None = None  # centre, plan mm
    size: Point2 | None = None  # (length along X, width along Y) mm
    rotation_deg: float = 0.0
    polygon: Polyline = Field(default_factory=list)
    depth: SpecValue = Field(default_factory=SpecValue)  # >0 raised, <0 recessed
    status: Status = Status.estimated
    provenance: list[Provenance] = Field(default_factory=list)


class ParsedCallout(_Model):
    value: float | None = None
    unit: str | None = None
    typ: bool = False
    negative: bool = False
    keywords: list[str] = Field(default_factory=list)
    section_label: str | None = None
    material: str | None = None


class Callout(_Model):
    id: str
    raw_text: str
    source_file: str
    page: int | None = None
    bbox: list[float]  # source units
    units: Literal["px", "pt"] = "px"
    view_id: str | None = None
    anchor: list[float] | None = None  # where its leader points, source units
    color: str = "red"
    method: Method = Method.ocr
    ocr_confidence: Confidence = 0.0
    parsed: ParsedCallout = Field(default_factory=ParsedCallout)
    resolved_to: str | None = None  # dotted spec path, e.g. "thicknesses.base_thickness"
    status: Literal["resolved", "unresolved", "ambiguous"] = "unresolved"
    notes: list[str] = Field(default_factory=list)


class Spec(_Model):
    schema_version: str = SCHEMA_VERSION
    meta: Meta = Field(default_factory=Meta)
    scales: list[ViewScale] = Field(default_factory=list)
    views: list[View] = Field(default_factory=list)
    outline: Outline | None = None
    side_profile: SideProfile | None = None
    sections: list[Section] = Field(default_factory=list)
    thicknesses: Thicknesses = Field(default_factory=Thicknesses)
    tread: Tread = Field(default_factory=Tread)
    material_zones: list[MaterialZone] = Field(default_factory=list)
    logos: list[Logo] = Field(default_factory=list)
    callouts: list[Callout] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    confirmed: bool = False  # set only by the user; gates "final" exports

    # ------------------------------------------------------------------ helpers
    def view(self, view_id: str) -> View | None:
        return next((v for v in self.views if v.id == view_id), None)

    def scale_for(self, view_id: str) -> ViewScale | None:
        return next((s for s in self.scales if s.view_id == view_id), None)

    def iter_values(self):
        """Yield (dotted_path, SpecValue) for every SpecValue in the spec."""
        yield from _walk_values(self, "")


def _walk_values(obj, prefix: str):
    if isinstance(obj, SpecValue):
        yield prefix, obj
        return
    if isinstance(obj, BaseModel):
        for name in type(obj).model_fields:
            yield from _walk_values(getattr(obj, name), f"{prefix}.{name}" if prefix else name)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_values(v, f"{prefix}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if isinstance(v, BaseModel):
                yield from _walk_values(v, f"{prefix}[{i}]")
