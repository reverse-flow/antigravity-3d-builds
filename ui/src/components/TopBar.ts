import type { ActiveProjectState, ProjectSummary, StudioMode } from "../types";
import { esc } from "../utils/dom";
import { ICONS } from "../utils/icons";

export interface TopBarCallbacks {
  onSelectProject: (projectId: string) => void;
  onModeChange: (mode: StudioMode) => void;
  onRestoreVersion: (version: number) => void;
  onToggleTheme: () => void;
  onTogglePanel: () => void;
}

export class TopBar {
  private el: HTMLElement;
  private popoverEl: HTMLElement;
  private historyOpen = false;
  private callbacks: TopBarCallbacks;
  private lastProject: ActiveProjectState | null = null;

  constructor(container: HTMLElement, callbacks: TopBarCallbacks) {
    this.el = document.createElement("header");
    this.el.className = "topbar";
    container.appendChild(this.el);

    this.popoverEl = document.createElement("div");
    this.popoverEl.className = "popover-menu";
    this.popoverEl.style.display = "none";
    container.appendChild(this.popoverEl);

    this.callbacks = callbacks;
    document.addEventListener("click", (e) => {
      if (
        this.historyOpen &&
        !this.popoverEl.contains(e.target as Node) &&
        !(e.target as Element)?.closest?.("[data-history-toggle]")
      ) {
        this.historyOpen = false;
        this.popoverEl.style.display = "none";
      }
    });
  }

  render(opts: {
    projects: ProjectSummary[];
    activeProject: ActiveProjectState | null;
    mode: StudioMode;
    theme: "light" | "dark";
    panelOpen: boolean;
    isStandalone: boolean;
    isFileViewer: boolean;
    fileName?: string;
  }): void {
    this.lastProject = opts.activeProject;
    const proj = opts.activeProject;
    const optionsHtml = opts.projects.length
      ? opts.projects
          .map(
            (p) =>
              `<option value="${esc(p.id)}" ${p.id === proj?.id ? "selected" : ""}>${esc(p.name)}</option>`,
          )
          .join("")
      : `<option value="">${esc(proj?.name ?? "No project")}</option>`;

    this.el.innerHTML = `
      <div class="topbar-left">
        <div class="brand-mark" title="Antigravity 3D Builds Studio">
          ${ICONS.logo}
          <span class="brand-text">3D Builds</span>
        </div>
        ${
          opts.isFileViewer
            ? `<span class="badge badge-info">${esc(opts.fileName ?? "Viewer")}</span>`
            : `<select class="project-select" id="tb-project-select" aria-label="Active project">${optionsHtml}</select>
               ${
                 proj
                   ? `<button class="version-pill" data-history-toggle="1" id="tb-version-btn" title="Version history">v${proj.version}</button>`
                   : ""
               }`
        }
        ${opts.isStandalone ? `<span class="badge badge-ok" title="Offline standalone HTML snapshot">Offline</span>` : ""}
      </div>

      ${
        opts.isFileViewer
          ? `<div style="font-size:12px;color:var(--muted-foreground);">Read-only CAD File Viewer</div>`
          : `<nav class="mode-tabs" aria-label="Studio mode">
               <button class="mode-tab ${opts.mode === "design" ? "active" : ""}" data-mode="design">Design</button>
               <button class="mode-tab ${opts.mode === "try" ? "active" : ""}" data-mode="try">Try</button>
               <button class="mode-tab ${opts.mode === "build" ? "active" : ""}" data-mode="build">Build</button>
             </nav>`
      }

      <div class="topbar-right">
        ${
          !opts.isFileViewer && proj
            ? `<button class="icon-btn" data-history-toggle="1" id="tb-history-btn" title="Version history">${ICONS.history}</button>`
            : ""
        }
        <button class="icon-btn" id="tb-theme-btn" title="Toggle Light / Dark theme">
          ${opts.theme === "dark" ? ICONS.sun : ICONS.moon}
        </button>
        <button class="icon-btn ${opts.panelOpen ? "active" : ""}" id="tb-panel-btn" title="Toggle side panel">
          ${ICONS.panel}
        </button>
      </div>
    `;

    this.el.querySelector("#tb-project-select")?.addEventListener("change", (e) => {
      const id = (e.target as HTMLSelectElement).value;
      if (id) this.callbacks.onSelectProject(id);
    });
    this.el.querySelectorAll<HTMLButtonElement>("[data-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.callbacks.onModeChange(btn.dataset.mode as StudioMode);
      });
    });
    this.el.querySelector("#tb-theme-btn")?.addEventListener("click", () => {
      this.callbacks.onToggleTheme();
    });
    this.el.querySelector("#tb-panel-btn")?.addEventListener("click", () => {
      this.callbacks.onTogglePanel();
    });
    this.el.querySelectorAll("[data-history-toggle]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        this.historyOpen = !this.historyOpen;
        this.renderHistoryPopover();
      });
    });

    if (this.historyOpen) this.renderHistoryPopover();
  }

  private renderHistoryPopover(): void {
    if (!this.historyOpen || !this.lastProject) {
      this.popoverEl.style.display = "none";
      return;
    }
    const versions = [...(this.lastProject.versions ?? [])].sort((a, b) => b.version - a.version);
    this.popoverEl.style.display = "flex";
    this.popoverEl.innerHTML = `
      <div class="section-header" style="padding:2px 4px;">
        <span class="section-title">Version History</span>
        <span class="mono" style="font-size:10.5px;color:var(--muted-foreground);">v${this.lastProject.version} current</span>
      </div>
      ${
        versions.length === 0
          ? `<div style="font-size:11.5px;color:var(--muted-foreground);padding:6px;">No saved snapshots yet.</div>`
          : versions
              .map(
                (v) => `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px;border-radius:6px;background:var(--input-bg);border:1px solid var(--border-subtle);">
            <div style="min-width:0;">
              <div style="display:flex;align-items:center;gap:6px;">
                <span class="mono" style="font-weight:700;font-size:11.5px;">v${v.version}</span>
                <span class="mono" style="font-size:10px;color:var(--muted-foreground);">${(v.volumeMm3 / 1000).toFixed(2)} cm³</span>
              </div>
              <div style="font-size:11px;color:var(--muted-foreground);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(v.summary || v.timestamp)}</div>
            </div>
            ${
              v.version === this.lastProject!.version
                ? `<span class="badge badge-info">Now</span>`
                : `<button class="btn btn-sm" data-restore-v="${v.version}">Restore</button>`
            }
          </div>`,
              )
              .join("")
      }
    `;

    this.popoverEl.querySelectorAll<HTMLButtonElement>("[data-restore-v]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ver = Number(btn.dataset.restoreV);
        this.historyOpen = false;
        this.popoverEl.style.display = "none";
        this.callbacks.onRestoreVersion(ver);
      });
    });
  }
}
