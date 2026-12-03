import { useRef, useState } from "react";
import { api, type Json, apiUrl } from "../api";
import type { Ctx } from "../App";

function matchesPattern(name: string, patterns: string[]): boolean {
  return patterns.some((p) => {
    const re = new RegExp("^" + p.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".") + "$", "i");
    return re.test(name);
  });
}

export default function Upload({ ctx }: { ctx: Ctx }) {
  const [over, setOver] = useState(false);
  const [pending, setPending] = useState<{ file: File; conf: boolean; auto: boolean }[]>([]);
  const [size, setSize] = useState("");
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const patterns: string[] = ctx.config?.confidential_patterns || ["*confidential*"];
  const files: Json[] = ctx.project?.files || [];

  const add = (list: FileList | null) => {
    if (!list) return;
    const next = Array.from(list).map((f) => {
      const auto = matchesPattern(f.name, patterns);
      return { file: f, conf: auto, auto };
    });
    setPending((p) => [...p, ...next]);
  };

  const uploadAll = async () => {
    setBusy(true);
    try {
      await api.upload(ctx.pid, pending.map((p) => p.file), pending.filter((p) => p.conf).map((p) => p.file.name));
      setPending([]);
      await ctx.refresh();
      ctx.notify("Uploaded. Page previews are ready.");
    } catch (e) {
      ctx.notify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };

  const extract = async (f: Json) => {
    const ok = await ctx.runJob(api.extract(ctx.pid, f.id, size || undefined), async () => {
      await ctx.refresh();
      await (ctx as Json).reloadSpec();
    });
    if (ok) {
      ctx.notify(`Extracted ${f.name}`);
      ctx.goto("review");
    }
  };

  return (
    <div className="page">
      <div className="card">
        <h2>Upload drawings</h2>
        <div
          className={`drop ${over ? "over" : ""}`}
          onClick={() => input.current?.click()}
          onDragOver={(e) => { e.preventDefault(); setOver(true); }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => { e.preventDefault(); setOver(false); add(e.dataTransfer.files); }}
        >
          Drop tech packs or sketches here (PDF, TIFF, PNG, JPG, HEIC), or click to choose.
          <input ref={input} type="file" multiple hidden data-testid="file-input" onChange={(e) => add(e.target.files)} />
        </div>
        {pending.length > 0 && (
          <div style={{ marginTop: 10 }}>
            {pending.map((p, i) => (
              <div className="row" key={i}>
                <span className="grow">{p.file.name} <span className="muted">({(p.file.size / 1e6).toFixed(2)} MB)</span></span>
                <label title={p.auto ? `matches ${patterns.join(", ")}` : "never send to any external service"}>
                  <input type="checkbox" checked={p.conf} disabled={p.auto}
                    onChange={(e) => setPending((all) => all.map((q, j) => (j === i ? { ...q, conf: e.target.checked } : q)))} />{" "}
                  confidential{p.auto && " (pattern match)"}
                </label>
              </div>
            ))}
            <div className="row" style={{ marginTop: 8 }}>
              <button className="primary" disabled={busy} onClick={uploadAll} data-testid="upload">{busy ? "Uploading…" : `Upload ${pending.length} file(s)`}</button>
              <button onClick={() => setPending([])}>Clear</button>
            </div>
          </div>
        )}
      </div>

      <div className="card">
        <h2>Files in this project</h2>
        <div className="row">
          <label>Shoe size (optional, sets the scale):</label>
          <input placeholder='e.g. US M 9, EU 42, MM 285' value={size} onChange={(e) => setSize(e.target.value)} data-testid="size" />
          <span className="muted">You can also set the scale later with the two-point tool.</span>
        </div>
        {files.length === 0 && <p className="muted">No files uploaded yet.</p>}
        <div className="files">
          {files.map((f) => (
            <div className="file" key={f.id}>
              <img src={apiUrl(`/api/projects/${ctx.pid}/files/${f.id}/pages/0`)} alt={f.name} />
              <div style={{ marginTop: 6 }}>
                <b>{f.name}</b> {ctx.project?.active_file === f.id && <span className="badge confirmed">active</span>}
              </div>
              <div className="muted">{f.kind.toUpperCase()} · {f.pages} page(s) · {f.page_classes.join(", ")}</div>
              <div className="row" style={{ marginTop: 6 }}>
                <label title={f.confidential_auto ? "matches a confidential pattern: cannot be un-flagged" : ""}>
                  <input type="checkbox" checked={f.confidential} disabled={f.confidential_auto}
                    onChange={async (e) => { await api.setConfidential(ctx.pid, f.id, e.target.checked); ctx.refresh(); }} />{" "}
                  confidential
                </label>
                {f.confidential && <span className="badge conf">never sent to AI</span>}
                <span className="grow" />
                <button className="primary" onClick={() => extract(f)} data-testid={`extract-${f.name}`}>Extract</button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
