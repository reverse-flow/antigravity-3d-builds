import {
  FEA_MATERIALS,
  FACE_SELECTORS,
  LOAD_AXES,
  type ActiveProjectState,
  type FEAResult,
} from "../types";
import type { PhysicsMode } from "../viewer/physics";
import { esc, fmtNum } from "../utils/dom";
import { ICONS } from "../utils/icons";

export interface TryPanelCallbacks {
  onStartLivePhysics: () => void;
  onStopPhysics: () => void;
  onTogglePause: () => void;
  onResetPhysics: () => void;
  onDropTest: () => void;
  onTipTest: () => void;
  onPushImpulse: () => void;
  onRunMujoco: (opts: { durationS: number; crankRpm: number }) => Promise<void>;
  onStartReplay: () => void;
  onRunFea: (opts: {
    partId: string;
    material: string;
    infillPercent: number;
    layerDirection: "xy" | "z";
    loadN: number;
    loadAxis: [number, number, number];
    fixedSelector: string;
    loadSelector: string;
  }) => Promise<void>;
  onToggleFeaOverlay: (show: boolean) => void;
  isFeaOverlayVisible: () => boolean;
  getPhysicsState?: () => { mode: PhysicsMode; paused: boolean };
  isStandalone: boolean;
}

export class TryPanel {
  private callbacks: TryPanelCallbacks;
  private subMode: "live" | "mujoco" = "live";
  private lastProjectId = "";
  private selectedPartId = "";
  private material = "PLA";
  private infillPercent = 40;
  private layerDirection: "xy" | "z" = "xy";
  private loadN = 50;
  private loadAxisKey = "-Z";
  private fixedSelector = "min_x";
  private loadSelector = "max_x";
  private crankRpm = 30;
  private durationS = 2.0;
  private busyMujoco = false;
  private busyFea = false;

  constructor(callbacks: TryPanelCallbacks) {
    this.callbacks = callbacks;
  }

  render(
    container: HTMLElement,
    project: ActiveProjectState | null,
    physicsMode: PhysicsMode,
    physicsPaused: boolean,
  ): void {
    if (!project) {
      container.innerHTML = `<div class="section-card" style="text-align:center;color:var(--muted-foreground);">Load or build a model first to run physics and stress tests.</div>`;
      return;
    }

    if (this.lastProjectId !== project.id) {
      this.lastProjectId = project.id;
      if (project.fea) {
        if (project.fea.partId) this.selectedPartId = project.fea.partId;
        if (project.fea.material) this.material = project.fea.material;
        if (typeof project.fea.infillPercent === "number" && Number.isFinite(project.fea.infillPercent)) {
          this.infillPercent = project.fea.infillPercent;
        }
        this.layerDirection = project.fea.layerDirection === "z" ? "z" : "xy";
      } else {
        this.selectedPartId = project.parts[0]?.id ?? "";
        this.layerDirection = "xy";
      }
    } else if (!this.selectedPartId && project.parts.length > 0) {
      this.selectedPartId = project.parts[0].id;
    }
    const fea = project.fea ?? null;
    const hasFrames = Boolean(project.physics?.mujocoFrames?.length);
    const feaVisible = this.callbacks.isFeaOverlayVisible();

    container.innerHTML = `
      <div class="section-card">
        <div class="section-header">
          <span class="section-title">Physics Sandbox</span>
          <span class="badge ${physicsMode === "live" ? "badge-ok" : physicsMode === "replay" ? "badge-info" : "badge-warn"}">
            ${physicsMode === "live" ? "60fps Live" : physicsMode === "replay" ? "MuJoCo" : "Idle"}
          </span>
        </div>

        <div class="mode-tabs" style="width:100%;">
          <button class="mode-tab ${this.subMode === "live" ? "active" : ""}" data-phys-tab="live" style="flex:1;">Desk (Live)</button>
          <button class="mode-tab ${this.subMode === "mujoco" ? "active" : ""}" data-phys-tab="mujoco" style="flex:1;">MuJoCo Replay</button>
        </div>

        ${
          this.subMode === "live"
            ? `
          <div style="font-size:11px;color:var(--muted-foreground);">
            Real-time <strong>cannon-es</strong> rigid-body desk sandbox. Click & drag parts directly in 3D to tug them.
          </div>
          <div class="btn-grid-3">
            <button class="btn btn-sm btn-primary" id="ph-drop">Drop</button>
            <button class="btn btn-sm" id="ph-tip">Tip</button>
            <button class="btn btn-sm" id="ph-push">Push</button>
          </div>
          <div class="btn-grid">
            <button class="btn btn-sm" id="ph-toggle">${physicsMode === "live" && !physicsPaused ? `${ICONS.pause} Pause` : `${ICONS.play} Play`}</button>
            <button class="btn btn-sm" id="ph-reset">${ICONS.reset} Reset</button>
          </div>
        `
            : `
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
            <label class="field-row">
              <span class="kpi-label">Duration (s)</span>
              <input class="text-input mono" id="mj-dur" type="number" min="0.5" max="10" step="0.5" value="${this.durationS}" />
            </label>
            <label class="field-row">
              <span class="kpi-label">Crank RPM</span>
              <input class="text-input mono" id="mj-rpm" type="number" min="-300" max="300" step="10" value="${this.crankRpm}" />
            </label>
          </div>
          <div class="btn-grid">
            ${
              this.callbacks.isStandalone
                ? `<button class="btn btn-sm" disabled title="Server required">Run Sim</button>`
                : `<button class="btn btn-sm btn-primary" id="mj-run" ${this.busyMujoco ? "disabled" : ""}>${this.busyMujoco ? "Running…" : "Run MuJoCo Sim"}</button>`
            }
            <button class="btn btn-sm" id="mj-play" ${hasFrames ? "" : "disabled"}>${ICONS.play} Replay (${project.physics?.mujocoFrames?.length ?? 0}f)</button>
          </div>
        `
        }
      </div>

      <div class="section-card">
        <div class="section-header">
          <span class="section-title">Stress Test (FEA)</span>
          ${
            fea
              ? `<button class="btn btn-sm" id="fea-toggle-btn">${feaVisible ? "Hide Map" : "Show Map"}</button>`
              : ""
          }
        </div>

        <label class="field-row">
          <span class="kpi-label">Part</span>
          <select class="select-input" id="fea-part">
            ${project.parts
              .map(
                (p) =>
                  `<option value="${esc(p.id)}" ${p.id === this.selectedPartId ? "selected" : ""}>${esc(p.name)}</option>`,
              )
              .join("")}
          </select>
        </label>

        <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
          <label class="field-row">
            <span class="kpi-label">Material</span>
            <select class="select-input" id="fea-mat">
              ${FEA_MATERIALS.map((mat) => `<option value="${mat}" ${mat === this.material ? "selected" : ""}>${mat}</option>`).join("")}
            </select>
          </label>
          <label class="field-row">
            <span class="kpi-label">Load (N)</span>
            <input class="text-input mono" id="fea-load-n" type="number" min="1" max="50000" step="5" value="${this.loadN}" />
          </label>
        </div>

        <div class="field-row">
          <div class="field-label-row">
            <span class="kpi-label">Infill %</span>
            <span class="mono" id="fea-infill-val" style="font-size:11px;">${this.infillPercent}%</span>
          </div>
          <input type="range" id="fea-infill" min="10" max="100" step="5" value="${this.infillPercent}" />
        </div>

        <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
          <label class="field-row">
            <span class="kpi-label">Fixed Face</span>
            <select class="select-input" id="fea-fixed">
              ${FACE_SELECTORS.map((f) => `<option value="${f.value}" ${f.value === this.fixedSelector ? "selected" : ""}>${f.label}</option>`).join("")}
            </select>
          </label>
          <label class="field-row">
            <span class="kpi-label">Load Face</span>
            <select class="select-input" id="fea-load-face">
              ${FACE_SELECTORS.map((f) => `<option value="${f.value}" ${f.value === this.loadSelector ? "selected" : ""}>${f.label}</option>`).join("")}
            </select>
          </label>
        </div>

        <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
          <label class="field-row">
            <span class="kpi-label">Load Axis</span>
            <select class="select-input" id="fea-axis">
              ${LOAD_AXES.map((a) => `<option value="${a.value}" ${a.value === this.loadAxisKey ? "selected" : ""}>${a.label}</option>`).join("")}
            </select>
          </label>
          <label class="field-row">
            <span class="kpi-label">Layer Dir</span>
            <select class="select-input" id="fea-layer-dir">
              <option value="xy" ${this.layerDirection === "xy" ? "selected" : ""}>XY (Flat)</option>
              <option value="z" ${this.layerDirection === "z" ? "selected" : ""}>Z (Vertical)</option>
            </select>
          </label>
        </div>

        ${
          this.callbacks.isStandalone
            ? `<button class="btn" disabled>Run Stress Test (Server Required)</button>`
            : `<button class="btn btn-primary" id="fea-run" ${this.busyFea || !project.parts.length ? "disabled" : ""}>${this.busyFea ? "Solving FEA Mesh…" : "Run Stress Test"}</button>`
        }

        ${fea ? renderFeaSummary(fea) : ""}
      </div>
    `;

    const rerenderLive = () => {
      const live = this.callbacks.getPhysicsState?.() ?? { mode: physicsMode, paused: physicsPaused };
      this.render(container, project, live.mode, live.paused);
    };

    // Bind events
    container.querySelectorAll<HTMLButtonElement>("[data-phys-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.subMode = btn.dataset.physTab as "live" | "mujoco";
        rerenderLive();
      });
    });

    container.querySelector("#ph-drop")?.addEventListener("click", () => this.callbacks.onDropTest());
    container.querySelector("#ph-tip")?.addEventListener("click", () => this.callbacks.onTipTest());
    container.querySelector("#ph-push")?.addEventListener("click", () => this.callbacks.onPushImpulse());
    container.querySelector("#ph-toggle")?.addEventListener("click", () => {
      if (physicsMode !== "live") this.callbacks.onStartLivePhysics();
      else this.callbacks.onTogglePause();
    });
    container.querySelector("#ph-reset")?.addEventListener("click", () => {
      this.callbacks.onStopPhysics();
    });

    container.querySelector("#mj-dur")?.addEventListener("change", (e) => {
      this.durationS = Math.max(0.5, Number((e.target as HTMLInputElement).value) || 2.0);
    });
    container.querySelector("#mj-rpm")?.addEventListener("change", (e) => {
      this.crankRpm = Number((e.target as HTMLInputElement).value) || 0;
    });
    container.querySelector("#mj-run")?.addEventListener("click", async () => {
      this.busyMujoco = true;
      rerenderLive();
      try {
        await this.callbacks.onRunMujoco({ durationS: this.durationS, crankRpm: this.crankRpm });
      } finally {
        this.busyMujoco = false;
        rerenderLive();
      }
    });
    container.querySelector("#mj-play")?.addEventListener("click", () => this.callbacks.onStartReplay());

    container.querySelector("#fea-part")?.addEventListener("change", (e) => {
      this.selectedPartId = (e.target as HTMLSelectElement).value;
    });
    container.querySelector("#fea-mat")?.addEventListener("change", (e) => {
      this.material = (e.target as HTMLSelectElement).value;
    });
    container.querySelector("#fea-load-n")?.addEventListener("change", (e) => {
      this.loadN = Math.max(1, Number((e.target as HTMLInputElement).value) || 50);
    });
    const infillEl = container.querySelector("#fea-infill") as HTMLInputElement | null;
    const infillVal = container.querySelector("#fea-infill-val");
    infillEl?.addEventListener("input", () => {
      this.infillPercent = Number(infillEl.value);
      if (infillVal) infillVal.textContent = `${this.infillPercent}%`;
    });
    container.querySelector("#fea-fixed")?.addEventListener("change", (e) => {
      this.fixedSelector = (e.target as HTMLSelectElement).value;
    });
    container.querySelector("#fea-load-face")?.addEventListener("change", (e) => {
      this.loadSelector = (e.target as HTMLSelectElement).value;
    });
    container.querySelector("#fea-axis")?.addEventListener("change", (e) => {
      this.loadAxisKey = (e.target as HTMLSelectElement).value;
    });
    container.querySelector("#fea-layer-dir")?.addEventListener("change", (e) => {
      this.layerDirection = (e.target as HTMLSelectElement).value === "z" ? "z" : "xy";
    });
    container.querySelector("#fea-toggle-btn")?.addEventListener("click", () => {
      this.callbacks.onToggleFeaOverlay(!this.callbacks.isFeaOverlayVisible());
      rerenderLive();
    });
    container.querySelector("#fea-run")?.addEventListener("click", async () => {
      const axis = LOAD_AXES.find((a) => a.value === this.loadAxisKey)?.vec ?? [0, 0, -1];
      this.busyFea = true;
      rerenderLive();
      try {
        await this.callbacks.onRunFea({
          partId: this.selectedPartId || project.parts[0].id,
          material: this.material,
          infillPercent: this.infillPercent,
          layerDirection: this.layerDirection,
          loadN: this.loadN,
          loadAxis: axis,
          fixedSelector: this.fixedSelector,
          loadSelector: this.loadSelector,
        });
      } finally {
        this.busyFea = false;
        rerenderLive();
      }
    });
  }
}

function renderFeaSummary(fea: FEAResult): string {
  const sf = fea.safetyFactor ?? 0;
  const sfBadge = sf >= 2.0 ? "badge-ok" : sf >= 1.2 ? "badge-warn" : "badge-err";
  const sfLabel = sf >= 2.0 ? "SAFE" : sf >= 1.2 ? "CAUTION" : "RISK";
  return `
    <div style="border-top:1px solid var(--border-subtle);padding-top:8px;display:flex;flex-direction:column;gap:7px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span class="badge ${sfBadge}">SF ${fmtNum(sf, 2)}× · ${sfLabel}</span>
        <span class="mono" style="font-size:10px;color:var(--muted-foreground);">${esc(fea.backend)}</span>
      </div>
      <div class="kpi-grid">
        <div class="kpi-tile">
          <div class="kpi-label">Peak σ (VM)</div>
          <div class="kpi-value">${fmtNum(fea.peakVonMisesMPa, 1)} MPa</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-label">Eff. Yield</div>
          <div class="kpi-value">${fmtNum(fea.effectiveYieldMPa, 1)} MPa</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-label">Deflection</div>
          <div class="kpi-value">${fmtNum(fea.maxDeflectionMm, 3)} mm</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-label">Infill / Dir</div>
          <div class="kpi-value">${fmtNum(fea.infillPercent, 0)}% ${esc(fea.layerDirection)}</div>
        </div>
      </div>
      ${
        fea.handCalc?.formula
          ? `<div style="padding:7px 8px;border-radius:6px;background:var(--input-bg);border:1px solid var(--border-subtle);font-size:11px;">
              <div style="font-weight:650;margin-bottom:2px;">Analytical Hand-Calc Cross-Check</div>
              <div class="mono" style="font-size:10.5px;color:var(--muted-foreground);">${esc(fea.handCalc.formula)}</div>
              <div class="mono" style="margin-top:3px;">σ = ${fmtNum(fea.handCalc.stressMPa, 1)} MPa · δ = ${fmtNum(fea.handCalc.deflectionMm, 3)} mm · Δ ${fmtNum(fea.handCalc.deltaPct, 1)}%</div>
            </div>`
          : ""
      }
      <div class="disclaimer-box">
        <strong>Safety Disclaimer:</strong> ${esc(
          fea.disclaimer ||
            "Estimate only — unverified linear static simulation. Single-part evaluation omits joints, tipping, impacts, creep, and full FDM anisotropy/infill. Physically test any load-bearing or safety-critical part.",
        )}
      </div>
    </div>
  `;
}
