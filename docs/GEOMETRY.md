# sole2cad: geometry and exports (Milestones 4–5)

`sole2cad build <spec.json>` turns an extracted spec into CAD. This page covers the method, the assumptions behind it, and its limits. For how a designer uses the outputs in Rhino, see [RHINO.md](RHINO.md).

## 1. Inputs and parameters (`geometry/params.py`)

Every build parameter records where its value came from. The export report lists the source of each one and flags defaults in red.

| parameter | priority (first wins) | default |
|---|---|---|
| base_thickness | CLI / API override → spec `thicknesses.base_thickness` (callout) → measured on a section profile | 3.0 mm |
| lug_depth | override → spec → measured | 3.0 mm |
| shank_lug_depth (midfoot lugs) | override → spec | = lug_depth |
| wall_height (sidewall) | override → transverse section profiles whose walls are ≥ 3 mm taller than the base (clamped to 25 mm) | 0 (none) |
| wall_thickness / flare_out | override → spec | 2.0 / 0 mm |
| logo_depth (recess) | override → spec logo depth | 0.5 mm, capped at 50% of the base |
| draft_deg, edge_margin, toe_spring, heel_lift | override only (toe spring and heel lift otherwise come from the side profile) | 0°, 1.0 mm, –, – |
| regions_as_lugs | off; single-loop "regions" are not built unless asked | false |

## 2. Curves (`geometry/curves.py`)

* **Polygon cleaning**: tiny segments (< 0.05 mm) are dropped. Orientation is set CCW for outer loops and CW for holes. Self-intersections are detected with an O(n²) segment test and **repaired** by rasterizing at 0.05 mm and re-tracing the outer contour. A polygon that can't be repaired is skipped and logged.
* **Outline NURBS**: a degree-3 interpolating B-spline (OCC `GeomAPI_Interpolate`) through 160 arc-length-resampled outline points. It is periodic when the outline has no corners. With corners it is open pieces joined at the kinks, so corners stay sharp. The same curve is written to the STEP, DXF (`SPLINE` with poles and knots) and .3dm (`NurbsCurve`), and the build script rebuilds it.
* **Lugs, regions, zones, logo**: closed polylines (they come from straight-sided drawings).

## 3. Solid (`geometry/solid.py`)

**Method: band intersection.** It is exact in plan and in side view.

```
slab    = outline prism (outline extruded vertically)
          ∩ rocker band (XZ region between z_u(x) and z_u(x)+base, extruded across Y)
lug_i   = lug prism ∩ (outline inset by edge_margin) prism ∩ band(z_u(x)−depth_i, z_u(x)+base/2)
outsole = slab − logo pad − recesses ∪ sidewall ring ∪ lugs
```

Here `z_g(x)` is the rocker (ground contact, Z = 0 where the sole touches the ground) and `z_u = z_g + lug_depth` is the base underside. Lugs hang down from the base to the ground. Shank lugs (midfoot) are shorter, so they don't reach the ground.

**Why not loft transverse sections** (as originally planned): a loft needs sections down to zero width at the toe and heel tips, which are degenerate sections. The band method has no such case, uses only simple booleans, and runs identically in OpenCascade and RhinoCommon. Transverse section shapes are used only for the sidewall height. The cross-section of the base is flat, and section curvature is not modelled.

**Rocker** (`geometry/rocker.py`): the lower envelope of the side profile's bottom edge, which includes lug teeth. It is computed with a 10 mm grey opening (removes the gaps between lugs while keeping slopes and end heights), 2 mm Gaussian smoothing, and both ends padded by linear extrapolation. Toe spring and heel lift overrides rescale the rise in front of the rocker apex or behind the heel contact. With no side view, the rocker is flat.

**Faceting (important).** In testing, OpenCascade booleans between two swept B-spline surfaces (the B-spline outline prism and a B-spline rocker band) returned volumes that were wrong by −64% to +200%, while still reporting "valid". So the OCC solid uses:
* a **400-facet polygon** of the NURBS outline (chord error about 0.01 mm);
* a **120-station polyline** rocker band.

That combination matches the analytic volume (area × base) to 0.01% on every sample. **STEP and STL are therefore finely faceted.** The exported curves stay true NURBS, and `build_in_rhino.py` rebuilds a smooth NURBS solid in Rhino. That is the recommended path for editing.

**Robustness**
* Faces are oriented before extruding, and `BRepLib.OrientClosedSolid` is the safety net. An inside-out prism is treated as its complement by OCC booleans.
* Lugs and the sidewall overlap the slab by half the base thickness instead of touching face to face; near-coplanar contact made booleans fail.
* Lug unions are batched, with a per-lug fallback. Each lug outcome (ok / skipped / failed plus the reason) goes into the report. A bad lug never stops the export.
* If the band intersection fails, the slab falls back to a flat extrusion of the outline. This is flagged as `FALLBACK` in the method and in the report.

**Validation** (`geometry/validate.py`):
* BRepCheck validity, and closedness (no free edges via `ShapeAnalysis_FreeBounds`);
* volume and bounding box;
* **slab volume ÷ (outline area × base)**, which must be 1.000 (an analytic self-check);
* min and median wall thickness from vertical rays at the stations (60 by default, denser at the ends; 3 rays per station).

## 4. Exports (`export/`)

| file | content |
|---|---|
| `sole2cad.dxf` | Layers OUTLINE (spline), TREAD_LUGS, TREAD_LUG_TOPS, TREAD_REGIONS, RECESSES, SECTION_LINES, SECTION_<X>, SIDE_PROFILE, MATERIAL_<name>, LOGO, ANNOTATIONS. `$INSUNITS` = 4 (mm). Side and section profiles are laid out flat below the plan. |
| `sole2cad.svg` | The same layers as `<g>` groups, in mm. |
| `outsole.step` | AP214, mm: the outsole solid. |
| `material_zones.step` | One body per material zone (the part of the base inside the zone polygon). It overlaps the outsole on purpose: it is for material assignment, not a second part. |
| `sole2cad.3dm` | rhino3dm, mm, tolerance 0.01. See RHINO.md for the layer tree. The solid is a **mesh** here, because rhino3dm can't create B-reps from OCC geometry. |
| `build_in_rhino.py` + `build_params.json` + `spec.json` | The native Rhino build (RHINO.md). |
| `outsole.stl` / `outsole.glb` | Preview meshes (0.1 mm tolerance). GLB has face colours: rubber, lugs, Exposed EVA zones, TPU, logo. |
| `source_page.png` | The source page, used as the trace image. |
| `export_report.html` | Thumbnails, key dimensions, parameters and their sources, validation, lug outcomes, every estimated and missing value, files, and the Rhino check once it has run. |
| `build_log.json` | The machine-readable version of the above. |
| `rhino_check.json` | Written by `sole2cad verify-rhino`. |

## 5. Results on real drawings

The drawings are a client's and are not in this repository; they are described by type only (see [ACCURACY.md](ACCURACY.md)). The scale comes from the size table (`--size "US M 9"`). Rhino results are from Rhino 9.1.26315 via `sole2cad verify-rhino`.

| drawing | OCC solid | lugs | Rhino: .3dm / STEP / DXF | build_in_rhino.py vs OCC |
|---|---|---|---|---|
| clean annotated PNG | valid, closed | all built | all pass; STEP volume identical | valid solid, volume +0.00%, bbox 0.006 mm; ray-sampled base and lug thickness match the callouts |
| sketch TIF (no callouts) | valid, closed (default thicknesses) | all built | all pass | +0.01%, 0.003 mm |
| shaded render JPG | valid, closed, sidewall estimated | – (no tread drawn) | all pass | +0.01%, 0.010 mm |
| vector PDF tech pack (confidential, local only) | valid, single solid | all built | all pass | within 0.01% volume, bbox within 0.5 mm |

## 6. Limits and assumptions

* **Not final geometry.** Every build comes from an unconfirmed spec, and the report says so. Dimensions are only as good as the extraction and the scale assumption.
* **Flat base cross-section**: no transverse curvature, cupping, or bevel apart from the optional vertical sidewall. `flare_out` makes the sidewall stand out by that amount; it is not a tapered flare.
* **Raised vs recessed** isn't known from line drawings. Every closed double-line shape becomes a raised lug at `lug_depth` (midfoot: `shank_lug_depth`). `recess_depth` is known (e.g. "-1mm TYP"), but which regions it applies to isn't, so nothing is recessed apart from the logo pad.
* **Draft** is applied as a ruled loft between the polygon and its inward offset. Lugs too small for the offset are built straight and logged.
* **Lugs are clipped** to the outline inset by `edge_margin` (1 mm), so lugs drawn up to the edge lose that margin.
* **The rocker is plan-independent**: Z depends only on X (no medial/lateral tilt or torsion).
* **STEP and STL are faceted** (see §3). Use the Rhino build script for smooth, editable NURBS.
* **Sidewall height** comes from partially traced transverse sections (e.g. on shaded renders) and is a rough estimate. Override it with `--wall-height`.
