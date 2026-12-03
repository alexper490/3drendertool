# Accuracy on real drawings

How the full web-app flow does on real outsole drawings, measured with `tools/sample_flows.py`. The script uses the same HTTP API the UI calls: upload → extract with a shoe size → apply only the fixes the export gate demands → build → zip → **Verify in Rhino 9** → score callouts against a golden file of values read by eye.

The drawings belong to a client and are confidential, so they are not in this repository, and this page records no names, dimensions, callout text or images from them. It describes each drawing only by type. To repeat the measurements on your own drawings, put them in the git-ignored `samples/` folder and run `uv run python tools/sample_flows.py`.

The drawings tested:

| drawing | type |
|---|---|
| A | clean linework with printed callouts and a section view, received as a screenshot PNG |
| B | the same design as A, sketch linework only (TIF), no callouts |
| C | shaded render (JPG) with handwritten dimensions and three section views, no tread drawn |
| D | multi-page vector PDF tech pack |

## Summary

| drawing | export gate after extract | user fixes needed | solid | lugs built | Rhino check (3dm / STEP / DXF / build script) |
|---|---|---|---|---|---|
| A | clear | **none** (size only) | valid, closed | all | pass / pass / pass / pass |
| B | base thickness missing | type base thickness | valid, closed | all | pass / pass / pass / pass |
| C | base thickness missing | type base thickness | valid, closed | no tread drawn | pass / pass / pass / pass |
| D | clear | none (size only) | valid, closed | all | pass / pass / pass / pass |

Pipeline time was under a minute per raster drawing including Rhino, and about 90–100 s for the PDF (300 dpi render plus OCR).

**User effort for a clean annotated drawing:** upload, type the size, press Extract, press Build, download. That's about 2 minutes of clicking plus about 1 minute of waiting. A sketch without callouts adds one typed value.

## Callouts

| drawing | callouts captured as text | numeric values exact | resolved to the right field / material |
|---|---|---|---|
| A (printed) | 11 of 12 | 3 of 6 | 9 of 10 |
| C (handwritten) | 1 of 15 | 0 of 12 | 0 of 6 |

* **Printed callouts read well.** Labelled thicknesses and material notes were read and resolved correctly. The misses were a small negative value printed in red over black linework (not isolated as a callout) and one digit misread at screenshot resolution (about 10 px text). These are the values to check on the Review page.
* **Handwriting is not readable by local OCR** (Tesseract). Section *geometry* is still found on drawing C (one longitudinal and two transverse sections, with profiles), but the thicknesses have to be typed, or read with the opt-in AI reader on a non-confidential file.

## Consistency checks

* **Two drawings of the same design** (A and B), measured independently, agree on ball, waist and heel width to within 0.6%. The overall length comes from the size table in both, so it is not an independent check.
* **Section thickness vs callouts** (drawing A): the base thickness measured on the section profile was within 3% of its callout, and the lug depth within 2.5%.

## Lugs

* **Clean linework (A):** about 94% of the visible lug shapes were traced as lugs, and all of them built into the solid. A few small shapes drawn *inside* larger lugs were counted as separate lugs; they are arguably recesses. Fix on the Review page with Select → "→ recess".
* **Sketch linework (B):** about 78% were traced as lugs. The sketch is looser and some pockets are open; most of the rest are found as single-face regions.

## Manual fixes a user should expect

1. **Always:** confirm the scale. The size-based scale is approximate; use the two-point Scale tool on a known dimension when the drawing has one.
2. **Sketches without callouts:** type the base thickness (required) and preferably the lug depth.
3. **Handwritten dimensions:** type them, or use the opt-in AI reader on a non-confidential file.
4. **Clean annotated drawings:** check small values, especially red text drawn over linework, and reclassify nested shapes as recesses where needed.

## "Estimate missing dimensions"

On the callout-free sketch (B), the estimates for base, lug and shank lug depth matched the values printed on the annotated version of the same design. They come from the median lug size (lug depth = 0.55 × lug width, clamped to 3–5 mm), base = half the lug depth, and shank lugs = 0.75 × lug depth. On the render with no tread (C) there are no lugs to measure, so typical values are used and the handwritten numbers should be typed.

The ratios were calibrated on one design, so expect roughly ±1 mm on other outsoles.

Side-view stacks measured from the drawing are used only when plausible (heel 10–50 mm, forefoot 6–40 mm). Otherwise typical running-shoe values are used (33 / 25 mm, 8 mm drop).

## Confidential drawing (flags only)

| check | result |
|---|---|
| auto-flagged confidential on upload | yes |
| AI reader enabled by default | no |
| AI send with the project toggle forced **on** | **refused by the backend (403 confidential)** |
| AI send log written | no (nothing was sent) |
| extract / build / zip | ok / ok / ok |
| solid valid, all lugs built | yes / yes |
| Rhino check (3dm, STEP, DXF, build script) | all pass |
