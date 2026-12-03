"""Score an extracted spec against a golden callouts file (accuracy targets, never inputs).

The default golden file is samples/golden.json, kept next to the private samples (git-ignored).
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .spec import Spec


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9.\-]", "", s.lower().replace("rnm", "mm").replace("nvn", "mm"))


@dataclass
class Row:
    expected: str
    found_text: str | None
    text_score: float
    value_expected: float | None
    value_found: float | None
    value_ok: bool | None
    resolves_expected: str | None
    resolves_found: str | None
    resolve_ok: bool | None


def score_callouts(spec: Spec, golden: dict) -> list[Row]:
    rows: list[Row] = []
    pool = list(spec.callouts)
    for g in golden.get("callouts", []):
        for _ in range(int(g.get("count", 1))):
            best, best_s = None, 0.0
            for c in pool:
                s = difflib.SequenceMatcher(None, _norm(g["text"]), _norm(c.raw_text)).ratio()
                if (
                    g.get("value") is not None
                    and c.parsed.value is not None
                    and abs(abs(c.parsed.value) - abs(g["value"])) < 1e-6
                ):
                    s += 0.25  # same number: likely the same callout even if the words are garbled
                if s > best_s:
                    best, best_s = c, s
            if best is not None and best_s >= 0.55:
                pool.remove(best)
            else:
                best = None
            v_exp = g.get("value")
            v_found = best.parsed.value if best is not None else None
            value_ok = (
                None if v_exp is None else (v_found is not None and abs(v_found - v_exp) < 1e-6)
            )
            r_exp = g.get("resolves_to")
            r_found = best.resolved_to if best is not None else None
            if g.get("material") and best is not None:
                r_exp, r_found = f"material_zones:{g['material']}", best.resolved_to
            resolve_ok = None if r_exp is None else (r_found == r_exp)
            rows.append(
                Row(
                    g["text"],
                    best.raw_text if best else None,
                    round(min(1.0, best_s), 2),
                    v_exp,
                    v_found,
                    value_ok,
                    r_exp,
                    r_found,
                    resolve_ok,
                )
            )
    return rows


def summarize(rows: list[Row]) -> dict:
    found = sum(r.found_text is not None for r in rows)
    vals = [r for r in rows if r.value_ok is not None]
    res = [r for r in rows if r.resolve_ok is not None]
    return {
        "callouts_expected": len(rows),
        "captured_as_text": found,
        "values_expected": len(vals),
        "values_correct": sum(bool(r.value_ok) for r in vals),
        "resolutions_expected": len(res),
        "resolutions_correct": sum(bool(r.resolve_ok) for r in res),
    }


def load_golden(path: str | Path | None = None) -> dict:
    p = Path(path) if path else Path(__file__).resolve().parents[2] / "samples" / "golden.json"
    return json.loads(p.read_text(encoding="utf-8"))


def markdown_table(name: str, rows: list[Row]) -> str:
    out = [
        f"**{name}**",
        "",
        "| expected | captured text | value exp | value read | ok | resolves to | ok |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:

        def b(x):
            return "" if x is None else ("yes" if x else "NO")

        out.append(
            f"| {r.expected} | {r.found_text or '-'} | {'' if r.value_expected is None else r.value_expected} | "
            f"{'' if r.value_found is None else r.value_found} | {b(r.value_ok)} | {r.resolves_found or '-'} | {b(r.resolve_ok)} |"
        )
    return "\n".join(out)
