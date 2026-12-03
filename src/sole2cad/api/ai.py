"""Optional: read handwritten callouts with Claude (vision). OFF by default.

Hard rules, enforced here on the backend (not only in the UI):
1. A file flagged confidential - by the user, by a confidential_patterns match on its name
   (current or original), or by its PDF metadata - is NEVER sent. The check runs before
   anything else, before any API client is created.
2. The project setting `ai_enabled` must be on, and ANTHROPIC_API_KEY must be set.
3. Per file, the user must have confirmed the send (consent recorded after the UI dialog that
   names the file and what is sent).
4. Only cropped annotation regions are sent (never the full sheet), plus the list of fields.
5. Every send is logged to <project>/ai_log.jsonl (file, crop count, timestamp, model).
Results land as status=estimated, method=llm until the user confirms them.
"""

from __future__ import annotations

import base64
import io
import json
import os
import time
from collections.abc import Callable

from PIL import Image
from pydantic import BaseModel, Field

from ..ingest.pdf import pdf_metadata
from ..ingest.sniff import is_confidential
from ..spec import Method, Spec, Status, prov
from ..spec.schema import Callout, Dimension, SpecValue
from .store import ProjectStore

MODEL = "claude-opus-5-5"
MAX_CROPS = 40
PAD_PX = 12
FIELDS = [
    "thicknesses.base_thickness",
    "thicknesses.lug_depth",
    "thicknesses.shank_lug_depth",
    "thicknesses.wall_thickness",
    "thicknesses.sidewall_thickness",
    "thicknesses.flare_out",
    "thicknesses.typical_feature_size",
    "thicknesses.recess_depth",
    "meta.topline",
    "meta.last_code",
    "section_dimension",
    "material_zone",
    "none",
]


class ConfidentialRefused(Exception):
    """The file is confidential; it will not be sent anywhere."""


class ConsentRequired(Exception):
    def __init__(self, plan: dict):
        super().__init__("confirm the send first")
        self.plan = plan


class AIDisabled(Exception):
    pass


class Reading(BaseModel):
    callout_id: str = Field(description="id of the crop, e.g. c3")
    text: str = Field(description="the text exactly as written in the crop")
    field: str = Field(
        description="which spec field this callout specifies (one of the allowed fields)"
    )
    value: float | None = Field(
        description="numeric value in the given unit, negative for recesses; null if none"
    )
    unit: str | None = Field(description="unit of value, usually mm; null if none")
    material: str | None = Field(description="material name when field is material_zone, else null")
    confidence: float = Field(description="0-1, how sure the reading is")


class Readings(BaseModel):
    readings: list[Reading]


# --------------------------------------------------------------------------- checks


def assert_sendable(store: ProjectStore, pid: str, fid: str) -> None:
    """Raise ConfidentialRefused if this file may not leave the machine. Always call first."""
    entry, path = store.file(pid, fid)
    pats = store.cfg.confidential_patterns
    meta = {}
    if entry.get("kind") == "pdf" and path.is_file():
        try:
            meta = pdf_metadata(path)
        except Exception:
            meta = {}
    reasons = []
    if entry.get("confidential") or entry.get("confidential_auto"):
        reasons.append("flagged confidential")
    for name in (entry.get("name", ""), entry.get("original_name", "")):
        if name and is_confidential(name, pats, meta):
            reasons.append(f"'{name}' matches confidential_patterns {pats}")
            break
    if reasons:
        raise ConfidentialRefused(f"{entry.get('name')}: not sent ({'; '.join(reasons)})")


def ai_status(store: ProjectStore, pid: str) -> dict:
    proj = store.read(pid)
    return {
        "enabled": bool(proj.get("settings", {}).get("ai_enabled")),
        "api_key_present": bool(os.environ.get("ANTHROPIC_API_KEY")),
        "model": MODEL,
    }


# --------------------------------------------------------------------------- crops


def _page_image(store: ProjectStore, pid: str, fid: str, page: int | None) -> Image.Image:
    p = store.path(pid) / "extract" / fid / "pages" / f"page_{(page or 0):03d}.png"
    if not p.is_file():
        raise FileNotFoundError("run extraction on this file first")
    return Image.open(p).convert("RGB")


def plan_crops(spec: Spec, img: Image.Image) -> list[tuple[Callout, bytes, tuple[int, int]]]:
    """PNG crops of callout regions, worst-read first (unresolved / low OCR confidence)."""
    W, H = img.size
    cands = sorted(
        spec.callouts,
        key=lambda c: (c.status == "resolved" and c.ocr_confidence >= 0.8, c.ocr_confidence),
    )
    out = []
    for c in cands[:MAX_CROPS]:
        x0, y0, x1, y1 = c.bbox
        box = (
            max(0, int(x0) - PAD_PX),
            max(0, int(y0) - PAD_PX),
            min(W, int(x1) + PAD_PX),
            min(H, int(y1) + PAD_PX),
        )
        if box[2] - box[0] < 4 or box[3] - box[1] < 4:
            continue
        crop = img.crop(box)
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        out.append((c, buf.getvalue(), crop.size))
    return out


def describe_send(store: ProjectStore, pid: str, fid: str) -> dict:
    entry, _ = store.file(pid, fid)
    spec, _ = store.load_spec(pid)
    crops = plan_crops(spec, _page_image(store, pid, fid, None))
    biggest = max((s for _, _, s in crops), default=(0, 0), key=lambda s: s[0] * s[1])
    return {
        "file": entry["name"],
        "crop_count": len(crops),
        "largest_crop_px": list(biggest),
        "what": f"{len(crops)} cropped annotation regions (callout boxes, not the full sheet) "
        f"and the list of spec field names",
        "model": MODEL,
        "destination": "Anthropic API (api.anthropic.com)",
    }


# --------------------------------------------------------------------------- send


def record_consent(store: ProjectStore, pid: str, fid: str) -> dict:
    assert_sendable(store, pid, fid)
    proj = store.read(pid)
    proj.setdefault("ai_consent", {})[fid] = {"at": time.time()}
    store.write(pid, proj)
    return proj["ai_consent"][fid]


def _instructions() -> str:
    return (
        "You are reading annotation callouts cropped from a footwear outsole tech pack "
        "(sketches and technical drawings, often handwritten). Each image is preceded by its id. "
        "For every crop, transcribe the text exactly, then decide which spec field it specifies. "
        f"Allowed fields: {', '.join(FIELDS)}. Use 'section_dimension' for a bare dimension on a "
        "section view, 'material_zone' for material labels (EVA, TPU, rubber), 'none' for text "
        "that is not a value (titles, section labels, size marks). Values in mm; '-1mm' is -1. "
        "Give a confidence between 0 and 1 and do not guess values you cannot read."
    )


def read_callouts(
    store: ProjectStore,
    pid: str,
    fid: str,
    client_factory: Callable | None = None,
) -> dict:
    # 1. confidentiality - before anything else, regardless of any toggle
    assert_sendable(store, pid, fid)
    st = ai_status(store, pid)
    if not st["enabled"]:
        raise AIDisabled("AI callout reading is off for this project")
    if not st["api_key_present"] and client_factory is None:
        raise AIDisabled("ANTHROPIC_API_KEY is not set in the server environment")
    proj = store.read(pid)
    if fid not in proj.get("ai_consent", {}):
        raise ConsentRequired(describe_send(store, pid, fid))
    spec, version = store.load_spec(pid)
    entry, _ = store.file(pid, fid)
    crops = plan_crops(spec, _page_image(store, pid, fid, None))
    if not crops:
        raise ValueError("no annotation regions found to send")

    content: list[dict] = []
    for c, png, _ in crops:
        content.append({"type": "text", "text": f"Crop {c.id}:"})
        content.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": base64.standard_b64encode(png).decode(),
                },
            }
        )
    content.append({"type": "text", "text": _instructions()})

    import anthropic

    client = (client_factory or anthropic.Anthropic)()
    log_line = {
        "at": time.time(),
        "file": entry["name"],
        "crop_count": len(crops),
        "model": MODEL,
        "callout_ids": [c.id for c, _, _ in crops],
    }
    with open(store.path(pid) / "ai_log.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(log_line) + "\n")
    response = client.beta.messages.parse(
        model=MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_format=Readings,
        messages=[{"role": "user", "content": content}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("the model declined to read these crops")
    readings: Readings = response.parsed_output
    applied = apply_readings(spec, readings, entry["name"])
    store.save_spec(pid, spec)
    return {
        "sent": log_line,
        "readings": [r.model_dump() for r in readings.readings],
        "applied": applied,
    }


def apply_readings(spec: Spec, readings: Readings, source: str) -> list[str]:
    """LLM readings -> spec values (estimated, method=llm). Confirmed values are never touched."""
    by_id = {c.id: c for c in spec.callouts}
    applied = []
    for r in readings.readings:
        c = by_id.get(r.callout_id)
        if c is None:
            continue
        c.notes.append(f"llm read: {r.text!r} (confidence {r.confidence:.2f})")
        p = prov(
            source,
            Method.llm,
            location=c.bbox,
            confidence=r.confidence,
            note=f"Claude read {r.text!r} in {c.id}",
        )
        if r.field.startswith("thicknesses.") and r.value is not None:
            name = r.field.split(".", 1)[1]
            cur = getattr(spec.thicknesses, name, None)
            if cur is None or cur.status == Status.confirmed:
                continue
            val = r.value if name == "recess_depth" else abs(r.value)
            setattr(
                spec.thicknesses,
                name,
                SpecValue(
                    value=val,
                    unit=r.unit or "mm",
                    status=Status.estimated,
                    confidence=min(0.9, r.confidence),
                    provenance=[p],
                    raw=r.text,
                ),
            )
            c.resolved_to, c.status = r.field, "resolved"
            applied.append(r.field)
        elif r.field == "section_dimension" and r.value is not None:
            sec = next((s for s in spec.sections if s.view_id and s.view_id == c.view_id), None)
            sv = SpecValue(
                value=r.value,
                unit=r.unit or "mm",
                status=Status.estimated,
                confidence=min(0.9, r.confidence),
                provenance=[p],
                raw=r.text,
            )
            if sec is not None:
                sec.dimensions.append(Dimension(kind="unknown", value=sv, callout_id=c.id))
                c.resolved_to, c.status = "sections.dimensions", "resolved"
                applied.append(f"sections[{sec.label}].dimensions")
        elif r.field in ("meta.topline", "meta.last_code"):
            setattr(spec.meta, r.field.split(".")[1], r.text)
            c.resolved_to, c.status = r.field, "resolved"
            applied.append(r.field)
    return applied
