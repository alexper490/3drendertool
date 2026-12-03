import { useEffect, useState } from "react";
import { api, type Json } from "../api";
import type { Ctx } from "../App";

export default function Projects({ ctx }: { ctx: Ctx }) {
  const [list, setList] = useState<Json[]>([]);
  const [name, setName] = useState("");
  const open = (ctx as Json).openProject as (id: string) => void;
  const load = () => api.projects().then(setList).catch(() => setList([]));
  useEffect(() => { load(); }, []);

  return (
    <div className="page">
      <div className="card">
        <h2>New project</h2>
        <div className="row">
          <input placeholder="project name, e.g. Trail Runner" value={name} onChange={(e) => setName(e.target.value)} data-testid="project-name" />
          <button className="primary" data-testid="create-project" onClick={async () => {
            const p = await api.createProject(name || "untitled");
            open(p.id);
          }}>Create</button>
        </div>
        {ctx.config?.ephemeral
          ? <div className="banner warn" data-testid="ephemeral-note">Nothing is saved. Drop your tech packs in for each project; uploads and results are deleted {ctx.config?.hosted ? <>after {ctx.config.session_ttl_min} minutes of inactivity and are only visible in this browser tab</> : <>when the server stops</>}, so <b>download your zip</b> before closing.</div>
          : <p className="muted">Everything stays on this computer. Projects are kept in the server's projects folder, which is never committed to git.</p>}
      </div>
      <div className="card">
        <h2>Projects</h2>
        {list.length === 0 && <p className="muted">No projects yet.</p>}
        <table className="spec">
          <tbody>
            {list.map((p) => (
              <tr key={p.id}>
                <td><b>{p.name}</b> <span className="muted">{p.id}</span></td>
                <td>{p.files.length} file(s){p.files.some((f: Json) => f.confidential) && <> <span className="badge conf">confidential</span></>}</td>
                <td className="muted">{new Date(p.created * 1000).toLocaleString()}</td>
                <td style={{ textAlign: "right" }}>
                  <button onClick={() => open(p.id)}>Open</button>{" "}
                  <button className="danger" onClick={async () => {
                    if (!confirm(`Delete project "${p.name}" and all its files and exports from disk? This cannot be undone.`)) return;
                    await api.deleteProject(p.id);
                    if (ctx.pid === p.id) open("");
                    load();
                  }}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
