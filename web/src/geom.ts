// Geometry helpers: page-pixel <-> spec-mm mapping via a view's affine transform.

export type P = [number, number];
export interface Affine { a: number; b: number; c: number; d: number; e: number; f: number }

export const toMM = (t: Affine, p: P): P => [t.a * p[0] + t.b * p[1] + t.c, t.d * p[0] + t.e * p[1] + t.f];

export function toPx(t: Affine, q: P): P {
  const det = t.a * t.e - t.b * t.d;
  const x = q[0] - t.c, y = q[1] - t.f;
  return [(t.e * x - t.b * y) / det, (-t.d * x + t.a * y) / det];
}

export const pts = (arr: P[]): string => arr.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");

export function polygonArea(p: P[]): number {
  let s = 0;
  for (let i = 0; i < p.length; i++) {
    const [x1, y1] = p[i], [x2, y2] = p[(i + 1) % p.length];
    s += x1 * y2 - x2 * y1;
  }
  return s / 2;
}

export function zoneFor(x: number, L: number): string {
  const f = L ? x / L : 0;
  return f < 0.3 ? "heel" : f < 0.6 ? "midfoot" : "forefoot";
}

export const dist = (a: P, b: P) => Math.hypot(a[0] - b[0], a[1] - b[1]);

/** All SpecValues in a spec, as [dotted path, value] (mirrors Spec.iter_values()). */
export function specValues(obj: any, prefix = ""): [string, any][] {
  const out: [string, any][] = [];
  if (obj && typeof obj === "object" && !Array.isArray(obj) && "status" in obj && "confidence" in obj && "provenance" in obj && "unit" in obj) {
    out.push([prefix, obj]);
    return out;
  }
  if (Array.isArray(obj)) {
    obj.forEach((v, i) => { if (v && typeof v === "object") out.push(...specValues(v, `${prefix}[${i}]`)); });
  } else if (obj && typeof obj === "object") {
    for (const [k, v] of Object.entries(obj)) {
      if (v && typeof v === "object") out.push(...specValues(v, prefix ? `${prefix}.${k}` : k));
    }
  }
  return out;
}

export function confirmedValue(value: number | null, unit: string, raw: string | null) {
  return value === null
    ? { value: null, unit, status: "missing", confidence: 0, provenance: [], raw }
    : {
        value, unit, status: "confirmed", confidence: 1, raw,
        provenance: [{ source_file: "user", page: null, location: null, location_units: "px", method: "manual", confidence: 1, note: "set in review UI" }],
      };
}

/** Set a SpecValue at a dotted path ("thicknesses.base_thickness", "sections[0].measured.x"). */
export function setAtPath(spec: any, path: string, v: any) {
  const parts = path.match(/[^.[\]]+|\[\d+\]/g) || [];
  let cur = spec;
  for (let i = 0; i < parts.length - 1; i++) {
    const p = parts[i];
    cur = p.startsWith("[") ? cur[Number(p.slice(1, -1))] : cur[p];
  }
  const last = parts[parts.length - 1];
  if (last.startsWith("[")) cur[Number(last.slice(1, -1))] = v;
  else cur[last] = v;
}
