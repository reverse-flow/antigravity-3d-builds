import "./styles/theme.css";
import { StudioBridge, extractFilePayload, extractJsonPayload, type ToolResultEvent } from "./bridge";
import {
  type ActiveProjectState,
  type ActiveTool,
  type DisplayMode,
  type ExportArtifactResult,
  type FEAResult,
  type FileViewerPayload,
  type PhysicsState,
  type PinRecord,
  type PrintBedLayout,
  type ProjectSummary,
  type StudioMode,
  type StudioState,
} from "./types";
import { TopBar } from "./components/TopBar";
import { DesignPanel } from "./components/DesignPanel";
import { TryPanel } from "./components/TryPanel";
import { BuildPanel } from "./components/BuildPanel";
import { SketchModal } from "./components/SketchModal";
import { FileViewerMode } from "./components/FileViewerMode";
import { CadScene, type CameraPreset } from "./viewer/scene";
import { CadTools } from "./viewer/tools";
import { FeaViewer } from "./viewer/fea_view";
import { PhysicsController } from "./viewer/physics";
import {
  buildBinaryStl,
  buildObjText,
  esc,
  fmtNum,
  showToast,
  slugify,
  triggerBlobDownload,
} from "./utils/dom";
import { ICONS } from "./utils/icons";

class StudioApp {
  private bridge = new StudioBridge("3d-builds-studio", { autoResize: false });
  private root: HTMLElement;
  private topBar!: TopBar;
  private viewportWrap!: HTMLElement;
  private sidePanel!: HTMLElement;
  private panelScroll!: HTMLElement;
  private toolbarAnchor!: HTMLElement;
  private statusStrip!: HTMLElement;
  private emptyOverlay!: HTMLElement;
  private replayBarEl!: HTMLElement;

  private cadScene!: CadScene;
  private cadTools!: CadTools;
  private feaViewer!: FeaViewer;
  private physics!: PhysicsController;

  private designPanel!: DesignPanel;
  private tryPanel!: TryPanel;
  private buildPanel!: BuildPanel;
  private sketchModal!: SketchModal;
  private fileViewer!: FileViewerMode;

  private projects: ProjectSummary[] = [];
  private activeProject: ActiveProjectState | null = null;
  private mode: StudioMode = "design";
  private displayMode: DisplayMode = "shaded";
  private activeTool: ActiveTool = "none";
  private panelOpen = true;
  private selectedPartId: string | null = null;
  private showBedOverlay = false;
  private showOverhang = false;
  private isFileViewer = false;
  private fileViewerOpening = false;
  private activeFile: FileViewerPayload | null = null;
  private isOrtho = false;

  constructor(root: HTMLElement) {
    this.root = root;
    this.buildShell();
    this.initControllers();
    void this.boot();
  }

  private buildShell(): void {
    this.root.innerHTML = "";
    this.root.className = "studio-shell";

    this.topBar = new TopBar(this.root, {
      onSelectProject: (pid) => void this.loadStudioState(pid),
      onModeChange: (m) => this.setMode(m),
      onRestoreVersion: (v) => void this.restoreVersion(v),
      onToggleTheme: () => {
        const next = this.bridge.toggleTheme();
        this.cadScene.applyTheme(next);
        this.renderTopBar();
      },
      onTogglePanel: () => {
        this.panelOpen = !this.panelOpen;
        this.sidePanel.classList.toggle("collapsed", !this.panelOpen);
        this.renderTopBar();
      },
    });

    const workspace = document.createElement("main");
    workspace.className = "workspace";
    this.root.appendChild(workspace);

    this.viewportWrap = document.createElement("section");
    this.viewportWrap.className = "viewport-wrap";
    workspace.appendChild(this.viewportWrap);

    const canvasHost = document.createElement("div");
    canvasHost.className = "viewport-canvas-host";
    this.viewportWrap.appendChild(canvasHost);

    // Top-left display mode & camera preset pill
    const pill = document.createElement("div");
    pill.className = "vp-pill-top-left";
    pill.id = "vp-display-pill";
    pill.innerHTML = `
      <button class="vp-btn active" data-disp="shaded">Shaded</button>
      <button class="vp-btn" data-disp="edges">Edges</button>
      <button class="vp-btn" data-disp="wireframe">Wire</button>
      <button class="vp-btn" data-disp="xray">X-Ray</button>
      <span class="vp-sep"></span>
      <button class="vp-btn" id="vp-proj-btn" title="Toggle Perspective / Orthographic">Persp</button>
      <span class="vp-sep"></span>
      <button class="vp-btn" data-cam="iso">Iso</button>
      <button class="vp-btn" data-cam="front">Front</button>
      <button class="vp-btn" data-cam="top">Top</button>
      <button class="vp-btn" data-cam="right">Right</button>
      <button class="vp-btn" data-cam="fit" title="Fit view">${ICONS.fit}</button>
    `;
    this.viewportWrap.appendChild(pill);

    // Interactive ViewCube
    const vcWrap = document.createElement("div");
    vcWrap.className = "viewcube-wrap";
    vcWrap.innerHTML = `
      <div class="viewcube-cube" id="viewcube-cube">
        <div class="vc-face vc-front" data-cam="front">Front</div>
        <div class="vc-face vc-back" data-cam="back">Back</div>
        <div class="vc-face vc-right" data-cam="right">Right</div>
        <div class="vc-face vc-left" data-cam="left">Left</div>
        <div class="vc-face vc-top" data-cam="top">Top</div>
        <div class="vc-face vc-bottom" data-cam="bottom">Bot</div>
      </div>
    `;
    this.viewportWrap.appendChild(vcWrap);
    const vcCube = vcWrap.querySelector("#viewcube-cube") as HTMLElement;

    // Empty state overlay
    this.emptyOverlay = document.createElement("div");
    this.emptyOverlay.className = "empty-overlay";
    this.emptyOverlay.innerHTML = `
      <div class="empty-card">
        <div style="width:36px;height:36px;margin:0 auto 10px;color:var(--primary);">${ICONS.logo}</div>
        <div style="font-weight:650;font-size:14px;margin-bottom:5px;">3D Builds Studio Ready</div>
        <div style="font-size:12px;color:var(--muted-foreground);">Ask Antigravity to design a parametric 3D model, import a STEP/STL/3MF file, or click <strong>Edit by Hand</strong> to sketch a 2D profile.</div>
      </div>
    `;
    this.viewportWrap.appendChild(this.emptyOverlay);

    // FEA legend container
    const feaLegendHost = document.createElement("div");
    feaLegendHost.className = "fea-legend";
    feaLegendHost.style.display = "none";
    this.viewportWrap.appendChild(feaLegendHost);

    // Status strip bottom-left
    this.statusStrip = document.createElement("div");
    this.statusStrip.className = "vp-status mono";
    this.viewportWrap.appendChild(this.statusStrip);

    // Bottom center toolbar + tool drawer + replay bar
    this.toolbarAnchor = document.createElement("div");
    this.toolbarAnchor.className = "vp-toolbar-anchor";
    this.replayBarEl = document.createElement("div");
    this.replayBarEl.className = "replay-bar";
    this.replayBarEl.style.display = "none";
    this.toolbarAnchor.appendChild(this.replayBarEl);
    const drawerMount = document.createElement("div");
    drawerMount.id = "vp-tool-drawer";
    this.toolbarAnchor.appendChild(drawerMount);
    const toolbar = document.createElement("div");
    toolbar.className = "vp-toolbar";
    toolbar.id = "vp-toolbar";
    toolbar.innerHTML = `
      <button class="tool-btn" data-tool="measure" title="Measure distance">${ICONS.ruler}<span>Measure</span></button>
      <button class="tool-btn" data-tool="section" title="Section plane">${ICONS.scissors}<span>Section</span></button>
      <button class="tool-btn" data-tool="explode" title="Explode assembly">${ICONS.explode}<span>Explode</span></button>
      <button class="tool-btn" data-tool="change" title="Pin or circle to edit">${ICONS.pin}<span>Change</span></button>
    `;
    this.toolbarAnchor.appendChild(toolbar);
    this.viewportWrap.appendChild(this.toolbarAnchor);

    // Right side panel
    this.sidePanel = document.createElement("aside");
    this.sidePanel.className = "side-panel";
    this.panelScroll = document.createElement("div");
    this.panelScroll.className = "panel-scroll";
    this.sidePanel.appendChild(this.panelScroll);
    workspace.appendChild(this.sidePanel);

    // Initialize 3D scene & overlays
    this.cadScene = new CadScene(canvasHost, vcCube);
    this.feaViewer = new FeaViewer(this.cadScene, feaLegendHost);
    this.feaViewer.setOnVisibilityChange(() => {
      if (this.mode === "try" && !this.isFileViewer) this.renderSidePanel();
    });
    this.physics = new PhysicsController(this.cadScene);

    this.cadScene.setOnSelectPart((pid) => {
      this.selectedPartId = pid;
      this.cadScene.setSelectedPart(pid);
      if (this.mode === "design" && !this.isFileViewer) this.renderSidePanel();
    });

    // Wire viewport buttons
    pill.querySelectorAll<HTMLButtonElement>("[data-disp]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.displayMode = btn.dataset.disp as DisplayMode;
        pill.querySelectorAll("[data-disp]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        this.cadScene.setDisplayMode(this.displayMode);
      });
    });

    pill.querySelector("#vp-proj-btn")?.addEventListener("click", (e) => {
      this.isOrtho = this.cadScene.toggleProjection();
      (e.currentTarget as HTMLButtonElement).textContent = this.isOrtho ? "Ortho" : "Persp";
      (e.currentTarget as HTMLButtonElement).classList.toggle("active", this.isOrtho);
    });

    this.viewportWrap.querySelectorAll<HTMLElement>("[data-cam]").forEach((el) => {
      el.addEventListener("click", () => {
        this.cadScene.setCameraPreset(el.dataset.cam as CameraPreset, true);
      });
    });

    toolbar.querySelectorAll<HTMLButtonElement>("[data-tool]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const t = btn.dataset.tool as ActiveTool;
        this.setActiveTool(this.activeTool === t ? "none" : t);
      });
    });
  }

  private initControllers(): void {
    this.cadTools = new CadTools(this.cadScene, this.viewportWrap, {
      onSavePin: async (pin) => this.savePin(pin),
      onSendPinToChat: async (pin) => this.sendPinToChat(pin),
      canSendMessage: () => this.bridge.getCapabilities().canSendMessage,
    });

    this.physics.setOnReplayTick((t, dur) => {
      const scrub = this.replayBarEl.querySelector("#rp-scrub") as HTMLInputElement | null;
      const lbl = this.replayBarEl.querySelector("#rp-time");
      if (scrub) scrub.value = String(t);
      if (lbl) lbl.textContent = `${t.toFixed(2)} / ${dur.toFixed(2)}s`;
    });

    this.sketchModal = new SketchModal({
      isStandalone: this.bridge.isStandalone,
      onSaveSketch: async (sketch, extrudeMm) => {
        if (!this.activeProject) {
          showToast("Create or open a project before extruding a sketch", "error");
          return;
        }
        try {
          const state = await this.bridge.callTool<StudioState>("app_save_sketch", {
            project_id: this.activeProject.id,
            sketch,
            extrude_mm: extrudeMm,
          });
          this.applyStudioState(state, Boolean(extrudeMm));
          showToast(`Saved sketch "${sketch.name}"`, "ok");
        } catch (err) {
          showToast(`Sketch save failed: ${(err as Error).message}`, "error");
        }
      },
    });

    this.designPanel = new DesignPanel({
      isStandalone: this.bridge.isStandalone,
      onUpdateParams: async (updates) => {
        if (!this.activeProject) return;
        if (Object.keys(updates).length === 0) {
          await this.loadStudioState(this.activeProject.id);
          return;
        }
        try {
          const state = await this.bridge.callTool<StudioState>("app_update_params", {
            project_id: this.activeProject.id,
            updates,
          });
          this.applyStudioState(state, false);
        } catch (err) {
          showToast(`Param update failed: ${(err as Error).message}`, "error");
        }
      },
      onTogglePartVisibility: (pid, vis) => {
        const part = this.activeProject?.parts.find((p) => p.id === pid);
        if (part) part.visible = vis;
        this.cadScene.setPartVisibility(pid, vis);
        this.renderSidePanel();
      },
      onSelectPart: (pid) => {
        this.selectedPartId = pid;
        this.cadScene.setSelectedPart(pid);
        this.renderSidePanel();
      },
      onFocusPin: (pin) => {
        this.cadScene.focusPoint(pin.position, pin.normal);
      },
      onOpenSketcher: () => this.sketchModal.open(),
      onRestoreVersion: (v) => void this.restoreVersion(v),
    });

    this.tryPanel = new TryPanel({
      isStandalone: this.bridge.isStandalone,
      onStartLivePhysics: () => {
        this.feaViewer.setVisible(false);
        this.physics.startLive();
        this.renderReplayBar();
        this.renderSidePanel();
      },
      onStopPhysics: () => {
        this.physics.stop();
        this.renderReplayBar();
        this.renderSidePanel();
      },
      onTogglePause: () => {
        this.physics.togglePause();
        this.renderReplayBar();
        this.renderSidePanel();
      },
      onResetPhysics: () => {
        this.physics.reset();
        this.renderReplayBar();
      },
      onDropTest: () => {
        this.feaViewer.setVisible(false);
        this.physics.dropTest();
        this.renderSidePanel();
      },
      onTipTest: () => {
        this.feaViewer.setVisible(false);
        this.physics.tipTest();
        this.renderSidePanel();
      },
      onPushImpulse: () => {
        this.feaViewer.setVisible(false);
        this.physics.pushImpulse();
        this.renderSidePanel();
      },
      onRunMujoco: async ({ durationS, crankRpm }) => {
        if (!this.activeProject) return;
        try {
          const phys = await this.bridge.callTool<PhysicsState>("app_run_mujoco_replay", {
            project_id: this.activeProject.id,
            duration_s: durationS,
            crank_rpm: crankRpm,
          });
          this.activeProject.physics = phys;
          this.physics.setPhysicsState(phys);
          this.feaViewer.setVisible(false);
          if (this.physics.startReplay()) {
            this.renderReplayBar();
            showToast(`MuJoCo simulation ready (${phys.mujocoFrames?.length ?? 0} frames)`, "ok");
          }
        } catch (err) {
          showToast(`MuJoCo sim failed: ${(err as Error).message}`, "error");
        }
      },
      onStartReplay: () => {
        this.feaViewer.setVisible(false);
        if (this.physics.startReplay()) {
          this.renderReplayBar();
          this.renderSidePanel();
        }
      },
      onRunFea: async (opts) => {
        if (!this.activeProject) return;
        try {
          const fea = await this.bridge.callTool<FEAResult>("app_run_stress_preset", {
            project_id: this.activeProject.id,
            part_id: opts.partId,
            material: opts.material,
            infill_percent: opts.infillPercent,
            layer_direction: opts.layerDirection,
            load_n: opts.loadN,
            load_axis: opts.loadAxis,
            fixed_selector: opts.fixedSelector,
            load_selector: opts.loadSelector,
          });
          this.activeProject.fea = fea;
          this.physics.stop();
          this.renderReplayBar();
          this.feaViewer.loadResult(fea, true);
          showToast(`FEA complete · SF ${fmtNum(fea.safetyFactor, 2)}×`, fea.safetyFactor >= 1.5 ? "ok" : "info");
        } catch (err) {
          showToast(`FEA failed: ${(err as Error).message}`, "error");
        }
      },
      onToggleFeaOverlay: (show) => {
        this.feaViewer.setVisible(show);
      },
      isFeaOverlayVisible: () => this.feaViewer.isVisible(),
      getPhysicsState: () => ({ mode: this.physics.getMode(), paused: this.physics.isPaused() }),
    });

    this.buildPanel = new BuildPanel({
      isStandalone: this.bridge.isStandalone,
      onPackBed: async ({ printerId, autoOrient, gapMm }) => {
        if (!this.activeProject) return;
        try {
          const layout = await this.bridge.callTool<PrintBedLayout>("app_pack_bed", {
            project_id: this.activeProject.id,
            printer_id: printerId,
            auto_orient: autoOrient,
            gap_mm: gapMm,
          });
          this.activeProject.printBed = layout;
          this.showBedOverlay = true;
          this.cadScene.setPrintBedOverlay(layout, true);
          showToast(
            layout.fits
              ? `Packed onto ${layout.printerName}`
              : `Overflow warning on ${layout.printerName}`,
            layout.fits ? "ok" : "error",
          );
        } catch (err) {
          showToast(`Print bed pack failed: ${(err as Error).message}`, "error");
        }
      },
      onToggleBedOverlay: (show) => {
        this.showBedOverlay = show;
        this.cadScene.setPrintBedOverlay(this.activeProject?.printBed ?? null, show);
      },
      onToggleOverhang: (show) => {
        this.showOverhang = show;
        this.cadScene.setOverhangHighlight(show);
      },
      onExportFormat: async (fmt) => this.handleExport(fmt),
      onGenerateDrawing: async (fmt) => this.handleGenerateDrawing(fmt),
      onMarkPlanUpdated: async () => {
        if (!this.activeProject) return;
        try {
          await this.bridge.callTool("app_mark_plan_updated", {
            project_id: this.activeProject.id,
          });
          if (this.activeProject.buildPlan) {
            this.activeProject.buildPlan.stale = false;
          }
          showToast("Build plan marked up to date", "ok");
          this.renderSidePanel();
        } catch (err) {
          showToast(`Failed to update plan: ${(err as Error).message}`, "error");
        }
      },
      onHighlightStepParts: (_sn, ids) => {
        this.cadScene.setHighlightedParts(ids.length ? ids : null);
      },
      isBedOverlayVisible: () => this.showBedOverlay,
      isOverhangVisible: () => this.showOverhang,
    });

    this.fileViewer = new FileViewerMode(this.bridge, {
      onLoadedProject: (proj, file) => {
        this.isFileViewer = true;
        this.activeFile = file;
        this.activeProject = proj;
        this.cadScene.loadParts(proj.parts, true);
        this.emptyOverlay.style.display = proj.parts.length ? "none" : "flex";
        this.renderTopBar();
        this.renderStatusStrip();
        this.renderSidePanel();
      },
      onImportAsProject: async (projectId) => {
        this.isFileViewer = false;
        this.activeFile = null;
        await this.loadStudioState(projectId);
      },
    });
  }

  private async boot(): Promise<void> {
    if (this.bridge.isStandalone) {
      const state = this.bridge.getStandaloneState();
      if (state) {
        this.applyStudioState(state, true);
      } else {
        this.renderAll();
      }
      return;
    }

    await this.bridge.connect({
      onThemeChange: (theme) => {
        this.cadScene.applyTheme(theme);
        this.renderTopBar();
      },
      onCapabilitiesChange: () => {
        this.renderTopBar();
      },
      onToolResult: (res) => {
        void this.handleToolResult(res);
      },
    });

    // Cold-start fallback: wait one tick so an immediate toolresult (e.g. cad_view_file) wins first
    this.renderAll();
    window.setTimeout(() => {
      if (
        !this.activeProject &&
        !this.isFileViewer &&
        !this.fileViewerOpening &&
        this.bridge.getCapabilities().canCallServerTool
      ) {
        void this.loadStudioState();
      }
    }, 80);
  }

  private async handleToolResult(res: ToolResultEvent): Promise<void> {
    const filePayload = extractFilePayload(res);
    if (filePayload) {
      this.fileViewerOpening = true;
      try {
        await this.fileViewer.openFile(filePayload);
      } catch (err) {
        showToast(`Failed to open file: ${(err as Error).message}`, "error");
      } finally {
        this.fileViewerOpening = false;
      }
      return;
    }

    const data = extractJsonPayload<Record<string, unknown>>(res);
    if (data && "activeProject" in data && "projects" in data) {
      this.applyStudioState(data as unknown as StudioState, !this.activeProject);
      return;
    }

    const pid =
      typeof data?.projectId === "string"
        ? data.projectId
        : typeof data?.id === "string"
          ? data.id
          : undefined;
    if (pid) {
      await this.loadStudioState(pid);
    } else if (!this.activeProject) {
      await this.loadStudioState();
    }
  }

  private async loadStudioState(projectId?: string): Promise<void> {
    if (this.bridge.isStandalone || !this.bridge.getCapabilities().canCallServerTool) return;
    try {
      const state = await this.bridge.callTool<StudioState>(
        "app_get_studio_state",
        projectId ? { project_id: projectId } : {},
      );
      const isNewProj = state.activeProject?.id !== this.activeProject?.id;
      this.applyStudioState(state, isNewProj);
    } catch (err) {
      showToast(`Could not load studio state: ${(err as Error).message}`, "error");
    }
  }

  private applyStudioState(state: StudioState, fitCamera: boolean): void {
    const prevId = this.activeProject?.id;
    this.projects = state.projects ?? [];
    this.activeProject = state.activeProject ?? null;
    this.isFileViewer = false;

    const proj = this.activeProject;
    this.emptyOverlay.style.display = proj && proj.parts.length > 0 ? "none" : "flex";

    if (proj) {
      if (proj.id !== prevId && this.physics.getMode() !== "idle") {
        this.physics.stop();
      }
      this.cadScene.loadParts(proj.parts, fitCamera || proj.id !== prevId);
      this.cadTools.setExplode(0);
      if (this.activeTool === "explode") this.renderToolDrawer();
      this.cadScene.setPinMarkers(proj.pins ?? []);
      this.physics.setPhysicsState(proj.physics ?? null);
      if (proj.printBed) {
        this.cadScene.setPrintBedOverlay(proj.printBed, this.showBedOverlay);
      }
      if (proj.fea) {
        // Auto-display FEA heatmap in standalone demos when a result is pre-baked
        const autoShowFea = this.bridge.isStandalone && this.mode === "try";
        this.feaViewer.loadResult(proj.fea, autoShowFea);
      } else {
        this.feaViewer.loadResult(null, false);
      }
    } else {
      if (this.physics.getMode() !== "idle") this.physics.stop();
      this.cadScene.loadParts([], false);
      this.cadTools.setExplode(0);
      this.cadScene.setPinMarkers([]);
      this.feaViewer.loadResult(null, false);
    }

    this.renderAll();
  }

  private async restoreVersion(version: number): Promise<void> {
    if (!this.activeProject || this.bridge.isStandalone) return;
    try {
      const state = await this.bridge.callTool<StudioState>("app_restore_version", {
        project_id: this.activeProject.id,
        version,
      });
      this.applyStudioState(state, false);
      showToast(`Restored to v${version}`, "ok");
    } catch (err) {
      showToast(`Restore failed: ${(err as Error).message}`, "error");
    }
  }

  private async savePin(pin: PinRecord): Promise<void> {
    if (!this.activeProject) return;
    this.activeProject.pins = [...(this.activeProject.pins ?? []), pin];
    this.cadScene.setPinMarkers(this.activeProject.pins);
    this.renderSidePanel();

    if (!this.bridge.isStandalone && this.bridge.getCapabilities().canCallServerTool) {
      try {
        await this.bridge.callTool("app_save_pin", {
          project_id: this.activeProject.id,
          pin,
        });
        showToast("Pin saved", "ok");
      } catch (err) {
        showToast(`Failed to persist pin: ${(err as Error).message}`, "error");
      }
    }
  }

  private async sendPinToChat(pin: PinRecord): Promise<void> {
    if (!this.activeProject) return;
    const msg =
      `3D Edit Request for project "${this.activeProject.name}" (${this.activeProject.id}):\n` +
      `- Part: ${pin.partId || "assembly"}\n` +
      `- Position (mm): [${pin.position.map((n) => n.toFixed(2)).join(", ")}]\n` +
      `- Surface normal: [${pin.normal.map((n) => n.toFixed(3)).join(", ")}]\n` +
      `${pin.lasso ? `- Marked region: freehand lasso (${pin.lasso.length} pts)\n` : ""}` +
      `- Requested change: ${pin.comment}`;

    await this.bridge.updateModelContext(msg, {
      projectId: this.activeProject.id,
      pin: {
        id: pin.id,
        partId: pin.partId,
        position: pin.position,
        normal: pin.normal,
        comment: pin.comment,
      },
    });
    const ok = await this.bridge.sendMessage(msg);
    if (ok) showToast("Sent edit pin to chat", "ok");
  }

  private async handleExport(format: string): Promise<void> {
    if (!this.activeProject) return;
    const baseName = slugify(this.activeProject.name || this.activeProject.id);

    // Client-side Blob downloads for Standalone Mode (and fallback formats)
    if (this.bridge.isStandalone) {
      if (format === "stl") {
        const bytes = buildBinaryStl(this.activeProject.parts);
        const ab = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer;
        triggerBlobDownload(new Blob([ab], { type: "model/stl" }), `${baseName}.stl`);
        showToast(`Downloaded ${baseName}.stl`, "ok");
      } else if (format === "obj") {
        const txt = buildObjText(this.activeProject.parts);
        triggerBlobDownload(new Blob([txt], { type: "model/obj" }), `${baseName}.obj`);
        showToast(`Downloaded ${baseName}.obj`, "ok");
      } else if (format === "json") {
        const txt = JSON.stringify(this.activeProject, null, 2);
        triggerBlobDownload(new Blob([txt], { type: "application/json" }), `${baseName}.json`);
        showToast(`Downloaded ${baseName}.json`, "ok");
      }
      return;
    }

    try {
      const artifact = await this.bridge.callTool<ExportArtifactResult>("app_export_artifact", {
        project_id: this.activeProject.id,
        format,
      });
      await this.bridge.downloadArtifact(artifact);
      showToast(`Exported ${artifact.filename}`, "ok");
    } catch (err) {
      showToast(`Export (${format}) failed: ${(err as Error).message}`, "error");
    }
  }

  private async handleGenerateDrawing(fmt: "pdf" | "dxf"): Promise<void> {
    if (!this.activeProject || this.bridge.isStandalone) return;
    try {
      const artifact = await this.bridge.callTool<ExportArtifactResult>("app_export_artifact", {
        project_id: this.activeProject.id,
        format: fmt,
      });
      await this.bridge.downloadArtifact(artifact);
      await this.loadStudioState(this.activeProject.id);
      showToast(`Generated & downloaded ${artifact.filename}`, "ok");
    } catch (err) {
      showToast(`Drawing failed: ${(err as Error).message}`, "error");
    }
  }

  private setMode(mode: StudioMode): void {
    this.mode = mode;
    if (mode !== "build") {
      this.cadScene.setHighlightedParts(null);
    }
    if (mode !== "try" && this.physics.getMode() !== "idle") {
      this.physics.stop();
      this.renderReplayBar();
    }
    this.renderTopBar();
    this.renderSidePanel();
  }

  private setActiveTool(tool: ActiveTool): void {
    this.activeTool = tool;
    this.cadTools.setActiveTool(tool);
    this.toolbarAnchor.querySelectorAll<HTMLButtonElement>("[data-tool]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tool === tool);
    });
    this.renderToolDrawer();
  }

  private renderToolDrawer(): void {
    const mount = this.toolbarAnchor.querySelector("#vp-tool-drawer") as HTMLElement;
    if (this.activeTool === "none") {
      mount.innerHTML = "";
      return;
    }

    if (this.activeTool === "measure") {
      const unit = this.cadTools.getMeasureUnit();
      mount.innerHTML = `
        <div class="tool-drawer">
          <span style="color:var(--muted-foreground);">Click 2 points or vertices</span>
          <button class="btn btn-sm ${unit === "mm" ? "btn-primary" : ""}" id="tm-mm">mm</button>
          <button class="btn btn-sm ${unit === "in" ? "btn-primary" : ""}" id="tm-in">in</button>
          <button class="btn btn-sm" id="tm-clear">Clear</button>
        </div>
      `;
      mount.querySelector("#tm-mm")?.addEventListener("click", () => {
        this.cadTools.setMeasureUnit("mm");
        this.renderToolDrawer();
      });
      mount.querySelector("#tm-in")?.addEventListener("click", () => {
        this.cadTools.setMeasureUnit("in");
        this.renderToolDrawer();
      });
      mount.querySelector("#tm-clear")?.addEventListener("click", () => this.cadTools.clearMeasure());
      return;
    }

    if (this.activeTool === "section") {
      const st = this.cadTools.getSectionState();
      mount.innerHTML = `
        <div class="tool-drawer">
          <button class="btn btn-sm ${st.axis === "x" ? "btn-primary" : ""}" data-sec-ax="x">X</button>
          <button class="btn btn-sm ${st.axis === "y" ? "btn-primary" : ""}" data-sec-ax="y">Y</button>
          <button class="btn btn-sm ${st.axis === "z" ? "btn-primary" : ""}" data-sec-ax="z">Z</button>
          <input type="range" id="ts-range" min="0" max="1" step="0.01" value="${st.ratio}" style="width:120px;" />
          <button class="btn btn-sm ${st.flip ? "btn-primary" : ""}" id="ts-flip">Flip</button>
          <button class="btn btn-sm" id="ts-clear">Reset</button>
        </div>
      `;
      mount.querySelectorAll<HTMLButtonElement>("[data-sec-ax]").forEach((b) => {
        b.addEventListener("click", () => {
          this.cadTools.setSectionState(b.dataset.secAx as "x" | "y" | "z", st.ratio, st.flip);
          this.renderToolDrawer();
        });
      });
      mount.querySelector("#ts-range")?.addEventListener("input", (e) => {
        const cur = this.cadTools.getSectionState();
        this.cadTools.setSectionState(cur.axis, Number((e.target as HTMLInputElement).value), cur.flip);
      });
      mount.querySelector("#ts-flip")?.addEventListener("click", () => {
        const cur = this.cadTools.getSectionState();
        this.cadTools.setSectionState(cur.axis, cur.ratio, !cur.flip);
        this.renderToolDrawer();
      });
      mount.querySelector("#ts-clear")?.addEventListener("click", () => {
        this.cadTools.clearSectionPlane();
        this.setActiveTool("none");
      });
      return;
    }

    if (this.activeTool === "explode") {
      const val = Math.round(this.cadTools.getExplode() * 100);
      mount.innerHTML = `
        <div class="tool-drawer">
          <span>Explode</span>
          <input type="range" id="te-range" min="0" max="100" step="1" value="${val}" style="width:140px;" />
          <span class="mono" id="te-val" style="min-width:34px;">${val}%</span>
          <button class="btn btn-sm" id="te-zero">0%</button>
        </div>
      `;
      const lbl = mount.querySelector("#te-val");
      const range = mount.querySelector("#te-range") as HTMLInputElement;
      range.addEventListener("input", () => {
        const pct = Number(range.value);
        if (lbl) lbl.textContent = `${pct}%`;
        this.cadTools.setExplode(pct / 100);
      });
      mount.querySelector("#te-zero")?.addEventListener("click", () => {
        range.value = "0";
        if (lbl) lbl.textContent = "0%";
        this.cadTools.setExplode(0);
      });
      return;
    }

    if (this.activeTool === "change") {
      const sub = this.cadTools.getChangeSubMode();
      mount.innerHTML = `
        <div class="tool-drawer">
          <button class="btn btn-sm ${sub === "pin" ? "btn-primary" : ""}" id="tc-pin">Click Pin</button>
          <button class="btn btn-sm ${sub === "lasso" ? "btn-primary" : ""}" id="tc-lasso">Circle / Lasso</button>
          <span style="color:var(--muted-foreground);">${sub === "pin" ? "Click model surface" : "Draw around region"}</span>
        </div>
      `;
      mount.querySelector("#tc-pin")?.addEventListener("click", () => {
        this.cadTools.setChangeSubMode("pin");
        this.renderToolDrawer();
      });
      mount.querySelector("#tc-lasso")?.addEventListener("click", () => {
        this.cadTools.setChangeSubMode("lasso");
        this.renderToolDrawer();
      });
    }
  }

  private renderReplayBar(): void {
    if (this.physics.getMode() !== "replay") {
      this.replayBarEl.style.display = "none";
      return;
    }
    const dur = this.physics.getReplayDuration();
    const cur = this.physics.getReplayTime();
    const playing = this.physics.isReplayPlaying();

    const speed = this.physics.getReplaySpeed();
    this.replayBarEl.style.display = "flex";
    this.replayBarEl.innerHTML = `
      <button class="icon-btn" id="rp-play-btn" style="height:24px;min-width:24px;padding:0;">${playing ? ICONS.pause : ICONS.play}</button>
      <input type="range" id="rp-scrub" min="0" max="${dur || 1}" step="0.01" value="${cur}" style="flex:1;" />
      <span class="mono" id="rp-time" style="white-space:nowrap;">${cur.toFixed(2)} / ${dur.toFixed(2)}s</span>
      <select class="select-input mono" id="rp-speed" style="width:58px;height:22px;font-size:10.5px;">
        <option value="0.25" ${speed === 0.25 ? "selected" : ""}>0.25×</option>
        <option value="0.5" ${speed === 0.5 ? "selected" : ""}>0.5×</option>
        <option value="1" ${speed === 1 ? "selected" : ""}>1×</option>
        <option value="2" ${speed === 2 ? "selected" : ""}>2×</option>
      </select>
    `;

    this.replayBarEl.querySelector("#rp-play-btn")?.addEventListener("click", () => {
      this.physics.setReplayPlaying(!this.physics.isReplayPlaying());
      this.renderReplayBar();
    });
    this.replayBarEl.querySelector("#rp-scrub")?.addEventListener("input", (e) => {
      this.physics.seekReplay(Number((e.target as HTMLInputElement).value));
    });
    this.replayBarEl.querySelector("#rp-speed")?.addEventListener("change", (e) => {
      this.physics.setReplaySpeed(Number((e.target as HTMLSelectElement).value));
    });
  }

  private renderTopBar(): void {
    this.topBar.render({
      projects: this.projects,
      activeProject: this.activeProject,
      mode: this.mode,
      theme: this.bridge.getTheme(),
      panelOpen: this.panelOpen,
      isStandalone: this.bridge.isStandalone,
      isFileViewer: this.isFileViewer,
      fileName: this.activeFile?.name,
    });
  }

  private renderStatusStrip(): void {
    const p = this.activeProject;
    if (!p || !p.parts.length) {
      this.statusStrip.innerHTML = `<span class="status-dot warn"></span><span>Empty</span>`;
      return;
    }
    const box = this.cadScene.getAssemblyBox();
    const sx = box.max.x - box.min.x;
    const sy = box.max.y - box.min.y;
    const sz = box.max.z - box.min.z;
    const valid = p.metrics.validSolids && p.metrics.interferenceCount === 0;
    this.statusStrip.innerHTML = `
      <span class="status-dot ${valid ? "" : "err"}"></span>
      <span>${p.parts.length} part${p.parts.length === 1 ? "" : "s"} · ${esc(fmtNum(sx, 1))}×${esc(fmtNum(sy, 1))}×${esc(fmtNum(sz, 1))} mm</span>
      ${p.metrics.interferenceCount > 0 ? `<span style="color:var(--destructive);font-weight:700;">${p.metrics.interferenceCount} clash</span>` : ""}
    `;
  }

  private renderSidePanel(): void {
    if (this.isFileViewer) {
      this.fileViewer.renderPanel(this.panelScroll, this.activeProject);
      return;
    }
    if (this.mode === "design") {
      this.designPanel.render(this.panelScroll, this.activeProject, this.selectedPartId);
    } else if (this.mode === "try") {
      this.tryPanel.render(
        this.panelScroll,
        this.activeProject,
        this.physics.getMode(),
        this.physics.isPaused(),
      );
    } else {
      this.buildPanel.render(this.panelScroll, this.activeProject);
    }
  }

  private renderAll(): void {
    this.renderTopBar();
    this.renderStatusStrip();
    this.renderSidePanel();
    this.renderReplayBar();
  }
}

const appRoot = document.getElementById("app");
if (appRoot) {
  new StudioApp(appRoot);
}
