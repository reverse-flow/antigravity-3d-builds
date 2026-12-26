export interface BBox {
  min: [number, number, number];
  max: [number, number, number];
  size: [number, number, number];
}

export interface MeshData {
  positions: number[];
  normals: number[];
  indices: number[];
}

export interface PartData {
  id: string;
  name: string;
  color: string;
  material: string;
  visible: boolean;
  bbox: BBox;
  volumeMm3: number;
  massG: number;
  com: [number, number, number];
  inertia?: number[] | null;
  stepPath?: string | null;
  stlPath?: string | null;
  mesh: MeshData;
}

export interface ParamDef {
  name: string;
  label: string;
  value: number | string | boolean;
  min?: number | null;
  max?: number | null;
  step?: number | null;
  unit: string;
  part: string;
}

export interface SketchShape {
  id?: string;
  type: "line" | "polyline" | "rect" | "circle" | "arc";
  points?: Array<[number, number]>;
  x?: number;
  y?: number;
  width?: number;
  height?: number;
  cx?: number;
  cy?: number;
  r?: number;
  startAngle?: number;
  endAngle?: number;
  ccw?: boolean;
  closed?: boolean;
}

export interface SketchRecord {
  name: string;
  plane: "XY" | "XZ" | "YZ" | string;
  unit: "mm" | "in" | string;
  shapes: SketchShape[];
  extrudeMm?: number | null;
}

export interface PinRecord {
  id: string;
  partId: string;
  position: [number, number, number];
  normal: [number, number, number];
  comment: string;
  lasso?: Array<[number, number]> | null;
  snapshotDataUrl?: string | null;
  createdAt?: string;
}

export interface VersionSummary {
  version: number;
  timestamp: string;
  summary: string;
  volumeMm3: number;
}

export interface ProjectSummary {
  id: string;
  name: string;
  version: number;
  updatedAt: string;
}

export interface InterferenceItem {
  partA: string;
  partB: string;
  volumeMm3: number;
  bbox?: BBox | null;
}

export interface ModelMetrics {
  validSolids: boolean;
  interferenceCount: number;
  interferences: InterferenceItem[];
  minWallMm?: number | null;
  overhangPct: number;
  warnings: string[];
}

export interface PhysicsBody {
  partId: string;
  name?: string;
  massG?: number;
  massKg?: number;
  mass?: number;
  com?: [number, number, number];
  bbox?: BBox;
  color?: string;
  fixed?: boolean;
  hull?: {
    vertices: number[][];
    faces: number[][];
  };
  hullVertices?: number[];
  hullIndices?: number[];
  position?: [number, number, number];
  size?: [number, number, number];
}

export interface PhysicsJoint {
  name: string;
  type: "fixed" | "revolute" | "hinge" | "prismatic" | "slider" | "gear" | "ball" | "free" | string;
  parent: string;
  child: string;
  anchor?: [number, number, number];
  axis?: [number, number, number];
  limits?: [number, number] | null;
  damping?: number;
  stiffness?: number;
  ratio?: number;
}

export interface MujocoPose {
  pos: [number, number, number];
  quat: [number, number, number, number]; // [x, y, z, w]
}

export interface MujocoFrame {
  t: number;
  poses: Record<string, MujocoPose>;
}

export interface PhysicsState {
  bodies: PhysicsBody[];
  joints: PhysicsJoint[];
  mujocoFrames: MujocoFrame[];
  fps: number;
  durationS?: number;
  warnings?: string[];
}

export interface FEAHandCalc {
  formula: string;
  stressMPa: number;
  deflectionMm: number;
  deltaPct: number;
}

export interface FEAMeshData {
  positions: number[];
  normals: number[];
  indices: number[];
  vonMisesMPa: number[];
  displacements: number[];
}

export interface FEAResult {
  backend: string;
  partId: string;
  material: string;
  infillPercent: number;
  layerDirection: string;
  peakVonMisesMPa: number;
  yieldMPa: number;
  effectiveYieldMPa: number;
  safetyFactor: number;
  maxDeflectionMm: number;
  peakLocation: [number, number, number];
  handCalc: FEAHandCalc;
  mesh: FEAMeshData;
  disclaimer: string;
}

export interface BedPlacement {
  partId: string;
  position: [number, number, number];
  rotationDeg: [number, number, number];
  overhangPct: number;
}

export interface PrintBedLayout {
  printerId: string;
  printerName: string;
  bedSizeMm: [number, number, number];
  fits: boolean;
  placements: BedPlacement[];
  estimatedFilamentG: number;
  estimatedMinutes: number;
  warnings: string[];
}

export interface BuildStep {
  step: number;
  title: string;
  description: string;
  highlightPartIds: string[];
}

export interface BuildTemplate {
  name: string;
  svgPath?: string | null;
  pdfPath?: string | null;
}

export interface BuildPlan {
  mode: "3d_print" | "wood" | "cardboard" | "sheet" | string;
  stale: boolean;
  bom: Array<Record<string, unknown>>;
  cutList: Array<Record<string, unknown>>;
  steps: BuildStep[];
  templates: BuildTemplate[];
}

export interface DrawingInfo {
  partId: string;
  sheetSize: string;
  title: string;
  material: string;
  pdfPath?: string | null;
  dxfPath?: string | null;
}

export interface ActiveProjectState {
  id: string;
  name: string;
  description?: string;
  version: number;
  versions: VersionSummary[];
  params: ParamDef[];
  sketches: SketchRecord[];
  pins: PinRecord[];
  parts: PartData[];
  metrics: ModelMetrics;
  physics: PhysicsState;
  fea?: FEAResult | null;
  printBed?: PrintBedLayout | null;
  buildPlan?: BuildPlan | null;
  drawing?: DrawingInfo | null;
}

export interface StudioState {
  projects: ProjectSummary[];
  activeProject: ActiveProjectState | null;
}

export interface FileViewerPayload {
  name: string;
  resourceUri: string;
  mimeType?: string;
}

export interface ExportArtifactResult {
  filename: string;
  mimeType: string;
  base64: string;
  savedPath?: string;
}

export interface HostCapabilitiesInfo {
  isStandalone: boolean;
  isConnected: boolean;
  canCallServerTool: boolean;
  canSendMessage: boolean;
  canUpdateModelContext: boolean;
  canDownloadFile: boolean;
  canReadResource: boolean;
  canWriteHostResource: boolean;
  displayMode: "inline" | "fullscreen" | "pip" | "global" | "file" | string;
}

export interface CardSummaryData {
  projectId?: string;
  name: string;
  version: number;
  partCount: number;
  bboxSizeMm: [number, number, number];
  volumeCm3: number;
  massG: number;
  validSolids: boolean;
  interferenceCount: number;
  safetyFactor?: number | null;
  minWallMm?: number | null;
  overhangPct?: number | null;
  buildPlanStale?: boolean;
  warnings?: string[];
}

export interface PrinterPreset {
  id: string;
  name: string;
  bedSizeMm: [number, number, number];
}

export const PRINTER_PRESETS: PrinterPreset[] = [
  { id: "bambu_a1_mini", name: "Bambu Lab A1 mini", bedSizeMm: [180, 180, 180] },
  { id: "bambu_a1", name: "Bambu Lab A1", bedSizeMm: [256, 256, 256] },
  { id: "bambu_p1p", name: "Bambu Lab P1P", bedSizeMm: [256, 256, 256] },
  { id: "bambu_p1s", name: "Bambu Lab P1S", bedSizeMm: [256, 256, 256] },
  { id: "bambu_x1c", name: "Bambu Lab X1-Carbon", bedSizeMm: [256, 256, 256] },
  { id: "bambu_x1e", name: "Bambu Lab X1E", bedSizeMm: [256, 256, 256] },
  { id: "bambu_h2d", name: "Bambu Lab H2D", bedSizeMm: [350, 320, 325] },
  { id: "prusa_mini", name: "Prusa MINI+", bedSizeMm: [180, 180, 180] },
  { id: "prusa_mk4s", name: "Prusa MK4S", bedSizeMm: [250, 210, 220] },
  { id: "prusa_core_one", name: "Prusa CORE One", bedSizeMm: [250, 220, 270] },
  { id: "prusa_xl", name: "Prusa XL", bedSizeMm: [360, 360, 360] },
  { id: "creality_ender3_v3", name: "Creality Ender-3 V3", bedSizeMm: [220, 220, 250] },
  { id: "creality_k1", name: "Creality K1", bedSizeMm: [220, 220, 250] },
  { id: "creality_k1_max", name: "Creality K1 Max", bedSizeMm: [300, 300, 300] },
  { id: "creality_k2_plus", name: "Creality K2 Plus", bedSizeMm: [350, 350, 350] },
  { id: "voron_v02", name: "Voron v0.2", bedSizeMm: [120, 120, 120] },
  { id: "voron_24_250", name: "Voron 2.4 (250)", bedSizeMm: [250, 250, 250] },
  { id: "voron_24_300", name: "Voron 2.4 (300)", bedSizeMm: [300, 300, 300] },
  { id: "voron_24_350", name: "Voron 2.4 (350)", bedSizeMm: [350, 350, 350] },
  { id: "elegoo_neptune4", name: "Elegoo Neptune 4", bedSizeMm: [225, 225, 265] },
  { id: "elegoo_centauri_carbon", name: "Elegoo Centauri Carbon", bedSizeMm: [256, 256, 256] },
  { id: "anycubic_kobra3", name: "Anycubic Kobra 3", bedSizeMm: [250, 250, 260] },
  { id: "qidi_plus4", name: "Qidi Plus 4", bedSizeMm: [305, 305, 280] },
  { id: "flashforge_ad5m", name: "FlashForge Adventurer 5M", bedSizeMm: [220, 220, 220] },
  { id: "ultimaker_s5", name: "UltiMaker S5", bedSizeMm: [330, 240, 300] },
  { id: "sovol_sv08", name: "Sovol SV08", bedSizeMm: [350, 350, 345] },
  { id: "ratrig_vcore4", name: "RatRig V-Core 4 (400)", bedSizeMm: [400, 400, 400] },
  { id: "custom", name: "Custom (200×200×200)", bedSizeMm: [200, 200, 200] },
];

export const FEA_MATERIALS = [
  "PLA",
  "PETG",
  "ABS",
  "ASA",
  "Nylon-PA12",
  "TPU",
  "Aluminum-6061",
  "Mild-Steel",
  "Stainless-304",
  "Birch-Plywood",
  "Pine-Wood",
] as const;

export const FACE_SELECTORS = [
  { value: "min_x", label: "Min X (-X)" },
  { value: "max_x", label: "Max X (+X)" },
  { value: "min_y", label: "Min Y (-Y)" },
  { value: "max_y", label: "Max Y (+Y)" },
  { value: "min_z", label: "Min Z (Bottom)" },
  { value: "max_z", label: "Max Z (Top)" },
] as const;

export const LOAD_AXES: Array<{ value: string; label: string; vec: [number, number, number] }> = [
  { value: "-Z", label: "-Z (Down)", vec: [0, 0, -1] },
  { value: "+Z", label: "+Z (Up)", vec: [0, 0, 1] },
  { value: "-X", label: "-X (Left)", vec: [-1, 0, 0] },
  { value: "+X", label: "+X (Right)", vec: [1, 0, 0] },
  { value: "-Y", label: "-Y (Back)", vec: [0, -1, 0] },
  { value: "+Y", label: "+Y (Front)", vec: [0, 1, 0] },
];

declare global {
  interface Window {
    __STANDALONE_BUILD__?: StudioState | ActiveProjectState | Record<string, unknown>;
  }
}

export type StudioMode = "design" | "try" | "build";
export type DisplayMode = "shaded" | "edges" | "wireframe" | "xray";
export type ActiveTool = "none" | "measure" | "section" | "explode" | "change";
