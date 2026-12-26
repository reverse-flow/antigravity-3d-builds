import type { StudioBridge } from "../bridge";
import type { ActiveProjectState, FileViewerPayload, PartData } from "../types";
import {
  buildBinaryStl,
  esc,
  fmtNum,
  parseObjBytes,
  parseStlBytes,
  showToast,
  uint8ToBase64,
} from "../utils/dom";
import { ICONS } from "../utils/icons";

export interface FileViewerCallbacks {
  onLoadedProject: (project: ActiveProjectState, file: FileViewerPayload) => void;
  onImportAsProject: (projectId: string) => Promise<void>;
}

export class FileViewerMode {
  private bridge: StudioBridge;
  private callbacks: FileViewerCallbacks;
  private currentFile: FileViewerPayload | null = null;
  private rawBytes: Uint8Array | null = null;

  constructor(bridge: StudioBridge, callbacks: FileViewerCallbacks) {
    this.bridge = bridge;
    this.callbacks = callbacks;
  }

  async openFile(file: FileViewerPayload): Promise<ActiveProjectState> {
    this.currentFile = file;
    const { bytes } = await this.bridge.readResourceBytes(file.resourceUri);
    this.rawBytes = bytes;
    const ext = file.name.toLowerCase().split(".").pop() ?? "";

    // Fast client-side parser for STL / OBJ so viewing works immediately with zero conversion overhead
    if (ext === "stl") {
      const proj = parseStlBytes(bytes, file.name);
      this.callbacks.onLoadedProject(proj, file);
      return proj;
    }
    if (ext === "obj") {
      const proj = parseObjBytes(bytes, file.name);
      this.callbacks.onLoadedProject(proj, file);
      return proj;
    }

    // STEP / STP / 3MF convert via app_convert_file_blob on server
    const b64 = uint8ToBase64(bytes);
    const converted = await this.bridge.callTool<{
      name?: string;
      parts?: PartData[];
      metrics?: ActiveProjectState["metrics"];
    }>("app_convert_file_blob", {
      filename: file.name,
      base64_data: b64,
      import_as_project: false,
    });

    const parts = converted.parts ?? [];
    const proj: ActiveProjectState = {
      id: `viewer_${file.name}`,
      name: converted.name || file.name,
      version: 1,
      versions: [],
      params: [],
      sketches: [],
      pins: [],
      parts,
      metrics: converted.metrics ?? {
        validSolids: parts.length > 0,
        interferenceCount: 0,
        interferences: [],
        minWallMm: null,
        overhangPct: 0,
        warnings: [],
      },
      physics: { bodies: [], joints: [], mujocoFrames: [], fps: 30 },
    };
    this.callbacks.onLoadedProject(proj, file);
    return proj;
  }

  renderPanel(container: HTMLElement, project: ActiveProjectState | null): void {
    const canWrite = this.bridge.getCapabilities().canWriteHostResource;
    const totalTris = (project?.parts ?? []).reduce(
      (s, p) => s + Math.floor((p.mesh?.indices?.length ?? 0) / 3),
      0,
    );
    const totalVol = (project?.parts ?? []).reduce((s, p) => s + (p.volumeMm3 || 0), 0) / 1000;

    container.innerHTML = `
      <div class="section-card">
        <div class="section-header">
          <span class="section-title">File Viewer</span>
          <span class="badge badge-info">Read</span>
        </div>
        <div style="font-weight:650;word-break:break-word;">${esc(this.currentFile?.name ?? project?.name ?? "CAD File")}</div>
        <div class="kpi-grid">
          <div class="kpi-tile">
            <div class="kpi-label">Bodies</div>
            <div class="kpi-value">${project?.parts.length ?? 0}</div>
          </div>
          <div class="kpi-tile">
            <div class="kpi-label">Triangles</div>
            <div class="kpi-value">${totalTris.toLocaleString()}</div>
          </div>
          <div class="kpi-tile">
            <div class="kpi-label">Volume</div>
            <div class="kpi-value">${fmtNum(totalVol, 1)} cm³</div>
          </div>
          <div class="kpi-tile">
            <div class="kpi-label">Size KB</div>
            <div class="kpi-value">${this.rawBytes ? fmtNum(this.rawBytes.byteLength / 1024, 0) : "—"}</div>
          </div>
        </div>
        <button class="btn btn-primary btn-sm" id="fv-import-btn" ${this.rawBytes ? "" : "disabled"}>Import as Editable Project</button>
        ${
          canWrite && this.currentFile
            ? `<button class="btn btn-sm" id="fv-save-back">${ICONS.save} Save Back to File</button>`
            : ""
        }
      </div>
    `;

    container.querySelector("#fv-import-btn")?.addEventListener("click", async () => {
      if (!this.currentFile || !this.rawBytes) return;
      try {
        const res = await this.bridge.callTool<{ projectId: string }>("app_convert_file_blob", {
          filename: this.currentFile.name,
          base64_data: uint8ToBase64(this.rawBytes),
          import_as_project: true,
        });
        showToast("Imported file as editable 3D project", "ok");
        await this.callbacks.onImportAsProject(res.projectId);
      } catch (err) {
        showToast(`Import failed: ${(err as Error).message}`, "error");
      }
    });

    container.querySelector("#fv-save-back")?.addEventListener("click", async () => {
      if (!this.currentFile || !project) return;
      try {
        const ext = this.currentFile.name.toLowerCase().split(".").pop() ?? "";
        const bytes = ext === "stl" ? buildBinaryStl(project.parts) : this.rawBytes;
        if (!bytes) return;
        await this.bridge.writeHostResource(
          this.currentFile.resourceUri,
          uint8ToBase64(bytes),
          this.currentFile.mimeType || "application/octet-stream",
        );
        showToast("Saved back to local file", "ok");
      } catch (err) {
        showToast(`Save failed: ${(err as Error).message}`, "error");
      }
    });
  }
}
