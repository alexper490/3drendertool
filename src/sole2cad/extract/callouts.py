"""Parse callout text and decide what spec field it refers to.

Parsing is deliberately tolerant of common OCR slips ("rnm" for "mm", "O" for "0")
but every parse keeps the raw text so the user can correct it.
"""

from __future__ import annotations

import re

from ..spec.schema import ParsedCallout

# OCR commonly reads "mm" as rnm / nm / mn / nvn / rnrn / mrn; all are accepted as mm.
_MM = r"mm|rnm|mrn|rnrn|nvn|nm|mn|m\b"
_NUM = re.compile(
    rf"(?P<neg>[-−–~])?\s*(?P<num>\d+(?:[.,]\d+)?)\s*(?P<unit>{_MM}|cm|in\b|\")?",
    re.IGNORECASE,
)
_TYP = re.compile(r"\(?\s*\bTYP\b\.?\s*\)?", re.IGNORECASE)
_SECTION = re.compile(r"\bsect(?:ion|\.)?\s*([A-Z])\s*[-– ]?\s*([A-Z])?\b", re.IGNORECASE)
_TOPLINE = re.compile(r"\btop\s*line\s*([0-9A-Z]{2,})", re.IGNORECASE)
_LAST = re.compile(r"\b([A-Z]?\d{4,}[0-9A-Z]*)\s*last\b", re.IGNORECASE)
_SIZE = re.compile(r"\bsize\s*([0-9]{1,2}(?:\.5)?|[A-Z])\b", re.IGNORECASE)
_LENGTH = re.compile(
    r"\b(overall|total)?\s*(length|len\.?|L)\s*[:=]?\s*(\d{3}(?:[.,]\d+)?)\s*mm", re.IGNORECASE
)
_WIDTH = re.compile(r"\b(width|W)\s*[:=]?\s*(\d{2,3}(?:[.,]\d+)?)\s*mm", re.IGNORECASE)

KEYWORDS = {
    "base": r"\bbase\b",
    "thickness": r"thick",
    "lug": r"\blugs?\b",
    "shank": r"\bshank\b",
    "flare": r"\bfla(?:re|ir)\b",
    "wall": r"\bwall\b",
    "depth": r"\bdepth\b",
    "logo": r"\blogo\b",
    "section": r"\bsect",
    "size": r"\bsize\b",
    "topline": r"top\s*line",
    "last": r"\blast\b",
    "length": r"\b(length|overall)\b",
    "width": r"\bwidth\b",
}
MATERIALS = [
    ("eva_exposed", r"exposed"),  # "Exposed EVA" (OCR often mangles the EVA part)
    ("eva", r"\beva\b"),
    ("tpu", r"\btpu\b"),
    ("rubber", r"\brubber\b"),
    ("carbon", r"\bcarbon\b"),
]


def parse(text: str) -> ParsedCallout:
    t = text.strip()
    # OCR reads a leading "1" as I / l / | ("Imm (TYP)"): fix it only right before a unit
    t = re.sub(rf"(?<![A-Za-z0-9])[Il|](?=(?:[.,]\d+)?\s*(?:{_MM})(?![a-z]))", "1", t)
    p = ParsedCallout()
    low = t.lower()
    p.keywords = [k for k, rx in KEYWORDS.items() if re.search(rx, low)]
    p.typ = bool(_TYP.search(t))
    for name, rx in MATERIALS:
        if re.search(rx, low):
            p.material = name
            break
    m = _SECTION.search(t)
    if m:
        a, b = m.group(1).upper(), (m.group(2) or m.group(1)).upper()
        p.section_label = a + b if a == b else a + b
    # numeric value: prefer a number followed by a unit
    best = None
    for mm in _NUM.finditer(t):
        unit = (mm.group("unit") or "").lower()
        score = 2 if re.fullmatch(_MM, unit) else (1 if unit else 0)
        if best is None or score > best[0]:
            best = (score, mm)
    if best is not None and (best[0] > 0 or not re.search(r"[A-Za-z]{3,}", t)):
        mm = best[1]
        v = float(mm.group("num").replace(",", "."))
        unit = (mm.group("unit") or "").lower()
        if unit and re.fullmatch(_MM, unit):
            unit = "mm"
        if unit == "cm":
            v, unit = v * 10.0, "mm"
        elif unit in ("in", '"'):
            v, unit = v * 25.4, "mm"
        neg = bool(mm.group("neg")) and mm.group("neg") != "~"
        p.value = -v if neg else v
        p.negative = neg
        p.unit = unit or None
    return p


def resolve(p: ParsedCallout, text: str, view_type: str | None) -> tuple[str | None, str]:
    """Map a parsed callout to a dotted spec path. Returns (path, status)."""
    kw = set(p.keywords)
    if p.material:
        return f"material_zones:{p.material}", "resolved"
    if "topline" in kw:
        return "meta.topline", "resolved"
    if "last" in kw and _LAST.search(text):
        return "meta.last_code", "resolved"
    if "size" in kw:
        return "meta.size", "ambiguous"
    if p.section_label and p.value is None:
        return f"section_label:{p.section_label}", "resolved"
    if p.value is None:
        return None, "unresolved"
    if "flare" in kw:
        return "thicknesses.flare_out", "resolved"
    if "shank" in kw:
        return "thicknesses.shank_lug_depth", "resolved"
    if "lug" in kw:
        return "thicknesses.lug_depth", "resolved"
    if "base" in kw:
        return "thicknesses.base_thickness", "resolved"
    if "wall" in kw:
        return "thicknesses.wall_thickness", "resolved"
    if "length" in kw and p.value >= 120:
        return "outline.measures.overall_length", "resolved"
    if "width" in kw:
        return "outline.measures.ball_width", "resolved"
    if p.negative and p.typ:
        return "thicknesses.recess_depth", "resolved"
    if p.typ:
        return "thicknesses.typical_feature_size", "resolved"
    if view_type == "section":
        return "sections.dimensions", "resolved"
    return None, "unresolved"


def extract_meta_text(text: str) -> dict[str, str]:
    out = {}
    m = _TOPLINE.search(text)
    if m:
        out["topline"] = m.group(1)
    m = _LAST.search(text)
    if m:
        out["last_code"] = m.group(1)
    m = _SIZE.search(text)
    if m:
        out["size_raw"] = m.group(1)
    return out


def printed_length(text: str) -> float | None:
    m = _LENGTH.search(text)
    return float(m.group(3).replace(",", ".")) if m else None


def printed_width(text: str) -> float | None:
    m = _WIDTH.search(text)
    return float(m.group(2).replace(",", ".")) if m else None
