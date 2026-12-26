import * as THREE from "three";
import type { FEAResult } from "../types";
import type { CadScene } from "./scene";
import { fmtNum } from "../utils/dom";

/**
 * Google Turbo perceptually uniform scientific colormap [0..1] -> RGB [0..1].
 */
function turboColor(tRaw: number): [number, number, number] {
  const t = Math.max(0, Math.min(1, tRaw));
  const r =
    0.13572138 +
    t * (4.6153926 + t * (-42.66032258 + t * (132.13108234 + t * (-152.94239396 + t * 59.28637943))));
  const g =
    0.09140261 +
    t * (2.19418839 + t * (4.84296658 + t * (-14.18503333 + t * (4.27729857 + t * 2.82956604))));
  const b =
    0.1066733 +
    t * (12.64194608 + t * (-60.58204836 + t * (110.36276771 + t * (-89.90310912 + t * 27.34824973))));
  return [
    Math.max(0, Math.min(1, r)),
    Math.max(0, Math.min(1, g)),
    Math.max(0, Math.min(1, b)),
  ];
}

export class FeaViewer {
  private cadScene: CadScene;
  private legendHost: HTMLElement;
  private group = new THREE.Group();
  private mesh: THREE.Mesh<THREE.BufferGeometry, THREE.MeshStandardMaterial> | null = null;
  private marker: THREE.Mesh<THREE.SphereGeometry, THREE.MeshBasicMaterial> | null = null;
  private currentFea: FEAResult | null = null;
  private visible = false;
  private deformScale = 5;
  private pulsePhase = 0;
  private onVisibilityChange?: (visible: boolean) => void;

  constructor(cadScene: CadScene, legendHost: HTMLElement) {
    this.cadScene = cadScene;
    this.legendHost = legendHost;
    this.cadScene.overlayGroup.add(this.group);
    this.cadScene.onFrame((dt) => this.update(dt));
  }

  setOnVisibilityChange(cb: (visible: boolean) => void): void {
    this.onVisibilityChange = cb;
  }

  getDeformScale(): number {
    return this.deformScale;
  }

  isVisible(): boolean {
    return this.visible;
  }

  loadResult(fea: FEAResult | null, autoShow = true): void {
    this.clearMesh();
    this.currentFea = fea;
    if (!fea || !fea.mesh?.positions?.length || !fea.mesh?.indices?.length) {
      this.setVisible(false);
      return;
    }

    const { positions, normals, indices, vonMisesMPa } = fea.mesh;
    let peak = Math.max(fea.peakVonMisesMPa || 0, 1e-6);
    for (let i = 0; i < vonMisesMPa.length; i++) {
      if (vonMisesMPa[i] > peak) peak = vonMisesMPa[i];
    }

    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
    if (normals?.length === positions.length) {
      geo.setAttribute("normal", new THREE.Float32BufferAttribute(normals, 3));
    } else {
      geo.computeVertexNormals();
    }
    geo.setIndex(indices);

    const colors = new Float32Array((positions.length / 3) * 3);
    for (let i = 0; i < positions.length / 3; i++) {
      const vm = vonMisesMPa[i] ?? 0;
      const [r, g, b] = turboColor(vm / peak);
      colors[i * 3] = r;
      colors[i * 3 + 1] = g;
      colors[i * 3 + 2] = b;
    }
    geo.setAttribute("color", new THREE.BufferAttribute(colors, 3));

    const mat = new THREE.MeshStandardMaterial({
      vertexColors: true,
      roughness: 0.42,
      metalness: 0.08,
      side: THREE.DoubleSide,
    });

    this.mesh = new THREE.Mesh(geo, mat);
    this.mesh.castShadow = true;
    this.mesh.receiveShadow = true;
    this.group.add(this.mesh);

    // Pulsing peak stress marker sphere
    const bbox = new THREE.Box3().setFromBufferAttribute(
      geo.getAttribute("position") as THREE.BufferAttribute,
    );
    const size = new THREE.Vector3();
    bbox.getSize(size);
    const r = Math.max(1.5, Math.min(5, size.length() * 0.028));
    this.marker = new THREE.Mesh(
      new THREE.SphereGeometry(r, 18, 18),
      new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.95 }),
    );
    this.group.add(this.marker);

    this.applyDeformation();
    this.setVisible(autoShow);
  }

  setDeformScale(scale: number): void {
    this.deformScale = Math.max(0, Math.min(20, scale));
    this.applyDeformation();
    this.renderLegend();
  }

  setVisible(visible: boolean): void {
    const next = visible && Boolean(this.currentFea && this.mesh);
    const changed = next !== this.visible;
    this.visible = next;
    this.group.visible = this.visible;
    this.cadScene.setAssemblyVisible(!this.visible);
    this.renderLegend();
    if (changed) this.onVisibilityChange?.(this.visible);
  }

  private applyDeformation(): void {
    if (!this.mesh || !this.currentFea) return;
    const base = this.currentFea.mesh.positions;
    const disp = this.currentFea.mesh.displacements ?? [];
    const attr = this.mesh.geometry.getAttribute("position") as THREE.BufferAttribute;
    const arr = attr.array as Float32Array;
    const hasDisp = disp.length === base.length;
    const s = this.deformScale;

    for (let i = 0; i < base.length; i++) {
      arr[i] = base[i] + (hasDisp ? disp[i] * s : 0);
    }
    attr.needsUpdate = true;
    this.mesh.geometry.computeVertexNormals();
    this.mesh.geometry.computeBoundingSphere();

    // Move peak marker to nearest deformed vertex
    if (this.marker) {
      const p = this.currentFea.peakLocation ?? [0, 0, 0];
      let bestIdx = 0;
      let bestD2 = Infinity;
      for (let i = 0; i + 2 < base.length; i += 3) {
        const dx = base[i] - p[0];
        const dy = base[i + 1] - p[1];
        const dz = base[i + 2] - p[2];
        const d2 = dx * dx + dy * dy + dz * dz;
        if (d2 < bestD2) {
          bestD2 = d2;
          bestIdx = i;
        }
      }
      this.marker.position.set(
        base[bestIdx] + (hasDisp ? disp[bestIdx] * s : 0),
        base[bestIdx + 1] + (hasDisp ? disp[bestIdx + 1] * s : 0),
        base[bestIdx + 2] + (hasDisp ? disp[bestIdx + 2] * s : 0),
      );
    }
  }

  private update(dt: number): void {
    if (!this.visible || !this.marker) return;
    this.pulsePhase += dt * 4.2;
    const s = 1 + Math.sin(this.pulsePhase) * 0.28;
    this.marker.scale.setScalar(s);
  }

  private renderLegend(): void {
    if (!this.visible || !this.currentFea) {
      this.legendHost.innerHTML = "";
      this.legendHost.style.display = "none";
      return;
    }
    const fea = this.currentFea;
    const peak = Math.max(fea.peakVonMisesMPa, 1e-3);
    const yieldPct = Math.max(0, Math.min(100, (fea.effectiveYieldMPa / peak) * 100));
    const showYieldTick = fea.effectiveYieldMPa > 0 && fea.effectiveYieldMPa <= peak;

    this.legendHost.style.display = "block";
    this.legendHost.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:4px;">
        <span style="font-weight:700;font-size:10.5px;">Von Mises (MPa)</span>
        <button class="icon-btn" id="fea-close-legend" style="height:20px;min-width:20px;padding:0;" title="Hide heatmap">✕</button>
      </div>
      <div class="fea-ramp-row">
        <div class="fea-ramp-bar">
          ${showYieldTick ? `<div class="fea-yield-tick" style="bottom:${yieldPct}%" title="Yield ${fmtNum(fea.effectiveYieldMPa, 1)} MPa"></div>` : ""}
        </div>
        <div class="fea-ramp-labels">
          <span>${fmtNum(peak, 1)}</span>
          <span>${fmtNum(peak * 0.5, 1)}</span>
          <span>0.0</span>
        </div>
      </div>
      ${showYieldTick ? `<div style="font-size:10px;color:var(--muted-foreground);" class="mono">Yield: ${fmtNum(fea.effectiveYieldMPa, 1)} MPa</div>` : ""}
      <div style="margin-top:6px;">
        <div style="display:flex;justify-content:space-between;font-size:10px;color:var(--muted-foreground);">
          <span>Deform</span>
          <span class="mono">${this.deformScale}×</span>
        </div>
        <input id="fea-deform-slider" type="range" min="0" max="20" step="1" value="${this.deformScale}" />
      </div>
    `;

    this.legendHost.querySelector("#fea-close-legend")?.addEventListener("click", () => {
      this.setVisible(false);
    });
    const slider = this.legendHost.querySelector("#fea-deform-slider") as HTMLInputElement | null;
    slider?.addEventListener("input", () => {
      this.setDeformScale(Number(slider.value));
    });
  }

  private clearMesh(): void {
    if (this.mesh) {
      this.group.remove(this.mesh);
      this.mesh.geometry.dispose();
      this.mesh.material.dispose();
      this.mesh = null;
    }
    if (this.marker) {
      this.group.remove(this.marker);
      this.marker.geometry.dispose();
      this.marker.material.dispose();
      this.marker = null;
    }
  }

  dispose(): void {
    this.clearMesh();
    this.cadScene.overlayGroup.remove(this.group);
  }
}
