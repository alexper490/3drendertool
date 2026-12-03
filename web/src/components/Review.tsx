import { useMemo, useState } from "react";
import { api, ApiError, type Json } from "../api";
import type { Ctx } from "../App";
import { confirmedValue, setAtPath, specValues } from "../geom";
import OverlayEditor, { type Selection } from "./OverlayEditor";

const REQUIRED_PATHS = ["thicknesses.base_thickness"];
const ASSIGNABLE = [
  "thicknesses.base_thickness", "thicknesses.lug_depth", "thicknesses.shank_lug_depth", "thicknesses.wall_thickness",
  "thicknesses.sidewall_thickness", "thicknesses.flare_out", "thicknesses.typical_feature_size", "thicknesses.recess_depth",
];
const VIEW_TYPES = ["bottom", "side", "section", "detail", "annotation", "unknown"];
const MATERIALS = ["eva_exposed", "eva", "tpu", "rubber", "carbon"];

export function requiredMissing(spec: Json): string[] {
  const out: string[] = [];
  if (!spec.outline || spec.outline.points.length < 3) out.push("outline");
  const s = spec.scales?.[0];
  if (!s || (s.method === "assumed" && String(s.reference).includes("default outsole length"))) out.push("scale");
  if (spec.thicknesses.base_thickness.value === null || spec.thicknesses.base_thickness.value === undefined) out.push("thicknesses.base_thickness");
  return out;
}

export default function Review({ ctx }: { ctx: Ctx }) {
  const [tab, setTab] = useState<"spec" | "sel" | "views" | "callouts">("spec");
  const [sel, setSelState] = useState<Selection | null>(null);
  const spec = ctx.specState!.spec;
  const missing = requiredMissing(spec);
  const setSel = (s: Selection | null) => { setSelState(s); if (s) setTab("sel"); };

  const build = async () => {
    try { await ctx.save(); } catch { return; }
    const j = await ctx.runJob(api.build(ctx.pid), async () => { await ctx.refresh(); });
    if (j) {
      (ctx as Json).onBuilt();
      const r = j.result;
      ctx.notify(r.ok ? `Built: valid solid, ${r.lugs_ok}/${r.lugs_total} lugs` : "Build finished but the solid is not valid: see the report", !r.ok);
      ctx.goto("preview");
    }
  };

  const estimate = async () => {
    try {
      await ctx.save();
      const r = await api.estimate(ctx.pid);
      ctx.replaceSpec(r);
      const n = (r.filled || []).length;
      ctx.notify(n ? `Estimated ${n} value(s): check the orange 'estimated' badges` : "Nothing missing to estimate");
    } catch (e) { ctx.notify((e as Error).message, true); }
  };

  return (
    <div className="review">
      <div className="editor"><OverlayEditor ctx={ctx} sel={sel} setSel={setSel} /></div>
      <div className="side">
        <div>
          <div style={{ padding: 10, borderBottom: "1px solid var(--line)" }}>
            {missing.length > 0
              ? <div className="banner bad" data-testid="required-missing">Needed before export: {missing.map((m) => (m === "scale" ? "scale (use the Scale tool or a size)" : m)).join(", ")}. Type them, or press <b>Estimate missing dimensions</b>.</div>
              : !spec.confirmed && <div className="banner warn">Exports will be built from estimated values (listed in the report).</div>}
            <div className="row">
              <button className="primary" disabled={missing.length > 0} onClick={build} data-testid="build">Build 3D + exports</button>
              <button disabled={!ctx.dirty} onClick={() => ctx.save().then(() => ctx.notify("Saved"))} data-testid="save">Save</button>
              <ScaleBySize ctx={ctx} />
            </div>
            <div className="row" style={{ marginTop: 6 }}>
              <button onClick={estimate} data-testid="estimate-missing"
                title="Fill every missing value with a reasoned estimate (from the drawing where possible, otherwise typical outsole values). Confirmed values are never changed; estimates are marked 'estimate' and listed in the report.">
                Estimate missing dimensions
              </button>
            </div>
          </div>
          <div className="tabs">
            {([["spec", "Spec values"], ["sel", "Selection"], ["views", "Views"], ["callouts", "Callouts & AI"]] as const).map(([k, l]) => (
              <button key={k} className={tab === k ? "on" : ""} onClick={() => setTab(k)} data-testid={`side-${k}`}>{l}</button>
            ))}
          </div>
        </div>
        <div className="body">
          {tab === "spec" && <SpecTable ctx={ctx} />}
          {tab === "sel" && <SelectionPanel ctx={ctx} sel={sel} setSel={setSelState} />}
          {tab === "views" && <ViewsPanel ctx={ctx} />}
          {tab === "callouts" && <CalloutsPanel ctx={ctx} setSel={setSel} />}
        </div>
      </div>
    </div>
  );
}

function ScaleBySize({ ctx }: { ctx: Ctx }) {
  const [v, setV] = useState("");
  return (
    <span className="row" style={{ gap: 4 }}>
      <input style={{ width: 110 }} placeholder="size e.g. US M 9" value={v} onChange={(e) => setV(e.target.value)} data-testid="scale-size" />
      <button onClick={async () => {
        try {
          await ctx.save();
          const body = /^\s*\d+(\.\d+)?\s*(mm)?\s*$/i.test(v) ? { mode: "length", length_mm: parseFloat(v) } : { mode: "size", size: v };
          ctx.replaceSpec(await api.scale(ctx.pid, body));
          ctx.notify(`Scale set from ${v}`);
        } catch (e) { ctx.notify((e as Error).message, true); }
      }} data-testid="scale-size-apply" title="Set the scale from a shoe size (approximate) or a known outsole length in mm">Set scale</button>
    </span>
  );
}

function SpecTable({ ctx }: { ctx: Ctx }) {
  const [onlyMissing, setOnlyMissing] = useState(false);
  const [perLug, setPerLug] = useState(false);
  const spec = ctx.specState!.spec;
  const rows = useMemo(() => specValues(spec).filter(([p]) => perLug || !p.startsWith("tread.")), [spec, perLug]);
  const shown = rows.filter(([, v]) => !onlyMissing || v.status === "missing");
  const commit = (path: string, raw: string, unit: string, old: Json) => {
    const val = raw.trim() === "" ? null : Number(raw);
    if (val !== null && Number.isNaN(val)) return;
    if (val === old.value) return;
    ctx.editSpec((s) => setAtPath(s, path, confirmedValue(val, unit, old.raw)));
  };
  return (
    <>
      <div className="row" style={{ marginBottom: 6 }}>
        <label><input type="checkbox" checked={onlyMissing} onChange={(e) => setOnlyMissing(e.target.checked)} data-testid="filter-missing" /> missing only</label>
        <label><input type="checkbox" checked={perLug} onChange={(e) => setPerLug(e.target.checked)} /> per-lug values</label>
        <span className="muted grow" style={{ textAlign: "right" }}>{shown.length} values</span>
      </div>
      <table className="spec">
        <thead><tr><th>field</th><th>value</th><th>status</th><th>conf.</th><th>source</th></tr></thead>
        <tbody>
          {shown.map(([path, v]) => {
            const pv = v.provenance?.[0];
            const loc = pv?.location;
            return (
              <tr key={path} className={REQUIRED_PATHS.includes(path) ? "req" : ""}>
                <td className="path" title={v.raw ? `raw text: ${v.raw}` : ""}>{path}</td>
                <td>
                  <input defaultValue={v.value ?? ""} key={`${path}:${v.value}`} data-testid={`val-${path}`}
                    onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
                    onBlur={(e) => commit(path, e.target.value, v.unit, v)} /> <span className="muted">{v.unit}</span>
                </td>
                <td><span className={`badge ${v.status}`}>{v.status}</span></td>
                <td>{v.confidence?.toFixed(2)}</td>
                <td>{pv ? (loc && pv.location_units === "px"
                  ? <span className="prov" title={pv.note || ""} onClick={() => ctx.setHighlight({ box: loc, label: path })}>{pv.method}</span>
                  : <span className="muted" title={pv.note || ""}>{pv.method}</span>) : "-"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="muted">Editing a value sets it to <b>confirmed</b> (method manual). Click a source link to see where it came from on the drawing.</p>
    </>
  );
}

function SelectionPanel({ ctx, sel, setSel }: { ctx: Ctx; sel: Selection | null; setSel: (s: Selection | null) => void }) {
  const spec = ctx.specState!.spec;
  const [field, setField] = useState(ASSIGNABLE[0]);
  const [val, setVal] = useState("");
  const [mat, setMat] = useState(MATERIALS[0]);
  if (!sel) return <p className="muted">Click a lug, region, material zone, section line or callout on the drawing. Use <b>+ Lug</b> to draw a new one.</p>;
  const lists: Record<string, Json[]> = { lug: spec.tread.lugs, region: spec.tread.regions, recess: spec.tread.recesses, zone: spec.material_zones, callout: spec.callouts, section: spec.sections };
  const obj = lists[sel.kind][sel.index];
  if (!obj) return <p className="muted">Nothing selected.</p>;
  const key = { lug: "lugs", region: "regions", recess: "recesses" } as Record<string, string>;

  const moveTo = (to: "lug" | "recess" | "region" | "zone") => {
    ctx.editSpec((s) => {
      const src = sel.kind === "zone" ? s.material_zones : s.tread[key[sel.kind]];
      const [o] = src.splice(sel.index, 1);
      if (to === "zone") {
        s.material_zones.push({ id: `zone_${o.id}`, polygon: o.polygon, material: mat, label: `set in review UI (${mat})`, location: null, status: "confirmed", provenance: [] });
      } else {
        const base = sel.kind === "zone"
          ? { id: `user_${o.id}`, polygon: o.polygon, inner_polygon: null, depth: { value: null, unit: "mm", status: "missing", confidence: 0, provenance: [], raw: null }, draft_angle_deg: null, zone: null, group: "user", area_mm2: 0, nesting_depth: 1, confidence: 1 }
          : o;
        const target = { ...base, kind: to === "recess" ? "pocket" : to, status: "confirmed" };
        s.tread[to === "lug" ? "lugs" : to === "recess" ? "recesses" : "regions"].push(target);
      }
    });
    setSel(null);
    ctx.notify(`Moved to ${to === "zone" ? `material zone (${mat})` : to}`);
  };

  if (sel.kind === "callout") {
    return (
      <div>
        <h3 style={{ marginTop: 0 }}>Callout {obj.id}</h3>
        <div className="kv">
          <span className="muted">raw text</span><b data-testid="callout-raw">{obj.raw_text || "(empty)"}</b>
          <span className="muted">read by</span><span>{obj.method}, confidence {obj.ocr_confidence.toFixed(2)}</span>
          <span className="muted">parsed</span><span>{obj.parsed.value ?? "-"} {obj.parsed.unit ?? ""} {obj.parsed.typ ? "(TYP)" : ""}</span>
          <span className="muted">assigned to</span><span>{obj.resolved_to || "unresolved"}</span>
          {obj.notes?.length > 0 && <><span className="muted">notes</span><span>{obj.notes.join("; ")}</span></>}
        </div>
        <h4>Assign to a spec field</h4>
        <div className="row">
          <select value={field} onChange={(e) => setField(e.target.value)}>{ASSIGNABLE.map((f) => <option key={f}>{f}</option>)}</select>
          <input style={{ width: 70 }} placeholder={String(obj.parsed.value ?? "mm")} value={val} onChange={(e) => setVal(e.target.value)} />
          <button className="primary" onClick={() => {
            const v = val === "" ? obj.parsed.value : Number(val);
            if (v === null || v === undefined || Number.isNaN(v)) return ctx.notify("type a value", true);
            ctx.editSpec((s) => {
              setAtPath(s, field, confirmedValue(field.endsWith("recess_depth") ? v : Math.abs(v), "mm", obj.raw_text));
              const c = s.callouts[sel.index];
              c.resolved_to = field;
              c.status = "resolved";
              c.notes.push("assigned in review UI");
            });
            ctx.notify(`${field} = ${v} mm (confirmed)`);
          }}>Assign</button>
        </div>
      </div>
    );
  }
  if (sel.kind === "section") {
    return (
      <div>
        <h3 style={{ marginTop: 0 }}>Section {obj.label}</h3>
        <p className="muted">{obj.orientation}. Drag the purple points on the drawing to move the section line.</p>
        <div className="kv">{Object.entries(obj.measured || {}).map(([k, v]: [string, Json]) => <><span className="muted" key={k}>{k}</span><span key={`${k}v`}>{v.value?.toFixed(2)} mm</span></>)}</div>
      </div>
    );
  }
  return (
    <div>
      <h3 style={{ marginTop: 0 }}>{sel.kind} {obj.id}</h3>
      <div className="kv">
        <span className="muted">zone</span><span>{obj.zone ?? obj.material ?? "-"}</span>
        <span className="muted">area</span><span>{obj.area_mm2 ? `${obj.area_mm2.toFixed(1)} mm²` : "-"}</span>
        <span className="muted">status</span><span className={`badge ${obj.status}`}>{obj.status}</span>
      </div>
      <h4>Reassign</h4>
      <div className="row">
        {sel.kind !== "lug" && <button onClick={() => moveTo("lug")}>→ lug</button>}
        {sel.kind !== "recess" && <button onClick={() => moveTo("recess")}>→ recess</button>}
        {sel.kind !== "region" && <button onClick={() => moveTo("region")}>→ region</button>}
        {sel.kind !== "zone" && (
          <>
            <select value={mat} onChange={(e) => setMat(e.target.value)}>{MATERIALS.map((m) => <option key={m}>{m}</option>)}</select>
            <button onClick={() => moveTo("zone")}>→ material zone</button>
          </>
        )}
      </div>
      <div className="row" style={{ marginTop: 10 }}>
        <button className="danger" onClick={() => {
          ctx.editSpec((s) => (sel.kind === "zone" ? s.material_zones : s.tread[key[sel.kind]]).splice(sel.index, 1));
          setSel(null);
        }}>Delete (Del)</button>
      </div>
      <p className="muted">Lugs are built at the lug depth (midfoot: shank lug depth). Recesses are cut by the recess depth. Regions are not built.</p>
    </div>
  );
}

function ViewsPanel({ ctx }: { ctx: Ctx }) {
  const spec = ctx.specState!.spec;
  const views = spec.views.filter((v: Json) => v.type !== "annotation");
  const [types, setTypes] = useState<Record<string, string>>(() => Object.fromEntries(spec.views.map((v: Json) => [v.id, v.type])));
  const changed = Object.entries(types).filter(([id, t]) => spec.views.find((v: Json) => v.id === id)?.type !== t);
  return (
    <div>
      <p className="muted">Detected views on the sheet. If one is wrong, change its type and re-extract (manual geometry edits are replaced).</p>
      <table className="spec">
        <tbody>
          {views.map((v: Json) => (
            <tr key={v.id}>
              <td>{v.id}{v.label ? ` (${v.label})` : ""}</td>
              <td>
                <select value={types[v.id]} onChange={(e) => setTypes((s) => ({ ...s, [v.id]: e.target.value }))}>
                  {VIEW_TYPES.map((t) => <option key={t}>{t}</option>)}
                </select>
              </td>
              <td className="muted">{v.bbox.map((b: number) => Math.round(b)).join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="row" style={{ marginTop: 8 }}>
        <button className="primary" disabled={changed.length === 0} onClick={async () => {
          if (!confirm("Re-extract with these view types? Manual edits on the drawing will be replaced.")) return;
          const ov = Object.fromEntries(changed);
          await ctx.runJob(api.extract(ctx.pid, ctx.project.active_file, undefined, ov), async () => { await ctx.refresh(); await (ctx as Json).reloadSpec(); });
        }}>Re-extract with {changed.length} change(s)</button>
      </div>
      <h4>Scale</h4>
      <div className="kv">
        {spec.scales.map((s: Json) => <><span className="muted" key={s.view_id}>{s.view_id}</span><span key={`${s.view_id}r`}>{s.mm_per_unit.toFixed(4)} mm/{s.unit} · {s.method} · {s.reference}</span></>)}
      </div>
    </div>
  );
}

function CalloutsPanel({ ctx, setSel }: { ctx: Ctx; setSel: (s: Selection) => void }) {
  const spec = ctx.specState!.spec;
  const [ai, setAi] = useState<Json>(null);
  const [plan, setPlan] = useState<Json>(null);
  const fid = ctx.project?.active_file;
  const file = ctx.project?.files.find((f: Json) => f.id === fid);
  const enabled = !!ctx.project?.settings?.ai_enabled;
  const keyPresent = !!ctx.config?.ai_api_key_present;

  const start = async () => {
    try {
      await ctx.save();
      setPlan(await api.aiPlan(ctx.pid, fid));
    } catch (e) {
      const d = e instanceof ApiError ? e.detail : null;
      ctx.notify(d?.message || (e as Error).message, true);
    }
  };
  const confirmSend = async () => {
    try {
      await api.aiConsent(ctx.pid, fid);
      setPlan(null);
      const j = await ctx.runJob(api.aiRead(ctx.pid, fid), async () => { await (ctx as Json).reloadSpec(); });
      if (j) setAi(j.result);
    } catch (e) {
      const d = e instanceof ApiError ? e.detail : null;
      ctx.notify(d?.message || (e as Error).message, true);
    }
  };

  return (
    <div>
      <table className="spec">
        <thead><tr><th>id</th><th>raw text</th><th>conf.</th><th>assigned</th></tr></thead>
        <tbody>
          {spec.callouts.map((c: Json, i: number) => (
            <tr key={c.id} style={{ cursor: "pointer" }} onClick={() => { setSel({ kind: "callout", index: i }); ctx.setHighlight({ box: c.bbox }); }}>
              <td>{c.id}</td><td>{c.raw_text || <span className="muted">(empty)</span>}</td>
              <td>{c.ocr_confidence.toFixed(2)}</td><td>{c.resolved_to || <span className="muted">-</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="card" style={{ marginTop: 12 }}>
        <h2>Read handwritten callouts with Claude (optional)</h2>
        <label>
          <input type="checkbox" checked={enabled} data-testid="ai-toggle"
            onChange={async (e) => { await api.settings(ctx.pid, e.target.checked); ctx.refresh(); }} />{" "}
          Use Claude to read handwritten callouts (off by default)
        </label>
        <p className="muted">
          Sends <b>cropped callout regions only</b> (not the full sheet) to the Anthropic API ({ctx.config?.ai_model}).
          Files marked confidential, including anything matching {String(ctx.config?.confidential_patterns || "*confidential*")}, are <b>never</b> sent; the server refuses them.
          Results come back as <i>estimated</i> values until you confirm them.
        </p>
        {!keyPresent && <div className="banner warn">ANTHROPIC_API_KEY is not set where the server runs: AI reading is unavailable.</div>}
        {file?.confidential && <div className="banner bad">{file.name} is confidential: it will not be sent.</div>}
        <button disabled={!enabled || !keyPresent || !fid || file?.confidential} onClick={start} data-testid="ai-read">Read callouts in {file?.name}</button>
        {ai && <pre className="small">{JSON.stringify(ai.readings, null, 1)}</pre>}
      </div>
      {plan && (
        <div className="modal-back">
          <div className="modal" role="dialog">
            <h3 style={{ marginTop: 0 }}>Send to Claude?</h3>
            <div className="kv">
              <span className="muted">file</span><b>{plan.file}</b>
              <span className="muted">what is sent</span><span>{plan.what}</span>
              <span className="muted">largest crop</span><span>{plan.largest_crop_px.join(" × ")} px</span>
              <span className="muted">to</span><span>{plan.destination}, model {plan.model}</span>
            </div>
            <p className="muted">This is asked once per file. Every send is logged in the project folder (ai_log.jsonl).</p>
            <div className="row">
              <button className="primary" onClick={confirmSend}>Send {plan.crop_count} crops</button>
              <button onClick={() => setPlan(null)}>Cancel</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
