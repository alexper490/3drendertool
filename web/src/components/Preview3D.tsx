import { Suspense, useEffect, useMemo, useState } from "react";
import { Canvas, useThree } from "@react-three/fiber";
import { Bounds, OrbitControls, useGLTF } from "@react-three/drei";
import * as THREE from "three";
import { api, type Json, apiUrl } from "../api";
import type { Ctx } from "../App";

function Model({ url, showLugs, colors, clipX, onBounds }: { url: string; showLugs: boolean; colors: boolean; clipX: number | null; onBounds: (b: [number, number]) => void }) {
  const { scene } = useGLTF(url);
  const { gl } = useThree();
  const plane = useMemo(() => new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0), []);
  useEffect(() => {
    gl.localClippingEnabled = true;
    const box = new THREE.Box3().setFromObject(scene);
    onBounds([box.min.x, box.max.x]);
  }, [scene, gl, onBounds]);
  useEffect(() => {
    plane.constant = clipX ?? 1e9;
    scene.traverse((o: THREE.Object3D) => {
      const m = o as THREE.Mesh;
      if (!m.isMesh) return;
      const mat = m.material as THREE.MeshStandardMaterial;
      // glTF defaults to metallic=1, which renders black without an environment map
      mat.metalness = 0;
      mat.roughness = 0.75;
      mat.vertexColors = colors;
      // rubber colours are dark; brighten them so the tread reads on screen
      mat.color = colors ? new THREE.Color(1.8, 1.8, 1.8) : new THREE.Color(0.62, 0.63, 0.67);
      mat.side = THREE.DoubleSide;
      mat.clippingPlanes = clipX === null ? [] : [plane];
      mat.needsUpdate = true;
    });
    const lugs = scene.getObjectByName("lugs");
    if (lugs) lugs.visible = showLugs;
  }, [scene, showLugs, colors, clipX, plane]);
  // the GLB is Z-up (CAD); three.js is Y-up
  return <primitive object={scene} rotation={[-Math.PI / 2, 0, 0]} />;
}

export default function Preview3D({ ctx }: { ctx: Ctx }) {
  const [info, setInfo] = useState<Json>(null);
  const [showLugs, setShowLugs] = useState(true);
  const [colors, setColors] = useState(true);
  const [bounds, setBounds] = useState<[number, number]>([0, 300]);
  const [clip, setClip] = useState<number | null>(null);
  useEffect(() => { api.exports(ctx.pid).then(setInfo).catch(() => setInfo(null)); }, [ctx.pid, ctx.buildNonce]);
  if (!info) return <div className="page"><div className="card">No build yet. Go to <b>Review</b> and press <b>Build</b>.</div></div>;
  const url = apiUrl(`/api/projects/${ctx.pid}/exports/file/outsole.glb?v=${ctx.buildNonce}-${info.validation?.volume_mm3?.toFixed(0)}`);
  const v = info.validation || {};
  const ok = (info.lugs || []).filter((l: Json) => l.status === "ok").length;
  const bad = (info.lugs || []).filter((l: Json) => l.status !== "ok");
  return (
    <div className="preview3d">
      <div className="viewport" data-testid="viewport">
        <Canvas camera={{ position: [-160, -170, 230], fov: 40, near: 1, far: 5000 }} gl={{ localClippingEnabled: true }}>
          <color attach="background" args={[getComputedStyle(document.documentElement).getPropertyValue("--canvas").trim() || "#e9ecef"]} />
          <hemisphereLight args={["#ffffff", "#8899aa", 0.9]} />
          <ambientLight intensity={0.4} />
          <directionalLight position={[200, 300, 200]} intensity={1.6} />
          <directionalLight position={[-200, -150, -100]} intensity={0.6} />
          <Suspense fallback={null}>
            <Bounds fit clip observe margin={1.1}>
              <Model url={url} showLugs={showLugs} colors={colors} clipX={clip} onBounds={setBounds} />
            </Bounds>
          </Suspense>
          <OrbitControls makeDefault />
        </Canvas>
      </div>
      <div className="side" style={{ display: "block", overflow: "auto", padding: 12 }}>
        <h3 style={{ marginTop: 0 }}>Preview</h3>
        <label><input type="checkbox" checked={showLugs} onChange={(e) => setShowLugs(e.target.checked)} /> lugs</label>{" "}
        <label><input type="checkbox" checked={colors} onChange={(e) => setColors(e.target.checked)} /> material colours</label>
        <h4>Section plane (cut along X)</h4>
        <label><input type="checkbox" checked={clip !== null} onChange={(e) => setClip(e.target.checked ? (bounds[0] + bounds[1]) / 2 : null)} /> enabled</label>
        <input type="range" min={bounds[0]} max={bounds[1]} step={0.5} disabled={clip === null} value={clip ?? bounds[1]} style={{ width: "100%" }}
          onChange={(e) => setClip(Number(e.target.value))} />
        <div className="muted">{clip !== null ? `X = ${clip.toFixed(1)} mm` : "drag to cut and check thicknesses"}</div>
        <h4>Solid</h4>
        <div className={`banner ${v.ok ? "ok" : "bad"}`}>{v.ok ? "Valid closed solid" : "Solid failed validation"}</div>
        <div className="kv">
          <span className="muted">volume</span><span>{v.volume_mm3?.toFixed(0)} mm³</span>
          <span className="muted">min wall</span><span>{v.min_wall_mm?.toFixed(2)} mm</span>
          <span className="muted">lugs</span><span>{ok} / {(info.lugs || []).length}</span>
          <span className="muted">method</span><span>{info.method}</span>
          <span className="muted">base / lugs</span><span>{info.params?.base_thickness} / {info.params?.lug_depth} mm</span>
        </div>
        {bad.length > 0 && <details><summary>{bad.length} lug(s) skipped or failed</summary><pre className="small">{bad.map((l: Json) => `${l.id}: ${l.status} ${l.reason}`).join("\n")}</pre></details>}
        <p className="muted">Rebuilds happen when you press Build on the Review page, not on every edit.</p>
        <button className="primary" onClick={() => ctx.goto("export")}>Go to export</button>
      </div>
    </div>
  );
}
