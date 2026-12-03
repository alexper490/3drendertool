import { useEffect, useState } from "react";
import { api, type Json, apiUrl } from "../api";
import type { Ctx } from "../App";
import { requiredMissing } from "./Review";

const LABELS: Record<string, string> = {
  "3dm": "Rhino .3dm (curves, mesh preview, trace image, notes)",
  step: "STEP solid (+ material zone bodies)",
  dxf: "DXF 2D curves (mm, named layers)",
  svg: "SVG 2D curves",
  stl: "STL mesh",
  glb: "GLB mesh with material colours",
  script: "Rhino build script (native editable NURBS)",
  report: "Export report (HTML)",
};

export default function ExportPanel({ ctx }: { ctx: Ctx }) {
  const [info, setInfo] = useState<Json>(null);
  const [opening, setOpening] = useState(false);
  const [opened, setOpened] = useState<string | null>(null);
  const [sel, setSel] = useState<Record<string, boolean>>(() => Object.fromEntries(Object.keys(LABELS).map((k) => [k, true])));
  const missing = requiredMissing(ctx.specState!.spec);
  useEffect(() => { api.exports(ctx.pid).then(setInfo).catch(() => setInfo(null)); }, [ctx.pid, ctx.buildNonce]);
  const types = Object.entries(sel).filter(([, v]) => v).map(([k]) => k).join(",");
  const rhinoFound = !!ctx.config?.rhino;

  return (
    <div className="page">
      {missing.length > 0 && <div className="banner bad">Export blocked: {missing.join(", ")} missing. Fix it on the Review page.</div>}
      {!info && missing.length === 0 && <div className="banner warn">Nothing built yet: press Build on the Review page.</div>}
      {ctx.dirty && <div className="banner warn">You have unsaved edits. Build again to include them in the exports.</div>}
      {info && ctx.config?.hosted && (
        <div className="card">
          <h2>Open in Rhino</h2>
          <p className="muted">Download the zip, unzip it, and open <code>sole2cad.3dm</code> in Rhino. Then run <code>build_in_rhino.py</code> (Tools → Script Editor → Open → Run) for the editable NURBS solid. Files on this site are deleted automatically, so keep your zip.</p>
        </div>
      )}
      {info && !ctx.config?.hosted && (
        <div className="card">
          <h2>Open in Rhino</h2>
          <div className="row">
            <button className="primary" disabled={!rhinoFound || opening} data-testid="open-rhino"
              title={rhinoFound ? ctx.config.rhino : "Rhino not found on this computer"}
              onClick={async () => {
                setOpening(true);
                try {
                  const r = await api.openRhino(ctx.pid);
                  setOpened(r.folder);
                  ctx.notify("Opening in Rhino: it builds the NURBS outsole automatically");
                } catch (e) { ctx.notify((e as Error).message, true); }
                finally { setTimeout(() => setOpening(false), 4000); }
              }}>{opening ? "Opening Rhino…" : "Open in Rhino"}</button>
            {!rhinoFound && <span className="muted">Rhino 8 or 9 was not found on this computer.</span>}
          </div>
          <p className="muted">Opens the whole project: the drawing as a trace image, all curves, the mesh preview, and the editable NURBS solid built by the script (on the <code>sole2cad::Rhino Build</code> layers).</p>
          {opened && <p className="muted" data-testid="rhino-folder">Files copied to <code>{opened}</code> so they stay after this session ends. Save your Rhino work there or anywhere you like.</p>}
        </div>
      )}
      {info && (
        <div className="card">
          <h2>Download</h2>
          {!ctx.specState!.spec.confirmed && <div className="banner warn">The spec is not confirmed: these are starting-point files built from estimated values (listed in the report).</div>}
          {Object.entries(LABELS).map(([k, label]) => (
            <div className="row" key={k}>
              <label className="grow"><input type="checkbox" checked={sel[k]} onChange={(e) => setSel((s) => ({ ...s, [k]: e.target.checked }))} /> {label}</label>
              {(info.groups[k] || []).map((n: string) => <a key={n} href={apiUrl(`/api/projects/${ctx.pid}/exports/file/${n}`)} download>{n}</a>)}
            </div>
          ))}
          <div className="row" style={{ marginTop: 10 }}>
            <a href={apiUrl(`/api/projects/${ctx.pid}/exports/zip?types=${types}`)} download data-testid="download-zip">
              <button className="primary" disabled={!types}>Download zip</button>
            </a>
            <a href={apiUrl(`/api/projects/${ctx.pid}/exports/file/export_report.html`)} target="_blank" rel="noreferrer"><button>Open report</button></a>
          </div>
        </div>
      )}
      {info && !ctx.config?.hosted && (
        <div className="card">
          <h2>Check in Rhino</h2>
          {info.rhino_check
            ? <div className={`banner ${info.rhino_check.all_ok ? "ok" : "bad"}`}>Rhino check: {info.rhino_check.all_ok ? "all passed" : "failed"} (3dm {String(info.rhino_check["3dm_ok"])}, STEP {String(info.rhino_check.step_ok)}, DXF {String(info.rhino_check.dxf_ok)}, build script {String(info.rhino_check.build_ok)})</div>
            : <p className="muted">Not checked yet.</p>}
          <button disabled={!rhinoFound} onClick={async () => {
            const j = await ctx.runJob(api.verifyRhino(ctx.pid));
            if (j) { setInfo(await api.exports(ctx.pid)); ctx.notify(j.result.all_ok ? "Rhino check passed" : "Rhino check found problems", !j.result.all_ok); }
          }} title={rhinoFound ? ctx.config.rhino : "Rhino not found on this computer"}>Verify in Rhino (opens Rhino briefly)</button>
        </div>
      )}
      <div className="card">
        <h2>How to open in Rhino</h2>
        <ol>
          <li><b>Editable NURBS outsole (recommended):</b> unzip everything into one folder. In Rhino: <i>Tools → Script Editor → File → Open</i> <code>build_in_rhino.py</code> → <i>Run</i>. It builds the outline, lugs and a closed solid on the <code>sole2cad::Rhino Build</code> layers, with the source drawing as a picture frame underneath.</li>
          <li><b>Change parameters:</b> edit the block at the top of the script (<code>BASE_THICKNESS</code>, <code>LUG_DEPTH</code>, <code>DRAFT_DEG</code>, <code>TOE_SPRING</code>, …) and run again; it replaces only its own objects.</li>
          <li><b>Look at everything:</b> open <code>sole2cad.3dm</code> (mm). Curves are on <code>sole2cad::Curves::*</code> layers; the solid there is a mesh preview. The trace image shows in <i>Rendered</i> or <i>Arctic</i> display mode (it looks mirrored because the drawing shows the sole from below).</li>
          <li><b>Another CAD tool:</b> import <code>outsole.step</code> (finely faceted closed solid) or <code>sole2cad.dxf</code>.</li>
        </ol>
        <p className="muted">Full guide: docs/RHINO.md in the project.</p>
      </div>
    </div>
  );
}
