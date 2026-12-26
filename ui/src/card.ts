import "./styles/theme.css";
import { StudioBridge, extractJsonPayload, type ToolResultEvent } from "./bridge";
import { esc, fmtNum } from "./utils/dom";
import { ICONS } from "./utils/icons";

interface SummaryPayload {
  projectId?: string;
  id?: string;
  name?: string;
  version?: number;
  partCount?: number;
  bbox?: { size?: [number, number, number] };
  bboxSizeMm?: [number, number, number];
  volumeMm3?: number;
  volumeCm3?: number;
  massG?: number;
  validSolids?: boolean;
  interferenceCount?: number;
  safetyFactor?: number | null;
  feaSafetyFactor?: number | null;
}

class SummaryCardApp {
  private bridge = new StudioBridge("3d-builds-card", { autoResize: true });
  private root: HTMLElement;
  private data: SummaryPayload | null = null;

  constructor(root: HTMLElement) {
    this.root = root;
    this.render();
    void this.boot();
  }

  private notifySizeSoon(): void {
    const push = () => {
      const card = this.root.querySelector(".summary-card") as HTMLElement | null;
      const h = Math.min(300, Math.max(120, Math.ceil((card?.scrollHeight ?? this.root.scrollHeight) + 4)));
      const w = Math.max(280, Math.ceil(window.innerWidth || 420));
      void this.bridge.sendSizeChanged(w, h);
    };
    window.setTimeout(push, 10);
    window.requestAnimationFrame(push);
  }

  private async boot(): Promise<void> {
    if (this.bridge.isStandalone) {
      const st = this.bridge.getStandaloneState();
      if (st?.activeProject) {
        const p = st.activeProject;
        this.data = {
          projectId: p.id,
          name: p.name,
          version: p.version,
          partCount: p.parts.length,
          volumeMm3: p.parts.reduce((s, x) => s + (x.volumeMm3 || 0), 0),
          massG: p.parts.reduce((s, x) => s + (x.massG || 0), 0),
          validSolids: p.metrics.validSolids,
          interferenceCount: p.metrics.interferenceCount,
          safetyFactor: p.fea?.safetyFactor ?? null,
        };
        this.render();
      }
      return;
    }

    await this.bridge.connect({
      onThemeChange: () => {
        this.notifySizeSoon();
      },
      onToolResult: (res) => this.handleToolResult(res),
    });
    // Guarantee size-changed emitted within 50ms of handshake
    this.notifySizeSoon();
  }

  private handleToolResult(res: ToolResultEvent): void {
    const payload = extractJsonPayload<SummaryPayload>(res);
    if (payload && (payload.name || payload.projectId || payload.partCount !== undefined)) {
      this.data = payload;
      this.render();
      this.notifySizeSoon();
    }
  }

  private async openInStudio(): Promise<void> {
    const pid = this.data?.projectId ?? this.data?.id;
    // Prefer sendMessage so Antigravity invokes cad_open_studio in the host and opens the aux_pane.
    if (this.bridge.getCapabilities().canSendMessage) {
      const ok = await this.bridge.sendMessage(
        pid ? `Open project "${pid}" in 3D Builds Studio.` : "Open 3D Builds Studio.",
      );
      if (ok) return;
    }
    if (this.bridge.getCapabilities().canCallServerTool) {
      try {
        await this.bridge.callTool("cad_open_studio", pid ? { project_id: pid } : {});
      } catch {
        // Ignore if host denies server tool call
      }
    }
  }

  private render(): void {
    const d = this.data;
    const volCm3 = d?.volumeCm3 ?? (d?.volumeMm3 !== undefined ? d.volumeMm3 / 1000 : null);
    const sz = d?.bboxSizeMm ?? d?.bbox?.size;
    const bboxStr = sz ? `${fmtNum(sz[0], 0)}×${fmtNum(sz[1], 0)}×${fmtNum(sz[2], 0)}` : "—";
    const valid = d ? (d.validSolids ?? true) && (d.interferenceCount ?? 0) === 0 : true;
    const sf = d?.safetyFactor ?? d?.feaSafetyFactor ?? null;

    this.root.innerHTML = `
      <div class="summary-card">
        <div class="summary-card-head">
          <div class="summary-card-title">
            <span style="width:18px;height:18px;color:var(--primary);display:inline-flex;flex-shrink:0;">${ICONS.logo}</span>
            <h2>${esc(d?.name ?? "3D Builds Model")}</h2>
            ${d?.version !== undefined ? `<span class="badge badge-info">v${d.version}</span>` : ""}
          </div>
          <span class="badge ${valid ? "badge-ok" : "badge-err"}">
            ${!d ? "Loading…" : !valid ? `${d.interferenceCount || 1} Issue` : "Valid"}
          </span>
        </div>

        <div class="summary-kpi-row">
          <div class="kpi-tile">
            <div class="kpi-label">Parts</div>
            <div class="kpi-value">${d?.partCount ?? "—"}</div>
          </div>
          <div class="kpi-tile">
            <div class="kpi-label">BBox (mm)</div>
            <div class="kpi-value" style="font-size:11.5px;">${esc(bboxStr)}</div>
          </div>
          <div class="kpi-tile">
            <div class="kpi-label">Volume</div>
            <div class="kpi-value">${volCm3 !== null ? `${fmtNum(volCm3, 1)} cm³` : "—"}</div>
          </div>
          <div class="kpi-tile">
            <div class="kpi-label">${sf !== null ? "FEA SF" : "Mass"}</div>
            <div class="kpi-value">${sf !== null ? `${fmtNum(sf, 2)}×` : d?.massG !== undefined ? `${fmtNum(d.massG, 1)} g` : "—"}</div>
          </div>
        </div>

        <div class="summary-card-foot">
          <span class="mono" style="font-size:11px;color:var(--muted-foreground);">
            ${d ? `${d.interferenceCount ?? 0} interference${(d.interferenceCount ?? 0) === 1 ? "" : "s"}` : "Waiting for model metrics"}
          </span>
          <button class="btn btn-primary btn-sm" id="open-studio-btn">Open in 3D Studio ${ICONS.external}</button>
        </div>
      </div>
    `;

    this.root.querySelector("#open-studio-btn")?.addEventListener("click", () => {
      void this.openInStudio();
    });
  }
}

const root = document.getElementById("card-root");
if (root) {
  new SummaryCardApp(root);
}
