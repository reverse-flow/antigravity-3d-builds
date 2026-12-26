import { PRINTER_PRESETS, type ActiveProjectState } from "../types";
import { esc, fmtMinutes, fmtNum } from "../utils/dom";
import { ICONS } from "../utils/icons";

export interface BuildPanelCallbacks {
  onPackBed: (opts: { printerId: string; autoOrient: boolean; gapMm: number }) => Promise<void>;
  onToggleBedOverlay: (show: boolean) => void;
  onToggleOverhang: (show: boolean) => void;
  onExportFormat: (format: string) => Promise<void>;
  onGenerateDrawing: (format: "pdf" | "dxf") => Promise<void>;
  onMarkPlanUpdated: () => Promise<void>;
  onHighlightStepParts: (stepNum: number | null, partIds: string[]) => void;
  isBedOverlayVisible: () => boolean;
  isOverhangVisible: () => boolean;
  isStandalone: boolean;
}

export class BuildPanel {
  private callbacks: BuildPanelCallbacks;
  private lastProjectId = "";
  private printerId = "bambu_a1";
  private autoOrient = true;
  private gapMm = 6;
  private activeStep: number | null = null;
  private busyPack = false;
  private busyExport: string | null = null;

  constructor(callbacks: BuildPanelCallbacks) {
    this.callbacks = callbacks;
  }

  render(container: HTMLElement, project: ActiveProjectState | null): void {
    if (!project) {
      container.innerHTML = `<div class="section-card" style="text-align:center;color:var(--muted-foreground);">No active project to prepare or export.</div>`;
      return;
    }

    const bed = project.printBed ?? null;
    if (this.lastProjectId !== project.id) {
      this.lastProjectId = project.id;
      if (bed?.printerId) this.printerId = bed.printerId;
    }
    const plan = project.buildPlan ?? null;
    const drawing = project.drawing ?? null;
    const showBed = this.callbacks.isBedOverlayVisible();
    const showOverhang = this.callbacks.isOverhangVisible();

    container.innerHTML = `
      <div class="section-card">
        <div class="section-header">
          <span class="section-title">Print Bed (${PRINTER_PRESETS.length} presets)</span>
          ${
            bed
              ? `<span class="badge ${bed.fits ? "badge-ok" : "badge-err"}">${bed.fits ? "FITS" : "OVERFLOW"}</span>`
              : ""
          }
        </div>

        <label class="field-row">
          <span class="kpi-label">Printer</span>
          <select class="select-input" id="bp-printer">
            ${PRINTER_PRESETS.map(
              (p) =>
                `<option value="${p.id}" ${p.id === this.printerId ? "selected" : ""}>${esc(p.name)} (${p.bedSizeMm[0]}×${p.bedSizeMm[1]}×${p.bedSizeMm[2]})</option>`,
            ).join("")}
          </select>
        </label>

        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11.5px;">
          <label style="display:flex;align-items:center;gap:5px;cursor:pointer;">
            <input type="checkbox" id="bp-auto-orient" ${this.autoOrient ? "checked" : ""} /> Auto-orient
          </label>
          <label style="display:flex;align-items:center;gap:5px;">
            Gap
            <input class="field-num" id="bp-gap" type="number" min="1" max="30" step="1" value="${this.gapMm}" style="width:48px;" /> mm
          </label>
        </div>

        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11.5px;">
          <label style="display:flex;align-items:center;gap:5px;cursor:pointer;">
            <input type="checkbox" id="bp-show-bed" ${showBed ? "checked" : ""} /> Bed volume
          </label>
          <label style="display:flex;align-items:center;gap:5px;cursor:pointer;">
            <input type="checkbox" id="bp-overhang" ${showOverhang ? "checked" : ""} /> Overhang &gt;45°
          </label>
        </div>

        ${
          this.callbacks.isStandalone
            ? ""
            : `<button class="btn btn-primary btn-sm" id="bp-pack" ${this.busyPack ? "disabled" : ""}>${this.busyPack ? "Packing…" : "Pack Print Bed"}</button>`
        }

        ${
          bed
            ? `<div class="kpi-grid">
                <div class="kpi-tile">
                  <div class="kpi-label">Filament</div>
                  <div class="kpi-value">${fmtNum(bed.estimatedFilamentG, 0)} g</div>
                </div>
                <div class="kpi-tile">
                  <div class="kpi-label">Est. Time</div>
                  <div class="kpi-value">${fmtMinutes(bed.estimatedMinutes)}</div>
                </div>
              </div>
              ${
                bed.warnings?.length
                  ? `<div style="font-size:11px;color:var(--warning);">${bed.warnings.map((w) => `• ${esc(w)}`).join("<br/>")}</div>`
                  : ""
              }`
            : ""
        }
      </div>

      <div class="section-card">
        <div class="section-header">
          <span class="section-title">Export Files</span>
          ${this.callbacks.isStandalone ? `<span class="badge badge-info">Client Blob</span>` : ""}
        </div>
        <div class="btn-grid-3">
          ${renderExportBtn("3mf", "3MF", this.busyExport, this.callbacks.isStandalone)}
          ${renderExportBtn("stl", "STL", this.busyExport, false)}
          ${renderExportBtn("step", "STEP", this.busyExport, this.callbacks.isStandalone)}
          ${renderExportBtn("glb", "GLB", this.busyExport, this.callbacks.isStandalone)}
          ${renderExportBtn("obj", "OBJ", this.busyExport, false)}
          ${renderExportBtn("standalone_html", "HTML", this.busyExport, this.callbacks.isStandalone)}
        </div>
        ${
          this.callbacks.isStandalone
            ? `<button class="btn btn-sm" id="bp-export-json">${ICONS.download} Project JSON</button>`
            : ""
        }
      </div>

      <div class="section-card">
        <div class="section-header">
          <span class="section-title">2D Engineering Drawing</span>
          ${drawing ? `<span class="badge badge-info">${esc(drawing.sheetSize || "A3")}</span>` : ""}
        </div>
        <div class="btn-grid">
          <button class="btn btn-sm" id="bp-draw-pdf" ${this.callbacks.isStandalone ? "disabled" : ""}>${ICONS.download} PDF Sheet</button>
          <button class="btn btn-sm" id="bp-draw-dxf" ${this.callbacks.isStandalone ? "disabled" : ""}>${ICONS.download} 1:1 DXF</button>
        </div>
        ${
          drawing && (drawing.pdfPath || drawing.dxfPath)
            ? `<div class="mono" style="font-size:10px;color:var(--muted-foreground);word-break:break-all;">
                ${drawing.pdfPath ? `PDF: ${esc(drawing.pdfPath)}<br/>` : ""}
                ${drawing.dxfPath ? `DXF: ${esc(drawing.dxfPath)}` : ""}
              </div>`
            : ""
        }
      </div>

      <div class="section-card">
        <div class="section-header">
          <span class="section-title">Build Plan</span>
          ${plan ? `<span class="badge badge-info">${esc(plan.mode)}</span>` : ""}
        </div>

        ${
          !plan
            ? `<div style="font-size:11.5px;color:var(--muted-foreground);">No build plan generated yet. Ask Antigravity to generate a BOM, cut list, or assembly instructions.</div>`
            : `
          ${
            plan.stale
              ? `<div class="stale-banner">
                  <span>Model changed since build steps were generated.</span>
                  ${this.callbacks.isStandalone ? "" : `<button class="btn btn-sm" id="bp-plan-refresh">Update Steps</button>`}
                </div>`
              : ""
          }

          ${
            plan.bom?.length
              ? `<div>
                  <div class="kpi-label" style="margin-bottom:4px;">Bill of Materials</div>
                  <table class="mini-table">
                    <thead><tr><th>Item</th><th>Qty</th><th>Spec</th></tr></thead>
                    <tbody>
                      ${plan.bom
                        .map(
                          (row) =>
                            `<tr><td>${esc(row.name ?? row.item ?? "")}</td><td class="mono">${esc(row.qty ?? row.quantity ?? 1)}</td><td style="color:var(--muted-foreground);">${esc(row.spec ?? row.material ?? row.notes ?? "")}</td></tr>`,
                        )
                        .join("")}
                    </tbody>
                  </table>
                </div>`
              : ""
          }

          ${
            plan.cutList?.length
              ? `<div>
                  <div class="kpi-label" style="margin-bottom:4px;">Cut List</div>
                  <table class="mini-table">
                    <thead><tr><th>Part</th><th>Size</th><th>Qty</th></tr></thead>
                    <tbody>
                      ${plan.cutList
                        .map((row) => {
                          const partLabel = row.part ?? row.name ?? row.partId ?? "";
                          const sizeLabel =
                            row.size ??
                            row.dimensions ??
                            (Array.isArray(row.sizeMm)
                              ? `${row.sizeMm.map((n) => fmtNum(Number(n), 1)).join("×")} mm`
                              : row.widthMm !== undefined
                                ? `${fmtNum(Number(row.widthMm), 1)}×${fmtNum(Number(row.depthMm ?? 0), 1)}×${fmtNum(Number(row.thicknessMm ?? 0), 1)} mm`
                                : "");
                          return `<tr><td>${esc(partLabel)}</td><td class="mono">${esc(sizeLabel)}</td><td class="mono">${esc(row.qty ?? row.quantity ?? 1)}</td></tr>`;
                        })
                        .join("")}
                    </tbody>
                  </table>
                </div>`
              : ""
          }

          ${
            plan.templates?.length
              ? `<div>
                  <div class="kpi-label" style="margin-bottom:4px;">1:1 Printable Templates</div>
                  ${plan.templates
                    .map(
                      (t) =>
                        `<div style="font-size:11px;padding:4px 6px;background:var(--input-bg);border-radius:5px;border:1px solid var(--border-subtle);margin-bottom:3px;">
                          <strong>${esc(t.name)}</strong>
                          <span class="mono" style="color:var(--muted-foreground);font-size:10px;"> ${t.svgPath ? "SVG" : ""}${t.svgPath && t.pdfPath ? " · " : ""}${t.pdfPath ? "PDF" : ""}</span>
                        </div>`,
                    )
                    .join("")}
                </div>`
              : ""
          }

          ${
            plan.steps?.length
              ? `<div style="display:flex;flex-direction:column;gap:5px;">
                  <div style="display:flex;justify-content:space-between;align-items:center;">
                    <span class="kpi-label">Assembly Steps (click to highlight)</span>
                    ${this.activeStep !== null ? `<button class="btn btn-sm" id="bp-clear-hl" style="height:20px;font-size:10px;">Clear</button>` : ""}
                  </div>
                  ${plan.steps
                    .map(
                      (st) => `
                    <div class="step-card ${this.activeStep === st.step ? "active" : ""}" data-step-num="${st.step}">
                      <div class="step-head">
                        <span class="step-num">${st.step}</span>
                        <span>${esc(st.title)}</span>
                      </div>
                      ${st.description ? `<div style="font-size:11px;color:var(--muted-foreground);margin-top:3px;padding-left:24px;">${esc(st.description)}</div>` : ""}
                    </div>`,
                    )
                    .join("")}
                </div>`
              : ""
          }
        `
        }
      </div>
    `;

    // Bind events
    container.querySelector("#bp-printer")?.addEventListener("change", (e) => {
      this.printerId = (e.target as HTMLSelectElement).value;
    });
    container.querySelector("#bp-auto-orient")?.addEventListener("change", (e) => {
      this.autoOrient = (e.target as HTMLInputElement).checked;
    });
    container.querySelector("#bp-gap")?.addEventListener("change", (e) => {
      this.gapMm = Math.max(1, Number((e.target as HTMLInputElement).value) || 6);
    });
    container.querySelector("#bp-show-bed")?.addEventListener("change", (e) => {
      this.callbacks.onToggleBedOverlay((e.target as HTMLInputElement).checked);
    });
    container.querySelector("#bp-overhang")?.addEventListener("change", (e) => {
      this.callbacks.onToggleOverhang((e.target as HTMLInputElement).checked);
    });
    container.querySelector("#bp-pack")?.addEventListener("click", async () => {
      this.busyPack = true;
      this.render(container, project);
      try {
        await this.callbacks.onPackBed({
          printerId: this.printerId,
          autoOrient: this.autoOrient,
          gapMm: this.gapMm,
        });
      } finally {
        this.busyPack = false;
        this.render(container, project);
      }
    });

    container.querySelectorAll<HTMLButtonElement>("[data-export-fmt]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const fmt = btn.dataset.exportFmt!;
        this.busyExport = fmt;
        this.render(container, project);
        try {
          await this.callbacks.onExportFormat(fmt);
        } finally {
          this.busyExport = null;
          this.render(container, project);
        }
      });
    });

    container.querySelector("#bp-export-json")?.addEventListener("click", () => {
      void this.callbacks.onExportFormat("json");
    });
    container.querySelector("#bp-draw-pdf")?.addEventListener("click", () => {
      void this.callbacks.onGenerateDrawing("pdf");
    });
    container.querySelector("#bp-draw-dxf")?.addEventListener("click", () => {
      void this.callbacks.onGenerateDrawing("dxf");
    });
    container.querySelector("#bp-plan-refresh")?.addEventListener("click", () => {
      void this.callbacks.onMarkPlanUpdated();
    });
    container.querySelector("#bp-clear-hl")?.addEventListener("click", () => {
      this.activeStep = null;
      this.callbacks.onHighlightStepParts(null, []);
      this.render(container, project);
    });

    container.querySelectorAll<HTMLElement>("[data-step-num]").forEach((el) => {
      el.addEventListener("click", () => {
        const sn = Number(el.dataset.stepNum);
        const step = plan?.steps?.find((s) => s.step === sn);
        if (!step) return;
        if (this.activeStep === sn) {
          this.activeStep = null;
          this.callbacks.onHighlightStepParts(null, []);
        } else {
          this.activeStep = sn;
          this.callbacks.onHighlightStepParts(sn, step.highlightPartIds ?? []);
        }
        this.render(container, project);
      });
    });
  }
}

function renderExportBtn(
  fmt: string,
  label: string,
  busyFmt: string | null,
  disabled: boolean,
): string {
  const isBusy = busyFmt === fmt;
  return `<button class="btn btn-sm" data-export-fmt="${fmt}" ${disabled || isBusy ? "disabled" : ""}>${isBusy ? "…" : `${ICONS.download} ${label}`}</button>`;
}
