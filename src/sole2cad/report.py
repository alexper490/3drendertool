"""Short plain-text extraction report: what was found, what is estimated, what is missing."""

from __future__ import annotations

from .spec import Spec, SpecValue, Status


def _fmt(v: SpecValue) -> str:
    if v.value is None:
        raw = f" (raw: {v.raw!r})" if v.raw else ""
        return f"MISSING{raw}"
    unit = "" if v.unit in ("", None) else f" {v.unit}"
    m = v.provenance[0].method.value if v.provenance else "?"
    return f"{v.value:.2f}{unit}  [{v.status.value}, {m}, conf {v.confidence:.2f}]"


def text_report(spec: Spec) -> str:
    L: list[str] = []
    src = spec.meta.sources[0] if spec.meta.sources else None
    L.append("sole2cad extraction report")
    L.append("=" * 60)
    if src:
        L.append(
            f"source      : {src.name}  ({src.kind}, {src.pages} page(s), {src.bytes / 1e6:.2f} MB)"
        )
        L.append(f"sha256      : {src.sha256}")
        if src.page_classes:
            L.append(f"page classes: {', '.join(src.page_classes)}")
    if spec.meta.confidential:
        L.append("CONFIDENTIAL: processed locally only. Do not upload or share these outputs.")
    if spec.meta.size:
        L.append(f"size        : {spec.meta.size.system.value} {spec.meta.size.value:g}")
    L.append(
        f"spec status : {'CONFIRMED' if spec.confirmed else 'NOT CONFIRMED (no final exports until the user confirms)'}"
    )
    L.append("")
    L.append("VIEWS")
    for v in spec.views:
        lab = f" {v.label}" if v.label else ""
        L.append(f"  {v.id:10s} {v.type.value:10s}{lab:4s} bbox={[int(b) for b in v.bbox]}")
    L.append("")
    L.append("SCALE")
    for s in spec.scales:
        L.append(
            f"  {s.view_id:10s} {s.mm_per_unit:.5f} mm/{s.unit}  {s.method.value:15s} conf {s.confidence:.2f}  {s.reference}"
        )
    L.append("")
    if spec.outline:
        m = spec.outline.measures
        L.append("OUTLINE (plan, mm)")
        L.append(
            f"  points           : {len(spec.outline.points)} (closed), corners kept sharp: {len(spec.outline.corner_indices)}"
        )
        L.append(f"  overall length   : {_fmt(m.overall_length)}")
        L.append(f"  ball width       : {_fmt(m.ball_width)} at X={m.ball_x.value or 0:.1f}")
        L.append(f"  waist width      : {_fmt(m.waist_width)} at X={m.waist_x.value or 0:.1f}")
        L.append(f"  heel width       : {_fmt(m.heel_width)} at X={m.heel_x.value or 0:.1f}")
    else:
        L.append("OUTLINE: not found")
    L.append("")
    if spec.side_profile:
        sp = spec.side_profile
        L.append("SIDE PROFILE")
        L.append(
            f"  bottom curve     : {len(sp.bottom_curve)} pts; top curve: {'yes' if sp.top_curve else 'no'}; ground side: {sp.ground_side}"
        )
        for name in (
            "toe_spring",
            "heel_lift",
            "rocker_apex_x",
            "heel_stack",
            "forefoot_stack",
            "drop",
            "heel_pitch_deg",
        ):
            L.append(f"  {name:16s} : {_fmt(getattr(sp, name))}")
    else:
        L.append("SIDE PROFILE: not found")
    L.append("")
    L.append(f"SECTIONS ({len(spec.sections)})")
    for s in spec.sections:
        has_line = "line" if s.line_path else "no line"
        has_prof = f"profile {len(s.profile)} pts" if s.profile else "no profile"
        L.append(f"  {s.label:4s} {s.orientation:12s} {has_line:8s} {has_prof}")
        for k, v in s.measured.items():
            L.append(f"       measured {k:18s}: {_fmt(v)}")
        for d in s.dimensions:
            L.append(f"       callout  {d.kind:18s}: {_fmt(d.value)}")
    L.append("")
    L.append("THICKNESSES")
    for name in type(spec.thicknesses).model_fields:
        if name == "extras":
            continue
        L.append(f"  {name:22s}: {_fmt(getattr(spec.thicknesses, name))}")
    for k, v in spec.thicknesses.extras.items():
        L.append(f"  extra {k:16s}: {_fmt(v)}")
    L.append("")
    t = spec.tread
    L.append("TREAD")
    L.append(f"  method   : {t.method}")
    L.append(
        f"  lugs     : {len(t.lugs)}  (by zone: "
        + ", ".join(
            f"{z} {sum(1 for x in t.lugs if x.zone == z)}" for z in ("heel", "midfoot", "forefoot")
        )
        + ")"
    )
    L.append(f"  regions  : {len(t.regions)} (closed shapes, role undetermined)")
    for n in t.notes:
        L.append(f"  note: {n}")
    L.append("")
    L.append(f"MATERIAL ZONES ({len(spec.material_zones)})")
    for z in spec.material_zones:
        L.append(
            f"  {z.id}: {z.material:12s} polygon {'yes' if z.polygon else 'no'}  location {z.location}  label {z.label!r}"
        )
    L.append(f"LOGOS ({len(spec.logos)})")
    for lg in spec.logos:
        L.append(f"  {lg.name}: centre {lg.position} size {lg.size} depth {_fmt(lg.depth)}")
    L.append("")
    L.append(f"CALLOUTS ({len(spec.callouts)})")
    for c in spec.callouts:
        val = "" if c.parsed.value is None else f" value={c.parsed.value:g}{c.parsed.unit or ''}"
        L.append(
            f"  {c.id:4s} {c.method.value:6s} conf {c.ocr_confidence:.2f} {c.status:10s} {c.raw_text!r:32s}{val}"
            f" -> {c.resolved_to or '-'}"
        )
    L.append("")
    est = [(p, v) for p, v in spec.iter_values() if v.status == Status.estimated]
    mis = [(p, v) for p, v in spec.iter_values() if v.status == Status.missing]
    L.append(f"ESTIMATED VALUES ({len(est)}) - usable, must be checked before confirming")
    for p, v in est:
        if p.startswith("tread.") or ".measured." in p:
            continue
        L.append(f"  {p}: {_fmt(v)}")
    L.append(f"MISSING VALUES ({len(mis)})")
    for p, v in mis:
        if p.startswith("tread."):
            continue
        L.append(f"  {p}{f'  raw {v.raw!r}' if v.raw else ''}")
    L.append("")
    L.append(f"WARNINGS ({len(spec.warnings)})")
    for w in spec.warnings:
        L.append(f"  ! {w}")
    return "\n".join(L) + "\n"
