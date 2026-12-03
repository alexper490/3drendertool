# Using sole2cad outputs in Rhino

Everything is in `outputs/<name>/export/` after `sole2cad build`. Tested in **Rhino 9.1** (Python 3.13). The scripts use only RhinoCommon calls that also exist in Rhino 8.

## Which file to use

| goal | open |
|---|---|
| **Editable NURBS outsole that you can change and rebuild** (recommended) | `build_in_rhino.py`, see below |
| Look at everything: curves on named layers, mesh preview, trace image, notes | `sole2cad.3dm` |
| A closed solid for another CAD tool | `outsole.step` (faceted, see GEOMETRY.md §3) |
| 2D curves for Illustrator or AutoCAD | `sole2cad.dxf` / `sole2cad.svg` |

Keep the export folder together: the script needs `spec.json`, `build_params.json` and `source_page.png` beside it.

## The Rhino build script (recommended)

1. Open Rhino and start a new model (millimetres; other units are scaled automatically).
2. **Tools → Script Editor**, then **File → Open** → `build_in_rhino.py` → **Run** (the green ▶).
   Or type `_-RunPythonScript` and paste the full path to the file.
3. The command line prints a summary, for example:
   `sole2cad: outsole VALID SOLID, volume 68373 mm3, 47 lugs added, 0 failed (11.5s)`

It creates these layers (your own layers are never touched):

```
sole2cad::Rhino Build::Outline     interpolated NURBS outline (degree 3)
sole2cad::Rhino Build::Lugs        lug curves (named lug0, lug1, ... with spec ids as user text)
sole2cad::Rhino Build::Outsole     the solid: one closed NURBS polysurface, named "Outsole"
sole2cad::Rhino Build::Reference   PictureFrame of the source drawing at true scale (trace over it)
```

### Changing parameters

Edit the block at the top of the script, save, and press **Run** again. Each run **deletes and replaces** only the objects on `sole2cad::Rhino Build`.

```python
BASE_THICKNESS = None    # mm - base plate thickness.            None = value from the spec
LUG_DEPTH = None         # mm - lug height below the base.       None = value from the spec
SHANK_LUG_DEPTH = None   # mm - lugs in the midfoot zone.        None = value from the spec
DRAFT_DEG = None         # degrees - lug wall draft (0 = straight). None = value from the build
TOE_SPRING = None        # mm - toe tip height above ground.     None = from the side profile
HEEL_LIFT = None         # mm - heel height above ground.        None = from the side profile
EDGE_MARGIN = None       # mm - lugs stay this far inside the outline. None = from the build
LOGO_DEPTH = None        # mm - logo pad recess.                 None = from the build
WALL_HEIGHT = None       # mm - sidewall above the base (0 = none). None = from the build
INCLUDE_REGIONS = False  # also build single-loop "regions" as lugs
SMOOTH = True            # True: NURBS rocker band; False: faceted band (more robust booleans)
ADD_PICTURE_FRAME = True  # trace-over picture of the source drawing at true scale
```

For example, `LUG_DEPTH = 5.0` and `DRAFT_DEG = 3` gives 5 mm lugs with 3° walls. `TOE_SPRING = 18` rescales the toe rise so the tip sits 18 mm above the ground.

To change the *shape* rather than the numbers (move a lug, edit the outline), correct the spec on the web app's Review page and rebuild. You can also edit the resulting NURBS in Rhino directly; the script then stops being the source of truth for that object.

### If something fails

* A lug that can't be built is skipped and listed (`lugs_failed`); the outsole is still created.
* If the slab boolean fails with the smooth band, the script retries with a faceted band automatically. You can also set `SMOOTH = False`.
* The script never saves your file. Undo removes its objects.

## sole2cad.3dm

Units are mm and absolute tolerance is 0.01.

```
sole2cad
  Curves       Outline (NURBS, same poles/knots as the STEP and DXF), Tread, TreadTops, Regions,
               Recesses, Sections (placed vertically on their section line), SectionLines,
               SideProfile (XZ curves beside the medial edge), Logo, Materials
  Solids       Outsole (mesh preview of the OpenCascade solid)
  Reference    SourceImage (textured plane at z = −1, true scale)
  Annotations  text dots: length, widths, thicknesses, toe spring, "NOT CONFIRMED"
```

* **Object names and user text** (Properties → Attribute User Text): every lug carries `spec_id`, `zone`, `depth_mm`, `build_status`, `build_note`, `status` and `confidence`.
* **Document user text** (Tools → Options → Document User Text): `sole2cad.spec_version`, `sole2cad.sources` (file plus sha256), `sole2cad.build_params`, `sole2cad.param_sources`, `sole2cad.estimated_values`, `sole2cad.missing_values`, `sole2cad.confirmed`, `sole2cad.confidential`.
* **Trace image**: the source page is mapped into the plan frame at true scale. Extracted curves sit exactly on the drawn lines. Show it in **Rendered** or **Arctic** display mode, or run the build script, which adds a PictureFrame visible in every mode. The image looks **mirrored**: the drawing shows the bottom of the sole, while the plan frame is viewed from above with +Y = lateral. Rhino may take a moment to load the bitmap.
* **Why a mesh, not a solid**: rhino3dm can't build B-reps from OpenCascade geometry. For a solid, run the build script (NURBS) or import `outsole.step`.

## Automated check: `sole2cad verify-rhino`

```powershell
uv run sole2cad verify-rhino outputs/my_sole/export
```

This starts Rhino (`Rhino.exe /nosplash /runscript=...`), runs `tools/rhino_verify.py` on headless documents, exits, and writes `rhino_check.json`. It also adds a "Rhino check" section to `export_report.html`. It checks:

* **3dm**: mm units, the expected layers, outline length = spec length (±0.5 mm), and that the reference image exists;
* **STEP**: imports, every brep `IsValid` and `IsSolid`, volume within ±2% and bbox within ±0.5 mm of OpenCascade;
* **DXF**: imports with its layers;
* **Build script**: runs, gives a valid closed solid, volume ±2% and bbox ±0.5 mm against OpenCascade, and measures base and lug thickness with vertical rays.

`tools/rhino_capture.py` saves viewport captures (`capture_top.png`, `capture_top_pictureframe.png`, `capture_perspective.png`) for a visual check.

If Rhino can't be launched automatically (for example, a sign-in dialog appears on first start), open Rhino by hand. Then go to **Tools → Script Editor → Open** `tools/rhino_verify.py`, set `EXPORT_DIR` at the top to the export folder, and **Run**. Then share `rhino_check.json`.
