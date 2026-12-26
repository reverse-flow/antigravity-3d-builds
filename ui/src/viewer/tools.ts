import * as THREE from "three";
import type { ActiveTool, PinRecord } from "../types";
import type { CadScene } from "./scene";
import { esc, fmtNum } from "../utils/dom";

export interface ToolsCallbacks {
  onSavePin: (pin: PinRecord) => Promise<void> | void;
  onSendPinToChat: (pin: PinRecord) => Promise<void> | void;
  canSendMessage: () => boolean;
}

export class CadTools {
  private cadScene: CadScene;
  private viewportHost: HTMLElement;
  private callbacks: ToolsCallbacks;

  private activeTool: ActiveTool = "none";

  // Measure state
  private measureUnit: "mm" | "in" = "mm";
  private measurePoints: THREE.Vector3[] = [];
  private measureGroup = new THREE.Group();
  private measurePillEl: HTMLElement;

  // Section plane state
  private sectionAxis: "x" | "y" | "z" = "z";
  private sectionRatio = 0.5;
  private sectionFlip = false;
  private sectionPlane = new THREE.Plane(new THREE.Vector3(0, 0, -1), 0);
  private sectionFrame: THREE.Mesh<THREE.PlaneGeometry, THREE.MeshBasicMaterial> | null = null;

  // Explode state
  private explodeFactor = 0;

  // Pin / lasso state
  private changeSubMode: "pin" | "lasso" = "pin";
  private lassoCanvas: HTMLCanvasElement;
  private lassoCtx: CanvasRenderingContext2D | null;
  private isDrawingLasso = false;
  private lassoScreenPts: Array<[number, number]> = [];
  private popoverEl: HTMLElement | null = null;

  constructor(cadScene: CadScene, viewportHost: HTMLElement, callbacks: ToolsCallbacks) {
    this.cadScene = cadScene;
    this.viewportHost = viewportHost;
    this.callbacks = callbacks;

    this.cadScene.overlayGroup.add(this.measureGroup);

    // Measure HTML pill
    this.measurePillEl = document.createElement("div");
    this.measurePillEl.className = "measure-pill";
    this.measurePillEl.style.display = "none";
    this.viewportHost.appendChild(this.measurePillEl);

    // Transparent lasso/pin overlay canvas
    this.lassoCanvas = document.createElement("canvas");
    this.lassoCanvas.className = "lasso-canvas";
    this.lassoCanvas.style.display = "none";
    this.viewportHost.appendChild(this.lassoCanvas);
    this.lassoCtx = this.lassoCanvas.getContext("2d");

    this.attachEvents();
    this.cadScene.onFrame(() => this.updateMeasurePillPosition());
  }

  private attachEvents(): void {
    const dom = this.cadScene.renderer?.domElement;
    dom?.addEventListener("pointerdown", (e) => {
      if (this.activeTool === "measure" && e.button === 0) {
        this.handleMeasureClick(e.clientX, e.clientY);
      } else if (this.activeTool === "change" && this.changeSubMode === "pin" && e.button === 0) {
        this.handlePinClick(e.clientX, e.clientY);
      }
    });

    this.lassoCanvas.addEventListener("pointerdown", (e) => {
      if (this.activeTool !== "change" || this.changeSubMode !== "lasso") return;
      this.syncLassoSize();
      this.isDrawingLasso = true;
      const rect = this.lassoCanvas.getBoundingClientRect();
      this.lassoScreenPts = [[e.clientX - rect.left, e.clientY - rect.top]];
      this.drawLasso();
      this.lassoCanvas.setPointerCapture(e.pointerId);
    });

    this.lassoCanvas.addEventListener("pointermove", (e) => {
      if (!this.isDrawingLasso) return;
      const rect = this.lassoCanvas.getBoundingClientRect();
      this.lassoScreenPts.push([e.clientX - rect.left, e.clientY - rect.top]);
      this.drawLasso();
    });

    this.lassoCanvas.addEventListener("pointerup", () => {
      if (!this.isDrawingLasso) return;
      this.isDrawingLasso = false;
      if (this.lassoScreenPts.length >= 4) {
        this.finalizeLasso();
      } else {
        this.clearLassoCanvas();
      }
    });
  }

  setActiveTool(tool: ActiveTool): void {
    this.activeTool = tool;
    this.cadScene.setPickEnabled(tool === "none");
    this.closePopover();

    const useLasso = tool === "change" && this.changeSubMode === "lasso";
    this.lassoCanvas.style.display = useLasso ? "block" : "none";
    this.cadScene.setOrbitEnabled(!useLasso);
    if (useLasso) this.syncLassoSize();

    if (tool !== "section") {
      // Keep active cut if user intentionally left it sliced? Clear only when turning off section tool?
      // Better UX: show frame while active; clear clipping only via explicit Reset or turning off.
      if (this.sectionFrame) this.sectionFrame.visible = false;
    } else {
      this.updateSectionPlane();
    }
  }

  getActiveTool(): ActiveTool {
    return this.activeTool;
  }

  // --- MEASURE ---
  getMeasureUnit(): "mm" | "in" {
    return this.measureUnit;
  }

  setMeasureUnit(unit: "mm" | "in"): void {
    this.measureUnit = unit;
    this.updateMeasurePillText();
  }

  clearMeasure(): void {
    this.measurePoints = [];
    this.clearGroup(this.measureGroup);
    this.measurePillEl.style.display = "none";
  }

  private handleMeasureClick(clientX: number, clientY: number): void {
    const hit = this.cadScene.raycastPart(clientX, clientY);
    if (!hit) return;
    if (this.measurePoints.length >= 2) this.clearMeasure();
    const snapped = this.snapNearestVertex(hit.object as THREE.Mesh, hit.point) ?? hit.point;
    this.measurePoints.push(snapped);
    this.rebuildMeasureVisuals();
  }

  private snapNearestVertex(mesh: THREE.Mesh, hitPt: THREE.Vector3): THREE.Vector3 | null {
    const pos = mesh.geometry?.getAttribute("position");
    if (!pos || pos.count === 0) return null;
    const size = new THREE.Vector3();
    this.cadScene.getAssemblyBox().getSize(size);
    const snapDist = Math.max(0.8, size.length() * 0.015);
    let best = Infinity;
    let bestPt: THREE.Vector3 | null = null;
    const v = new THREE.Vector3();
    const step = pos.count > 8000 ? Math.ceil(pos.count / 8000) : 1;
    for (let i = 0; i < pos.count; i += step) {
      v.fromBufferAttribute(pos, i).applyMatrix4(mesh.matrixWorld);
      const d = v.distanceTo(hitPt);
      if (d < best && d <= snapDist) {
        best = d;
        bestPt = v.clone();
      }
    }
    return bestPt;
  }

  private rebuildMeasureVisuals(): void {
    this.clearGroup(this.measureGroup);
    const size = new THREE.Vector3();
    this.cadScene.getAssemblyBox().getSize(size);
    const r = Math.max(0.8, Math.min(3.5, size.length() * 0.014));

    for (const pt of this.measurePoints) {
      const sph = new THREE.Mesh(
        new THREE.SphereGeometry(r, 14, 14),
        new THREE.MeshBasicMaterial({ color: 0x38bdf8, depthTest: false }),
      );
      sph.position.copy(pt);
      sph.renderOrder = 10;
      this.measureGroup.add(sph);
    }

    if (this.measurePoints.length === 2) {
      const [a, b] = this.measurePoints;
      const line = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints([a, b]),
        new THREE.LineBasicMaterial({ color: 0x38bdf8, depthTest: false }),
      );
      line.renderOrder = 9;
      this.measureGroup.add(line);
      this.updateMeasurePillText();
      this.updateMeasurePillPosition();
      this.measurePillEl.style.display = "block";
    }
  }

  private updateMeasurePillText(): void {
    if (this.measurePoints.length !== 2) return;
    const [a, b] = this.measurePoints;
    const scale = this.measureUnit === "in" ? 1 / 25.4 : 1;
    const total = a.distanceTo(b) * scale;
    const dx = (b.x - a.x) * scale;
    const dy = (b.y - a.y) * scale;
    const dz = (b.z - a.z) * scale;
    const d = this.measureUnit === "in" ? 3 : 2;
    this.measurePillEl.innerHTML =
      `<strong>${fmtNum(total, d)} ${this.measureUnit}</strong>` +
      ` <span style="opacity:0.78;">ΔX ${fmtNum(dx, d)} · ΔY ${fmtNum(dy, d)} · ΔZ ${fmtNum(dz, d)}</span>`;
  }

  private updateMeasurePillPosition(): void {
    if (this.measurePoints.length !== 2 || this.measurePillEl.style.display === "none") return;
    const mid = this.measurePoints[0].clone().add(this.measurePoints[1]).multiplyScalar(0.5);
    const p = this.cadScene.projectToScreen(mid);
    if (!p.visible) {
      this.measurePillEl.style.opacity = "0";
      return;
    }
    this.measurePillEl.style.opacity = "1";
    this.measurePillEl.style.left = `${p.x}px`;
    this.measurePillEl.style.top = `${p.y}px`;
  }

  // --- SECTION PLANE ---
  getSectionState(): { axis: "x" | "y" | "z"; ratio: number; flip: boolean } {
    return { axis: this.sectionAxis, ratio: this.sectionRatio, flip: this.sectionFlip };
  }

  setSectionState(axis: "x" | "y" | "z", ratio: number, flip: boolean): void {
    this.sectionAxis = axis;
    this.sectionRatio = Math.max(0, Math.min(1, ratio));
    this.sectionFlip = flip;
    this.updateSectionPlane();
  }

  clearSectionPlane(): void {
    this.cadScene.setClippingPlanes([]);
    if (this.sectionFrame) {
      this.cadScene.overlayGroup.remove(this.sectionFrame);
      this.sectionFrame.geometry.dispose();
      this.sectionFrame.material.dispose();
      this.sectionFrame = null;
    }
  }

  private updateSectionPlane(): void {
    const box = this.cadScene.getAssemblyBox();
    const min = box.min;
    const max = box.max;
    const size = new THREE.Vector3();
    const center = new THREE.Vector3();
    box.getSize(size);
    box.getCenter(center);

    const sign = this.sectionFlip ? 1 : -1;
    const normal = new THREE.Vector3(
      this.sectionAxis === "x" ? sign : 0,
      this.sectionAxis === "y" ? sign : 0,
      this.sectionAxis === "z" ? sign : 0,
    );

    const val =
      this.sectionAxis === "x"
        ? THREE.MathUtils.lerp(min.x, max.x, this.sectionRatio)
        : this.sectionAxis === "y"
          ? THREE.MathUtils.lerp(min.y, max.y, this.sectionRatio)
          : THREE.MathUtils.lerp(min.z, max.z, this.sectionRatio);

    this.sectionPlane.set(normal, -sign * val);
    this.cadScene.setClippingPlanes([this.sectionPlane]);

    // Visual translucent slice frame
    const pad = Math.max(size.length() * 0.12, 8);
    const fw =
      this.sectionAxis === "x" ? Math.max(size.y, 10) + pad : Math.max(size.x, 10) + pad;
    const fh =
      this.sectionAxis === "z" ? Math.max(size.y, 10) + pad : Math.max(size.z, 10) + pad;

    if (this.sectionFrame) {
      this.cadScene.overlayGroup.remove(this.sectionFrame);
      this.sectionFrame.geometry.dispose();
      this.sectionFrame.material.dispose();
    }

    this.sectionFrame = new THREE.Mesh(
      new THREE.PlaneGeometry(fw, fh),
      new THREE.MeshBasicMaterial({
        color: 0x38bdf8,
        transparent: true,
        opacity: 0.14,
        side: THREE.DoubleSide,
        depthWrite: false,
      }),
    );
    this.sectionFrame.position.copy(center);
    if (this.sectionAxis === "x") {
      this.sectionFrame.position.x = val;
      this.sectionFrame.rotation.y = Math.PI / 2;
    } else if (this.sectionAxis === "y") {
      this.sectionFrame.position.y = val;
      this.sectionFrame.rotation.x = Math.PI / 2;
    } else {
      this.sectionFrame.position.z = val;
    }
    this.sectionFrame.visible = this.activeTool === "section";
    this.cadScene.overlayGroup.add(this.sectionFrame);
  }

  // --- EXPLODE ---
  getExplode(): number {
    return this.explodeFactor;
  }

  setExplode(ratio: number): void {
    this.explodeFactor = Math.max(0, Math.min(1, ratio));
    const entries = Array.from(this.cadScene.getPartEntries().values());
    if (entries.length <= 1) return;

    const box = this.cadScene.getAssemblyBox();
    const assemblyCenter = new THREE.Vector3();
    const size = new THREE.Vector3();
    box.getCenter(assemblyCenter);
    box.getSize(size);
    const maxSpread = Math.max(size.length() * 0.65, 25);

    entries.forEach((entry, idx) => {
      const dir = entry.centroid.clone().sub(assemblyCenter);
      if (dir.lengthSq() < 1e-4) {
        const angle = (idx / entries.length) * Math.PI * 2;
        dir.set(Math.cos(angle), Math.sin(angle), 0.35);
      }
      dir.normalize();
      entry.group.position.copy(entry.basePos).addScaledVector(dir, this.explodeFactor * maxSpread);
    });
  }

  // --- CHANGE (PIN-TO-EDIT / LASSO) ---
  getChangeSubMode(): "pin" | "lasso" {
    return this.changeSubMode;
  }

  setChangeSubMode(sub: "pin" | "lasso"): void {
    this.changeSubMode = sub;
    if (this.activeTool === "change") {
      const useLasso = sub === "lasso";
      this.lassoCanvas.style.display = useLasso ? "block" : "none";
      this.cadScene.setOrbitEnabled(!useLasso);
      if (useLasso) this.syncLassoSize();
    }
  }

  private syncLassoSize(): void {
    this.lassoCanvas.width = Math.max(1, this.viewportHost.clientWidth);
    this.lassoCanvas.height = Math.max(1, this.viewportHost.clientHeight);
  }

  private drawLasso(): void {
    if (!this.lassoCtx) return;
    const ctx = this.lassoCtx;
    ctx.clearRect(0, 0, this.lassoCanvas.width, this.lassoCanvas.height);
    if (this.lassoScreenPts.length < 2) return;
    ctx.save();
    ctx.strokeStyle = "#f59e0b";
    ctx.lineWidth = 2.5;
    ctx.setLineDash([6, 4]);
    ctx.beginPath();
    ctx.moveTo(this.lassoScreenPts[0][0], this.lassoScreenPts[0][1]);
    for (let i = 1; i < this.lassoScreenPts.length; i++) {
      ctx.lineTo(this.lassoScreenPts[i][0], this.lassoScreenPts[i][1]);
    }
    ctx.stroke();
    ctx.fillStyle = "rgba(245, 158, 11, 0.14)";
    ctx.fill();
    ctx.restore();
  }

  private clearLassoCanvas(): void {
    this.lassoCtx?.clearRect(0, 0, this.lassoCanvas.width, this.lassoCanvas.height);
    this.lassoScreenPts = [];
  }

  private handlePinClick(clientX: number, clientY: number): void {
    const hit = this.cadScene.raycastPart(clientX, clientY);
    if (!hit) return;
    const rect = this.viewportHost.getBoundingClientRect();
    const sx = clientX - rect.left;
    const sy = clientY - rect.top;

    // Draw small target dot into snapshot overlay canvas
    this.syncLassoSize();
    if (this.lassoCtx) {
      this.lassoCtx.clearRect(0, 0, this.lassoCanvas.width, this.lassoCanvas.height);
      this.lassoCtx.strokeStyle = "#f59e0b";
      this.lassoCtx.fillStyle = "#f59e0b";
      this.lassoCtx.lineWidth = 2;
      this.lassoCtx.beginPath();
      this.lassoCtx.arc(sx, sy, 9, 0, Math.PI * 2);
      this.lassoCtx.stroke();
      this.lassoCtx.beginPath();
      this.lassoCtx.arc(sx, sy, 3, 0, Math.PI * 2);
      this.lassoCtx.fill();
    }
    const snap = this.cadScene.captureSnapshotDataUrl(this.lassoCanvas);
    this.clearLassoCanvas();

    this.openPinPopover({
      sx,
      sy,
      partId: hit.partId,
      position: [hit.point.x, hit.point.y, hit.point.z],
      normal: [hit.normal.x, hit.normal.y, hit.normal.z],
      lasso: null,
      snapshotDataUrl: snap,
    });
  }

  private finalizeLasso(): void {
    const pts = this.lassoScreenPts;
    let cx = 0;
    let cy = 0;
    for (const [x, y] of pts) {
      cx += x;
      cy += y;
    }
    cx /= pts.length;
    cy /= pts.length;
    const rect = this.viewportHost.getBoundingClientRect();
    const hit = this.cadScene.raycastPart(rect.left + cx, rect.top + cy);
    const snap = this.cadScene.captureSnapshotDataUrl(this.lassoCanvas);

    const pos: [number, number, number] = hit
      ? [hit.point.x, hit.point.y, hit.point.z]
      : [0, 0, 0];
    const norm: [number, number, number] = hit
      ? [hit.normal.x, hit.normal.y, hit.normal.z]
      : [0, 0, 1];
    const sampled = pts.filter((_, i) => i % Math.max(1, Math.floor(pts.length / 24)) === 0);

    this.clearLassoCanvas();
    this.openPinPopover({
      sx: cx,
      sy: cy,
      partId: hit?.partId ?? "",
      position: pos,
      normal: norm,
      lasso: sampled,
      snapshotDataUrl: snap,
    });
  }

  private openPinPopover(ctx: {
    sx: number;
    sy: number;
    partId: string;
    position: [number, number, number];
    normal: [number, number, number];
    lasso: Array<[number, number]> | null;
    snapshotDataUrl: string | null;
  }): void {
    this.closePopover();
    const hostW = this.viewportHost.clientWidth;
    const hostH = this.viewportHost.clientHeight;
    const left = Math.max(10, Math.min(hostW - 280, ctx.sx + 12));
    const top = Math.max(50, Math.min(hostH - 280, ctx.sy - 20));

    const el = document.createElement("div");
    el.className = "pin-popover";
    el.style.left = `${left}px`;
    el.style.top = `${top}px`;

    const canSend = this.callbacks.canSendMessage();
    el.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span class="badge badge-warn">${ctx.lasso ? "Region Edit" : "Pin Edit"}${ctx.partId ? ` · ${esc(ctx.partId)}` : ""}</span>
        <button class="icon-btn" id="pin-cancel-x" style="height:20px;min-width:20px;padding:0;">✕</button>
      </div>
      ${ctx.snapshotDataUrl ? `<img src="${ctx.snapshotDataUrl}" alt="Annotated viewport" />` : ""}
      <div class="mono" style="font-size:10px;color:var(--muted-foreground);">
        XYZ [${fmtNum(ctx.position[0], 1)}, ${fmtNum(ctx.position[1], 1)}, ${fmtNum(ctx.position[2], 1)}] mm
      </div>
      <textarea class="textarea-input" id="pin-note" placeholder="Describe the change (e.g. widen fillet to 4 mm, add M4 slot here)…"></textarea>
      <div style="display:flex;gap:6px;justify-content:flex-end;">
        <button class="btn btn-sm" id="pin-save-btn">Save Pin</button>
        ${canSend ? `<button class="btn btn-sm btn-primary" id="pin-send-btn">Send to Chat</button>` : ""}
      </div>
    `;
    this.viewportHost.appendChild(el);
    this.popoverEl = el;
    const noteInput = el.querySelector("#pin-note") as HTMLTextAreaElement;
    noteInput.focus();

    const buildPin = (): PinRecord => ({
      id: `pin_${Date.now().toString(36)}`,
      partId: ctx.partId,
      position: ctx.position,
      normal: ctx.normal,
      comment: noteInput.value.trim() || "Requested edit at marked location",
      lasso: ctx.lasso,
      snapshotDataUrl: ctx.snapshotDataUrl,
      createdAt: new Date().toISOString(),
    });

    el.querySelector("#pin-cancel-x")?.addEventListener("click", () => this.closePopover());
    el.querySelector("#pin-save-btn")?.addEventListener("click", async () => {
      await this.callbacks.onSavePin(buildPin());
      this.closePopover();
    });
    el.querySelector("#pin-send-btn")?.addEventListener("click", async () => {
      const pin = buildPin();
      await this.callbacks.onSavePin(pin);
      await this.callbacks.onSendPinToChat(pin);
      this.closePopover();
    });
  }

  private closePopover(): void {
    this.popoverEl?.remove();
    this.popoverEl = null;
  }

  private clearGroup(g: THREE.Group): void {
    while (g.children.length > 0) {
      const ch = g.children[0];
      g.remove(ch);
      if ((ch as THREE.Mesh).geometry) (ch as THREE.Mesh).geometry.dispose();
      const mat = (ch as THREE.Mesh).material;
      if (Array.isArray(mat)) mat.forEach((m) => m.dispose());
      else if (mat) mat.dispose();
    }
  }

  dispose(): void {
    this.clearMeasure();
    this.clearSectionPlane();
    this.closePopover();
    this.measurePillEl.remove();
    this.lassoCanvas.remove();
    this.cadScene.overlayGroup.remove(this.measureGroup);
  }
}
