import type { ActiveProjectState, ParamDef, PinRecord } from "../types";
import { debounce, esc, fmtNum } from "../utils/dom";
import { ICONS } from "../utils/icons";

export interface DesignPanelCallbacks {
  onUpdateParams: (updates: Record<string, number | string | boolean>) => Promise<void>;
  onTogglePartVisibility: (partId: string, visible: boolean) => void;
  onSelectPart: (partId: string | null) => void;
  onFocusPin: (pin: PinRecord) => void;
  onOpenSketcher: () => void;
  onRestoreVersion: (version: number) => void;
  isStandalone: boolean;
}

export class DesignPanel {
  private callbacks: DesignPanelCallbacks;
  private pendingUpdates: Record<string, number | string | boolean> = {};
  private debouncedFlush: () => void;

  constructor(callbacks: DesignPanelCallbacks) {
    this.callbacks = callbacks;
    this.debouncedFlush = debounce(() => {
      const payload = { ...this.pendingUpdates };
      this.pendingUpdates = {};
      if (Object.keys(payload).length > 0) {
        void this.callbacks.onUpdateParams(payload);
      }
    }, 250);
  }

  private queueParam(name: string, value: number | string | boolean): void {
    this.pendingUpdates[name] = value;
    this.debouncedFlush();
  }

  render(container: HTMLElement, project: ActiveProjectState | null, selectedPartId: string | null): void {
    if (!project) {
      container.innerHTML = `<div class="section-card" style="text-align:center;color:var(--muted-foreground);">
        No active 3D build yet. Ask Antigravity to design a part or import a STEP/STL file to begin.
      </div>`;
      return;
    }

    const totalVolCm3 = project.parts.reduce((s, p) => s + (p.volumeMm3 || 0), 0) / 1000;
    const totalMassG = project.parts.reduce((s, p) => s + (p.massG || 0), 0);
    const m = project.metrics;
    const numericParams = project.params.filter((p) => typeof p.value === "number");
    const otherParams = project.params.filter((p) => typeof p.value !== "number");

    container.innerHTML = `
      <div class="section-card">
        <div class="section-header">
          <span class="section-title">Metrics</span>
          <span class="badge ${m.validSolids && m.interferenceCount === 0 ? "badge-ok" : "badge-err"}">
            ${!m.validSolids ? "Invalid Solid" : m.interferenceCount > 0 ? `${m.interferenceCount} Clash` : "Valid"}
          </span>
        </div>
        <div class="kpi-grid">
          <div class="kpi-tile">
            <div class="kpi-label">Volume</div>
            <div class="kpi-value">${fmtNum(totalVolCm3, 1)} cm³</div>
          </div>
          <div class="kpi-tile">
            <div class="kpi-label">Mass</div>
            <div class="kpi-value">${fmtNum(totalMassG, 1)} g</div>
          </div>
          <div class="kpi-tile">
            <div class="kpi-label">Min Wall</div>
            <div class="kpi-value">${m.minWallMm != null ? `${fmtNum(m.minWallMm, 1)} mm` : "—"}</div>
          </div>
          <div class="kpi-tile">
            <div class="kpi-label">Overhang</div>
            <div class="kpi-value">${fmtNum(m.overhangPct, 0)}%</div>
          </div>
        </div>
        ${
          m.warnings?.length
            ? `<div style="font-size:11px;color:var(--warning);">${m.warnings.map((w) => `• ${esc(w)}`).join("<br/>")}</div>`
            : ""
        }
      </div>

      <div class="section-card">
        <div class="section-header">
          <span class="section-title">Parameters</span>
          ${
            this.callbacks.isStandalone
              ? `<span class="badge badge-info">Snapshot</span>`
              : `<button class="btn btn-sm" id="dp-reset-params" title="Refresh project state">Sync</button>`
          }
        </div>
        ${
          project.params.length === 0
            ? `<div style="font-size:11.5px;color:var(--muted-foreground);">No editable parameters declared for this model.</div>`
            : numericParams.map((p) => renderNumericParam(p, this.callbacks.isStandalone)).join("") +
              otherParams.map((p) => renderOtherParam(p, this.callbacks.isStandalone)).join("")
        }
      </div>

      <div class="section-card">
        <div class="section-header">
          <span class="section-title">Parts (${project.parts.length})</span>
          <button class="btn btn-sm btn-primary" id="dp-sketch-btn">${ICONS.pencil} Edit by Hand</button>
        </div>
        <div style="display:flex;flex-direction:column;gap:2px;">
          ${project.parts
            .map(
              (p) => `
            <div class="part-row ${selectedPartId === p.id ? "selected" : ""}" data-part-id="${esc(p.id)}">
              <span class="part-swatch" style="background:${esc(p.color || "#6E8FA8")};"></span>
              <div class="part-meta">
                <div class="part-name">${esc(p.name)}</div>
                <div class="part-sub">${esc(p.material)} · ${fmtNum(p.bbox.size[0], 1)}×${fmtNum(p.bbox.size[1], 1)}×${fmtNum(p.bbox.size[2], 1)} · ${fmtNum(p.massG, 1)}g</div>
              </div>
              <button class="icon-btn" data-vis-id="${esc(p.id)}" title="${p.visible ? "Hide part" : "Show part"}" style="height:24px;min-width:24px;padding:0;">
                ${p.visible ? ICONS.eye : ICONS.eyeOff}
              </button>
            </div>`,
            )
            .join("")}
        </div>
      </div>

      ${
        project.sketches.length > 0
          ? `<div class="section-card">
              <div class="section-header">
                <span class="section-title">Sketches (${project.sketches.length})</span>
              </div>
              ${project.sketches
                .map(
                  (s) => `
                <div style="display:flex;justify-content:space-between;font-size:11.5px;padding:4px 6px;background:var(--input-bg);border-radius:5px;border:1px solid var(--border-subtle);">
                  <span>${esc(s.name)}</span>
                  <span class="mono" style="color:var(--muted-foreground);">${esc(s.plane)} · ${s.shapes.length} shapes${s.extrudeMm ? ` · ${s.extrudeMm}mm` : ""}</span>
                </div>`,
                )
                .join("")}
            </div>`
          : ""
      }

      ${
        project.pins.length > 0
          ? `<div class="section-card">
              <div class="section-header">
                <span class="section-title">Edit Pins (${project.pins.length})</span>
              </div>
              ${project.pins
                .map(
                  (pin, idx) => `
                <div class="step-card" data-pin-idx="${idx}">
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                    <span style="font-weight:600;font-size:11.5px;">${esc(pin.partId || "Assembly")}</span>
                    <span class="mono" style="font-size:10px;color:var(--muted-foreground);">[${fmtNum(pin.position[0], 0)}, ${fmtNum(pin.position[1], 0)}, ${fmtNum(pin.position[2], 0)}]</span>
                  </div>
                  <div style="font-size:11px;color:var(--muted-foreground);margin-top:2px;">${esc(pin.comment)}</div>
                </div>`,
                )
                .join("")}
            </div>`
          : ""
      }
    `;

    // Wire events
    container.querySelector("#dp-sketch-btn")?.addEventListener("click", () => {
      this.callbacks.onOpenSketcher();
    });
    container.querySelector("#dp-reset-params")?.addEventListener("click", () => {
      void this.callbacks.onUpdateParams({});
    });

    container.querySelectorAll<HTMLInputElement>("[data-param-range]").forEach((range) => {
      const name = range.dataset.paramRange!;
      const numInput = container.querySelector<HTMLInputElement>(`[data-param-num="${CSS.escape(name)}"]`);
      range.addEventListener("input", () => {
        const val = Number(range.value);
        if (numInput) numInput.value = String(val);
        this.queueParam(name, val);
      });
    });

    container.querySelectorAll<HTMLInputElement>("[data-param-num]").forEach((numInput) => {
      const name = numInput.dataset.paramNum!;
      const range = container.querySelector<HTMLInputElement>(`[data-param-range="${CSS.escape(name)}"]`);
      numInput.addEventListener("change", () => {
        const val = Number(numInput.value);
        if (Number.isFinite(val)) {
          if (range) range.value = String(val);
          this.queueParam(name, val);
        }
      });
    });

    container.querySelectorAll<HTMLInputElement>("[data-param-bool]").forEach((chk) => {
      chk.addEventListener("change", () => {
        this.queueParam(chk.dataset.paramBool!, chk.checked);
      });
    });

    container.querySelectorAll<HTMLInputElement>("[data-param-text]").forEach((inp) => {
      inp.addEventListener("change", () => {
        this.queueParam(inp.dataset.paramText!, inp.value);
      });
    });

    container.querySelectorAll<HTMLElement>("[data-part-id]").forEach((row) => {
      row.addEventListener("click", (e) => {
        if ((e.target as Element)?.closest?.("[data-vis-id]")) return;
        const pid = row.dataset.partId!;
        this.callbacks.onSelectPart(selectedPartId === pid ? null : pid);
      });
    });

    container.querySelectorAll<HTMLButtonElement>("[data-vis-id]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const pid = btn.dataset.visId!;
        const part = project.parts.find((p) => p.id === pid);
        if (part) this.callbacks.onTogglePartVisibility(pid, !part.visible);
      });
    });

    container.querySelectorAll<HTMLElement>("[data-pin-idx]").forEach((el) => {
      el.addEventListener("click", () => {
        const pin = project.pins[Number(el.dataset.pinIdx)];
        if (pin) this.callbacks.onFocusPin(pin);
      });
    });
  }
}

function renderNumericParam(p: ParamDef, disabled: boolean): string {
  const val = Number(p.value);
  const min = p.min ?? Math.min(0, Math.floor(val * 0.25));
  const max = p.max ?? Math.max(100, Math.ceil(val * 2.5));
  const step = p.step ?? (max - min <= 10 ? 0.1 : max - min <= 60 ? 0.5 : 1);
  return `
    <div class="field-row">
      <div class="field-label-row">
        <span class="field-name" title="${esc(p.label || p.name)}">${esc(p.label || p.name)}${p.unit ? ` <span style="color:var(--muted-foreground);font-size:10.5px;">(${esc(p.unit)})</span>` : ""}</span>
        <input class="field-num" type="number" data-param-num="${esc(p.name)}" value="${val}" min="${min}" max="${max}" step="${step}" ${disabled ? "disabled" : ""} />
      </div>
      <input type="range" data-param-range="${esc(p.name)}" value="${val}" min="${min}" max="${max}" step="${step}" ${disabled ? "disabled" : ""} />
    </div>
  `;
}

function renderOtherParam(p: ParamDef, disabled: boolean): string {
  if (typeof p.value === "boolean") {
    return `
      <label class="field-label-row" style="cursor:pointer;">
        <span class="field-name">${esc(p.label || p.name)}</span>
        <input type="checkbox" data-param-bool="${esc(p.name)}" ${p.value ? "checked" : ""} ${disabled ? "disabled" : ""} />
      </label>`;
  }
  return `
    <div class="field-row">
      <span class="field-name">${esc(p.label || p.name)}</span>
      <input class="text-input" type="text" data-param-text="${esc(p.name)}" value="${esc(p.value)}" ${disabled ? "disabled" : ""} />
    </div>`;
}
