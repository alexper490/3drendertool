"""export_report.html: thumbnails, key dimensions, parameters with their sources,
estimated / missing values, lug results, validation (OpenCascade and, when present, Rhino)."""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path

import cv2
import numpy as np

from ..geometry.solid import BuildResult
from ..spec import Spec, Status


def _img_tag(img: np.ndarray, alt: str, width: int = 440) -> str:
    ok, buf = cv2.imencode(".png", img)
    b64 = base64.b64encode(buf.tobytes()).decode() if ok else ""
    return f'<figure><img alt="{html.escape(alt)}" width="{width}" src="data:image/png;base64,{b64}"/><figcaption>{html.escape(alt)}</figcaption></figure>'


def _row(cells, head=False) -> str:
    tag = "th" if head else "td"
    return "<tr>" + "".join(f"<{tag}>{html.escape(str(c))}</{tag}>" for c in cells) + "</tr>"


def _fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def write_report(
    spec: Spec,
    res: BuildResult,
    files: dict,
    thumbs: dict,
    path: Path,
    rhino_check: dict | None = None,
) -> Path:
    m = spec.outline.measures
    v = res.validation
    parts = [
        "<!doctype html><html><head><meta charset='utf-8'><title>sole2cad export report</title>",
        "<style>body{font-family:system-ui,sans-serif;margin:24px;color:#222;max-width:1100px}"
        "table{border-collapse:collapse;margin:8px 0 20px}td,th{border:1px solid #ccc;padding:4px 8px;font-size:13px;text-align:left}"
        "th{background:#f2f2f2}.bad{color:#b00020;font-weight:600}.ok{color:#0a7d2c;font-weight:600}"
        "figure{display:inline-block;margin:6px}figcaption{font-size:12px;color:#555}.warn{background:#fff4e5;padding:8px 12px;border-left:4px solid #f0a000}</style>",
        "</head><body>",
        f"<h1>sole2cad export: {html.escape(spec.meta.project_name)}</h1>",
    ]
    if spec.meta.confidential:
        parts.append(
            "<p class='warn'><b>CONFIDENTIAL source.</b> Keep this report and all exports on this machine.</p>"
        )
    if not spec.confirmed:
        parts.append(
            "<p class='warn'>Spec <b>not confirmed</b>: these are starting-point exports built from estimated values (listed below), not final geometry.</p>"
        )
    parts.append("<h2>Previews</h2>" + "".join(_img_tag(img, name) for name, img in thumbs.items()))

    parts.append(
        "<h2>Key dimensions</h2><table>" + _row(["value", "mm", "status", "confidence"], True)
    )
    for name, sv in (
        ("overall length", m.overall_length),
        ("ball width", m.ball_width),
        ("waist width", m.waist_width),
        ("heel width", m.heel_width),
    ):
        parts.append(_row([name, _fmt(sv.value), sv.status.value, f"{sv.confidence:.2f}"]))
    parts.append(_row(["toe spring (rocker used)", f"{res.rocker.toe_spring:.2f}", "derived", ""]))
    parts.append(_row(["heel lift (rocker used)", f"{res.rocker.heel_lift:.2f}", "derived", ""]))
    parts.append("</table>")

    parts.append("<h2>Build parameters</h2><table>" + _row(["parameter", "value", "source"], True))
    for k, val in res.params.as_dict().items():
        if k == "sources":
            continue
        src = res.params.sources.get(k, "")
        cls = " class='bad'" if "DEFAULT" in src else ""
        parts.append(
            f"<tr><td>{k}</td><td>{html.escape(_fmt(val))}</td><td{cls}>{html.escape(src)}</td></tr>"
        )
    parts.append("</table>")

    parts.append("<h2>Validation</h2><table>" + _row(["check", "OpenCascade", "Rhino"], True))
    rc = (rhino_check or {}).get("summary", {})

    def flag(x):
        return "<span class='ok'>yes</span>" if x else "<span class='bad'>NO</span>"

    rows = [
        ("valid B-rep", flag(v.get("valid")), flag(rc.get("build_valid")) if rc else "not run"),
        (
            "closed (no free edges / IsSolid)",
            flag(v.get("closed")),
            flag(rc.get("build_solid")) if rc else "not run",
        ),
        ("solids", v.get("n_solids"), ""),
        (
            "volume mm³",
            f"{v.get('volume_mm3', 0):.1f}",
            f"{rc.get('build_volume', 0):.1f}" if rc.get("build_volume") else "",
        ),
        ("slab volume / (outline area × base)", _fmt(v.get("slab_vs_area_x_base")), ""),
        (
            "min / median wall at stations mm",
            f"{_fmt(v.get('min_wall_mm'))} / {_fmt(v.get('median_wall_mm'))}",
            "",
        ),
        ("bbox mm", " ".join(f"{k}={val:.2f}" for k, val in v.get("bbox", {}).items()), ""),
    ]
    for a, b, c in rows:
        parts.append(f"<tr><td>{a}</td><td>{b}</td><td>{c}</td></tr>")
    parts.append("</table>")
    if rhino_check:
        parts.append(
            "<details><summary>Rhino check (rhino_check.json)</summary><pre>"
            + html.escape(json.dumps(rhino_check, indent=2))
            + "</pre></details>"
        )
    parts.append(
        "<p>Solid method: "
        + html.escape(res.method)
        + "</p><ul>"
        + "".join(f"<li>{html.escape(x)}</li>" for x in res.log)
        + "</ul>"
    )

    bad = [x for x in res.lugs if x.status != "ok"]
    parts.append(
        f"<h2>Lugs: {sum(x.status == 'ok' for x in res.lugs)} added, {len(bad)} skipped/failed</h2>"
    )
    if bad:
        parts.append(
            "<table>"
            + _row(["lug", "status", "reason"], True)
            + "".join(_row([x.id, x.status, x.reason]) for x in bad)
            + "</table>"
        )

    est = [
        (p, sv)
        for p, sv in spec.iter_values()
        if sv.status == Status.estimated and not p.startswith("tread.")
    ]
    mis = [
        (p, sv)
        for p, sv in spec.iter_values()
        if sv.status == Status.missing and not p.startswith("tread.")
    ]
    n_lug_est = sum(
        1
        for p, sv in spec.iter_values()
        if p.startswith("tread.") and sv.status == Status.estimated
    )
    parts.append(
        f"<h2>Estimated values ({len(est)}, plus {n_lug_est} per-lug depths)</h2><table>"
        + _row(["spec path", "value", "unit", "method", "confidence"], True)
    )
    for p, sv in est:
        meth = sv.provenance[0].method.value if sv.provenance else ""
        parts.append(_row([p, _fmt(sv.value), sv.unit, meth, f"{sv.confidence:.2f}"]))
    parts.append("</table>")
    parts.append(
        f"<h2>Missing values ({len(mis)})</h2><table>" + _row(["spec path", "raw text"], True)
    )
    for p, sv in mis:
        parts.append(_row([p, sv.raw or ""]))
    parts.append("</table>")
    parts.append(
        "<h2>Files</h2><ul>"
        + "".join(
            f"<li>{html.escape(Path(f).name)}</li>"
            for k, f in files.items()
            if not k.startswith("_")
        )
        + "</ul>"
    )
    parts.append("</body></html>")
    path.write_text("\n".join(parts), encoding="utf-8")
    return path
