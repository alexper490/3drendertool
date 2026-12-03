// Thin client for the sole2cad FastAPI backend.
// Local: same origin (/api). Hosted: VITE_API_BASE points at the backend (e.g. on Render) and
// every request carries this tab's session id (+ the access code if the server needs one).

export type Json = any; // the spec is large and validated server-side by its pydantic schema

export interface Job {
  id: string;
  kind: string;
  status: "queued" | "running" | "done" | "error";
  progress: number;
  message: string;
  error?: string | null;
  detail?: string | null;
  result: Json;
  elapsed_s: number;
}

export class ApiError extends Error {
  status: number;
  detail: Json;
  constructor(status: number, detail: Json) {
    super(typeof detail === "string" ? detail : detail?.message || JSON.stringify(detail));
    this.status = status;
    this.detail = detail;
  }
}

const API_BASE: string = ((import.meta as Json).env?.VITE_API_BASE || "").replace(/\/$/, "");

function store(): Storage | null {
  try { return window.sessionStorage; } catch { return null; }
}

/** One session per browser tab: nothing is shared between tabs or visitors. */
export const SESSION_ID: string = (() => {
  const s = store();
  let id = s?.getItem("sole2cad.sid") || "";
  if (!/^[A-Za-z0-9-]{16,64}$/.test(id)) {
    id = (crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`).replace(/[^A-Za-z0-9-]/g, "");
    s?.setItem("sole2cad.sid", id);
  }
  return id;
})();

export function getAccessCode(): string { return store()?.getItem("sole2cad.code") || ""; }
export function setAccessCode(code: string) { store()?.setItem("sole2cad.code", code); }

/** Absolute URL for links / <img> / downloads: adds the session id and access code. */
export function apiUrl(path: string): string {
  const u = new URL(API_BASE + path, window.location.href);
  u.searchParams.set("sid", SESSION_ID);
  const code = getAccessCode();
  if (code) u.searchParams.set("code", code);
  return u.toString();
}

async function req(method: string, path: string, body?: Json, headers: Record<string, string> = {}): Promise<Json> {
  const url = API_BASE + path;
  const init: RequestInit = { method, headers: { "X-Session": SESSION_ID, ...headers } };
  const code = getAccessCode();
  if (code) (init.headers as Record<string, string>)["X-Access-Code"] = code;
  if (body instanceof FormData) init.body = body;
  else if (body !== undefined) {
    init.body = JSON.stringify(body);
    (init.headers as Record<string, string>)["Content-Type"] = "application/json";
  }
  const r = await fetch(url, init);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new ApiError(r.status, (data as Json)?.detail ?? data);
  return data;
}

export const api = {
  config: () => req("GET", "/api/config"),
  projects: () => req("GET", "/api/projects"),
  createProject: (name: string) => {
    const f = new FormData();
    f.append("name", name);
    return req("POST", "/api/projects", f);
  },
  project: (pid: string) => req("GET", `/api/projects/${pid}`),
  deleteProject: (pid: string) => req("DELETE", `/api/projects/${pid}`),
  upload: (pid: string, files: File[], confidential: string[]) => {
    const f = new FormData();
    files.forEach((x) => f.append("files", x));
    f.append("confidential", confidential.join(","));
    return req("POST", `/api/projects/${pid}/files`, f);
  },
  setConfidential: (pid: string, fid: string, confidential: boolean) =>
    req("PATCH", `/api/projects/${pid}/files/${fid}`, { confidential }),
  extract: (pid: string, file_id: string, size?: string, view_overrides?: Record<string, string>) =>
    req("POST", `/api/projects/${pid}/extract`, { file_id, size: size || null, view_overrides: view_overrides || null }),
  spec: (pid: string) => req("GET", `/api/projects/${pid}/spec`),
  putSpec: (pid: string, spec: Json, version: number) =>
    req("PUT", `/api/projects/${pid}/spec`, { spec }, { "If-Match": `"${version}"` }),
  setValue: (pid: string, path: string, value: number | null, version: number) =>
    req("POST", `/api/projects/${pid}/spec/value`, { path, value }, { "If-Match": `"${version}"` }),
  scale: (pid: string, body: Json) => req("POST", `/api/projects/${pid}/scale`, body),
  estimate: (pid: string) => req("POST", `/api/projects/${pid}/estimate`),
  openRhino: (pid: string) => req("POST", `/api/projects/${pid}/open-rhino`),
  build: (pid: string, overrides?: Json) => req("POST", `/api/projects/${pid}/build`, { overrides: overrides || null }),
  exports: (pid: string) => req("GET", `/api/projects/${pid}/exports`),
  verifyRhino: (pid: string) => req("POST", `/api/projects/${pid}/verify-rhino`),
  settings: (pid: string, ai_enabled: boolean) => req("PUT", `/api/projects/${pid}/settings`, { ai_enabled }),
  ai: (pid: string) => req("GET", `/api/projects/${pid}/ai`),
  aiPlan: (pid: string, file_id: string) => req("POST", `/api/projects/${pid}/ai/plan`, { file_id }),
  aiConsent: (pid: string, file_id: string) => req("POST", `/api/projects/${pid}/ai/consent`, { file_id }),
  aiRead: (pid: string, file_id: string) => req("POST", `/api/projects/${pid}/ai/read`, { file_id }),
  job: (jid: string) => req("GET", `/api/jobs/${jid}`),
};

/** Follow a job with SSE (falls back to polling) until done/error. */
export function followJob(job: Job, onUpdate: (j: Job) => void): Promise<Job> {
  return new Promise((resolve, reject) => {
    let done = false;
    const finish = (j: Job) => {
      if (done) return;
      done = true;
      onUpdate(j);
      j.status === "done" ? resolve(j) : reject(new ApiError(500, j.error || "job failed"));
    };
    const poll = async () => {
      while (!done) {
        try {
          const j: Job = await api.job(job.id);
          if (j.status === "done" || j.status === "error") return finish(j);
          onUpdate(j);
        } catch (e) {
          if (!done) {
            done = true;
            reject(e);
          }
          return;
        }
        await new Promise((r) => setTimeout(r, 700));
      }
    };
    if (typeof EventSource === "undefined") return void poll();
    const es = new EventSource(apiUrl(`/api/jobs/${job.id}/events`));
    es.onmessage = (ev) => {
      const j: Job = JSON.parse(ev.data);
      if (j.status === "done" || j.status === "error") {
        es.close();
        finish(j);
      } else onUpdate(j);
    };
    es.onerror = () => {
      es.close();
      void poll();
    };
  });
}
