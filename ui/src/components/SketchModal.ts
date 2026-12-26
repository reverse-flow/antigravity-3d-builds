import type { SketchRecord, SketchShape } from "../types";
import { esc, triggerBlobDownload } from "../utils/dom";
import { ICONS } from "../utils/icons";

type SketchTool = "select" | "line" | "polyline" | "rect" | "circle" | "arc";

export interface SketchModalCallbacks {
  onSaveSketch: (sketch: SketchRecord, extrudeMm?: number) => Promise<void>;
  isStandalone: boolean;
}

export class SketchModal {
  private backdrop: HTMLElement | null = null;
  private callbacks: SketchModalCallbacks;

  private tool: SketchTool = "rect";
  private plane: "XY" | "XZ" | "YZ" = "XY";
  private snapMm = 2;
  private extrudeMm = 10;
  private sketchName = "hand_sketch";

  private shapes: SketchShape[] = [];
  private undoStack: SketchShape[][] = [];
  private redoStack: SketchShape[][] = [];
  private selectedIndex: number | null = null;

  // View transform (mm coordinates -> SVG viewBox)
  private viewCenter: [number, number] = [0, 0];
  private viewHalfW = 70; // mm
  private panning = false;
  private panStart: { x: number; y: number; cx: number; cy: number } | null = null;

  // Active drawing draft
  private draftPts: Array<[number, number]> = [];
  private hoverPt: [number, number] | null = null;
  private svgEl: SVGSVGElement | null = null;

  constructor(callbacks: SketchModalCallbacks) {
    this.callbacks = callbacks;
  }

  open(existing?: SketchRecord): void {
    if (this.backdrop) this.close();
    if (existing) {
      this.sketchName = existing.name || "hand_sketch";
      this.plane = (existing.plane as "XY" | "XZ" | "YZ") || "XY";
      this.shapes = structuredClone(existing.shapes ?? []);
      this.extrudeMm = existing.extrudeMm ?? 10;
    } else {
      this.shapes = [];
      this.selectedIndex = null;
      this.draftPts = [];
    }
    this.undoStack = [];
    this.redoStack = [];

    const backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";
    backdrop.innerHTML = `
      <div class="sketch-modal" role="dialog" aria-label="2D CAD Sketch Editor">
        <div class="sketch-head">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <strong>2D CAD Sketch</strong>
            <input class="text-input" id="sk-name" value="${esc(this.sketchName)}" style="width:150px;height:26px;" />
            <select class="select-input" id="sk-plane" style="width:74px;height:26px;">
              <option value="XY" ${this.plane === "XY" ? "selected" : ""}>XY</option>
              <option value="XZ" ${this.plane === "XZ" ? "selected" : ""}>XZ</option>
              <option value="YZ" ${this.plane === "YZ" ? "selected" : ""}>YZ</option>
            </select>
            <select class="select-input" id="sk-snap" style="width:86px;height:26px;" title="Grid snap">
              <option value="0">Snap Off</option>
              <option value="1">1 mm</option>
              <option value="2" selected>2 mm</option>
              <option value="5">5 mm</option>
              <option value="10">10 mm</option>
            </select>
          </div>
          <button class="icon-btn" id="sk-close" title="Close">${ICONS.close}</button>
        </div>

        <div class="sketch-toolbar">
          <button class="btn btn-sm" data-sk-tool="select">Select</button>
          <button class="btn btn-sm" data-sk-tool="line">Line</button>
          <button class="btn btn-sm" data-sk-tool="polyline">Polyline</button>
          <button class="btn btn-sm btn-primary" data-sk-tool="rect">Rect</button>
          <button class="btn btn-sm" data-sk-tool="circle">Circle</button>
          <button class="btn btn-sm" data-sk-tool="arc">Arc</button>
          <div class="vp-sep" style="margin:0 4px;"></div>
          <button class="btn btn-sm" id="sk-undo">Undo</button>
          <button class="btn btn-sm" id="sk-redo">Redo</button>
          <button class="btn btn-sm" id="sk-del">Delete</button>
          <button class="btn btn-sm" id="sk-clear">Clear</button>
          <span class="mono" id="sk-coords" style="margin-left:auto;font-size:11px;color:var(--muted-foreground);">0.0, 0.0 mm</span>
        </div>

        <div class="sketch-canvas-wrap" id="sk-canvas-wrap">
          <svg id="sk-svg" xmlns="http://www.w3.org/2000/svg"></svg>
        </div>

        <div class="sketch-footer">
          <div style="display:flex;align-items:center;gap:8px;font-size:11.5px;color:var(--muted-foreground);">
            <span>Drag wheel/middle-click to pan · Scroll to zoom · Double-click finishes polyline</span>
          </div>
          <div style="display:flex;align-items:center;gap:8px;">
            <label style="display:flex;align-items:center;gap:5px;font-size:12px;">
              Extrude
              <input class="field-num" id="sk-extrude" type="number" min="0" step="1" value="${this.extrudeMm}" style="width:60px;" />
              mm
            </label>
            <button class="btn btn-sm" id="sk-export-svg">${ICONS.download} SVG</button>
            ${
              this.callbacks.isStandalone
                ? ""
                : `<button class="btn btn-sm btn-primary" id="sk-save">Save & Extrude</button>`
            }
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(backdrop);
    this.backdrop = backdrop;
    this.svgEl = backdrop.querySelector("#sk-svg") as SVGSVGElement;

    this.bindEvents(backdrop);
    this.updateToolButtons();
    this.renderSvg();
  }

  close(): void {
    this.backdrop?.remove();
    this.backdrop = null;
    this.svgEl = null;
  }

  private bindEvents(root: HTMLElement): void {
    root.querySelector("#sk-close")?.addEventListener("click", () => this.close());
    root.addEventListener("click", (e) => {
      if (e.target === root) this.close();
    });

    root.querySelector("#sk-name")?.addEventListener("change", (e) => {
      this.sketchName = (e.target as HTMLInputElement).value.trim() || "hand_sketch";
    });
    root.querySelector("#sk-plane")?.addEventListener("change", (e) => {
      this.plane = (e.target as HTMLSelectElement).value as "XY" | "XZ" | "YZ";
    });
    root.querySelector("#sk-snap")?.addEventListener("change", (e) => {
      this.snapMm = Number((e.target as HTMLSelectElement).value) || 0;
    });
    root.querySelector("#sk-extrude")?.addEventListener("change", (e) => {
      this.extrudeMm = Number((e.target as HTMLInputElement).value) || 0;
    });

    root.querySelectorAll<HTMLButtonElement>("[data-sk-tool]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.tool = btn.dataset.skTool as SketchTool;
        this.draftPts = [];
        this.updateToolButtons();
        this.renderSvg();
      });
    });

    root.querySelector("#sk-undo")?.addEventListener("click", () => {
      if (!this.undoStack.length) return;
      this.redoStack.push(structuredClone(this.shapes));
      this.shapes = this.undoStack.pop()!;
      this.selectedIndex = null;
      this.renderSvg();
    });
    root.querySelector("#sk-redo")?.addEventListener("click", () => {
      if (!this.redoStack.length) return;
      this.undoStack.push(structuredClone(this.shapes));
      this.shapes = this.redoStack.pop()!;
      this.renderSvg();
    });
    root.querySelector("#sk-del")?.addEventListener("click", () => {
      if (this.selectedIndex === null) return;
      this.pushUndo();
      this.shapes.splice(this.selectedIndex, 1);
      this.selectedIndex = null;
      this.renderSvg();
    });
    root.querySelector("#sk-clear")?.addEventListener("click", () => {
      if (!this.shapes.length) return;
      this.pushUndo();
      this.shapes = [];
      this.draftPts = [];
      this.selectedIndex = null;
      this.renderSvg();
    });
    root.querySelector("#sk-export-svg")?.addEventListener("click", () => {
      const svgText = this.buildExportSvg();
      triggerBlobDownload(new Blob([svgText], { type: "image/svg+xml" }), `${this.sketchName}.svg`);
    });
    root.querySelector("#sk-save")?.addEventListener("click", async () => {
      const record: SketchRecord = {
        name: this.sketchName,
        plane: this.plane,
        unit: "mm",
        shapes: structuredClone(this.shapes),
        extrudeMm: this.extrudeMm > 0 ? this.extrudeMm : undefined,
      };
      await this.callbacks.onSaveSketch(record, this.extrudeMm > 0 ? this.extrudeMm : undefined);
      this.close();
    });

    const svg = this.svgEl!;
    svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      const factor = e.deltaY > 0 ? 1.14 : 0.88;
      this.viewHalfW = Math.max(10, Math.min(500, this.viewHalfW * factor));
      this.renderSvg();
    });

    svg.addEventListener("pointerdown", (e) => {
      if (e.button === 1 || (e.button === 0 && e.shiftKey)) {
        this.panning = true;
        this.panStart = {
          x: e.clientX,
          y: e.clientY,
          cx: this.viewCenter[0],
          cy: this.viewCenter[1],
        };
        svg.setPointerCapture(e.pointerId);
        return;
      }
      if (e.button !== 0) return;

      const pt = this.clientToMm(e.clientX, e.clientY, true);
      if (this.tool === "select") {
        const hit = (e.target as Element).closest?.("[data-shape-idx]");
        this.selectedIndex = hit ? Number((hit as HTMLElement).dataset.shapeIdx) : null;
        this.renderSvg();
        return;
      }

      if (this.tool === "polyline") {
        const last = this.draftPts[this.draftPts.length - 1];
        if (!last || Math.hypot(pt[0] - last[0], pt[1] - last[1]) > 1e-3) {
          this.draftPts.push(pt);
        }
        this.renderSvg();
        return;
      }

      this.draftPts.push(pt);
      if (
        (this.tool === "line" || this.tool === "rect" || this.tool === "circle") &&
        this.draftPts.length === 2
      ) {
        this.commitDraft();
      } else if (this.tool === "arc" && this.draftPts.length === 3) {
        this.commitDraft();
      }
      this.renderSvg();
    });

    svg.addEventListener("pointermove", (e) => {
      if (this.panning && this.panStart) {
        const rect = svg.getBoundingClientRect();
        const scale = (this.viewHalfW * 2) / Math.max(rect.width, 1);
        this.viewCenter = [
          this.panStart.cx - (e.clientX - this.panStart.x) * scale,
          this.panStart.cy + (e.clientY - this.panStart.y) * scale,
        ];
        this.renderSvg();
        return;
      }
      const pt = this.clientToMm(e.clientX, e.clientY, true);
      this.hoverPt = pt;
      const coordEl = root.querySelector("#sk-coords");
      if (coordEl) coordEl.textContent = `${pt[0].toFixed(1)}, ${pt[1].toFixed(1)} mm`;
      if (this.draftPts.length > 0) this.renderSvg();
    });

    svg.addEventListener("pointerup", () => {
      this.panning = false;
      this.panStart = null;
    });

    svg.addEventListener("dblclick", () => {
      if (this.tool === "polyline" && this.draftPts.length >= 2) {
        this.commitDraft();
        this.renderSvg();
      }
    });
  }

  private pushUndo(): void {
    this.undoStack.push(structuredClone(this.shapes));
    if (this.undoStack.length > 40) this.undoStack.shift();
    this.redoStack = [];
  }

  private commitDraft(): void {
    this.pushUndo();
    const pts = this.draftPts;
    if (this.tool === "line" && pts.length >= 2) {
      this.shapes.push({ id: mkId(), type: "line", points: [pts[0], pts[1]] });
    } else if (this.tool === "polyline" && pts.length >= 2) {
      const first = pts[0];
      const last = pts[pts.length - 1];
      const closed = pts.length >= 3 && Math.hypot(last[0] - first[0], last[1] - first[1]) <= Math.max(2, this.snapMm * 1.5);
      this.shapes.push({
        id: mkId(),
        type: "polyline",
        points: closed ? pts.slice(0, -1) : [...pts],
        closed,
      });
    } else if (this.tool === "rect" && pts.length >= 2) {
      const x = Math.min(pts[0][0], pts[1][0]);
      const y = Math.min(pts[0][1], pts[1][1]);
      const width = Math.abs(pts[1][0] - pts[0][0]);
      const height = Math.abs(pts[1][1] - pts[0][1]);
      if (width > 0.1 && height > 0.1) {
        this.shapes.push({ id: mkId(), type: "rect", x, y, width, height });
      }
    } else if (this.tool === "circle" && pts.length >= 2) {
      const r = Math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]);
      if (r > 0.1) {
        this.shapes.push({ id: mkId(), type: "circle", cx: pts[0][0], cy: pts[0][1], r });
      }
    } else if (this.tool === "arc" && pts.length >= 3) {
      const arc = arcFromThreePoints(pts[0], pts[1], pts[2]);
      if (arc) this.shapes.push({ id: mkId(), type: "arc", ...arc });
    }
    this.draftPts = [];
  }

  private clientToMm(clientX: number, clientY: number, snap: boolean): [number, number] {
    if (!this.svgEl) return [0, 0];
    const rect = this.svgEl.getBoundingClientRect();
    const aspect = Math.max(rect.height, 1) / Math.max(rect.width, 1);
    const halfH = this.viewHalfW * aspect;
    let x = this.viewCenter[0] + ((clientX - rect.left) / rect.width - 0.5) * this.viewHalfW * 2;
    // Flip Y so sketcher is right-handed CAD +Y up
    let y = this.viewCenter[1] - ((clientY - rect.top) / rect.height - 0.5) * halfH * 2;
    if (snap && this.snapMm > 0) {
      x = Math.round(x / this.snapMm) * this.snapMm;
      y = Math.round(y / this.snapMm) * this.snapMm;
    }
    return [Number(x.toFixed(2)), Number(y.toFixed(2))];
  }

  private updateToolButtons(): void {
    this.backdrop?.querySelectorAll<HTMLButtonElement>("[data-sk-tool]").forEach((b) => {
      b.classList.toggle("btn-primary", b.dataset.skTool === this.tool);
    });
  }

  private renderSvg(): void {
    if (!this.svgEl) return;
    const rect = this.svgEl.getBoundingClientRect();
    const aspect = rect.width > 0 ? Math.max(rect.height, 1) / rect.width : 0.65;
    const halfH = this.viewHalfW * aspect;
    const vx = this.viewCenter[0] - this.viewHalfW;
    const vy = -(this.viewCenter[1] + halfH);
    this.svgEl.setAttribute("viewBox", `${vx} ${vy} ${this.viewHalfW * 2} ${halfH * 2}`);

    const gridStep = this.viewHalfW > 180 ? 20 : this.viewHalfW > 70 ? 10 : 5;
    const gx0 = Math.floor(vx / gridStep) * gridStep;
    const gx1 = vx + this.viewHalfW * 2;
    const gy0 = Math.floor((this.viewCenter[1] - halfH) / gridStep) * gridStep;
    const gy1 = this.viewCenter[1] + halfH;
    const strokeW = this.viewHalfW * 0.008;
    const fontSz = this.viewHalfW * 0.042;

    const parts: string[] = [];
    // Grid lines
    for (let x = gx0; x <= gx1; x += gridStep) {
      const maj = x === 0 || x % (gridStep * 2) === 0;
      parts.push(
        `<line x1="${x}" y1="${-gy1}" x2="${x}" y2="${-gy0}" stroke="${x === 0 ? "#22c55e" : "var(--border)"}" stroke-width="${x === 0 ? strokeW * 1.1 : strokeW * 0.45}" stroke-opacity="${maj ? 0.55 : 0.25}" />`,
      );
    }
    for (let y = gy0; y <= gy1; y += gridStep) {
      const maj = y === 0 || y % (gridStep * 2) === 0;
      parts.push(
        `<line x1="${vx}" y1="${-y}" x2="${gx1}" y2="${-y}" stroke="${y === 0 ? "#ef4444" : "var(--border)"}" stroke-width="${y === 0 ? strokeW * 1.1 : strokeW * 0.45}" stroke-opacity="${maj ? 0.55 : 0.25}" />`,
      );
    }

    // Committed shapes
    this.shapes.forEach((s, idx) => {
      const sel = idx === this.selectedIndex;
      const stroke = sel ? "#f59e0b" : "#38bdf8";
      const sw = sel ? strokeW * 2.2 : strokeW * 1.5;
      parts.push(renderShapeSvg(s, idx, stroke, sw, fontSz));
    });

    // Live preview draft
    if (this.draftPts.length > 0 && this.hoverPt) {
      const p0 = this.draftPts[0];
      const p1 = this.hoverPt;
      if (this.tool === "rect") {
        const x = Math.min(p0[0], p1[0]);
        const y = Math.min(p0[1], p1[1]);
        const w = Math.abs(p1[0] - p0[0]);
        const h = Math.abs(p1[1] - p0[1]);
        parts.push(
          `<rect x="${x}" y="${-(y + h)}" width="${w}" height="${h}" fill="rgba(56,189,248,0.12)" stroke="#38bdf8" stroke-dasharray="${strokeW * 2} ${strokeW * 1.5}" stroke-width="${strokeW * 1.2}" />`,
          `<text x="${x + w / 2}" y="${-(y + h) - fontSz * 0.4}" fill="var(--foreground)" font-size="${fontSz}" text-anchor="middle" font-family="monospace">${w.toFixed(1)}×${h.toFixed(1)} mm</text>`,
        );
      } else if (this.tool === "circle") {
        const r = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
        parts.push(
          `<circle cx="${p0[0]}" cy="${-p0[1]}" r="${r}" fill="rgba(56,189,248,0.12)" stroke="#38bdf8" stroke-dasharray="${strokeW * 2} ${strokeW * 1.5}" stroke-width="${strokeW * 1.2}" />`,
          `<text x="${p0[0]}" y="${-p0[1] - r - fontSz * 0.4}" fill="var(--foreground)" font-size="${fontSz}" text-anchor="middle" font-family="monospace">Ø${(r * 2).toFixed(1)} mm</text>`,
        );
      } else if (this.tool === "line" || this.tool === "polyline") {
        const pts = [...this.draftPts, p1];
        const d = pts.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x} ${-y}`).join(" ");
        const last = this.draftPts[this.draftPts.length - 1];
        const len = Math.hypot(p1[0] - last[0], p1[1] - last[1]);
        parts.push(
          `<path d="${d}" fill="none" stroke="#38bdf8" stroke-dasharray="${strokeW * 2} ${strokeW * 1.5}" stroke-width="${strokeW * 1.2}" />`,
          `<text x="${(last[0] + p1[0]) / 2}" y="${-(last[1] + p1[1]) / 2 - fontSz * 0.4}" fill="var(--foreground)" font-size="${fontSz}" text-anchor="middle" font-family="monospace">${len.toFixed(1)} mm</text>`,
        );
      } else if (this.tool === "arc" && this.draftPts.length === 2) {
        const arc = arcFromThreePoints(this.draftPts[0], this.draftPts[1], p1);
        if (arc) {
          parts.push(renderShapeSvg({ type: "arc", ...arc }, -1, "#38bdf8", strokeW * 1.2, fontSz));
        }
      }
    }

    this.svgEl.innerHTML = parts.join("");
  }

  private buildExportSvg(): string {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    const expand = (x: number, y: number) => {
      if (x < minX) minX = x;
      if (x > maxX) maxX = x;
      if (y < minY) minY = y;
      if (y > maxY) maxY = y;
    };
    for (const s of this.shapes) {
      if (s.type === "rect") {
        const x = s.x ?? 0;
        const y = s.y ?? 0;
        expand(x, -(y + (s.height ?? 0)));
        expand(x + (s.width ?? 0), -y);
      } else if (s.type === "circle" || s.type === "arc") {
        const cx = s.cx ?? 0;
        const cy = -(s.cy ?? 0);
        const r = s.r ?? 5;
        expand(cx - r, cy - r);
        expand(cx + r, cy + r);
      } else if (s.points?.length) {
        for (const [x, y] of s.points) expand(x, -y);
      }
    }
    if (!Number.isFinite(minX)) {
      minX = -50;
      minY = -50;
      maxX = 50;
      maxY = 50;
    }
    const pad = 12;
    const vx = minX - pad;
    const vy = minY - pad;
    const vw = Math.max(20, maxX - minX + pad * 2);
    const vh = Math.max(20, maxY - minY + pad * 2);
    const body = this.shapes
      .map((s, idx) => renderShapeSvg(s, idx, "#111827", 0.35, 3, "#111827"))
      .join("\n  ");
    return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${vx.toFixed(2)} ${vy.toFixed(2)} ${vw.toFixed(2)} ${vh.toFixed(2)}" width="${vw.toFixed(2)}mm" height="${vh.toFixed(2)}mm">\n  ${body}\n</svg>\n`;
  }
}

function renderShapeSvg(
  s: SketchShape,
  idx: number,
  stroke: string,
  sw: number,
  fontSz: number,
  labelFill = "var(--foreground)",
): string {
  const attr = idx >= 0 ? `data-shape-idx="${idx}" style="cursor:pointer;"` : "";
  if (s.type === "rect") {
    const x = s.x ?? 0;
    const y = s.y ?? 0;
    const w = s.width ?? 0;
    const h = s.height ?? 0;
    return `<g ${attr}><rect x="${x}" y="${-(y + h)}" width="${w}" height="${h}" fill="rgba(56,189,248,0.14)" stroke="${stroke}" stroke-width="${sw}" /><text x="${x + w / 2}" y="${-(y + h) - fontSz * 0.35}" fill="${labelFill}" font-size="${fontSz}" text-anchor="middle" font-family="monospace">${w.toFixed(1)}×${h.toFixed(1)}</text></g>`;
  }
  if (s.type === "circle") {
    const cx = s.cx ?? 0;
    const cy = s.cy ?? 0;
    const r = s.r ?? 5;
    return `<g ${attr}><circle cx="${cx}" cy="${-cy}" r="${r}" fill="rgba(56,189,248,0.14)" stroke="${stroke}" stroke-width="${sw}" /><text x="${cx}" y="${-cy - r - fontSz * 0.35}" fill="${labelFill}" font-size="${fontSz}" text-anchor="middle" font-family="monospace">Ø${(r * 2).toFixed(1)}</text></g>`;
  }
  if ((s.type === "line" || s.type === "polyline") && s.points?.length) {
    const d = s.points.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x} ${-y}`).join(" ") + (s.closed ? " Z" : "");
    return `<g ${attr}><path d="${d}" fill="${s.closed ? "rgba(56,189,248,0.14)" : "none"}" stroke="${stroke}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round" /></g>`;
  }
  if (s.type === "arc") {
    const cx = s.cx ?? 0;
    const cy = s.cy ?? 0;
    const r = s.r ?? 10;
    const a0Deg = s.startAngle ?? 0;
    const a1Deg = s.endAngle ?? 90;
    const a0 = (a0Deg * Math.PI) / 180;
    const a1 = (a1Deg * Math.PI) / 180;
    const x0 = cx + r * Math.cos(a0);
    const y0 = -(cy + r * Math.sin(a0));
    const x1 = cx + r * Math.cos(a1);
    const y1 = -(cy + r * Math.sin(a1));
    // CAD Y-up is flipped in SVG Y-down: CCW in CAD corresponds to sweep-flag=0 in SVG.
    const ccw = s.ccw ?? a1Deg >= a0Deg;
    const spanDeg = ccw
      ? (((a1Deg - a0Deg) % 360) + 360) % 360
      : (((a0Deg - a1Deg) % 360) + 360) % 360;
    const sweep = ccw ? 0 : 1;
    const large = spanDeg > 180 ? 1 : 0;
    return `<g ${attr}><path d="M ${x0} ${y0} A ${r} ${r} 0 ${large} ${sweep} ${x1} ${y1}" fill="none" stroke="${stroke}" stroke-width="${sw}" /></g>`;
  }
  return "";
}

function arcFromThreePoints(
  p1: [number, number],
  p2: [number, number],
  p3: [number, number],
): { cx: number; cy: number; r: number; startAngle: number; endAngle: number; ccw: boolean } | null {
  const [x1, y1] = p1;
  const [x2, y2] = p2;
  const [x3, y3] = p3;
  const d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2));
  if (Math.abs(d) < 1e-5) return null;
  const ux =
    ((x1 * x1 + y1 * y1) * (y2 - y3) +
      (x2 * x2 + y2 * y2) * (y3 - y1) +
      (x3 * x3 + y3 * y3) * (y1 - y2)) /
    d;
  const uy =
    ((x1 * x1 + y1 * y1) * (x3 - x2) +
      (x2 * x2 + y2 * y2) * (x1 - x3) +
      (x3 * x3 + y3 * y3) * (x2 - x1)) /
    d;
  const r = Math.hypot(x1 - ux, y1 - uy);
  const norm = (deg: number) => ((deg % 360) + 360) % 360;
  const startAngle = norm((Math.atan2(y1 - uy, x1 - ux) * 180) / Math.PI);
  const midAngle = norm((Math.atan2(y2 - uy, x2 - ux) * 180) / Math.PI);
  const endAngle = norm((Math.atan2(y3 - uy, x3 - ux) * 180) / Math.PI);
  // Test whether sweeping CCW from startAngle reaches midAngle before endAngle.
  const ccwMid = norm(midAngle - startAngle);
  const ccwEnd = norm(endAngle - startAngle);
  const ccw = ccwMid < ccwEnd;
  return {
    cx: Number(ux.toFixed(2)),
    cy: Number(uy.toFixed(2)),
    r: Number(r.toFixed(2)),
    startAngle,
    endAngle,
    ccw,
  };
}

function mkId(): string {
  return `s_${Math.random().toString(36).slice(2, 8)}`;
}
