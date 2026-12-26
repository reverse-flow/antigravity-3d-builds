import type { ActiveProjectState, MeshData, PartData } from "../types";

export function esc(value: unknown): string {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function debounce<T extends (...args: never[]) => void>(fn: T, delayMs: number): T {
  let timer: number | undefined;
  return ((...args: Parameters<T>) => {
    if (timer !== undefined) window.clearTimeout(timer);
    timer = window.setTimeout(() => fn(...args), delayMs);
  }) as T;
}

export function fmtNum(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toFixed(digits);
}

export function fmtMinutes(minutes: number): string {
  if (!Number.isFinite(minutes) || minutes <= 0) return "—";
  const h = Math.floor(minutes / 60);
  const m = Math.round(minutes % 60);
  return h > 0 ? `${h}h ${m}m` : `${m}m`;
}

export function slugify(name: string): string {
  return (
    name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "") || "model"
  );
}

export function uint8ToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

export function base64ToUint8(base64: string): Uint8Array {
  const clean = base64.replace(/^data:[^;]+;base64,/, "");
  const bin = atob(clean);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    out[i] = bin.charCodeAt(i);
  }
  return out;
}

export function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1500);
}

export function showToast(message: string, kind: "info" | "ok" | "error" = "info"): void {
  let host = document.getElementById("toast-container");
  if (!host) {
    host = document.createElement("div");
    host.id = "toast-container";
    host.className = "toast-container";
    document.body.appendChild(host);
  }
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  host.appendChild(el);
  window.setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.2s";
    window.setTimeout(() => el.remove(), 220);
  }, 3200);
}

/**
 * Build a binary STL Uint8Array directly from project part meshes (used in standalone mode).
 */
export function buildBinaryStl(parts: PartData[]): Uint8Array {
  const visible = parts.filter((p) => p.visible !== false && p.mesh?.indices?.length >= 3);
  let triCount = 0;
  for (const p of visible) triCount += Math.floor(p.mesh.indices.length / 3);

  const buffer = new ArrayBuffer(84 + triCount * 50);
  const view = new DataView(buffer);
  const header = "Antigravity 3D Builds Studio STL";
  for (let i = 0; i < header.length && i < 80; i++) {
    view.setUint8(i, header.charCodeAt(i));
  }
  view.setUint32(80, triCount, true);

  let offset = 84;
  for (const p of visible) {
    const pos = p.mesh.positions;
    const idx = p.mesh.indices;
    for (let i = 0; i + 2 < idx.length; i += 3) {
      const a = idx[i] * 3;
      const b = idx[i + 1] * 3;
      const c = idx[i + 2] * 3;
      const ax = pos[a] ?? 0, ay = pos[a + 1] ?? 0, az = pos[a + 2] ?? 0;
      const bx = pos[b] ?? 0, by = pos[b + 1] ?? 0, bz = pos[b + 2] ?? 0;
      const cx = pos[c] ?? 0, cy = pos[c + 1] ?? 0, cz = pos[c + 2] ?? 0;

      const ux = bx - ax, uy = by - ay, uz = bz - az;
      const vx = cx - ax, vy = cy - ay, vz = cz - az;
      let nx = uy * vz - uz * vy;
      let ny = uz * vx - ux * vz;
      let nz = ux * vy - uy * vx;
      const len = Math.hypot(nx, ny, nz) || 1;
      nx /= len;
      ny /= len;
      nz /= len;

      view.setFloat32(offset, nx, true);
      view.setFloat32(offset + 4, ny, true);
      view.setFloat32(offset + 8, nz, true);
      view.setFloat32(offset + 12, ax, true);
      view.setFloat32(offset + 16, ay, true);
      view.setFloat32(offset + 20, az, true);
      view.setFloat32(offset + 24, bx, true);
      view.setFloat32(offset + 28, by, true);
      view.setFloat32(offset + 32, bz, true);
      view.setFloat32(offset + 36, cx, true);
      view.setFloat32(offset + 40, cy, true);
      view.setFloat32(offset + 44, cz, true);
      view.setUint16(offset + 48, 0, true);
      offset += 50;
    }
  }
  return new Uint8Array(buffer);
}

/**
 * Build a Wavefront OBJ string directly from project part meshes (used in standalone mode).
 */
export function buildObjText(parts: PartData[]): string {
  const lines: string[] = ["# Antigravity 3D Builds Studio OBJ"];
  let vOffset = 1;
  for (const p of parts) {
    if (p.visible === false || !p.mesh?.positions?.length) continue;
    lines.push(`o ${p.name.replace(/\s+/g, "_")}`);
    const pos = p.mesh.positions;
    const norm = p.mesh.normals;
    const idx = p.mesh.indices;
    const hasNorm = norm && norm.length === pos.length;
    for (let i = 0; i + 2 < pos.length; i += 3) {
      lines.push(`v ${pos[i].toFixed(4)} ${pos[i + 1].toFixed(4)} ${pos[i + 2].toFixed(4)}`);
    }
    if (hasNorm) {
      for (let i = 0; i + 2 < norm.length; i += 3) {
        lines.push(`vn ${norm[i].toFixed(4)} ${norm[i + 1].toFixed(4)} ${norm[i + 2].toFixed(4)}`);
      }
    }
    for (let i = 0; i + 2 < idx.length; i += 3) {
      const a = idx[i] + vOffset;
      const b = idx[i + 1] + vOffset;
      const c = idx[i + 2] + vOffset;
      lines.push(hasNorm ? `f ${a}//${a} ${b}//${b} ${c}//${c}` : `f ${a} ${b} ${c}`);
    }
    vOffset += Math.floor(pos.length / 3);
  }
  return lines.join("\n") + "\n";
}

export function computeMeshStats(mesh: MeshData): {
  bbox: { min: [number, number, number]; max: [number, number, number]; size: [number, number, number] };
  volumeMm3: number;
  com: [number, number, number];
} {
  const pos = mesh.positions;
  const idx = mesh.indices;
  if (!pos.length) {
    return {
      bbox: { min: [0, 0, 0], max: [0, 0, 0], size: [0, 0, 0] },
      volumeMm3: 0,
      com: [0, 0, 0],
    };
  }
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  for (let i = 0; i + 2 < pos.length; i += 3) {
    const x = pos[i], y = pos[i + 1], z = pos[i + 2];
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (z < minZ) minZ = z;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
    if (z > maxZ) maxZ = z;
  }
  let vol = 0;
  for (let i = 0; i + 2 < idx.length; i += 3) {
    const a = idx[i] * 3, b = idx[i + 1] * 3, c = idx[i + 2] * 3;
    const ax = pos[a], ay = pos[a + 1], az = pos[a + 2];
    const bx = pos[b], by = pos[b + 1], bz = pos[b + 2];
    const cx = pos[c], cy = pos[c + 1], cz = pos[c + 2];
    vol +=
      (ax * (by * cz - bz * cy) +
        ay * (bz * cx - bx * cz) +
        az * (bx * cy - by * cx)) /
      6;
  }
  return {
    bbox: {
      min: [minX, minY, minZ],
      max: [maxX, maxY, maxZ],
      size: [maxX - minX, maxY - minY, maxZ - minZ],
    },
    volumeMm3: Math.abs(vol),
    com: [(minX + maxX) / 2, (minY + maxY) / 2, (minZ + maxZ) / 2],
  };
}

/**
 * Client-side binary or ASCII STL parser fallback for instant Custom File Viewer rendering.
 */
export function parseStlBytes(bytes: Uint8Array, name: string): ActiveProjectState {
  const positions: number[] = [];
  const normals: number[] = [];
  const indices: number[] = [];

  const isBinary = (() => {
    if (bytes.byteLength < 84) return false;
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const triCount = view.getUint32(80, true);
    return 84 + triCount * 50 === bytes.byteLength;
  })();

  if (isBinary) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const triCount = view.getUint32(80, true);
    let offset = 84;
    for (let i = 0; i < triCount; i++) {
      const nx = view.getFloat32(offset, true);
      const ny = view.getFloat32(offset + 4, true);
      const nz = view.getFloat32(offset + 8, true);
      for (let v = 0; v < 3; v++) {
        const vo = offset + 12 + v * 12;
        positions.push(
          view.getFloat32(vo, true),
          view.getFloat32(vo + 4, true),
          view.getFloat32(vo + 8, true),
        );
        normals.push(nx, ny, nz);
        indices.push(indices.length);
      }
      offset += 50;
    }
  } else {
    const text = new TextDecoder().decode(bytes);
    let nx = 0, ny = 0, nz = 1;
    const lines = text.split(/\r?\n/);
    for (const raw of lines) {
      const line = raw.trim();
      if (line.startsWith("facet normal")) {
        const parts = line.split(/\s+/);
        nx = Number(parts[2]) || 0;
        ny = Number(parts[3]) || 0;
        nz = Number(parts[4]) || 1;
      } else if (line.startsWith("vertex")) {
        const parts = line.split(/\s+/);
        positions.push(Number(parts[1]) || 0, Number(parts[2]) || 0, Number(parts[3]) || 0);
        normals.push(nx, ny, nz);
        indices.push(indices.length);
      }
    }
  }

  return wrapSingleMeshAsProject(name, { positions, normals, indices });
}

/**
 * Client-side Wavefront OBJ parser fallback for instant Custom File Viewer rendering.
 */
export function parseObjBytes(bytes: Uint8Array, name: string): ActiveProjectState {
  const text = new TextDecoder().decode(bytes);
  const verts: number[] = [];
  const norms: number[] = [];
  const positions: number[] = [];
  const normals: number[] = [];
  const indices: number[] = [];

  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const parts = line.split(/\s+/);
    if (parts[0] === "v" && parts.length >= 4) {
      verts.push(Number(parts[1]) || 0, Number(parts[2]) || 0, Number(parts[3]) || 0);
    } else if (parts[0] === "vn" && parts.length >= 4) {
      norms.push(Number(parts[1]) || 0, Number(parts[2]) || 0, Number(parts[3]) || 0);
    } else if (parts[0] === "f" && parts.length >= 4) {
      const faceVerts = parts.slice(1).map((tok) => {
        const [viStr, , niStr] = tok.split("/");
        let vi = parseInt(viStr, 10);
        if (vi < 0) vi = verts.length / 3 + vi;
        else vi -= 1;
        let ni = niStr ? parseInt(niStr, 10) : NaN;
        if (!Number.isNaN(ni)) {
          if (ni < 0) ni = norms.length / 3 + ni;
          else ni -= 1;
        }
        return { vi, ni };
      });
      for (let i = 1; i + 1 < faceVerts.length; i++) {
        const tri = [faceVerts[0], faceVerts[i], faceVerts[i + 1]];
        const v0 = tri[0].vi * 3, v1 = tri[1].vi * 3, v2 = tri[2].vi * 3;
        const ux = (verts[v1] ?? 0) - (verts[v0] ?? 0);
        const uy = (verts[v1 + 1] ?? 0) - (verts[v0 + 1] ?? 0);
        const uz = (verts[v1 + 2] ?? 0) - (verts[v0 + 2] ?? 0);
        const vx = (verts[v2] ?? 0) - (verts[v0] ?? 0);
        const vy = (verts[v2 + 1] ?? 0) - (verts[v0 + 1] ?? 0);
        const vz = (verts[v2 + 2] ?? 0) - (verts[v0 + 2] ?? 0);
        let fnx = uy * vz - uz * vy;
        let fny = uz * vx - ux * vz;
        let fnz = ux * vy - uy * vx;
        const flen = Math.hypot(fnx, fny, fnz) || 1;
        fnx /= flen;
        fny /= flen;
        fnz /= flen;

        for (const fv of tri) {
          const vp = fv.vi * 3;
          positions.push(verts[vp] ?? 0, verts[vp + 1] ?? 0, verts[vp + 2] ?? 0);
          if (!Number.isNaN(fv.ni) && norms.length > fv.ni * 3 + 2) {
            const np = fv.ni * 3;
            normals.push(norms[np], norms[np + 1], norms[np + 2]);
          } else {
            normals.push(fnx, fny, fnz);
          }
          indices.push(indices.length);
        }
      }
    }
  }

  return wrapSingleMeshAsProject(name, { positions, normals, indices });
}

function wrapSingleMeshAsProject(name: string, mesh: MeshData): ActiveProjectState {
  const stats = computeMeshStats(mesh);
  const partId = "imported_part";
  return {
    id: slugify(name),
    name,
    version: 1,
    versions: [],
    params: [],
    sketches: [],
    pins: [],
    parts: [
      {
        id: partId,
        name,
        color: "#6E8FA8",
        material: "PLA",
        visible: true,
        bbox: stats.bbox,
        volumeMm3: stats.volumeMm3,
        massG: (stats.volumeMm3 / 1000) * 1.24,
        com: stats.com,
        mesh,
      },
    ],
    metrics: {
      validSolids: mesh.indices.length >= 3,
      interferenceCount: 0,
      interferences: [],
      minWallMm: null,
      overhangPct: 0,
      warnings: [],
    },
    physics: {
      bodies: [
        {
          partId,
          name,
          massG: Math.max(1, (stats.volumeMm3 / 1000) * 1.24),
          com: stats.com,
          bbox: stats.bbox,
          color: "#6E8FA8",
          fixed: false,
        },
      ],
      joints: [],
      mujocoFrames: [],
      fps: 30,
    },
  };
}
