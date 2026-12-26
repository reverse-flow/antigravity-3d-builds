import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps/app-with-deps";
import type {
  ActiveProjectState,
  ExportArtifactResult,
  FileViewerPayload,
  HostCapabilitiesInfo,
  StudioState,
} from "./types";
import { base64ToUint8, triggerBlobDownload } from "./utils/dom";

type Theme = "light" | "dark";

export interface ToolResultEvent {
  structuredContent?: Record<string, unknown>;
  content?: Array<{ type: string; text?: string; [key: string]: unknown }>;
  isError?: boolean;
}

export interface BridgeListeners {
  onToolResult?: (payload: ToolResultEvent) => void;
  onToolInput?: (args: Record<string, unknown>) => void;
  onThemeChange?: (theme: Theme) => void;
  onCapabilitiesChange?: (caps: HostCapabilitiesInfo) => void;
}

interface QueueTask<T> {
  run: () => Promise<T>;
  resolve: (value: T) => void;
  reject: (err: unknown) => void;
}

const MAX_IN_FLIGHT = 3;

export class StudioBridge {
  readonly app: App | null = null;
  readonly isStandalone: boolean;
  private isConnected = false;
  private listeners: BridgeListeners = {};
  private activeCount = 0;
  private queue: Array<QueueTask<unknown>> = [];
  private currentTheme: Theme = "dark";
  private hostContext: Record<string, unknown> = {};

  constructor(appName: string, options: { autoResize?: boolean } = {}) {
    this.isStandalone = Boolean(window.__STANDALONE_BUILD__);
    if (!this.isStandalone) {
      this.app = new App(
        { name: appName, version: "0.1.0" },
        {},
        { autoResize: options.autoResize ?? false },
      );
    }
  }

  getTheme(): Theme {
    return this.currentTheme;
  }

  setLocalTheme(theme: Theme): void {
    this.currentTheme = theme;
    applyDocumentTheme(theme);
    this.listeners.onThemeChange?.(theme);
  }

  toggleTheme(): Theme {
    const next: Theme = this.currentTheme === "dark" ? "light" : "dark";
    this.setLocalTheme(next);
    return next;
  }

  getHostContext(): Record<string, unknown> {
    return this.hostContext;
  }

  getCapabilities(): HostCapabilitiesInfo {
    if (this.isStandalone || !this.app || !this.isConnected) {
      return {
        isStandalone: this.isStandalone,
        isConnected: this.isConnected,
        canCallServerTool: false,
        canSendMessage: false,
        canUpdateModelContext: false,
        canDownloadFile: false,
        canReadResource: false,
        canWriteHostResource: false,
        displayMode: this.isStandalone ? "global" : "inline",
      };
    }

    const caps = (this.app.getHostCapabilities() ?? {}) as Record<string, unknown>;
    const ctx = ((this.app.getHostContext() ?? this.hostContext) as Record<string, unknown>);
    const displayMode = String(ctx.displayMode ?? ctx["com.google.antigravity/displayMode"] ?? "inline");
    const isGlobalMode = displayMode === "global";

    const resourcesExt = (ctx["com.google.antigravity/resources"] ??
      (caps.experimental as Record<string, unknown> | undefined)?.["com.google.antigravity/resources"]) as
      | { write?: boolean; read?: boolean }
      | undefined;

    return {
      isStandalone: false,
      isConnected: true,
      canCallServerTool: Boolean(caps.serverTools ?? true),
      canSendMessage: Boolean(caps.message) && !isGlobalMode,
      canUpdateModelContext: Boolean(caps.updateModelContext) && !isGlobalMode,
      canDownloadFile: Boolean(caps.downloadFile),
      canReadResource: Boolean(caps.serverResources ?? true),
      canWriteHostResource: Boolean(resourcesExt?.write),
      displayMode,
    };
  }

  getStandaloneState(): StudioState | null {
    const raw = window.__STANDALONE_BUILD__;
    if (!raw || typeof raw !== "object") return null;
    if ("activeProject" in raw && raw.activeProject) {
      const s = raw as StudioState;
      return {
        projects: s.projects ?? [],
        activeProject: s.activeProject,
      };
    }
    if ("parts" in raw && Array.isArray((raw as ActiveProjectState).parts)) {
      const proj = raw as ActiveProjectState;
      return {
        projects: [
          {
            id: proj.id || "standalone",
            name: proj.name || "Standalone Model",
            version: proj.version || 1,
            updatedAt: new Date().toISOString(),
          },
        ],
        activeProject: proj,
      };
    }
    return null;
  }

  async connect(listeners: BridgeListeners): Promise<HostCapabilitiesInfo> {
    this.listeners = listeners;

    // Detect preferred system color scheme before host overrides it
    if (window.matchMedia?.("(prefers-color-scheme: light)").matches) {
      this.currentTheme = "light";
      applyDocumentTheme("light");
    } else {
      this.currentTheme = "dark";
      applyDocumentTheme("dark");
    }

    if (this.isStandalone || !this.app) {
      return this.getCapabilities();
    }

    // MUST register handlers BEFORE app.connect() so initial tool payloads are never missed!
    this.app.ontoolinput = (params) => {
      const args = (params?.arguments ?? {}) as Record<string, unknown>;
      this.listeners.onToolInput?.(args);
    };

    this.app.ontoolresult = (params) => {
      this.listeners.onToolResult?.({
        structuredContent: params?.structuredContent as Record<string, unknown> | undefined,
        content: params?.content as Array<{ type: string; text?: string }> | undefined,
        isError: params?.isError,
      });
    };

    this.app.onhostcontextchanged = (ctx) => {
      this.applyHostContext((ctx ?? {}) as Record<string, unknown>);
    };

    try {
      await this.app.connect();
      this.isConnected = true;
      const initialCtx = (this.app.getHostContext() ?? {}) as Record<string, unknown>;
      this.applyHostContext(initialCtx);
    } catch {
      this.isConnected = false;
    }

    const caps = this.getCapabilities();
    this.listeners.onCapabilitiesChange?.(caps);
    return caps;
  }

  private applyHostContext(ctx: Record<string, unknown>): void {
    this.hostContext = { ...this.hostContext, ...ctx };
    const theme = ctx.theme;
    if (theme === "light" || theme === "dark") {
      this.currentTheme = theme;
      applyDocumentTheme(theme);
      this.listeners.onThemeChange?.(theme);
    }
    const styles = ctx.styles as { variables?: Record<string, string | undefined> } | undefined;
    if (styles?.variables) {
      applyHostStyleVariables(
        styles.variables as Parameters<typeof applyHostStyleVariables>[0],
      );
      // Mirror host variables into semantic tokens when present
      const root = document.documentElement;
      const vars = styles.variables;
      if (vars["--color-background-primary"]) {
        root.style.setProperty("--background", vars["--color-background-primary"]!);
      }
      if (vars["--color-background-secondary"]) {
        root.style.setProperty("--card", vars["--color-background-secondary"]!);
      }
      if (vars["--color-border-primary"]) {
        root.style.setProperty("--border", vars["--color-border-primary"]!);
      }
      if (vars["--color-text-primary"]) {
        root.style.setProperty("--foreground", vars["--color-text-primary"]!);
      }
      if (vars["--color-text-secondary"]) {
        root.style.setProperty("--muted-foreground", vars["--color-text-secondary"]!);
      }
    }
    this.listeners.onCapabilitiesChange?.(this.getCapabilities());
  }

  /**
   * FIFO concurrency-capped tool call wrapper (max 3 in-flight; host caps at 4).
   */
  callTool<T = Record<string, unknown>>(
    name: string,
    args: Record<string, unknown> = {},
  ): Promise<T> {
    if (!this.app || !this.isConnected) {
      return Promise.reject(new Error(`MCP host unavailable for tool: ${name}`));
    }
    return this.enqueue(async () => {
      const res = await this.app!.callServerTool({ name, arguments: args });
      if (res.isError) {
        const msg =
          res.content
            ?.filter((c) => c.type === "text" && "text" in c)
            .map((c) => (c as { text: string }).text)
            .join("\n") || `Tool ${name} returned an error`;
        throw new Error(msg);
      }
      const parsed = extractJsonPayload<T>(res as ToolResultEvent);
      return parsed;
    });
  }

  private enqueue<T>(run: () => Promise<T>): Promise<T> {
    return new Promise<T>((resolve, reject) => {
      this.queue.push({ run, resolve, reject } as QueueTask<unknown>);
      this.drain();
    });
  }

  private drain(): void {
    while (this.activeCount < MAX_IN_FLIGHT && this.queue.length > 0) {
      const task = this.queue.shift()!;
      this.activeCount++;
      task
        .run()
        .then(task.resolve, task.reject)
        .finally(() => {
          this.activeCount--;
          this.drain();
        });
    }
  }

  async sendMessage(text: string): Promise<boolean> {
    const caps = this.getCapabilities();
    if (!caps.canSendMessage || !this.app) return false;
    const res = await this.app.sendMessage({
      role: "user",
      content: [{ type: "text", text }],
    });
    return !res.isError;
  }

  async updateModelContext(text: string, structuredContent?: Record<string, unknown>): Promise<boolean> {
    const caps = this.getCapabilities();
    if (!caps.canUpdateModelContext || !this.app) return false;
    try {
      await this.app.updateModelContext({
        content: [{ type: "text", text }],
        structuredContent,
      });
      return true;
    } catch {
      return false;
    }
  }

  async sendSizeChanged(width: number, height: number): Promise<void> {
    if (!this.app || !this.isConnected) return;
    try {
      await this.app.sendSizeChanged({
        width: Math.max(100, Math.ceil(width)),
        height: Math.max(80, Math.ceil(height)),
      });
    } catch {
      // Ignore unsupported size-changed in non-inline hosts
    }
  }

  async downloadArtifact(result: ExportArtifactResult): Promise<boolean> {
    const caps = this.getCapabilities();
    if (caps.canDownloadFile && this.app) {
      try {
        const res = await this.app.downloadFile({
          contents: [
            {
              type: "resource",
              resource: {
                uri: `file:///${result.filename}`,
                mimeType: result.mimeType,
                blob: result.base64,
              },
            },
          ],
        });
        if (!res.isError) return true;
      } catch {
        // Fallback to blob anchor download
      }
    }
    const bytes = base64ToUint8(result.base64);
    const ab = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer;
    triggerBlobDownload(new Blob([ab], { type: result.mimeType }), result.filename);
    return true;
  }

  /**
   * Read an opaque `antigravity-file://` or server resource URI via MCP `resources/read`.
   */
  async readResourceBytes(uri: string): Promise<{ bytes: Uint8Array; mimeType?: string }> {
    if (!this.app || !this.isConnected) {
      throw new Error("Host unavailable for resources/read");
    }
    const res = await this.app.readServerResource({ uri });
    const first = res.contents?.[0];
    if (!first) throw new Error(`Empty resource returned for ${uri}`);
    if ("blob" in first && typeof first.blob === "string") {
      return { bytes: base64ToUint8(first.blob), mimeType: first.mimeType };
    }
    if ("text" in first && typeof first.text === "string") {
      return {
        bytes: new TextEncoder().encode(first.text),
        mimeType: first.mimeType,
      };
    }
    throw new Error(`Unsupported resource payload for ${uri}`);
  }

  /**
   * Save modified bytes back to the local file via Antigravity host extension when permitted.
   */
  async writeHostResource(uri: string, base64: string, mimeType: string): Promise<void> {
    if (!this.app || !this.isConnected) {
      throw new Error("Host unavailable for resource write");
    }
    const reqApp = this.app as unknown as {
      request: (payload: { method: string; params: Record<string, unknown> }, schema: unknown) => Promise<unknown>;
    };
    const anyResultSchema = {
      "~standard": {
        version: 1 as const,
        vendor: "agy-3d-builds",
        validate: (value: unknown) => ({ value }),
      },
    };
    await reqApp.request(
      {
        method: "com.google.antigravity/resources/write",
        params: { uri, blob: base64, mimeType },
      },
      anyResultSchema,
    );
  }
}

export function extractJsonPayload<T = Record<string, unknown>>(payload: ToolResultEvent): T {
  if (payload.structuredContent && Object.keys(payload.structuredContent).length > 0) {
    return payload.structuredContent as T;
  }
  const text = payload.content?.find((c) => c.type === "text" && typeof c.text === "string")?.text;
  if (text) {
    try {
      return JSON.parse(text) as T;
    } catch {
      return { text } as unknown as T;
    }
  }
  return {} as T;
}

export function extractFilePayload(payload?: ToolResultEvent | null): FileViewerPayload | null {
  const obj = payload?.structuredContent ?? (payload ? extractJsonPayload(payload) : null);
  if (!obj || typeof obj !== "object") return null;
  const f = (obj as Record<string, unknown>).file;
  if (f && typeof f === "object") {
    const file = f as Record<string, unknown>;
    if (typeof file.resourceUri === "string" && file.resourceUri.length > 0) {
      return {
        name: String(file.name ?? "model.stl"),
        resourceUri: file.resourceUri,
        mimeType: typeof file.mimeType === "string" ? file.mimeType : undefined,
      };
    }
  }
  return null;
}
