"""Orchestrates ingest -> views -> extraction -> spec, and writes the outputs.

All processing is local. Nothing in this module (or anything it imports) opens a network
connection; confidential inputs are additionally flagged in the spec and the report.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from . import __version__
from .config import Config
from .debug import COLORS, PngOverlay, SvgOverlay, outline_svg_mm
from .extract import callouts as co
from .extract.color import Masks, debug_composite, separate
from .extract.geom import (
    Frame2D,
    ensure_ccw,
    fit_closed_curve,
    point_in_poly,
    polyline_length,
    resample,
    width_profile,
)
from .extract.ocr import OcrResult, ocr_masks, tesseract_ready
from .extract.raster import (
    PlanGeometry,
    SectionLineRaw,
    SectionRaw,
    SideRaw,
    TreadRaw,
    extract_plan,
    extract_section,
    extract_side,
    extract_tread_linework,
    extract_tread_shaded,
    find_logos,
    find_section_lines,
    outline_measures,
    plan_frame,
    section_local,
    section_measures,
    side_affine,
    side_to_xz,
)
from .extract.scale import ManualScale, resolve_plan_scale
from .extract.vector import VectorPlan, extract_vector_plan
from .extract.views import ViewCandidate, disk, segment_views
from .ingest import IngestedPage, IngestResult, ingest
from .spec import (
    Affine2D,
    Callout,
    Dimension,
    Logo,
    LugRegion,
    MaterialZone,
    Method,
    Outline,
    Section,
    SideProfile,
    SizeSpec,
    Spec,
    SpecValue,
    Status,
    View,
    ViewScale,
    ViewType,
    better,
    estimated,
    missing,
    prov,
)


@dataclass
class ExtractOptions:
    size: SizeSpec | None = None
    manual: ManualScale | None = None
    pages: list[int] | None = None
    project_name: str | None = None
    foot_side: str = "left"
    deskew: bool = True
    ocr: bool = True
    # user corrections of the view classification, by view id ("v0", or spec id "p0_v0")
    view_overrides: dict[str, str] | None = None


@dataclass
class PageAnalysis:
    page: IngestedPage
    masks: Masks
    views: list[ViewCandidate]
    view_notes: list[str]
    ocr: list[OcrResult] = field(default_factory=list)
    plan: PlanGeometry | None = None
    side: SideRaw | None = None
    sections: list[SectionRaw] = field(default_factory=list)
    section_lines: list[SectionLineRaw] = field(default_factory=list)
    tread: TreadRaw | None = None
    logos: list[dict] = field(default_factory=list)
    vector: VectorPlan | None = None
    notes: list[str] = field(default_factory=list)

    def view(self, vtype: ViewType) -> ViewCandidate | None:
        return next((v for v in self.views if v.type == vtype), None)


@dataclass
class PlanSource:
    """Uniform plan-view geometry regardless of raster/vector origin."""

    contour: np.ndarray  # source units
    corners: list[int]
    frame: Frame2D  # source units -> plan frame (source units)
    units: str  # px | pt
    units_per_px: float  # source units per page pixel (1 raster, 72/dpi vector)
    length_units: float
    width_units: float
    lugs: list[dict]
    regions: list[dict]
    method: Method
    heel_conf: float
    lateral_conf: float
    notes: list[str]


# --------------------------------------------------------------------------- analysis


def analyze_page(
    page: IngestedPage,
    cfg: Config,
    *,
    do_ocr: bool,
    pdf_path: Path | None,
    view_overrides: dict[str, str] | None = None,
) -> PageAnalysis:
    masks = separate(page.rgb, cfg.colors)
    views, vnotes = segment_views(masks, cfg)
    if view_overrides:
        apply_view_overrides(views, masks, cfg, view_overrides, page.index, vnotes)
    a = PageAnalysis(page, masks, views, vnotes)
    bottom = a.view(ViewType.bottom)
    if bottom is not None:
        a.plan = extract_plan(bottom, masks, cfg)
        if a.plan is None:
            a.notes.append("bottom view found but its outline could not be closed")
    # Vector pages: the PDF text layer is authoritative, so OCR is skipped - unless the text
    # layer holds no dimensions at all (dimension text converted to outlines, common in
    # Illustrator exports); then local OCR runs on the render as a fallback.
    if do_ocr and pdf_path is not None and page.page_class in ("vector", "mixed"):
        import pymupdf

        from .extract.vector import page_texts

        with pymupdf.open(pdf_path) as doc:
            texts = page_texts(doc[page.index])
        has_dims = any(co.parse(t.text).value is not None for t in texts)
        if has_dims:
            do_ocr = False
            a.notes.append("vector page: callouts read from the PDF text layer (no OCR)")
        else:
            a.notes.append(
                f"vector page text layer has {len(texts)} spans but no dimensions (likely outlined text): "
                "running local OCR on the render as a fallback"
            )
            a.ocr_fallback = True  # type: ignore[attr-defined]
    if do_ocr:
        H, W = masks.black.shape
        excl = np.zeros((H, W), bool)
        for v in views:
            if v.type in (ViewType.bottom, ViewType.side) and v.filled is not None:
                x0, y0, x1, y1 = v.bbox
                excl[y0:y1, x0:x1] |= cv2.dilate(v.filled.astype(np.uint8), disk(4)) > 0
        if a.plan is not None:
            ox, oy = a.plan.offset
            f = cv2.dilate(a.plan.filled.astype(np.uint8), disk(4)) > 0
            hh, ww = f.shape
            ys, xs = slice(max(0, oy), min(H, oy + hh)), slice(max(0, ox), min(W, ox + ww))
            excl[ys, xs] |= f[ys.start - oy : ys.stop - oy, xs.start - ox : xs.stop - ox]
        a.ocr = ocr_masks(
            {"red": masks.red, "black": masks.black}, {"red": None, "black": excl}, cfg
        )
    text_boxes = [
        r.group.bbox
        for r in a.ocr
        if r.group.n_glyphs > 1 and len(re.findall(r"[A-Za-z0-9]", r.text)) >= 2
    ]
    side_v = a.view(ViewType.side)
    if side_v is not None:
        a.side = extract_side(side_v, masks, a.plan, cfg, text_boxes)
    for v in views:
        if v.type == ViewType.section:
            s = extract_section(v, masks, a.plan, cfg, text_boxes)
            if s is not None:
                a.sections.append(s)
    if a.plan is not None:
        if a.plan.mode == "linework":
            a.tread = extract_tread_linework(a.plan, masks, cfg)
        else:
            a.tread = extract_tread_shaded(a.plan, page.rgb, cfg)
        # single handwritten letters are unreliable: only confident reads may label a line
        letters = [
            (
                r.text,
                ((r.group.bbox[0] + r.group.bbox[2]) / 2, (r.group.bbox[1] + r.group.bbox[3]) / 2),
            )
            for r in a.ocr
            if re.fullmatch(r"[A-H]", r.text or "") and r.confidence >= 80
        ]
        # erase only confidently read words from the red mask before looking for section lines
        boxes = [
            r.group.bbox
            for r in a.ocr
            if r.group.n_glyphs > 1
            and r.confidence >= 60
            and len(re.findall(r"[A-Za-z0-9]", r.text)) >= 3
        ]
        others = [v.bbox for v in views if v.type in (ViewType.side, ViewType.section)]
        a.section_lines = find_section_lines(masks, a.plan, letters, boxes, others)
        a.logos = find_logos(a.plan.view, masks)
        if pdf_path is not None and page.page_class in ("vector", "mixed"):
            k = 72.0 / float(page.dpi)
            bb = [c * k for c in a.plan.view.bbox]
            try:
                a.vector = extract_vector_plan(
                    pdf_path, page.index, bb, cfg, fallback_outline_pt=a.plan.contour_px * k
                )
            except Exception as exc:  # keep the raster result if vector parsing fails
                a.notes.append(f"vector extraction failed: {exc.__class__.__name__}: {exc}")
            if a.vector is not None and a.vector.outline_source != "vector":
                a.notes.append(
                    "vector paths do not close into an outline loop; outline from the 300 dpi render, "
                    "tread loops / text / section lines from the vector paths"
                )
    return a


def apply_view_overrides(
    views, masks, cfg, overrides: dict[str, str], page_index: int, notes
) -> None:
    """Set view types chosen by the user. Keys are view ids ("v3") or spec ids ("p0_v3")."""
    from .extract.views import ensure_filled

    wanted = {}
    for key, t in overrides.items():
        k = key.split("_", 1)[1] if key.startswith(f"p{page_index}_") else key
        wanted[k] = ViewType(t)
    for v in views:
        if v.id in wanted:
            new = wanted[v.id]
            if new == ViewType.bottom:  # only one bottom view
                for o in views:
                    if o is not v and o.type == ViewType.bottom:
                        o.type = ViewType.detail
            if new == ViewType.side:
                for o in views:
                    if o is not v and o.type == ViewType.side:
                        o.type = ViewType.detail
            notes.append(f"user override: {v.id} {v.type.value} -> {new.value}")
            v.type = new
            v.notes.append("type set by the user")
            if new in (ViewType.bottom, ViewType.side, ViewType.section):
                ensure_filled(v, masks)


def plan_source(a: PageAnalysis) -> PlanSource | None:
    if a.vector is not None and a.vector.outline_source == "vector":
        v = a.vector
        frame, L, Wd, hc, lc, notes = plan_frame(v.outline)
        return PlanSource(
            v.outline,
            v.corners,
            frame,
            "pt",
            72.0 / float(a.page.dpi),
            L,
            Wd,
            v.lugs,
            v.regions,
            Method.vector,
            hc,
            lc,
            notes + [f"vector paths: {v.stats}"],
        )
    if a.plan is None:
        return None
    p = a.plan
    if a.vector is not None:  # hybrid: raster outline, vector tread loops (pt -> page px)
        k = float(a.page.dpi) / 72.0

        def to_px(d: dict) -> dict:
            e = dict(d)
            e["outer"] = d["outer"] * k
            if d.get("inner") is not None:
                e["inner"] = d["inner"] * k
            return e

        lugs = [to_px(d) for d in a.vector.lugs]
        regions = [to_px(d) for d in a.vector.regions]
        extra = [f"vector paths: {a.vector.stats}"]
    else:
        lugs = a.tread.lugs if a.tread else []
        regions = a.tread.regions if a.tread else []
        extra = a.tread.notes if a.tread else []
    return PlanSource(
        p.contour_px,
        p.corners,
        p.frame,
        "px",
        1.0,
        p.length_px,
        p.max_width_px,
        lugs,
        regions,
        Method.derived,
        p.heel_confidence,
        p.lateral_confidence,
        p.notes + extra,
    )


# --------------------------------------------------------------------------- spec building


def _pt(p) -> tuple[float, float]:
    return (round(float(p[0]), 3), round(float(p[1]), 3))


def _poly(p: np.ndarray) -> list[tuple[float, float]]:
    return [_pt(q) for q in np.asarray(p)]


def _zone(x: float, L: float) -> str:
    f = x / L if L else 0
    return "heel" if f < 0.3 else ("midfoot" if f < 0.6 else "forefoot")


def build_spec(
    res: IngestResult, analyses: list[PageAnalysis], cfg: Config, opts: ExtractOptions
) -> Spec:
    spec = Spec()
    src = res.source.name
    spec.meta.project_name = opts.project_name or res.path.stem
    spec.meta.sources = [res.source]
    spec.meta.confidential = res.source.confidential
    spec.meta.size = opts.size
    spec.meta.foot_side = opts.foot_side  # type: ignore[assignment]
    spec.meta.tool_version = __version__
    if res.source.confidential:
        spec.meta.notes.append(
            "CONFIDENTIAL source: processed locally only; never upload or share outputs."
        )

    def score(a: PageAnalysis) -> float:
        return a.plan.view.scores.get("bottom", 0.0) if a.plan else -1.0

    a = max(analyses, key=score)
    page_idx = a.page.index if res.source.pages > 1 or res.source.kind == "pdf" else None
    if not tesseract_ready(cfg) and opts.ocr:
        spec.warnings.append(
            "Tesseract not found: callout text was not read (install it or set ocr.tesseract_cmd)"
        )
    for an in analyses:
        spec.warnings += [f"page {an.page.index}: {n}" for n in an.notes]

    # ---- views
    vid = {}
    for v in a.views:
        if v.type == ViewType.annotation:
            continue
        sid = f"p{a.page.index}_{v.id}"
        vid[v.id] = sid
        spec.views.append(
            View(
                id=sid,
                type=v.type,
                label=v.label,
                source_file=src,
                page=page_idx,
                bbox=[float(c) for c in v.bbox],
                units="px",
                classification_confidence=float(min(0.9, 0.4 + v.scores.get("bottom", 0) / 2))
                if v.type == ViewType.bottom
                else 0.6,
                notes=v.notes + [f"scores={v.scores}"],
            )
        )

    # ---- callouts (all pages)
    callouts: list[Callout] = []
    for an in analyses:
        pidx = an.page.index if page_idx is not None else None
        if an.vector is not None:
            k = float(an.page.dpi) / 72.0
            for t in an.vector.texts:
                bb_px = [c * k for c in t.bbox]
                callouts.append(
                    _make_callout(
                        f"c{len(callouts)}",
                        t.text,
                        src,
                        pidx,
                        bb_px,
                        None,
                        t.color,
                        Method.vector,
                        0.95,
                        an,
                    )
                )
        if an.vector is None or getattr(an, "ocr_fallback", False):
            for r in an.ocr:
                conf = max(0.0, r.confidence) / 100.0
                callouts.append(
                    _make_callout(
                        f"c{len(callouts)}",
                        r.text,
                        src,
                        pidx,
                        list(r.group.bbox),
                        r.anchor,
                        r.group.color,
                        Method.ocr,
                        conf,
                        an,
                    )
                )
    for c in callouts:
        if c.view_id in vid:
            c.view_id = vid[c.view_id]
    spec.callouts = callouts

    ps = plan_source(a)
    if ps is None:
        spec.warnings.append(
            "no bottom (plan) view outline found: no outline, scale, tread or section lines"
        )
    else:
        _build_plan(spec, a, ps, cfg, opts, vid, page_idx)
    _build_side(spec, a, vid, page_idx)
    _build_sections(spec, a, ps, vid, page_idx)
    _apply_callouts(spec, a, ps, cfg)
    _finalize_thicknesses(spec)
    return spec


def _make_callout(
    cid, text, src, page, bbox, anchor, color, method, conf, an: PageAnalysis
) -> Callout:
    parsed = co.parse(text or "")
    pt = anchor if anchor is not None else ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
    view = None
    best = math.inf
    for v in an.views:
        if v.type == ViewType.annotation:
            continue
        x0, y0, x1, y1 = v.bbox
        dx = max(x0 - pt[0], 0, pt[0] - x1)
        dy = max(y0 - pt[1], 0, pt[1] - y1)
        d = math.hypot(dx, dy)
        if d < best:
            best, view = d, v
    vtype = (
        view.type.value if view is not None and best < 0.15 * max(an.masks.black.shape) else None
    )
    path, status = co.resolve(parsed, text or "", vtype)
    return Callout(
        id=cid,
        raw_text=text or "",
        source_file=src,
        page=page,
        bbox=[float(b) for b in bbox],
        units="px",
        view_id=view.id if vtype else None,
        anchor=[float(anchor[0]), float(anchor[1])] if anchor else None,
        color=color,
        method=method,
        ocr_confidence=float(min(1.0, max(0.0, conf))),
        parsed=parsed,
        resolved_to=path,
        status=status,  # type: ignore[arg-type]
    )


def _build_plan(
    spec: Spec, a: PageAnalysis, ps: PlanSource, cfg: Config, opts: ExtractOptions, vid, page_idx
) -> None:
    src = spec.meta.sources[0].name
    bottom = a.plan.view if a.plan else a.view(ViewType.bottom)
    view_id = vid.get(bottom.id, "bottom") if bottom else "bottom"
    # printed overall length / width
    plen = pwid = None
    for c in spec.callouts:
        v = co.printed_length(c.raw_text)
        if v and plen is None:
            plen = (v, c.raw_text)
        w = co.printed_width(c.raw_text)
        if w and pwid is None:
            pwid = (w, c.raw_text)
    # a vector PDF page keeps its physical units even when the outline came from the render
    is_vec_page = a.page.pdf_info is not None and a.page.page_class in ("vector", "mixed")
    one_to_one = (
        (25.4 / 72.0) if ps.units == "pt" else ((25.4 / float(a.page.dpi)) if is_vec_page else None)
    )
    scale, warns = resolve_plan_scale(
        view_id,
        ps.length_units,
        ps.width_units,
        ps.units,
        cfg,
        manual=opts.manual,
        units_per_px=ps.units_per_px,
        printed_length_mm=plen,
        printed_width_mm=pwid,
        size=opts.size,
        vector_one_to_one=one_to_one,
    )
    spec.scales.append(scale)
    spec.warnings += warns
    s = scale.mm_per_unit
    pts = ensure_ccw(ps.frame.to_frame(ps.contour) * s)
    meas = outline_measures(pts)
    p_out = prov(
        src,
        ps.method,
        page=page_idx,
        location=list(bottom.bbox) if bottom else None,
        units="px",
        confidence=0.8 if ps.method == Method.vector else 0.6,
        note="; ".join(ps.notes[:3]),
    )
    conf = float(min(scale.confidence, 0.9 if ps.method == Method.vector else 0.75))
    o = Outline(
        view_id=view_id,
        points=_poly(pts),
        corner_indices=ps.corners,
        confidence=conf,
        provenance=[p_out],
    )
    o.measures.overall_length = estimated(meas["length"][0], p_out, confidence=conf)
    for key, wname, xname in (
        ("ball", "ball_width", "ball_x"),
        ("waist", "waist_width", "waist_x"),
        ("heel", "heel_width", "heel_x"),
    ):
        w, x = meas[key]
        setattr(o.measures, wname, estimated(w, p_out, confidence=conf * 0.95))
        setattr(o.measures, xname, estimated(x, p_out, confidence=conf * 0.95))
    if scale.status == Status.confirmed:
        o.measures.overall_length.status = Status.estimated  # geometry still machine-extracted
    spec.outline = o
    for v in spec.views:
        if v.id == view_id:
            v.transform = Affine2D(**dict(zip("abcdef", ps.frame.affine(s), strict=True)))
            v.units = "px"
            if ps.units == "pt":  # transform expects page px: fold in pt-per-px
                k = ps.units_per_px
                t = v.transform
                v.transform = Affine2D(a=t.a * k, b=t.b * k, c=t.c, d=t.d * k, e=t.e * k, f=t.f)
            v.notes.append(
                f"heel confidence {ps.heel_conf:.2f}, lateral confidence {ps.lateral_conf:.2f}"
            )
    if ps.lateral_conf < 0.4:
        spec.warnings.append(
            "medial/lateral side is uncertain (outline nearly symmetric): check +Y = lateral"
        )
    if ps.heel_conf < 0.4:
        spec.warnings.append("heel/toe direction is uncertain: check X runs heel -> toe")

    L = meas["length"][0]

    def to_mm(poly_src: np.ndarray) -> np.ndarray:
        return ps.frame.to_frame(poly_src) * s

    def px_to_mm(poly_px: np.ndarray) -> np.ndarray:
        return ps.frame.to_frame(np.asarray(poly_px, dtype=float) * ps.units_per_px) * s

    a_plan_px = abs(cv2.contourArea(ps.contour.astype(np.float32))) / (
        ps.units_per_px**2 if ps.units == "pt" else 1
    )
    for i, d in enumerate(ps.lugs):
        outer = ensure_ccw(to_mm(d["outer"]))
        inner = ensure_ccw(to_mm(d["inner"])) if d.get("inner") is not None else None
        cx = float(outer[:, 0].mean())
        spec.tread.lugs.append(
            LugRegion(
                id=f"lug{i}",
                polygon=_poly(outer),
                inner_polygon=_poly(inner) if inner is not None else None,
                kind="lug",
                zone=_zone(cx, L),
                area_mm2=round(abs(float(cv2.contourArea(outer.astype(np.float32)))), 2),
                nesting_depth=int(d.get("nesting", 2)),
                status=Status.estimated,
                confidence=float(d.get("conf", 0.5)),
            )
        )
    for i, d in enumerate(ps.regions):
        outer = ensure_ccw(to_mm(d["outer"]))
        cx = float(outer[:, 0].mean())
        spec.tread.regions.append(
            LugRegion(
                id=f"region{i}",
                polygon=_poly(outer),
                kind="region",
                zone=_zone(cx, L),
                area_mm2=round(abs(float(cv2.contourArea(outer.astype(np.float32)))), 2),
                nesting_depth=1,
                status=Status.estimated,
                confidence=float(d.get("conf", 0.3)),
            )
        )
    shaded = a.plan is not None and a.plan.mode == "shaded" and a.vector is None
    spec.tread.method = (
        "vector closed loops + nesting"
        if a.vector is not None
        else (
            "shaded render: edge-bounded regions (best effort)"
            if shaded
            else "raster face graph: connected non-background faces (wall facets + top face)"
        )
    )
    if shaded:
        spec.tread.notes.append(
            "Tread from a shaded render is best effort: regions are edge-bounded areas, not confirmed lugs."
        )
    spec.tread.notes.append(
        "Raised lug vs recessed pocket cannot be told from line drawings alone; double-line shapes are stored as lugs (estimated)."
    )
    _ = a_plan_px
    # logos
    for lg in a.logos:
        poly = px_to_mm(lg["polygon"])
        c = poly.mean(axis=0)
        ext = poly.max(axis=0) - poly.min(axis=0)
        spec.logos.append(
            Logo(
                name="logo (yellow)",
                position=_pt(c),
                size=_pt(ext),
                rotation_deg=float(lg["angle"]),
                polygon=_poly(poly),
                depth=missing(raw=None),
                provenance=[
                    prov(
                        src,
                        Method.derived,
                        page=page_idx,
                        location=list(lg["center"]),
                        confidence=0.6,
                    )
                ],
            )
        )
    # section lines (plan side)
    a._px_to_mm = px_to_mm  # type: ignore[attr-defined]
    a._outline_mm = pts  # type: ignore[attr-defined]
    a._mm_per_px = s * ps.units_per_px  # type: ignore[attr-defined]


def _build_side(spec: Spec, a: PageAnalysis, vid, page_idx) -> None:
    if a.side is None or spec.outline is None:
        if a.view(ViewType.side) is not None and a.side is None:
            spec.warnings.append("side view found but no profile could be extracted")
        return
    src = spec.meta.sources[0].name
    L = spec.outline.measures.overall_length.value or 0
    bottom, top, m, k = side_to_xz(a.side, L)
    v_id = vid.get(a.side.view.id, "side")
    p = prov(
        src,
        Method.derived,
        page=page_idx,
        location=list(a.side.view.bbox),
        confidence=0.5,
        note="side view length matched to outline length; " + "; ".join(a.side.notes),
    )
    n = 240
    b = resample(bottom, n, closed=False)
    t = resample(top, n, closed=False) if top is not None else None
    sp = SideProfile(
        view_id=v_id,
        bottom_curve=_poly(b),
        top_curve=_poly(t) if t is not None else None,
        provenance=[p],
    )
    sp.toe_spring = estimated(m.get("toe_spring"), p, confidence=0.45)
    sp.heel_lift = estimated(m.get("heel_lift"), p, confidence=0.4)
    sp.rocker_apex_x = estimated(m.get("rocker_apex_x"), p, confidence=0.35)
    if "heel_stack" in m:
        sp.heel_stack = estimated(m["heel_stack"], p, confidence=0.3)
        sp.forefoot_stack = estimated(m["forefoot_stack"], p, confidence=0.3)
        sp.drop = estimated(m["drop"], p, confidence=0.25)
        sp.heel_pitch_deg = estimated(m["heel_pitch_deg"], p, confidence=0.25, unit="deg")
    sp.ground_side = {
        ("lo", True): "left",
        ("hi", True): "right",
        ("lo", False): "top",
        ("hi", False): "bottom",
    }[(a.side.ground_side, a.side.vertical)]  # type: ignore[assignment]
    spec.side_profile = sp
    # page px -> (X, Z) mm for drawing the side profile over the source (ground tilt ignored)
    aff = side_affine(a.side, k)
    for v in spec.views:
        if v.id == v_id:
            v.transform = Affine2D(**dict(zip("abcdef", aff, strict=True)))
            v.notes.append(
                "transform maps page px to side-profile (X, Z) mm; ground tilt not included"
            )
    spec.scales.append(
        ViewScale(
            view_id=v_id,
            mm_per_unit=k,
            unit="px",
            method="derived",
            reference="side-view length matched to plan outline length",
            confidence=0.5,
        )
    )


def _build_sections(spec: Spec, a: PageAnalysis, ps: PlanSource | None, vid, page_idx) -> None:
    src = spec.meta.sources[0].name
    px_to_mm = getattr(a, "_px_to_mm", None)
    outline_mm = getattr(a, "_outline_mm", None)
    plan_mm_per_px = getattr(a, "_mm_per_px", None)
    # plan-side section lines
    lines = []
    if px_to_mm is not None:
        if a.vector is not None and a.vector.section_lines:
            k = float(a.page.dpi) / 72.0
            src_lines = [
                SectionLineRaw(p * k, None, False, "unknown") for p in a.vector.section_lines
            ]
            # reuse raster labels/orientation where available
            src_lines = a.section_lines or src_lines
        else:
            src_lines = a.section_lines
        for sl in src_lines:
            path = px_to_mm(sl.path_px)
            dense = resample(path, 400, closed=False)
            inside = np.array([point_in_poly(outline_mm, q) for q in dense])
            # Section profiles are drawn aligned with the plan view, so the profile length
            # corresponds to the X extent of the cut inside the outline (not the path length,
            # which is longer for a jogged line).
            inside_len = float(np.ptp(dense[inside][:, 0])) if inside.sum() >= 2 else 0.0
            lines.append((sl, path, inside_len))

    # section views
    def label_from_text(view: ViewCandidate) -> str | None:
        x0, y0, x1, y1 = view.bbox
        mx, my = 0.25 * (x1 - x0), 0.25 * (y1 - y0)
        best = None
        for c in spec.callouts:
            if c.parsed.section_label:
                cx, cy = (c.bbox[0] + c.bbox[2]) / 2, (c.bbox[1] + c.bbox[3]) / 2
                if x0 - mx <= cx <= x1 + mx and y0 - my <= cy <= y1 + my:
                    best = c.parsed.section_label
        return best

    plan_vertical = ps is not None and abs(ps.frame.ax[1]) > abs(ps.frame.ax[0])
    used_lines: set[int] = set()
    sec_objs: list[Section] = []
    ordered = sorted(a.sections, key=lambda s: (s.view.bbox[1], s.view.bbox[0]))
    # Pairing without readable labels: longitudinal view <-> longitudinal line; transverse views
    # top-to-bottom on the page <-> transverse lines toe-to-heel when the plan's toe points up
    # (reversed otherwise). This is a drawing convention, so such labels stay "estimated".
    toe_up = ps is not None and (ps.frame.ax[1] < 0 if plan_vertical else ps.frame.ax[0] < 0)
    trans_lines = sorted(
        [i for i, (sl, _, _) in enumerate(lines) if sl.orientation == "transverse"],
        key=lambda i: -float(np.mean(lines[i][1][:, 0])),  # toe (large X) first
    )
    if not toe_up:
        trans_lines = trans_lines[::-1]
    for s in ordered:
        label = label_from_text(s.view)
        label_src = "text"
        longitudinal = s.vertical == plan_vertical if ps is not None else s.vertical
        orient = "longitudinal" if longitudinal else "transverse"
        match = None
        if label:
            for i, (sl, _path, _il) in enumerate(lines):
                if i not in used_lines and sl.label and sl.label * 2 == label:
                    match = i
                    break
        if match is None:
            pool = (
                trans_lines
                if orient == "transverse"
                else [i for i, (sl, _, _) in enumerate(lines) if sl.orientation == orient]
            )
            match = next((i for i in pool if i not in used_lines), None)
        if label is None:
            if match is not None and lines[match][0].label:
                label = lines[match][0].label * 2
                label_src = "section line"
            else:
                label = "?"
                label_src = "none"
        notes = []
        if match is not None:
            used_lines.add(match)
            sl, path, inside_len = lines[match]
            if orient == "longitudinal" and inside_len > 0:
                k = inside_len / s.span_px
                ref = f"section length matched to X-extent of the {sl.label}-{sl.label} cut inside the outline ({inside_len:.1f} mm)"
                sconf = 0.5
            else:
                # transverse: outline width along the line
                k, ref, sconf = _transverse_scale(path, outline_mm, s.span_px)
        elif plan_mm_per_px is not None:
            k, ref, sconf = (
                plan_mm_per_px,
                "no matching section line: assumed plan-view scale",
                0.25,
            )
            notes.append("scale assumed equal to plan view")
        else:
            continue
        prof = section_local(s, k)
        meas = section_measures(s, k)
        p = prov(
            src,
            Method.derived,
            page=page_idx,
            location=list(s.view.bbox),
            confidence=sconf,
            note=f"label from {label_src}; {ref}; " + "; ".join(s.notes),
        )
        sec = Section(
            label=label,
            orientation=orient,
            view_id=vid.get(s.view.id),
            profile=_poly(prof),
            provenance=[p],
            measured={k_: estimated(v, p, confidence=sconf * 0.8) for k_, v in meas.items()},
        )
        if match is not None:
            path = lines[match][1]
            sec.line_start, sec.line_end = _pt(path[0]), _pt(path[-1])
            sec.line_path = _poly(path)
        sec_objs.append(sec)
        for v in spec.views:
            if v.id == vid.get(s.view.id):
                v.label = label
        spec.scales.append(
            ViewScale(
                view_id=vid.get(s.view.id, label),
                mm_per_unit=k,
                unit="px",
                method="derived" if match is not None else "assumed",
                reference=ref,
                confidence=sconf,
            )
        )
    # section lines without a drawn profile
    for i, (sl, path, _il) in enumerate(lines):
        if i in used_lines:
            continue
        sec_objs.append(
            Section(
                label=(sl.label or "?") * 2,
                orientation=sl.orientation,
                line_start=_pt(path[0]),
                line_end=_pt(path[-1]),
                line_path=_poly(path),
                status=Status.estimated,
                provenance=[
                    prov(
                        src,
                        Method.derived,
                        page=page_idx,
                        confidence=0.4,
                        note="section line found, no profile view matched",
                    )
                ],
            )
        )
    spec.sections = sec_objs


def _transverse_scale(path_mm: np.ndarray, outline_mm: np.ndarray | None, span_px: float):
    if outline_mm is None:
        return 1.0, "no outline", 0.1
    p0, p1 = path_mm[0], path_mm[-1]
    d = p1 - p0
    d = d / (np.linalg.norm(d) + 1e-9)
    nrm = np.array([-d[1], d[0]])
    tn = np.column_stack([(outline_mm - p0) @ nrm, (outline_mm - p0) @ d])
    wp = width_profile(tn, np.array([0.0]))
    width = float(wp[0, 1] - wp[0, 0]) if not np.isnan(wp[0, 0]) else 0.0
    if width <= 0:
        return 1.0, "section line misses outline", 0.1
    return (
        width / span_px,
        f"section width matched to outline width along the line ({width:.1f} mm)",
        0.45,
    )


def _apply_callouts(spec: Spec, a: PageAnalysis, ps: PlanSource | None, cfg: Config) -> None:
    src = spec.meta.sources[0].name
    min_conf = cfg.ocr.min_confidence / 100.0
    px_to_mm = getattr(a, "_px_to_mm", None)
    view_types = {v.id: v.type for v in spec.views}
    for c in spec.callouts:
        if not c.resolved_to:
            continue
        # An OCR'd number only counts with context (a unit, a keyword or TYP): a bare digit read
        # from handwriting ("4 / f") is far more likely noise than a dimension.
        has_context = bool(c.parsed.unit or c.parsed.keywords or c.parsed.typ or c.parsed.material)
        good = c.method == Method.vector or (c.ocr_confidence >= min_conf and has_context)
        p = prov(
            src,
            c.method,
            page=c.page,
            location=c.bbox,
            confidence=c.ocr_confidence,
            note=f"callout {c.id}: {c.raw_text!r}",
        )
        path = c.resolved_to
        if path.startswith("material_zones:"):
            mat = path.split(":", 1)[1]
            poly, loc = [], None
            if (
                c.anchor
                and px_to_mm is not None
                and view_types.get(c.view_id or "") == ViewType.bottom
            ):
                loc_mm = px_to_mm(np.array([c.anchor]))[0]
                loc = _pt(loc_mm)
                if a.tread is not None and a.tread.face_labels is not None:
                    fp = a.tread.face_polygon_at(tuple(c.anchor))
                    if fp is not None:
                        poly = _poly(ensure_ccw(px_to_mm(fp)))
            spec.material_zones.append(
                MaterialZone(
                    id=f"zone{len(spec.material_zones)}",
                    polygon=poly,
                    material=mat,
                    label=c.raw_text,
                    location=loc,
                    status=Status.estimated,
                    provenance=[p],
                )
            )
            c.notes.append(
                "material zone polygon = drawing face at the leader tip"
                if poly
                else "material zone location only"
            )
            continue
        if path == "meta.topline":
            spec.meta.topline = co.extract_meta_text(c.raw_text).get("topline", c.raw_text)
            continue
        if path == "meta.last_code":
            spec.meta.last_code = co.extract_meta_text(c.raw_text).get("last_code", c.raw_text)
            continue
        if path == "meta.size":
            spec.meta.notes.append(
                f"size callout {c.raw_text!r} is ambiguous (e.g. '8' vs 'B'); not used for scale"
            )
            continue
        if path.startswith("section_label:"):
            continue
        val = c.parsed.value
        sv = (
            estimated(
                abs(val) if path != "thicknesses.recess_depth" else val,
                p,
                confidence=0.9 * c.ocr_confidence,
                raw=c.raw_text,
            )
            if (good and val is not None)
            else missing(p, raw=c.raw_text, confidence=c.ocr_confidence)
        )
        if not good:
            c.notes.append(
                f"OCR confidence {c.ocr_confidence:.2f} below {min_conf:.2f}: value left missing for manual entry"
            )
        if path.startswith("thicknesses."):
            field_ = path.split(".", 1)[1]
            cur = getattr(spec.thicknesses, field_)
            setattr(
                spec.thicknesses,
                field_,
                better(sv, cur)
                if cur.status != Status.missing or sv.status != Status.missing
                else sv,
            )
        elif path == "sections.dimensions":
            sec = _section_for_view(spec, c.view_id)
            if sec is not None:
                kind = _dimension_kind(c)
                sec.dimensions.append(Dimension(kind=kind, value=sv, callout_id=c.id))
            else:
                spec.thicknesses.extras[f"callout_{c.id}"] = sv
        elif path.startswith("outline.measures"):
            pass  # used for scale
    # dimensions in section views that resolved to thickness fields also go on the section
    for c in spec.callouts:
        if (
            c.resolved_to
            and c.resolved_to.startswith("thicknesses.")
            and view_types.get(c.view_id or "") == ViewType.section
        ):
            sec = _section_for_view(spec, c.view_id)
            if sec is not None:
                val = getattr(spec.thicknesses, c.resolved_to.split(".", 1)[1])
                sec.dimensions.append(
                    Dimension(kind=c.resolved_to.split(".", 1)[1], value=val, callout_id=c.id)
                )


def _section_for_view(spec: Spec, view_id: str | None) -> Section | None:
    return next((s for s in spec.sections if s.view_id and s.view_id == view_id), None)


def _dimension_kind(c: Callout) -> str:
    kw = set(c.parsed.keywords)
    for k in ("base", "lug", "shank", "flare", "wall"):
        if k in kw:
            return k
    if c.parsed.negative:
        return "recess"
    return "unknown"


def _finalize_thicknesses(spec: Spec) -> None:
    """Fill thickness fields still missing from section-profile measurements (derived)."""
    for sec in spec.sections:
        for key in ("base_thickness", "lug_depth"):
            meas = sec.measured.get(key)
            if meas is None or meas.value is None:
                continue
            cur = getattr(spec.thicknesses, key)
            if cur.status == Status.missing and cur.value is None:
                d = meas.model_copy(deep=True)
                d.confidence = min(d.confidence, 0.35)
                for p in d.provenance:
                    p.note = (p.note or "") + f" | measured on section {sec.label} profile"
                setattr(spec.thicknesses, key, d)
    # lug depth onto lugs
    ld = spec.thicknesses.lug_depth
    sld = spec.thicknesses.shank_lug_depth
    for lug in spec.tread.lugs:
        src = sld if (lug.zone == "midfoot" and sld.value is not None) else ld
        if src.value is not None:
            d = src.model_copy(deep=True)
            d.confidence = min(d.confidence, 0.4)
            lug.depth = d
    rd = spec.thicknesses.recess_depth
    if rd.value is not None:
        spec.tread.notes.append(
            f"recess depth {rd.value} mm (TYP) known but which regions are recessed is not determined"
        )


# --------------------------------------------------------------------------- outputs


def write_outputs(spec: Spec, analyses: list[PageAnalysis], outdir: Path) -> dict[str, Path]:
    from .report import text_report
    from .spec import save_spec

    outdir.mkdir(parents=True, exist_ok=True)
    dbg = outdir / "debug"
    dbg.mkdir(exist_ok=True)
    files: dict[str, Path] = {}
    files["spec"] = save_spec(spec, outdir / "spec.json")
    a = max(analyses, key=lambda an: an.plan.view.scores.get("bottom", 0.0) if an.plan else -1.0)
    H, W = a.page.rgb.shape[:2]
    href = f"../pages/page_{a.page.index:03d}.png"

    # 01 masks
    cv2.imwrite(
        str(dbg / "01_masks.png"), cv2.cvtColor(debug_composite(a.masks), cv2.COLOR_RGB2BGR)
    )
    # 02 views
    sv = SvgOverlay(W, H, href)
    for v in a.views:
        col = {
            "bottom": COLORS["outline"],
            "side": COLORS["side"],
            "section": COLORS["section"],
        }.get(v.type.value, "#aaaaaa")
        sv.rect(v.bbox, col, 2 if v.type != ViewType.annotation else 0.7, f"{v.id}:{v.type.value}")
    files["views_svg"] = sv.save(dbg / "02_views.svg")
    # 03 outline + 04 tread + 05 side + 06 sections, all in one overlay set
    png = PngOverlay(a.page.rgb)
    s_out = SvgOverlay(W, H, href)
    s_tread = SvgOverlay(W, H, href)
    s_side = SvgOverlay(W, H, href)
    s_sec = SvgOverlay(W, H, href)
    for v in a.views:
        if v.type != ViewType.annotation:
            png.rect(v.bbox, COLORS["view"], f"{v.type.value}")
    if a.plan is not None:
        k = 1.0
        contour_px = a.plan.contour_px
        if a.vector is not None:
            k = float(a.page.dpi) / 72.0
            contour_px = a.vector.outline * k
        png.poly(contour_px, COLORS["outline"], width=png.t + 1)
        s_out.poly(contour_px, COLORS["outline"], 2)
        lugs = a.vector.lugs if a.vector is not None else (a.tread.lugs if a.tread else [])
        regions = a.vector.regions if a.vector is not None else (a.tread.regions if a.tread else [])
        for d in lugs:
            png.poly(d["outer"] * k, COLORS["lug"])
            s_tread.poly(d["outer"] * k, COLORS["lug"], 1.2)
            if d.get("inner") is not None:
                png.poly(d["inner"] * k, COLORS["lug_inner"])
                s_tread.poly(d["inner"] * k, COLORS["lug_inner"], 0.8)
        for d in regions:
            png.poly(d["outer"] * k, COLORS["region"])
            s_tread.poly(d["outer"] * k, COLORS["region"], 0.8, dash="3,2")
        for sl in a.section_lines:
            png.poly(sl.path_px, COLORS["section_line"], closed=False, width=png.t + 1)
            s_out.poly(sl.path_px, COLORS["section_line"], 2, closed=False, dash="6,4")
            png.text(
                *sl.path_px[0],
                f"{sl.label}{'' if sl.label_confident else '?'}",
                COLORS["section_line"],
            )
        for lg in a.logos:
            png.poly(lg["polygon"], COLORS["logo"])
            s_out.poly(lg["polygon"], COLORS["logo"], 1.5)
        # frame arrows: heel point and +X direction
        f = a.plan.frame
        o = f.origin + f.ax * f.t0
        tip = o + f.ax * 0.25 * a.plan.length_px
        lat = o + f.an * 0.12 * a.plan.length_px
        png.poly(np.array([o, tip]), "#000000", closed=False, width=png.t + 1)
        png.poly(np.array([o, lat]), "#ff00ff", closed=False, width=png.t + 1)
        png.text(*tip, "+X toe", "#000000")
        png.text(*lat, "+Y lat", "#ff00ff")
    if a.side is not None:
        sd = a.side
        if sd.vertical:
            b = np.column_stack([sd.bottom_px, sd.stations_px])
            t = np.column_stack([sd.top_px, sd.stations_px]) if sd.top_px is not None else None
        else:
            b = np.column_stack([sd.stations_px, sd.bottom_px])
            t = np.column_stack([sd.stations_px, sd.top_px]) if sd.top_px is not None else None
        png.poly(b, COLORS["side"], closed=False, width=png.t + 1)
        s_side.poly(b, COLORS["side"], 2, closed=False)
        if t is not None:
            png.poly(t, COLORS["side_top"], closed=False)
            s_side.poly(t, COLORS["side_top"], 1.2, closed=False)
    for sec in a.sections:
        png.poly(sec.contour_px, COLORS["section"], width=png.t + 1)
        s_sec.poly(sec.contour_px, COLORS["section"], 1.5)
    for c in spec.callouts:
        col = COLORS["callout"] if c.status == "resolved" else "#888888"
        png.rect(c.bbox, col, c.id)
        s_out.rect(c.bbox, col, 1, f"{c.id}: {c.raw_text[:24]}")
        if c.anchor:
            png.dot(*c.anchor, col)
    s_out.save(dbg / "03_outline.svg")
    s_tread.save(dbg / "04_tread.svg")
    s_side.save(dbg / "05_side.svg")
    s_sec.save(dbg / "06_sections.svg")
    files["overlay"] = png.save(outdir / "overlay.png")
    if spec.outline is not None:
        files["outline_svg"] = outline_svg_mm(
            outdir / "outline.svg",
            spec.outline.points,
            [lug.polygon for lug in spec.tread.lugs],
            [lug.inner_polygon for lug in spec.tread.lugs],
            [r.polygon for r in spec.tread.regions],
            [s.line_path for s in spec.sections if s.line_path],
            [lg.polygon for lg in spec.logos if lg.polygon],
        )
    rep = text_report(spec)
    files["report"] = outdir / "report.txt"
    files["report"].write_text(rep, encoding="utf-8")
    return files


def run_extract(
    path: str | Path, outdir: str | Path, cfg: Config, opts: ExtractOptions
) -> tuple[Spec, dict[str, Path], list[PageAnalysis]]:
    path, outdir = Path(path), Path(outdir)
    res = ingest(path, cfg, outdir, pages=opts.pages, do_deskew=opts.deskew)
    pdf_path = path if res.source.kind == "pdf" else None
    analyses = [
        analyze_page(p, cfg, do_ocr=opts.ocr, pdf_path=pdf_path, view_overrides=opts.view_overrides)
        for p in res.pages
    ]
    spec = build_spec(res, analyses, cfg, opts)
    files = write_outputs(spec, analyses, outdir)
    return spec, files, analyses


_ = (fit_closed_curve, polyline_length, SpecValue)
