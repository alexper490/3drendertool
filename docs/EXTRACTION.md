# sole2cad: 2D extraction (Milestones 0–3)

How `sole2cad extract` turns an outsole drawing into `spec.json`. It covers what each stage does, the thresholds it uses, where it fails, and how accurate it is on synthetic drawings with known answers and on real drawings.

Everything runs locally. Nothing in the code opens a network connection. Files that match `confidential_patterns` (default `["*confidential*"]`, checked against the file name and the PDF metadata) are flagged `meta.confidential = true` in the spec and the report. No external or LLM feature exists yet; the config flag `external_services_enabled` defaults to `false`. `samples/`, `outputs/` and `sole2cad.local.toml` (where you can add your own patterns) are git-ignored.

---

## 1. Conventions

| | |
|---|---|
| Units | mm everywhere in the spec. Source locations are in page **pixels** (`units: "px"`) of the normalized page image `outputs/<file>/pages/page_NNN.png`. |
| Plan frame | X runs heel→toe, and the heel back point sits at **X = 0**. Y is the medial/lateral width, **+Y lateral** (left foot unless `--foot right`). Z is up, and the ground contact plane is Z = 0. |
| Side profile | (X, Z) with the heel at X = 0. The ground plane is the longest lower convex-hull edge of the bottom curve. |
| Section profile | Local (s, z). s runs along the section, starting at the heel end for longitudinal sections and at page-left for transverse ones. z is measured up from the ground-side extreme. |
| `View.transform` | An affine map from page px to the view's mm frame: `X = a·u + b·v + c`, `Y = d·u + e·v + f`. |
| Every value | Every value is a `SpecValue {value, unit, status, confidence, provenance[], raw}`. `provenance` lists the file, page, px box, method (`vector` \| `ocr` \| `llm` \| `manual` \| `derived`), confidence, and a note. |
| Status | `confirmed` means the user said so; only a manual scale gets this today. `estimated` means extracted and usable, but it must be checked. `missing` means not found or unreadable, with the raw text kept. Nothing is final until `spec.confirmed = true`, which a later UI sets. |

---

## 2. Pipeline

```
ingest ─► colour masks ─► views ─► plan outline + frame ─► scale ─► tread
                                   │                               ├► section lines (plan)
                                   │                               └► logos, material zones
                                   ├► OCR / PDF text ─► callouts ─► thicknesses, meta
                                   ├► side profile (X,Z)
                                   └► section profiles (s,z) ─► measured thickness
```

### 2.1 Ingest (`ingest/`)
* **Type by magic bytes**: PDF, TIFF/BigTIFF, PNG, JPG, HEIC (needs the `heic` extra). File extensions are ignored.
* **TIFF**: read with tifffile + imagecodecs. It handles LZW/Deflate/JPEG compression, multiple pages, 1/8/16-bit and float samples, palette images, min-is-white, CMYK (converted naively without ICC), and associated or unassociated alpha (composited on white). Pillow is the fallback.
* **PNG/JPG**: EXIF orientation is applied and embedded ICC profiles are converted to sRGB.
* **PDF pages** are classified by drawing ops (path items) against image area:
  `raster` if images cover ≥ 50% of the page and there are < 200 ops; `vector` if images cover ≤ 5% and there are ≥ 20 ops; `empty` if < 20 ops; `mixed` otherwise.
  Pages are rendered with PyMuPDF at 300 dpi, capped so the long side is at most 9000 px. Poppler isn't needed.
* **Deskew**: the median deviation of long Hough lines from horizontal or vertical. The page is rotated only when |angle| is between 0.3° and 10° and at least 3 lines agree. Originals are never modified.

### 2.2 Colour separation (`extract/color.py`), HSV on OpenCV scales
| mask | rule (defaults, `[colors]` in config) |
|---|---|
| red | H ≤ 10 or H ≥ 160, S ≥ 25, V ≥ 60 |
| blue | 95 ≤ H ≤ 135, S ≥ 22, V ≥ 60 |
| yellow | 16 ≤ H ≤ 38, S ≥ 80, V ≥ 100 |
| black (linework) | S ≤ 80 and V ≤ T, where T = max(Otsu, paper − max(20, 4σ_paper)), clamped to [90, 238] |
| dark (shaded renders) | V ≤ min(paper − 40, 0.75·paper) |

The saturation floors are deliberately low, because marker colours in phone photos and JPEGs are pale (S around 25–55). Pixels within 2 px of any coloured stroke are removed from *black* and *dark*, so a red line's grey fringe can't act as geometry. Coloured specks under 4 px are dropped as JPEG chroma noise. The black threshold combines two estimates. Otsu alone splits dark strokes from light ones and loses faint pencil, which is what happened on a real sketch TIF.

### 2.3 Views (`extract/views.py`)
1. Geometry ink = black ∪ dark ∪ blue ∪ yellow. Red is handled separately as annotation.
2. **Bridge removal.** Long, thin, straight horizontal or vertical strokes (≥ 6% of the page's long side and ≤ 6 px thick) are removed when all three of these hold:
   * at least 8% of their length runs through empty paper;
   * they have a **free end** sticking out into the paper (outline straights continue into curves, and bands end on the outline);
   * after removal they touch ≥ 2 view-sized clusters. View-sized means ≥ 5% of the ink and ≥ 25% of the largest cluster's ink or bbox area.
   This removes heel baselines and length guide lines.
3. Connected components of the ink dilated by 0.6% of the page's long side become view candidates. A cluster smaller than min(0.4% of the page, 15% of the largest cluster) is an annotation. A cluster ≥ 90% inside a bigger view's box is merged into it (a logo inside the outline, for example).
4. **Classification:**
   * **bottom**: max of solidity² × exp(−((aspect − 2.7)/0.6)²) × min(1, fill/0.4). On shaded pages this is multiplied by dark_fraction², because the side view carries an unshaded upper.
   * **side**: long side within 0.7–1.35× the bottom's, and the same orientation preferred.
   * **section**: blue hatch over 5% of the cluster, or a large red/blue cluster (≥ 25% of the bottom length), or a large red-only cluster.
   * Everything else is `detail`.

### 2.4 Plan outline and frame (`extract/raster.py: extract_plan, plan_frame`)
* The crop is the view's box and region **grown by 2% of its size**. Segmentation's bridge removal can erase drawing pixels that coincide with a reference line, such as a heel resting on a baseline, and that shrinks the view's box.
* The ink is black ∪ yellow ∪ (red dilated by 3 px **within 4 px of black ink**). Red patches the gaps that crossing section lines cut into the outline. Leaders, arrowheads and labels standing off the outline are not added. Shaded renders also add *dark*.
* Long straight strokes with a free end (reference lines) are removed before closing. Their pixels inside the drawing's convex hull are put back, which keeps a tangent heel closed.
* The ink is closed with radius r ∈ {1, 2, 4, 7, 12}, holes are filled, the result is opened with a **stroke-sized** radius, and the largest component is kept. An opening as large as r would erode narrow strips of sole between the outline and the first tread band. The chosen r is the **smallest acceptable one whose area reaches 99% of the area at r = 7**, where acceptable means fill ≥ 25% of the bbox and solidity ≥ 0.8. A smaller radius that falls short has a leak.
* **Leak seal**: the filled shape is closed with radius 0.8% of the view's long side and holes are filled again. Bays reached through narrow gaps get filled, while the arch is untouched.
* For linework, the contour is moved to the stroke centerline, an erosion of half the stroke width estimated from the skeleton and distance transform.
* **Curve fit**: uniform resampling, then Gaussian smoothing (σ = 0.2% of the perimeter), then corner detection (turn > 50° over ±1.2% of the points), then a periodic cubic B-spline, or piecewise splines between corners so corners stay sharp. The result has 400 points.
* **Frame**: the long axis comes from polygon moments. **Heel = the narrower end** (max width over the first 35% against the last 35%). **Medial = the side with the deeper arch dip** (the edge falls below its 20%–75% chord over 30–60% of length). +Y is lateral. Both confidences are stored; a warning is raised below 0.4.
* **Measures**: length = max X. Ball = max width over 55–85% of L. Waist = min width over 30–60%. Heel = max width over 5–22%. The X station of each is stored.

### 2.5 Scale (`extract/scale.py`)
The first rule that applies wins:
0. **manual**: `--scale-points x1,y1,x2,y2 --scale-mm D` in page px. This is the user's explicit override, so it goes first, and it is the only path that gives status `confirmed`.
1. **printed dimension**: a callout like "L = 285 mm" or "overall length 285mm", or a width.
2. **size table**: `--size "US M 9"` etc. gives the outsole length = last length + 6 mm (`data/size_table.csv`). It is approximate and depends on the last.
3. **vector 1:1**: on PDF vector pages, if 1 pt = 0.3528 mm gives an outline length of 180–360 mm.
4. **assumed**: a default length of 280 mm, with confidence 0.1 and a loud warning.

The side view is scaled by matching its length to the outline length (`derived`). Section views are scaled from their own geometry: a longitudinal section's s-extent is matched to the X-extent of its section line inside the outline, and a transverse section's to the outline width along its line. If no section line is matched, the plan scale is assumed (confidence 0.25).

### 2.6 Tread (`extract_tread_linework`)
The face graph: **faces** are white regions enclosed by strokes inside the outline, eroded by the stroke width + 1. Faces smaller than 0.004% of the outline or with an inradius under 1.2 px are stroke noise. Red pixels within 4 px of black ink are added as walls; these are the gaps a crossing section line cut into lug outlines.
**Background faces** are those that touch the outline, are bigger than 6% of the outline, or are long and thin (longer than 0.35 × the max width with aspect > 5, i.e. channel bands).
Each connected group of the remaining faces, adjacent across one stroke, is one closed shape. A group of **2+ faces** is a double-line shape (wall facets + top face) and is stored as a **lug**: `kind="lug"`, outer polygon, `inner_polygon` = the largest face, `status` estimated. A **single face** is a `region` whose role is undetermined.
Raised and recessed can't be told apart from line drawings. Every shape stays `estimated` and the report says so.
**Shaded renders** are best effort: CLAHE + Canny closed regions with 0.2–5% of the outline area and solidity ≥ 0.75 become `regions` at confidence 0.2.
**Vector PDFs**: closed loops inside the outline become a containment tree. A loop with children is a lug (inner = its largest child) and a leaf loop is a region.

### 2.7 Side profile (`extract_side`, `side_to_xz`)
* A straight line parallel to the view covering ≥ 70% of its length (collinear pieces pooled) is a **ground reference line**. It is removed from the silhouette and fixes Z = 0 and the ground side.
* Rows cut by a crossing annotation line are interpolated: rows with < 25% of the median ink count.
* The longest run of rows with ≥ 15% of the median width is kept. This drops leaders and labels hanging off the ends.
* **Ground side**: the reference line if there is one. Otherwise the side whose edge lies along its supporting hull line for longer (difference ≥ 0.08), falling back to lug roughness (total variation of the high-pass edge).
* **Heel end**: taken from the plan view when both are drawn in the same orientation, otherwise the thicker end.
* **Metrics**: the ground plane is the longest lower-hull edge. Toe spring is Z_bottom at 98% of L and heel lift at 2% of L; the very end rows often hold the heel counter or upper. Rocker apex X is the toe-side end of the contact edge. Heel and forefoot stack (at 12% and 70% of L), drop, and pitch are only reported when the top curve gives a 3–80 mm stack.

### 2.8 Section lines and profiles
* **Lines**: red pixels around the plan (bbox + 12% of L), minus confidently read words and minus other views' boxes, are passed to HoughLinesP with min length 7% of L and max gap 4% of L. Then:
  * collinear duplicates are merged (angle < 4°, both endpoints within max(8 px, 2% of L), offset measured with the cluster's own normal);
  * near-parallel crossing pieces are joined into a kinked path;
  * end-to-end pieces are chained (gap ≤ 10% of L, bend < 60°);
  * paths are kept if they are ≥ 25% of L and ≥ 35% inside the outline;
  * paths lying along a longer path are dropped.
  Orientation is longitudinal if |cos| to the plan axis is above 0.7, transverse below 0.4. **Labels** come from confidently read single letters (OCR ≥ 80) near the ends. Otherwise A goes to the longitudinal line and B, C… to transverse lines toe→heel. Fallback labels show as `A?` in the overlay.
* **Profiles**: red ∪ blue, plus grey hatch strokes when the view is hatched, minus text boxes. This is closed, filled, and opened, and the largest piece plus pieces that *extend* it lengthwise are kept and bridged with one stroke. The closing radius is the smallest reaching 90% of the best fill. Pairing a view with a line uses "SECTION XX" text first. Otherwise longitudinal pairs with longitudinal, and transverse views top-to-bottom pair with transverse lines toe-to-heel.
* **Measured thickness**: per station, the material run length **minus one outline stroke width**. `base_thickness` is the 25th percentile and `lug_depth` is p95 − base, reported only when max thickness ≤ 15 mm (outsole-only profiles). Hatched midsole sections report min/p25/median/p95/max only.

### 2.9 Callouts (`extract/ocr.py`, `extract/callouts.py`)
* **Vector pages**: the PDF text layer is authoritative (method `vector`, confidence 0.95). If the text layer contains **no dimensions at all** (outlined text, common in Illustrator exports), local OCR runs on the render as a fallback.
* **Raster**: Tesseract 5.4 (local) runs on glyph groups of the red and black masks. Black excludes the inside of the plan and side views.
  * Glyphs are 5 px to 4.5% of the page tall. Thin strokes and arrow leaders (w ≥ 4.5h) are excluded so the leader can be followed to its **anchor** (the far tip).
  * Rows of dash-shaped glyphs are dashed lines, not words. Stacked lines are merged into one callout (psm 6).
* **Parsing**: the number and unit are read tolerantly. "rnm", "nvn", "mn" and similar are accepted as mm, and a leading I/l/| before a unit is read as 1. Also parsed: `(TYP)`, keywords (base, lug, shank, flare/flair, wall, …), materials (`Exposed` → eva_exposed, EVA, TPU, rubber), `Section XX`, topline, last code, and size. Size is always **ambiguous** (e.g. "8" against "B") and is never used for scale.
* **Resolution** to a spec path: flare → flare_out; shank → shank_lug_depth; lug → lug_depth; base → base_thickness; wall → wall_thickness; negative + TYP → recess_depth; TYP → typical_feature_size; a number in a section view → that section's dimensions. A material callout becomes a `MaterialZone` whose polygon is the tread face at its leader tip.
* **Status rule**: an OCR value is `estimated` only if confidence ≥ 0.6 **and** it has context (a unit, keyword, TYP or material). Otherwise the value is `missing` and the raw text and confidence are kept for manual entry. This keeps handwriting noise like "4 / f" from becoming numbers.

### 2.10 Outputs (`outputs/<file>/`)
| file | content |
|---|---|
| `spec.json` | The full spec (schema `docs/spec.schema.json`, version 1.0.0, with a migration hook in `spec/io.py`). |
| `outline.svg` | Plan curves in mm: the outline, lugs (outer and top face), regions, section lines, and logo. SVG y = −Y. |
| `overlay.png` | Detections drawn on the source: views, outline, lugs, section lines and labels, side curves, section profiles, callout boxes and anchors, and the frame axes. |
| `report.txt` | What was found, every estimated value, every missing value, and warnings. |
| `pages/page_NNN.png` | The normalized page. All px locations refer to this image. |
| `debug/01_masks.png` … `06_sections.svg` | Per-stage overlays. The SVGs reference the page PNG. |

---

## 3. Thresholds

Every number above is a field in `config.py` (`ColorConfig`, `ViewConfig`, `OutlineConfig`, `TreadConfig`, `OcrConfig`, `SizeConfig`). Override them in `sole2cad.toml`, `sole2cad.local.toml` (git-ignored), or `--config file.toml`, for example:

```toml
[colors]
red_s_min = 40          # stricter red for saturated digital drawings

[ocr]
min_confidence = 70

[size]
outsole_allowance_mm = 8.0
```

---

## 4. Accuracy

### 4.1 Synthetic drawings with known geometry (`tests/test_synthetic.py`)
`tests/fixtures/synth.py` draws a 1:1 vector PDF. It contains:
* an outline (L 285.00, ball 102.65, waist 69.28, heel 77.35 mm), drawn twice to exercise dedupe;
* 12 lugs: 8 with wall facets and 4 nested without connectors;
* a channel band and a yellow logo;
* a red dashed A–A line crossing three lugs;
* red callouts, a side view (toe spring 12 mm, which is 10.45 mm at the 98% station), and Section AA (base 2.0, lugs 4.0).

The PDF is rasterized at 150 and 300 dpi. Raster runs use a manual scale (1 in = dpi px).

| input | length | ball width | waist width | heel width | lugs | AA base | AA lug depth | toe spring @98% |
|---|---|---|---|---|---|---|---|---|
| truth | 285.00 | 102.65 | 69.28 | 77.35 | 12 | 2.00 | 4.00 | 10.45 |
| vector PDF (1:1 assumed) | 284.95 (−0.02%) | 102.71 (+0.05%) | 69.30 (+0.03%) | 77.50 (+0.18%) | **12/12** | 1.95 | 4.04 | 10.5 |
| raster 150 dpi | 284.63 (−0.13%) | 102.32 (−0.33%) | 68.93 (−0.50%) | 77.10 (−0.33%) | **12/12** | 2.04 | 3.87 | 10.5 |
| raster 300 dpi | 284.81 (−0.07%) | 102.51 (−0.14%) | 69.10 (−0.26%) | 77.32 (−0.04%) | **12/12** | 1.95 | 4.04 | 10.5 |

The tests assert length and ball width within ±1%, waist within ±2%, and an exact lug count. Vector text-layer callouts give base 2.0 and lug depth 4.0 with method `vector`.

### 4.2 Real drawings

The real drawings belong to a client and are confidential. They are not in this repository, and no names, dimensions, callout text or images from them are recorded here. The results are summarised by drawing type; see also [ACCURACY.md](ACCURACY.md).

The scale on every real drawing came from the size table (`--size "US M 9"`). Absolute mm values are therefore only as right as that assumption. Ratios, widths relative to length, and drawing-internal thicknesses don't depend on it.

**Clean annotated linework (screenshot PNG) and a sketch of the same design (TIF).**

| check | annotated PNG | sketch TIF |
|---|---|---|
| views | bottom, side, one section | bottom, side |
| outline | one closed loop | one closed loop |
| lugs vs visible lug shapes (visual count) | about 94% | about 78% as lugs; most of the rest are found as single-face regions (lugs drawn as single loops in the sketch) |
| side profile | yes (toe spring, heel lift, rocker apex) | yes (toe spring, heel lift) |
| section measured | base and lug depth within 6% and 1% of their callouts | n/a |
| section line | found (jogged path, label read) | n/a |

The two versions agree on plan widths to within 0.5%, which is a useful self-check.

Callouts on the annotated PNG: **11/12 captured as text, 3/6 values exact, 9/10 resolved** to the right field or material. Labelled thicknesses and material notes (with leader lines to their zones) resolve correctly. The misses: a small negative value printed in red over the plan linework was not isolated, so the matcher paired its row with a similar callout elsewhere, and one digit was misread at screenshot resolution.

**Shaded render (JPG) with handwritten dimensions.**

| check | result |
|---|---|
| views | bottom, side, three sections |
| outline | one closed loop (dark-region fill) |
| section lines | one longitudinal (hand-drawn with a kink) and two transverse; labels by convention (OCR could not read the handwritten letters) |
| section profiles | **longitudinal complete** (hatched midsole + outsole). **Transverse partial**: floor, lugs and one wall traced, the other wall missing. Their transverse scale is therefore less reliable. |
| side profile | yes; ground found from the drawn ground line |
| tread | best effort: edge-bounded regions only, no lugs claimed (shaded render) |
| callouts | **handwriting: 1/15 captured**, 0 values. The raw OCR strings are kept with low confidence and every value is left `missing` for manual entry, as specified. |

**Vector PDF tech pack (confidential).** It is processed locally only.

| check | result |
|---|---|
| classification | pass: page(s) classified as **vector** |
| views | pass: bottom and side views found |
| outline | pass: **from the vector paths** (closed loop found through junction-smooth chaining) |
| tread | pass: lugs from vector closed loops |
| section lines | pass: dashed red vector section lines found. No section profile views were detected (not drawn in red/blue). |
| callouts | partial: the text layer holds **no dimensions** (likely outlined text), so the local OCR fallback runs; some thickness values resolve |
| scale | 1:1 PDF units assumed, confidence 0.5. Confirm it or pass `--size`. |
| run time | about 90–100 s (300 dpi render plus OCR) |

---

## 5. Known failure modes

* **Handwriting OCR fails.** Pencil labels on a shaded render come out as garbage. By design the values stay `missing` with the raw text kept, and the user types them in on the web app's Review page (or uses the opt-in AI reader on non-confidential files). Section-line letters in handwriting are also unreadable, so labels come from the drawing convention (marked "?" in the overlay).
* **Red text over black linework** (a small callout printed inside the plan view) is not reliably isolated.
* **Single digits misread** (for example a 5 read as a 4) at screenshot resolution (about 10 px text). Higher-resolution inputs help.
* **Raised vs recessed** can't be determined from line drawings. All lugs are `estimated`, and `recess_depth` is not mapped to specific regions.
* **Shaded renders**: tread is best effort only, and transverse hatched sections may be partially traced (missing walls), which skews their scale.
* **Sketch linework**: lugs drawn as single loops or with broken inner lines come out as `regions`, not `lugs`.
* **Scale**: without `--size`, a printed overall dimension, or a manual scale, rasters fall back to an assumed 280 mm (flagged). Size-table lengths are approximate.
* **Heel/toe and medial/lateral** are heuristic (narrow end = heel; deeper arch dip = medial). Near-symmetric outlines, such as snowboard-style soles, raise a warning. Check the frame arrows in `overlay.png`.
* **Section-to-line pairing** without readable "SECTION XX" text relies on layout convention (transverse views top-to-bottom ↔ lines toe-to-heel).
* **Vector PDFs**: outlines split at every junction are joined by smooth continuation. If that fails, the outline comes from the render and lugs and text still come from the paths. Outlined (path) text needs the OCR fallback.
* **Not used**: potrace. OpenCV contours plus B-spline fitting with corner preservation already produce smooth, CAD-ready curves without another native dependency.
