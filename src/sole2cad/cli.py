"""sole2cad command line.

sole2cad ingest  <file> [-o OUT]            sniff, classify pages, render/normalise, previews
sole2cad extract <file> [-o OUT] [--size "US M 9"] [--scale-points x1,y1,x2,y2 --scale-mm D]
sole2cad show    <OUT> [--open]             print the report, list debug files
sole2cad schema  [-o FILE]                  write the spec JSON Schema
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import __version__
from .config import load_config


def _default_out(path: Path) -> Path:
    return Path("outputs") / path.stem


def cmd_ingest(args) -> int:
    from .ingest import ingest

    cfg = load_config(args.config)
    path = Path(args.file)
    out = Path(args.output) if args.output else _default_out(path)
    res = ingest(path, cfg, out, do_deskew=not args.no_deskew)
    info = {
        "source": res.source.model_dump(),
        "pages": [
            {
                "index": p.index,
                "class": p.page_class,
                "size_px": list(p.rgb.shape[:2][::-1]),
                "dpi": p.dpi,
                "preview": str(p.preview_path) if p.preview_path else None,
                "notes": p.notes,
                **(
                    {
                        "drawing_ops": p.pdf_info.n_drawings,
                        "images": p.pdf_info.n_images,
                        "image_area_frac": round(p.pdf_info.image_area_frac, 3),
                        "text_chars": p.pdf_info.text_chars,
                    }
                    if p.pdf_info
                    else {}
                ),
            }
            for p in res.pages
        ],
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "ingest.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    print(
        f"{res.source.name}: {res.source.kind}, {res.source.pages} page(s), confidential={res.source.confidential}"
    )
    for p in info["pages"]:
        extra = (
            f" ops={p.get('drawing_ops')} img_area={p.get('image_area_frac')}"
            if "drawing_ops" in p
            else ""
        )
        print(f"  page {p['index']}: {p['class']:7s} {p['size_px'][0]}x{p['size_px'][1]} px{extra}")
    print(f"wrote {out / 'ingest.json'} and page previews in {out / 'pages'}")
    return 0


def cmd_extract(args) -> int:
    from .extract.scale import parse_manual, parse_size
    from .pipeline import ExtractOptions, run_extract

    cfg = load_config(args.config)
    path = Path(args.file)
    out = Path(args.output) if args.output else _default_out(path)
    opts = ExtractOptions(
        size=parse_size(args.size) if args.size else None,
        manual=parse_manual(args.scale_points, args.scale_mm) if args.scale_points else None,
        pages=[int(p) for p in args.pages.split(",")] if args.pages else None,
        project_name=args.project,
        foot_side=args.foot,
        deskew=not args.no_deskew,
        ocr=not args.no_ocr,
    )
    if args.scale_points and args.scale_mm is None:
        print("--scale-points needs --scale-mm", file=sys.stderr)
        return 2
    t0 = time.time()
    spec, files, _ = run_extract(path, out, cfg, opts)
    if args.quiet:
        print(f"wrote {out} ({time.time() - t0:.1f}s)")
    else:
        print(files["report"].read_text(encoding="utf-8"))
        print(
            f"outputs in {out}: "
            + ", ".join(p.name for p in files.values())
            + f"  ({time.time() - t0:.1f}s)"
        )
    return 0


def cmd_show(args) -> int:
    out = Path(args.outdir)
    rep = out / "report.txt"
    if not rep.is_file():
        print(f"no report.txt in {out}; run `sole2cad extract` first", file=sys.stderr)
        return 1
    print(rep.read_text(encoding="utf-8"))
    dbg = out / "debug"
    if dbg.is_dir():
        print("debug overlays:")
        for f in sorted(dbg.iterdir()):
            print(f"  {f}")
    if args.open:
        target = out / "overlay.png"
        if target.is_file() and hasattr(os, "startfile"):
            os.startfile(target)  # type: ignore[attr-defined]  # local viewer only
    return 0


def cmd_score(args) -> int:
    from .eval import load_golden, markdown_table, score_callouts, summarize
    from .spec import load_spec

    spec = load_spec(Path(args.outdir) / "spec.json")
    golden = load_golden(args.golden)
    key = args.key or spec.meta.sources[0].name
    if key not in golden:
        print(
            f"no golden entry for {key!r}; keys: {[k for k in golden if not k.startswith('_')]}",
            file=sys.stderr,
        )
        return 1
    rows = score_callouts(spec, golden[key])
    print(markdown_table(key, rows))
    print()
    print(json.dumps(summarize(rows), indent=2))
    return 0


def cmd_build(args) -> int:
    from .build import run_build

    overrides = {
        "base_thickness": args.base,
        "lug_depth": args.lug_depth,
        "shank_lug_depth": args.shank_lug_depth,
        "draft_deg": args.draft,
        "edge_margin": args.edge_margin,
        "toe_spring": args.toe_spring,
        "heel_lift": args.heel_lift,
        "wall_height": args.wall_height,
        "regions_as_lugs": True if args.regions_as_lugs else None,
    }
    t0 = time.time()
    out = run_build(args.spec, args.output, overrides)
    v = out.result.validation
    ok_lugs = sum(x.status == "ok" for x in out.result.lugs)
    print(
        f"solid: {'VALID' if v.get('ok') else 'INVALID'} | volume {v.get('volume_mm3', 0):.0f} mm3 | "
        f"min wall {v.get('min_wall_mm') or 0:.2f} mm | lugs {ok_lugs}/{len(out.result.lugs)} | {out.result.method}"
    )
    for name, f in out.files.items():
        print(f"  {name:13s} {f}")
    print(f"done in {time.time() - t0:.1f}s")
    return 0 if v.get("ok") else 3


def cmd_verify_rhino(args) -> int:
    from .rhino import run_rhino_verify

    res = run_rhino_verify(Path(args.export_dir), timeout=args.timeout)
    print(json.dumps(res.get("summary", res), indent=2))
    return 0 if res.get("summary", {}).get("all_ok") else 4


SESSION_PREFIX = "sole2cad_session_"


def _clean_stale_sessions() -> None:
    """Remove session folders left by a server that was killed (e.g. its window was closed).
    A running server keeps `.lock` open, and Windows refuses to delete an open file, so only
    folders whose server is gone are removed."""
    import os
    import shutil
    import tempfile

    for d in Path(tempfile.gettempdir()).glob(SESSION_PREFIX + "*"):
        lock = d / ".lock"
        try:
            if lock.exists():
                os.remove(lock)  # fails while the owning server is running
            shutil.rmtree(d, ignore_errors=True)
        except OSError:
            continue


def cmd_serve(args) -> int:
    import atexit
    import shutil
    import tempfile

    import uvicorn

    from .api import create_app

    if args.projects and not (args.hosted or os.environ.get("SOLE2CAD_HOSTED")):
        # opt-in: keep projects in a folder between runs (local only)
        root, ephemeral = Path(args.projects), False
    else:  # default: nothing is saved; the session folder is deleted when the server stops
        _clean_stale_sessions()
        root, ephemeral = Path(tempfile.mkdtemp(prefix=SESSION_PREFIX)), True
        lock = open(root / ".lock", "w")  # noqa: SIM115 - held open for the server's lifetime

        def _cleanup():
            lock.close()
            shutil.rmtree(root, ignore_errors=True)

        atexit.register(_cleanup)
    hosted = bool(args.hosted or os.environ.get("SOLE2CAD_HOSTED"))
    if hosted:  # public deployment (Docker / Render / Railway / Fly): see docs/DEPLOY.md
        port = int(os.environ.get("PORT", args.port))
        origins = [o.strip() for o in os.environ.get("SOLE2CAD_ALLOWED_ORIGINS", "").split(",")]
        app = create_app(
            root,
            ephemeral=True,
            hosted=True,
            access_code=os.environ.get("SOLE2CAD_ACCESS_CODE") or None,
            allowed_origins=[o for o in origins if o] or None,
            session_ttl_s=float(os.environ.get("SOLE2CAD_SESSION_TTL_MIN", "120")) * 60,
            max_upload_mb=float(os.environ.get("SOLE2CAD_MAX_UPLOAD_MB", "80")),
        )
        print(f"sole2cad HOSTED mode on 0.0.0.0:{port} (sessions expire, nothing is kept)")
        try:
            uvicorn.run(app, host="0.0.0.0", port=port, log_level="info", proxy_headers=True)  # noqa: S104
        finally:
            _cleanup()
        return 0
    app = create_app(root, ephemeral=ephemeral)
    url = f"http://127.0.0.1:{args.port}"
    print(f"sole2cad web app on {url}  (local only; Ctrl+C to stop)")
    print(
        "Nothing is saved: uploads and results are deleted when the server stops. "
        "Download your zip before closing."
        if ephemeral
        else f"Projects are kept in {root}"
    )
    if args.open:
        import threading
        import webbrowser

        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")  # never 0.0.0.0
    finally:
        if ephemeral:
            _cleanup()
    return 0


def cmd_schema(args) -> int:
    from .spec import write_json_schema

    path = write_json_schema(args.output)
    print(f"wrote {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sole2cad", description="Outsole tech packs / sketches -> spec + CAD geometry"
    )
    p.add_argument("--version", action="version", version=f"sole2cad {__version__}")
    p.add_argument("--config", help="extra TOML config file (defaults <- sole2cad.toml <- this)")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("ingest", help="detect type, classify PDF pages, render and normalise")
    a.add_argument("file")
    a.add_argument("-o", "--output")
    a.add_argument("--no-deskew", action="store_true")
    a.set_defaults(func=cmd_ingest)

    e = sub.add_parser(
        "extract", help="full 2D extraction -> spec.json, outline.svg, overlay.png, report"
    )
    e.add_argument("file")
    e.add_argument("-o", "--output")
    e.add_argument(
        "--size", help='e.g. "US M 9", "US W 8", "EU 42", "UK 8", "MM 290" (outsole length)'
    )
    e.add_argument("--scale-points", help="x1,y1,x2,y2 in page pixels (see outputs/<file>/pages/)")
    e.add_argument("--scale-mm", type=float, help="known distance between the two points, mm")
    e.add_argument("--pages", help="comma-separated 0-based page indices (PDF / multi-page TIFF)")
    e.add_argument("--project", help="project name for the spec")
    e.add_argument("--foot", choices=["left", "right"], default="left")
    e.add_argument("--no-deskew", action="store_true")
    e.add_argument("--no-ocr", action="store_true", help="skip local OCR")
    e.add_argument("-q", "--quiet", action="store_true", help="do not print the report")
    e.set_defaults(func=cmd_extract)

    s = sub.add_parser("show", help="print the report of an output folder and list debug overlays")
    s.add_argument("outdir")
    s.add_argument("--open", action="store_true", help="open overlay.png in the local image viewer")
    s.set_defaults(func=cmd_show)

    sc = sub.add_parser(
        "score", help="score an output folder's callouts against samples/golden.json"
    )
    sc.add_argument("outdir")
    sc.add_argument("--key", help="golden entry (default: the source file name)")
    sc.add_argument("--golden", help="path to a golden JSON file")
    sc.set_defaults(func=cmd_score)

    b = sub.add_parser(
        "build", help="spec.json -> DXF, SVG, STEP, 3dm, STL, GLB, Rhino build script, report"
    )
    b.add_argument("spec", help="path to spec.json (from `sole2cad extract`)")
    b.add_argument("-o", "--output", help="output folder (default: <spec folder>/export)")
    b.add_argument("--base", type=float, help="base thickness mm (overrides the spec)")
    b.add_argument("--lug-depth", type=float)
    b.add_argument("--shank-lug-depth", type=float)
    b.add_argument("--draft", type=float, help="lug draft angle in degrees")
    b.add_argument("--edge-margin", type=float, help="keep lugs this many mm inside the outline")
    b.add_argument("--toe-spring", type=float, help="toe tip height above ground, mm")
    b.add_argument("--heel-lift", type=float, help="heel height above ground, mm")
    b.add_argument(
        "--wall-height", type=float, help="sidewall height above the base, mm (0 = none)"
    )
    b.add_argument(
        "--regions-as-lugs", action="store_true", help="also build single-loop regions as lugs"
    )
    b.set_defaults(func=cmd_build)

    vr = sub.add_parser(
        "verify-rhino",
        help="open the exports in the installed Rhino and check them (writes rhino_check.json)",
    )
    vr.add_argument("export_dir")
    vr.add_argument("--timeout", type=float, default=600)
    vr.set_defaults(func=cmd_verify_rhino)

    sv = sub.add_parser("serve", help="run the local web app (127.0.0.1 only)")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument(
        "--projects",
        help="keep projects in this folder between runs (default: nothing is saved; a temporary session folder is deleted on exit)",
    )
    sv.add_argument("--open", action="store_true", help="open the browser")
    sv.add_argument(
        "--hosted",
        action="store_true",
        help="public web deployment: binds 0.0.0.0:$PORT, per-visitor sessions (docs/DEPLOY.md)",
    )
    sv.set_defaults(func=cmd_serve)

    j = sub.add_parser("schema", help="write the spec JSON Schema")
    j.add_argument("-o", "--output", default="docs/spec.schema.json")
    j.set_defaults(func=cmd_schema)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
