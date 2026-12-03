import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Json, apiUrl } from "../api";
import type { Ctx } from "../App";
import { type Affine, dist, type P, polygonArea, pts, toMM, toPx, zoneFor } from "../geom";

export interface Selection { kind: "lug" | "region" | "recess" | "zone" | "callout" | "section"; index: number }

export const LAYERS = [
  { key: "outline", label: "Outline", color: "#00a000", hot: "1" },
  { key: "lugs", label: "Lugs", color: "#1f6fe0", hot: "2" },
  { key: "regions", label: "Regions", color: "#8a8f98", hot: "3" },
  { key: "sections", label: "Section lines", color: "#d000d0", hot: "4" },
  { key: "side", label: "Side profile", color: "#00a0c0", hot: "5" },
  { key: "zones", label: "Materials", color: "#8a2be2", hot: "6" },
  { key: "callouts", label: "Callouts", color: "#ff7f00", hot: "7" },
  { key: "logo", label: "Logo", color: "#c8a000", hot: "8" },
] as const;
type LayerKey = (typeof LAYERS)[number]["key"];
type Tool = "select" | "polygon" | "scale" | "pan";

interface Props { ctx: Ctx; sel: Selection | null; setSel: (s: Selection | null) => void }

export default function OverlayEditor({ ctx, sel, setSel }: Props) {
  const spec = ctx.specState!.spec;
  const fid = ctx.project?.active_file;
  const bottom = spec.views.find((v: Json) => v.type === "bottom" && v.transform);
  const sideView = spec.side_profile ? spec.views.find((v: Json) => v.id === spec.side_profile.view_id && v.transform) : null;
  const T: Affine | null = bottom?.transform || null;
  const page = bottom?.page ?? 0;
  const svgRef = useRef<SVGSVGElement>(null);
  const [img, setImg] = useState<{ w: number; h: number } | null>(null);
  const [vb, setVb] = useState<[number, number, number, number]>([0, 0, 1000, 1000]);
  const [layers, setLayers] = useState<Record<LayerKey, boolean>>({
    outline: true, lugs: true, regions: true, sections: true, side: true, zones: true, callouts: true, logo: true,
  });
  const [tool, setTool] = useState<Tool>("select");
  const [poly, setPoly] = useState<P[]>([]);
  const [scalePts, setScalePts] = useState<P[]>([]);
  const [scaleMM, setScaleMM] = useState("");
  const [drag, setDrag] = useState<Json>(null);
  const [cursor, setCursor] = useState<P | null>(null);
  const space = useRef(false);

  const src = fid ? apiUrl(`/api/projects/${ctx.pid}/source/${fid}?page=${page}&v=${ctx.project?.spec_version ?? 0}`) : "";
  useEffect(() => {
    if (!src) return;
    const im = new Image();
    im.onload = () => {
      setImg({ w: im.naturalWidth, h: im.naturalHeight });
      setVb([0, 0, im.naturalWidth, im.naturalHeight]);
    };
    im.src = src;
  }, [src]);

  // center on highlighted provenance
  useEffect(() => {
    const h = ctx.highlight;
    if (!h?.box || !img) return;
    const [x0, y0, x1, y1] = h.box.length === 4 ? h.box : [h.box[0] - 20, h.box[1] - 20, h.box[0] + 20, h.box[1] + 20];
    const w = Math.max(200, (x1 - x0) * 4), hh = Math.max(200, (y1 - y0) * 4);
    setVb([(x0 + x1) / 2 - w / 2, (y0 + y1) / 2 - hh / 2, w, hh]);
  }, [ctx.highlight, img]);

  const px = (q: P): P => (T ? toPx(T, q) : q);
  const mm = (p: P): P => (T ? toMM(T, p) : p);
  const L = spec.outline?.measures?.overall_length?.value || 300;

  const toImg = (e: { clientX: number; clientY: number }): P => {
    const svg = svgRef.current!;
    const pt = svg.createSVGPoint();
    pt.x = e.clientX;
    pt.y = e.clientY;
    const r = pt.matrixTransform(svg.getScreenCTM()!.inverse());
    return [r.x, r.y];
  };

  // ---------------------------------------------------------------- keyboard
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA")) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const layer = LAYERS.find((l) => l.hot === e.key);
      if (layer) setLayers((s) => ({ ...s, [layer.key]: !s[layer.key] }));
      else if (e.key === "v") setTool("select");
      else if (e.key === "p") setTool("polygon");
      else if (e.key === "s") setTool("scale");
      else if (e.key === "h") setTool("pan");
      else if (e.key === " ") { space.current = true; e.preventDefault(); }
      else if (e.key === "Escape") { setPoly([]); setScalePts([]); setSel(null); }
      else if (e.key === "Enter" && tool === "polygon") finishPolygon();
      else if ((e.key === "Delete" || e.key === "Backspace") && sel) deleteSelected();
      else if (e.key === "0") img && setVb([0, 0, img.w, img.h]);
    };
    const onUp = (e: KeyboardEvent) => { if (e.key === " ") space.current = false; };
    window.addEventListener("keydown", onKey);
    window.addEventListener("keyup", onUp);
    return () => { window.removeEventListener("keydown", onKey); window.removeEventListener("keyup", onUp); };
  });

  // ---------------------------------------------------------------- edits
  const deleteSelected = () => {
    if (!sel) return;
    const key = { lug: "lugs", region: "regions", recess: "recesses" } as const;
    ctx.editSpec((s) => {
      if (sel.kind in key) s.tread[key[sel.kind as keyof typeof key]].splice(sel.index, 1);
      else if (sel.kind === "zone") s.material_zones.splice(sel.index, 1);
    });
    setSel(null);
  };

  const finishPolygon = () => {
    if (poly.length < 3) return;
    const ring = poly.map(mm);
    const cx = ring.reduce((a, p) => a + p[0], 0) / ring.length;
    ctx.editSpec((s) => {
      const id = `user_lug${(s.tread.lugs.length + 1).toString()}_${Date.now() % 10000}`;
      s.tread.lugs.push({
        id, polygon: ring, inner_polygon: null, kind: "lug",
        depth: { value: null, unit: "mm", status: "missing", confidence: 0, provenance: [], raw: null },
        draft_angle_deg: null, zone: zoneFor(cx, L), group: "user", area_mm2: Math.abs(polygonArea(ring)),
        nesting_depth: 1, status: "confirmed", confidence: 1,
      });
    });
    setPoly([]);
    ctx.notify("Lug added (Ctrl+Z to undo)");
  };

  const applyScale = async () => {
    const d = parseFloat(scaleMM);
    if (scalePts.length !== 2 || !(d > 0)) return;
    try {
      await ctx.save();
      const s = await api.scale(ctx.pid, { mode: "points", p1: scalePts[0], p2: scalePts[1], distance_mm: d });
      ctx.replaceSpec(s);
      setScalePts([]);
      setScaleMM("");
      setTool("select");
      ctx.notify(`Scale set: ${d} mm over ${dist(scalePts[0], scalePts[1]).toFixed(0)} px`);
    } catch (e) {
      ctx.notify((e as Error).message, true);
    }
  };

  // ---------------------------------------------------------------- pointer
  const onWheel = (e: React.WheelEvent) => {
    const [x, y] = toImg(e);
    const k = e.deltaY > 0 ? 1.15 : 1 / 1.15;
    setVb(([vx, vy, vw, vh]) => [x - (x - vx) * k, y - (y - vy) * k, vw * k, vh * k]);
  };

  const onDown = (e: React.PointerEvent) => {
    const p = toImg(e);
    if (e.button === 1 || tool === "pan" || space.current) {
      setDrag({ kind: "pan", start: [e.clientX, e.clientY], vb });
      (e.target as Element).setPointerCapture?.(e.pointerId);
      return;
    }
    if (tool === "polygon") {
      if (e.detail >= 2) finishPolygon();
      else setPoly((q) => [...q, p]);
      return;
    }
    if (tool === "scale") {
      setScalePts((q) => (q.length >= 2 ? [p] : [...q, p]));
      return;
    }
    setSel(null);
  };

  const onMove = (e: React.PointerEvent) => {
    const p = toImg(e);
    setCursor(p);
    if (!drag) return;
    if (drag.kind === "pan") {
      const svg = svgRef.current!;
      const sx = drag.vb[2] / svg.clientWidth, sy = drag.vb[3] / svg.clientHeight;
      const s = Math.max(sx, sy);
      setVb([drag.vb[0] - (e.clientX - drag.start[0]) * s, drag.vb[1] - (e.clientY - drag.start[1]) * s, drag.vb[2], drag.vb[3]]);
    } else setDrag({ ...drag, now: p });
  };

  const onUp = () => {
    if (drag && drag.now) {
      const q = mm(drag.now);
      if (drag.kind === "outline") {
        ctx.editSpec((s) => {
          const P0: P[] = s.outline.points;
          const n = P0.length, i = drag.index, R = drag.radius;
          const d: P = [q[0] - P0[i][0], q[1] - P0[i][1]];
          for (let k = -R; k <= R; k++) {
            const j = (i + k + n) % n;
            const w = 0.5 * (1 + Math.cos((Math.PI * k) / (R + 1)));
            P0[j] = [P0[j][0] + d[0] * w, P0[j][1] + d[1] * w];
          }
          s.outline.status = "confirmed";
        });
      } else if (drag.kind === "section") {
        ctx.editSpec((s) => {
          const sec = s.sections[drag.index];
          const path: P[] = sec.line_path;
          path[drag.vertex] = q;
          sec.line_start = path[0];
          sec.line_end = path[path.length - 1];
          sec.status = "confirmed";
        });
      }
    }
    setDrag(null);
  };

  // ---------------------------------------------------------------- rendering helpers
  const sw = vb[2] / 900; // stroke width that stays ~1 screen px
  const outlinePx: P[] = useMemo(() => (spec.outline?.points || []).map((q: P) => px(q)), [spec.outline, T]);
  const step = Math.max(1, Math.ceil(outlinePx.length / 48));
  const dragPreview = (() => {
    if (!drag?.now || drag.kind !== "outline") return outlinePx;
    const n = outlinePx.length, i = drag.index, R = drag.radius;
    const d: P = [drag.now[0] - outlinePx[i][0], drag.now[1] - outlinePx[i][1]];
    const out = outlinePx.slice();
    for (let k = -R; k <= R; k++) {
      const j = (i + k + n) % n, w = 0.5 * (1 + Math.cos((Math.PI * k) / (R + 1)));
      out[j] = [out[j][0] + d[0] * w, out[j][1] + d[1] * w];
    }
    return out;
  })();
  const selColor = "#ff2d55";

  const polyEl = (ring: P[], color: string, kind: Selection["kind"], index: number, dash?: string) => {
    const on = sel?.kind === kind && sel.index === index;
    return (
      <polygon
        key={`${kind}${index}`} points={pts(ring.map(px))} fill={on ? `${selColor}33` : `${color}14`}
        stroke={on ? selColor : color} strokeWidth={on ? sw * 2.5 : sw * 1.3} strokeDasharray={dash}
        style={{ cursor: tool === "select" ? "pointer" : undefined }}
        onPointerDown={(e) => { if (tool === "select" && e.button === 0) { e.stopPropagation(); setSel({ kind, index }); } }}
        data-testid={`${kind}-${index}`}
      />
    );
  };

  if (!T || !img) {
    return <div className="canvas" style={{ display: "grid", placeItems: "center" }}><span className="muted">{!T ? "No plan view in this spec: fix the view types and re-extract." : "Loading image…"}</span></div>;
  }

  const sideT: Affine | null = sideView?.transform || null;
  const sidePx = (curve: P[] | null) => (curve && sideT ? curve.map((q) => toPx(sideT, q)) : []);

  return (
    <>
      <div className="toolbar">
        {(["select", "polygon", "scale", "pan"] as Tool[]).map((t) => (
          <button key={t} className={tool === t ? "on" : ""} onClick={() => { setTool(t); setPoly([]); setScalePts([]); }} data-testid={`tool-${t}`}
            title={{ select: "Select / drag points (V)", polygon: "Add lug polygon (P): click points, Enter or double-click to finish", scale: "Scale (S): click two points, type the distance", pan: "Pan (H, or hold Space)" }[t]}>
            {{ select: "Select", polygon: "+ Lug", scale: "Scale", pan: "Pan" }[t]}
          </button>
        ))}
        <span className="sep" />
        <div className="layers">
          {LAYERS.map((l) => (
            <label key={l.key} title={`toggle with ${l.hot}`}>
              <input type="checkbox" checked={layers[l.key]} onChange={() => setLayers((s) => ({ ...s, [l.key]: !s[l.key] }))} />
              <span className="swatch" style={{ background: l.color }} />{l.label}
            </label>
          ))}
        </div>
        {tool === "scale" && (
          <>
            <span className="sep" />
            <span className="muted">{scalePts.length < 2 ? `click point ${scalePts.length + 1} of 2` : `${dist(scalePts[0], scalePts[1]).toFixed(1)} px =`}</span>
            {scalePts.length === 2 && (
              <>
                <input style={{ width: 70 }} placeholder="mm" value={scaleMM} onChange={(e) => setScaleMM(e.target.value)} onKeyDown={(e) => e.key === "Enter" && applyScale()} autoFocus data-testid="scale-mm" />
                <button className="primary" onClick={applyScale} data-testid="scale-apply">Set scale</button>
              </>
            )}
          </>
        )}
        {tool === "polygon" && <span className="muted">{poly.length} point(s) · Enter / double-click to finish · Esc to cancel</span>}
      </div>
      <div className="canvas">
        <svg ref={svgRef} viewBox={vb.join(" ")} preserveAspectRatio="xMidYMid meet"
          onWheel={onWheel} onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp} onPointerLeave={onUp}
          style={{ cursor: tool === "pan" || drag?.kind === "pan" ? "grab" : tool === "select" ? "default" : "crosshair" }} data-testid="overlay">
          <image href={src} x={0} y={0} width={img.w} height={img.h} opacity={0.7} />
          {layers.zones && spec.material_zones.map((z: Json, i: number) => z.polygon.length >= 3 && polyEl(z.polygon, "#8a2be2", "zone", i, `${sw * 4},${sw * 3}`))}
          {layers.regions && spec.tread.regions.map((r: Json, i: number) => polyEl(r.polygon, "#8a8f98", "region", i, `${sw * 3},${sw * 2}`))}
          {layers.lugs && spec.tread.recesses.map((r: Json, i: number) => polyEl(r.polygon, "#a000a0", "recess", i))}
          {layers.lugs && spec.tread.lugs.map((r: Json, i: number) => polyEl(r.polygon, "#1f6fe0", "lug", i))}
          {layers.logo && spec.logos.map((lg: Json, i: number) => lg.polygon.length > 2 && <polygon key={`logo${i}`} points={pts(lg.polygon.map(px))} fill="none" stroke="#c8a000" strokeWidth={sw * 1.5} />)}
          {layers.outline && outlinePx.length > 2 && (
            <>
              <polygon points={pts(dragPreview)} fill="none" stroke="#00a000" strokeWidth={sw * 2} data-testid="outline" />
              {tool === "select" && dragPreview.filter((_, i) => i % step === 0).map((p, k) => (
                <circle key={k} cx={p[0]} cy={p[1]} r={sw * 4} fill="#00a000" stroke="#fff" strokeWidth={sw}
                  style={{ cursor: "move" }}
                  onPointerDown={(e) => { e.stopPropagation(); (e.target as Element).setPointerCapture?.(e.pointerId); setDrag({ kind: "outline", index: k * step, radius: step }); }} />
              ))}
            </>
          )}
          {layers.sections && spec.sections.map((s: Json, i: number) => s.line_path?.length >= 2 && (
            <g key={`sec${i}`}>
              <polyline points={pts((drag?.kind === "section" && drag.index === i && drag.now ? s.line_path.map((q: P, v: number) => (v === drag.vertex ? mm(drag.now) : q)) : s.line_path).map(px))}
                fill="none" stroke="#d000d0" strokeWidth={sw * 2} strokeDasharray={`${sw * 8},${sw * 5}`}
                onPointerDown={(e) => { if (tool === "select") { e.stopPropagation(); setSel({ kind: "section", index: i }); } }} />
              {(s.line_path as P[]).map((q, v) => {
                const p = px(q);
                return <circle key={v} cx={p[0]} cy={p[1]} r={sw * 4} fill="#d000d0" style={{ cursor: "move" }}
                  onPointerDown={(e) => { if (tool !== "select") return; e.stopPropagation(); (e.target as Element).setPointerCapture?.(e.pointerId); setDrag({ kind: "section", index: i, vertex: v }); }} />;
              })}
              <text x={px(s.line_path[0])[0] + sw * 6} y={px(s.line_path[0])[1]} fontSize={sw * 14} fill="#d000d0">{s.label}</text>
            </g>
          ))}
          {layers.side && sideT && (
            <>
              <polyline points={pts(sidePx(spec.side_profile.bottom_curve))} fill="none" stroke="#00a0c0" strokeWidth={sw * 2} />
              {spec.side_profile.top_curve && <polyline points={pts(sidePx(spec.side_profile.top_curve))} fill="none" stroke="#80d0e0" strokeWidth={sw * 1.2} />}
            </>
          )}
          {layers.callouts && spec.callouts.map((c: Json, i: number) => {
            const [x0, y0, x1, y1] = c.bbox;
            const on = sel?.kind === "callout" && sel.index === i;
            const col = c.status === "resolved" ? "#ff7f00" : "#9aa0a6";
            return (
              <rect key={c.id} x={x0 - 2} y={y0 - 2} width={x1 - x0 + 4} height={y1 - y0 + 4} fill={on ? "#ff7f0033" : "transparent"}
                stroke={on ? selColor : col} strokeWidth={on ? sw * 2.5 : sw * 1.2} style={{ cursor: "pointer" }}
                onPointerDown={(e) => { if (tool === "select") { e.stopPropagation(); setSel({ kind: "callout", index: i }); } }} data-testid={`callout-${c.id}`}>
                <title>{c.raw_text}</title>
              </rect>
            );
          })}
          {ctx.highlight?.box && (() => {
            const b = ctx.highlight.box;
            const [x0, y0, x1, y1] = b.length === 4 ? b : [b[0] - 8, b[1] - 8, b[0] + 8, b[1] + 8];
            return <rect x={x0 - 4} y={y0 - 4} width={x1 - x0 + 8} height={y1 - y0 + 8} fill="none" stroke={selColor} strokeWidth={sw * 3}><animate attributeName="opacity" values="1;0.2;1" dur="1.2s" repeatCount="indefinite" /></rect>;
          })()}
          {poly.length > 0 && <polyline points={pts([...poly, ...(cursor ? [cursor] : [])])} fill="#1f6fe022" stroke="#1f6fe0" strokeWidth={sw * 2} />}
          {scalePts.map((p, i) => <circle key={i} cx={p[0]} cy={p[1]} r={sw * 5} fill="#ff2d55" />)}
          {scalePts.length === 2 && <line x1={scalePts[0][0]} y1={scalePts[0][1]} x2={scalePts[1][0]} y2={scalePts[1][1]} stroke="#ff2d55" strokeWidth={sw * 2} />}
        </svg>
      </div>
      <div className="statusbar">
        <span>{cursor ? `px ${cursor[0].toFixed(0)}, ${cursor[1].toFixed(0)}` : ""}</span>
        <span>{cursor && T ? `plan X ${mm(cursor)[0].toFixed(1)} mm, Y ${mm(cursor)[1].toFixed(1)} mm` : ""}</span>
        <span className="grow" />
        <span>wheel zoom · <span className="kbd">Space</span> drag pan · <span className="kbd">0</span> fit · <span className="kbd">1-8</span> layers · <span className="kbd">Ctrl+Z</span>/<span className="kbd">Ctrl+Y</span> undo/redo · <span className="kbd">Del</span> delete</span>
      </div>
    </>
  );
}
