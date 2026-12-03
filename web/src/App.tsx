import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, followJob, getAccessCode, setAccessCode, type Job, type Json } from "./api";
import Upload from "./components/Upload";
import Review from "./components/Review";
import Preview3D from "./components/Preview3D";
import ExportPanel from "./components/ExportPanel";
import Projects from "./components/Projects";

type Tab = "projects" | "upload" | "review" | "preview" | "export";

export interface SpecState { spec: Json; version: number; required_missing: string[] }

export interface Ctx {
  pid: string;
  project: Json;
  config: Json;
  specState: SpecState | null;
  dirty: boolean;
  editSpec: (fn: (s: Json) => void, label?: string) => void;
  replaceSpec: (s: SpecState) => void;
  save: () => Promise<SpecState | null>;
  runJob: (p: Promise<Job>, then?: (j: Job) => void | Promise<void>) => Promise<Job | null>;
  refresh: () => Promise<void>;
  notify: (msg: string, err?: boolean) => void;
  highlight: Json;
  setHighlight: (h: Json) => void;
  goto: (t: Tab) => void;
  buildNonce: number;
}

export default function App() {
  const [theme, setTheme] = useState<string>(() => localStorage.getItem("s2c-theme") || "auto");
  const [config, setConfig] = useState<Json>(null);
  const [tab, setTab] = useState<Tab>("projects");
  const [pid, setPid] = useState<string>(() => localStorage.getItem("s2c-project") || "");
  const [project, setProject] = useState<Json>(null);
  const [specState, setSpecState] = useState<SpecState | null>(null);
  const [dirty, setDirty] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const [toast, setToast] = useState<{ msg: string; err: boolean } | null>(null);
  const [highlight, setHighlight] = useState<Json>(null);
  const [buildNonce, setBuildNonce] = useState(0);
  const undo = useRef<Json[]>([]);
  const redo = useRef<Json[]>([]);

  useEffect(() => {
    if (theme === "auto") document.documentElement.removeAttribute("data-theme");
    else document.documentElement.setAttribute("data-theme", theme);
    try { localStorage.setItem("s2c-theme", theme); } catch { /* ignore */ }
  }, [theme]);

  useEffect(() => { api.config().then(setConfig).catch(() => setConfig({})); }, []);
  const [unlocked, setUnlocked] = useState(false);
  useEffect(() => {
    if (!config?.access_code_required) return;
    if (getAccessCode()) api.projects().then(() => setUnlocked(true)).catch(() => setUnlocked(false));
  }, [config]);

  const notify = useCallback((msg: string, err = false) => {
    setToast({ msg, err });
    window.setTimeout(() => setToast(null), err ? 7000 : 3500);
  }, []);

  const loadSpec = useCallback(async (id: string) => {
    try {
      const s = await api.spec(id);
      setSpecState(s);
      setDirty(false);
      undo.current = [];
      redo.current = [];
    } catch {
      setSpecState(null);
    }
  }, []);

  const refresh = useCallback(async () => {
    if (!pid) return;
    try {
      const p = await api.project(pid);
      setProject(p);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        setPid("");
        setProject(null);
        setTab("projects");
      }
    }
  }, [pid]);

  useEffect(() => {
    try { localStorage.setItem("s2c-project", pid); } catch { /* ignore */ }
    setSpecState(null);
    setProject(null);
    if (pid) {
      refresh();
      loadSpec(pid);
    }
  }, [pid, refresh, loadSpec]);

  const editSpec = useCallback((fn: (s: Json) => void) => {
    setSpecState((cur) => {
      if (!cur) return cur;
      undo.current.push(cur.spec);
      if (undo.current.length > 100) undo.current.shift();
      redo.current = [];
      const next = structuredClone(cur.spec);
      fn(next);
      return { ...cur, spec: next };
    });
    setDirty(true);
  }, []);

  const replaceSpec = useCallback((s: SpecState) => { setSpecState(s); setDirty(false); }, []);

  const save = useCallback(async (): Promise<SpecState | null> => {
    if (!specState || !dirty) return specState;
    try {
      const s = await api.putSpec(pid, specState.spec, specState.version);
      setSpecState(s);
      setDirty(false);
      return s;
    } catch (e) {
      notify(`Save failed: ${(e as Error).message}`, true);
      throw e;
    }
  }, [pid, specState, dirty, notify]);

  const runJob = useCallback(async (p: Promise<Job>, then?: (j: Job) => void | Promise<void>) => {
    try {
      const j0 = await p;
      setJob(j0);
      const j = await followJob(j0, setJob);
      if (then) await then(j);
      window.setTimeout(() => setJob(null), 1500);
      return j;
    } catch (e) {
      setJob(null);
      notify((e as Error).message, true);
      return null;
    }
  }, [notify]);

  // undo / redo for spec edits (overlay editor and table)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA")) return;
      const z = e.key.toLowerCase() === "z", y = e.key.toLowerCase() === "y";
      if ((e.ctrlKey || e.metaKey) && (z || y)) {
        e.preventDefault();
        const isRedo = y || e.shiftKey;
        setSpecState((cur) => {
          if (!cur) return cur;
          const from = isRedo ? redo.current : undo.current;
          const to = isRedo ? undo.current : redo.current;
          const prev = from.pop();
          if (prev === undefined) return cur;
          to.push(cur.spec);
          return { ...cur, spec: prev };
        });
        setDirty(true);
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        save().catch(() => undefined);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [save]);

  const ctx: Ctx = {
    pid, project, config, specState, dirty, editSpec, replaceSpec, save, runJob, refresh, notify,
    highlight, setHighlight, goto: setTab, buildNonce,
  };
  (ctx as Json).onBuilt = () => setBuildNonce((n) => n + 1);
  (ctx as Json).reloadSpec = () => loadSpec(pid);
  (ctx as Json).openProject = (id: string) => { setPid(id); setTab(id ? "upload" : "projects"); };

  const steps: [Tab, string, boolean][] = [
    ["projects", "Projects", true],
    ["upload", "1 Upload", !!pid],
    ["review", "2 Review & correct", !!specState],
    ["preview", "3 3D preview", !!project?.has_export],
    ["export", "4 Export", !!specState],
  ];

  if (config?.access_code_required && !unlocked) {
    return <AccessGate onOk={() => setUnlocked(true)} />;
  }

  return (
    <div className="app">
      <header className="top">
        <span className="brand">sole2cad</span>
        <span className="muted">{project ? project.name : "outsole sketch → CAD"}</span>
        {dirty && <span className="badge estimated" title="Ctrl+S to save">unsaved edits</span>}
        <span className="spacer" />
        {job && (
          <div style={{ width: 260 }} data-testid="job">
            <div className="muted" style={{ fontSize: 12 }}>{job.message} · {job.elapsed_s}s</div>
            <div className="progress"><div style={{ width: `${Math.round(job.progress * 100)}%` }} /></div>
          </div>
        )}
        <select value={theme} onChange={(e) => setTheme(e.target.value)} title="theme">
          <option value="auto">theme: auto</option>
          <option value="light">light</option>
          <option value="dark">dark</option>
        </select>
      </header>
      <nav className="steps">
        {steps.map(([t, label, enabled]) => (
          <button key={t} className={tab === t ? "on" : ""} disabled={!enabled} onClick={() => setTab(t)} data-testid={`tab-${t}`}>
            {label}
          </button>
        ))}
      </nav>
      <main>
        {tab === "projects" && <Projects ctx={ctx} />}
        {tab === "upload" && pid && <Upload ctx={ctx} />}
        {tab === "review" && specState && <Review ctx={ctx} />}
        {tab === "preview" && <Preview3D ctx={ctx} />}
        {tab === "export" && specState && <ExportPanel ctx={ctx} />}
      </main>
      {toast && <div className={`toast ${toast.err ? "err" : ""}`} role="status">{toast.msg}</div>}
    </div>
  );
}

function AccessGate({ onOk }: { onOk: () => void }) {
  const [code, setCode] = useState("");
  const [err, setErr] = useState("");
  const tryCode = async () => {
    setAccessCode(code.trim());
    try { await api.projects(); onOk(); } catch { setErr("That access code is not right."); }
  };
  return (
    <div className="app">
      <header className="top"><span className="brand">sole2cad</span><span className="muted">outsole sketch → CAD</span></header>
      <main><div className="page"><div className="card" style={{ maxWidth: 420 }}>
        <h2>Access code</h2>
        <p className="muted">Enter the access code you were given to use sole2cad.</p>
        <div className="row">
          <input type="password" value={code} autoFocus data-testid="access-code"
            onChange={(e) => setCode(e.target.value)} onKeyDown={(e) => e.key === "Enter" && tryCode()} />
          <button className="primary" onClick={tryCode} data-testid="access-go">Continue</button>
        </div>
        {err && <div className="banner bad" style={{ marginTop: 8 }}>{err}</div>}
      </div></div></main>
    </div>
  );
}
