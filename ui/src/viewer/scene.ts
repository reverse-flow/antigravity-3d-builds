import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import type {
  DisplayMode,
  PartData,
  PinRecord,
  PrintBedLayout,
} from "../types";

export type CameraPreset =
  | "iso"
  | "front"
  | "back"
  | "top"
  | "bottom"
  | "right"
  | "left"
  | "fit";

export interface PartObjectEntry {
  data: PartData;
  group: THREE.Group;
  mesh: THREE.Mesh<THREE.BufferGeometry, THREE.MeshStandardMaterial>;
  edges: THREE.LineSegments<THREE.EdgesGeometry, THREE.LineBasicMaterial>;
  overhangMesh: THREE.Mesh<THREE.BufferGeometry, THREE.MeshBasicMaterial>;
  basePos: THREE.Vector3;
  baseQuat: THREE.Quaternion;
  centroid: THREE.Vector3;
}

export class CadScene {
  readonly container: HTMLElement;
  readonly scene: THREE.Scene;
  readonly assemblyGroup: THREE.Group;
  readonly overlayGroup: THREE.Group;
  readonly bedGroup: THREE.Group;
  readonly pinGroup: THREE.Group;
  readonly renderer: THREE.WebGLRenderer | null = null;
  readonly webglAvailable: boolean;

  private perspCamera: THREE.PerspectiveCamera;
  private orthoCamera: THREE.OrthographicCamera;
  private activeCamera: THREE.PerspectiveCamera | THREE.OrthographicCamera;
  private isOrtho = false;
  private controls: OrbitControls | null = null;

  private keyLight!: THREE.DirectionalLight;
  private fillLight!: THREE.DirectionalLight;
  private rimLight!: THREE.DirectionalLight;
  private hemiLight!: THREE.HemisphereLight;
  private gridHelper!: THREE.GridHelper;
  private groundPlane!: THREE.Mesh;
  private axesHelper!: THREE.Group;

  private partEntries = new Map<string, PartObjectEntry>();
  private displayMode: DisplayMode = "shaded";
  private selectedPartId: string | null = null;
  private highlightedPartIds: Set<string> | null = null;
  private overhangEnabled = false;
  private clippingPlanes: THREE.Plane[] = [];
  private currentTheme: "light" | "dark" = "dark";
  private bedLayout: PrintBedLayout | null = null;
  private showBedOverlay = false;

  private viewCubeEl: HTMLElement | null = null;
  private resizeObserver: ResizeObserver | null = null;
  private rafId = 0;
  private disposed = false;
  private lastTime = performance.now();

  private tween: {
    start: number;
    duration: number;
    fromPos: THREE.Vector3;
    toPos: THREE.Vector3;
    fromTarget: THREE.Vector3;
    toTarget: THREE.Vector3;
  } | null = null;

  private frameCallbacks: Array<(dt: number) => void> = [];
  private onSelectPartCallback?: (partId: string | null) => void;
  private pointerDownPos: { x: number; y: number } | null = null;
  private raycaster = new THREE.Raycaster();
  private pickEnabled = true;

  private assemblyBox = new THREE.Box3(
    new THREE.Vector3(-40, -40, 0),
    new THREE.Vector3(40, 40, 40),
  );

  constructor(container: HTMLElement, viewCubeEl: HTMLElement | null = null) {
    this.container = container;
    this.viewCubeEl = viewCubeEl;

    this.scene = new THREE.Scene();
    this.assemblyGroup = new THREE.Group();
    this.overlayGroup = new THREE.Group();
    this.bedGroup = new THREE.Group();
    this.pinGroup = new THREE.Group();
    this.scene.add(this.assemblyGroup, this.overlayGroup, this.bedGroup, this.pinGroup);

    const w = Math.max(container.clientWidth, 320);
    const h = Math.max(container.clientHeight, 240);

    // CAD Z-up coordinate system matches build123d / OCCT / MuJoCo / bed_packer
    this.perspCamera = new THREE.PerspectiveCamera(36, w / h, 0.2, 20000);
    this.perspCamera.up.set(0, 0, 1);
    this.perspCamera.position.set(160, -160, 130);

    const aspect = w / h;
    const frustum = 140;
    this.orthoCamera = new THREE.OrthographicCamera(
      (-frustum * aspect) / 2,
      (frustum * aspect) / 2,
      frustum / 2,
      -frustum / 2,
      0.1,
      20000,
    );
    this.orthoCamera.up.set(0, 0, 1);
    this.orthoCamera.position.copy(this.perspCamera.position);
    this.activeCamera = this.perspCamera;

    try {
      const renderer = new THREE.WebGLRenderer({
        antialias: true,
        alpha: true,
        preserveDrawingBuffer: true,
        powerPreference: "high-performance",
      });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.setSize(w, h, false);
      renderer.toneMapping = THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure = 1.08;
      renderer.shadowMap.enabled = true;
      renderer.shadowMap.type = THREE.PCFSoftShadowMap;
      renderer.localClippingEnabled = true;
      renderer.outputColorSpace = THREE.SRGBColorSpace;
      this.renderer = renderer;
      this.webglAvailable = true;
      container.appendChild(renderer.domElement);
    } catch {
      this.webglAvailable = false;
      this.renderWebglFallback();
      return;
    }

    this.setupLightingAndStage();
    this.setupControls();
    this.attachEvents();
    this.applyTheme("dark");
    this.startLoop();
  }

  private renderWebglFallback(): void {
    const el = document.createElement("div");
    el.className = "webgl-fallback";
    el.innerHTML = `<div class="webgl-fallback-card">
      <div style="font-weight:650;color:var(--foreground);margin-bottom:6px;">3D WebGL Viewport Unavailable</div>
      <div style="font-size:12px;line-height:1.45;">Your browser or sandbox blocked WebGL rendering. All parametric controls, stress-test results, BOM/build steps, and STL/3MF/STEP/DXF exports remain available in the side panel.</div>
    </div>`;
    this.container.appendChild(el);
  }

  private setupLightingAndStage(): void {
    this.hemiLight = new THREE.HemisphereLight(0xeef4ff, 0x2a3140, 0.9);
    this.hemiLight.position.set(0, 0, 500);
    this.scene.add(this.hemiLight);

    // Key light (studio 3-point)
    this.keyLight = new THREE.DirectionalLight(0xffffff, 1.55);
    this.keyLight.position.set(220, -240, 320);
    this.keyLight.castShadow = true;
    this.keyLight.shadow.mapSize.set(2048, 2048);
    this.keyLight.shadow.bias = -0.0005;
    this.keyLight.shadow.normalBias = 0.04;
    this.keyLight.shadow.camera.near = 10;
    this.keyLight.shadow.camera.far = 1400;
    const sc = 200;
    this.keyLight.shadow.camera.left = -sc;
    this.keyLight.shadow.camera.right = sc;
    this.keyLight.shadow.camera.top = sc;
    this.keyLight.shadow.camera.bottom = -sc;
    this.scene.add(this.keyLight);

    // Cool fill light
    this.fillLight = new THREE.DirectionalLight(0xb9d7ff, 0.65);
    this.fillLight.position.set(-240, 120, 160);
    this.scene.add(this.fillLight);

    // Warm subtle rim light
    this.rimLight = new THREE.DirectionalLight(0xffead2, 0.45);
    this.rimLight.position.set(-80, 260, 140);
    this.scene.add(this.rimLight);

    // XY build-plate grid at Z = 0
    this.gridHelper = new THREE.GridHelper(400, 40, 0x475569, 0x263041);
    this.gridHelper.rotation.x = Math.PI / 2;
    this.gridHelper.position.z = -0.08;
    this.scene.add(this.gridHelper);

    // Shadow catcher plane on XY (Z = 0)
    const planeGeo = new THREE.PlaneGeometry(1600, 1600);
    const planeMat = new THREE.ShadowMaterial({ opacity: 0.24 });
    this.groundPlane = new THREE.Mesh(planeGeo, planeMat);
    this.groundPlane.position.z = -0.1;
    this.groundPlane.receiveShadow = true;
    this.scene.add(this.groundPlane);

    // Crisp RGB axes indicator at origin
    this.axesHelper = new THREE.Group();
    const len = 36;
    const mkAxis = (dir: THREE.Vector3, color: number) => {
      const geo = new THREE.BufferGeometry().setFromPoints([
        new THREE.Vector3(0, 0, 0),
        dir.clone().multiplyScalar(len),
      ]);
      return new THREE.Line(geo, new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.85 }));
    };
    this.axesHelper.add(
      mkAxis(new THREE.Vector3(1, 0, 0), 0xef4444),
      mkAxis(new THREE.Vector3(0, 1, 0), 0x22c55e),
      mkAxis(new THREE.Vector3(0, 0, 1), 0x3b82f6),
    );
    this.scene.add(this.axesHelper);
  }

  private setupControls(): void {
    if (!this.renderer) return;
    this.controls = new OrbitControls(this.activeCamera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.maxDistance = 6000;
    this.controls.minDistance = 4;
    this.controls.screenSpacePanning = true;
  }

  private attachEvents(): void {
    if (!this.renderer) return;
    const dom = this.renderer.domElement;

    dom.addEventListener("pointerdown", (e) => {
      this.pointerDownPos = { x: e.clientX, y: e.clientY };
      this.tween = null;
    });

    dom.addEventListener("pointerup", (e) => {
      if (!this.pickEnabled || !this.pointerDownPos) return;
      const dist = Math.hypot(
        e.clientX - this.pointerDownPos.x,
        e.clientY - this.pointerDownPos.y,
      );
      this.pointerDownPos = null;
      if (dist < 4 && e.button === 0) {
        const hit = this.raycastPart(e.clientX, e.clientY);
        this.onSelectPartCallback?.(hit?.partId ?? null);
      }
    });

    this.resizeObserver = new ResizeObserver(() => this.handleResize());
    this.resizeObserver.observe(this.container);
  }

  setOnSelectPart(cb: (partId: string | null) => void): void {
    this.onSelectPartCallback = cb;
  }

  setPickEnabled(enabled: boolean): void {
    this.pickEnabled = enabled;
  }

  setOrbitEnabled(enabled: boolean): void {
    if (this.controls) this.controls.enabled = enabled;
  }

  getCamera(): THREE.PerspectiveCamera | THREE.OrthographicCamera {
    return this.activeCamera;
  }

  getControls(): OrbitControls | null {
    return this.controls;
  }

  getPartEntries(): Map<string, PartObjectEntry> {
    return this.partEntries;
  }

  getAssemblyBox(): THREE.Box3 {
    return this.assemblyBox.clone();
  }

  onFrame(cb: (dt: number) => void): void {
    this.frameCallbacks.push(cb);
  }

  applyTheme(theme: "light" | "dark"): void {
    this.currentTheme = theme;
    if (!this.webglAvailable) return;

    const isLight = theme === "light";
    this.hemiLight.color.setHex(isLight ? 0xffffff : 0xdce8ff);
    this.hemiLight.groundColor.setHex(isLight ? 0xc6d0de : 0x202736);
    this.hemiLight.intensity = isLight ? 1.05 : 0.85;
    (this.groundPlane.material as THREE.ShadowMaterial).opacity = isLight ? 0.14 : 0.28;

    // Replace grid helper colors cleanly
    const parent = this.gridHelper.parent;
    if (parent) {
      parent.remove(this.gridHelper);
      this.gridHelper.geometry.dispose();
      (this.gridHelper.material as THREE.Material).dispose();
    }
    this.gridHelper = new THREE.GridHelper(
      400,
      40,
      isLight ? 0x94a3b8 : 0x475569,
      isLight ? 0xcbd5e1 : 0x242d3c,
    );
    this.gridHelper.rotation.x = Math.PI / 2;
    this.gridHelper.position.z = -0.08;
    this.scene.add(this.gridHelper);

    const edgeColor = isLight ? 0x1e293b : 0x0b0f16;
    for (const entry of this.partEntries.values()) {
      entry.edges.material.color.setHex(edgeColor);
      entry.edges.material.opacity = isLight ? 0.42 : 0.52;
    }

    if (this.showBedOverlay) this.rebuildBedOverlay();
  }

  loadParts(parts: PartData[], fitCamera = false): void {
    if (!this.webglAvailable) return;

    // Dispose old meshes
    for (const entry of this.partEntries.values()) {
      this.assemblyGroup.remove(entry.group);
      entry.mesh.geometry.dispose();
      entry.mesh.material.dispose();
      entry.edges.geometry.dispose();
      entry.edges.material.dispose();
      entry.overhangMesh.geometry.dispose();
      entry.overhangMesh.material.dispose();
    }
    this.partEntries.clear();

    const overallBox = new THREE.Box3();
    const edgeColor = this.currentTheme === "light" ? 0x1e293b : 0x0b0f16;

    for (const part of parts) {
      const m = part.mesh;
      if (!m || !m.positions?.length || !m.indices?.length) continue;

      const geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.Float32BufferAttribute(m.positions, 3));
      if (m.normals?.length === m.positions.length) {
        geo.setAttribute("normal", new THREE.Float32BufferAttribute(m.normals, 3));
      } else {
        geo.computeVertexNormals();
      }
      geo.setIndex(m.indices);
      geo.computeBoundingBox();
      geo.computeBoundingSphere();

      const color = new THREE.Color(part.color || "#6E8FA8");
      const isMetal = /alumin|steel|stainless|brass|metal/i.test(part.material || "");
      const mat = new THREE.MeshStandardMaterial({
        color,
        roughness: isMetal ? 0.28 : 0.48,
        metalness: isMetal ? 0.78 : 0.08,
        side: THREE.DoubleSide,
        clippingPlanes: this.clippingPlanes,
      });

      const mesh = new THREE.Mesh(geo, mat);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      mesh.userData.partId = part.id;

      const edgeGeo = new THREE.EdgesGeometry(geo, 22);
      const edgeMat = new THREE.LineBasicMaterial({
        color: edgeColor,
        transparent: true,
        opacity: this.currentTheme === "light" ? 0.42 : 0.52,
        clippingPlanes: this.clippingPlanes,
      });
      const edges = new THREE.LineSegments(edgeGeo, edgeMat);

      // Overhang (>45 deg downward face normal) highlight overlay geometry
      const overhangGeo = buildOverhangOverlayGeometry(m.positions, m.indices);
      const overhangMat = new THREE.MeshBasicMaterial({
        color: 0xef4444,
        transparent: true,
        opacity: 0.72,
        side: THREE.DoubleSide,
        depthWrite: false,
        polygonOffset: true,
        polygonOffsetFactor: -1,
        clippingPlanes: this.clippingPlanes,
      });
      const overhangMesh = new THREE.Mesh(overhangGeo, overhangMat);
      overhangMesh.visible = this.overhangEnabled;

      const group = new THREE.Group();
      group.name = `part_${part.id}`;
      group.visible = part.visible !== false;
      group.add(mesh, edges, overhangMesh);
      this.assemblyGroup.add(group);

      const box = geo.boundingBox?.clone() ?? new THREE.Box3();
      const centroid = new THREE.Vector3();
      box.getCenter(centroid);
      overallBox.union(box);

      this.partEntries.set(part.id, {
        data: part,
        group,
        mesh,
        edges,
        overhangMesh,
        basePos: new THREE.Vector3(0, 0, 0),
        baseQuat: new THREE.Quaternion(),
        centroid,
      });
    }

    if (!overallBox.isEmpty()) {
      this.assemblyBox.copy(overallBox);
      this.updateShadowFrustum();
    }

    this.applyMaterialAppearance();
    if (fitCamera) {
      this.setCameraPreset("iso", false);
    }
  }

  private updateShadowFrustum(): void {
    const size = new THREE.Vector3();
    const center = new THREE.Vector3();
    this.assemblyBox.getSize(size);
    this.assemblyBox.getCenter(center);
    const radius = Math.max(size.length() * 0.85, 60);
    const cam = this.keyLight.shadow.camera;
    cam.left = -radius;
    cam.right = radius;
    cam.top = radius;
    cam.bottom = -radius;
    cam.near = 5;
    cam.far = radius * 8;
    cam.updateProjectionMatrix();
    this.keyLight.position.set(center.x + radius * 1.4, center.y - radius * 1.6, center.z + radius * 2.2);
    this.keyLight.target.position.copy(center);
    this.keyLight.target.updateMatrixWorld();
  }

  setPartVisibility(partId: string, visible: boolean): void {
    const entry = this.partEntries.get(partId);
    if (!entry) return;
    entry.data.visible = visible;
    entry.group.visible = visible;
  }

  setSelectedPart(partId: string | null): void {
    this.selectedPartId = partId;
    this.applyMaterialAppearance();
  }

  setHighlightedParts(ids: string[] | null): void {
    this.highlightedPartIds = ids && ids.length > 0 ? new Set(ids) : null;
    this.applyMaterialAppearance();
  }

  setDisplayMode(mode: DisplayMode): void {
    this.displayMode = mode;
    this.applyMaterialAppearance();
  }

  setOverhangHighlight(enabled: boolean): void {
    this.overhangEnabled = enabled;
    for (const entry of this.partEntries.values()) {
      if (enabled) this.rebuildOverhangForEntry(entry);
      entry.overhangMesh.visible = enabled;
    }
  }

  private rebuildOverhangForEntry(entry: PartObjectEntry): void {
    const m = entry.data.mesh;
    if (!m?.positions?.length || !m?.indices?.length) return;
    entry.overhangMesh.geometry.dispose();
    entry.overhangMesh.geometry = buildOverhangOverlayGeometry(
      m.positions,
      m.indices,
      entry.group.quaternion,
      entry.group.position,
    );
  }

  setClippingPlanes(planes: THREE.Plane[]): void {
    this.clippingPlanes = planes;
    for (const entry of this.partEntries.values()) {
      entry.mesh.material.clippingPlanes = planes;
      entry.edges.material.clippingPlanes = planes;
      entry.overhangMesh.material.clippingPlanes = planes;
    }
  }

  setAssemblyVisible(visible: boolean): void {
    this.assemblyGroup.visible = visible;
  }

  resetPartTransforms(): void {
    for (const entry of this.partEntries.values()) {
      entry.group.position.copy(entry.basePos);
      entry.group.quaternion.copy(entry.baseQuat);
      if (this.overhangEnabled) this.rebuildOverhangForEntry(entry);
    }
  }

  setPrintBedOverlay(layout: PrintBedLayout | null, show: boolean): void {
    this.bedLayout = layout;
    this.showBedOverlay = show;
    if (show && layout?.placements?.length) {
      const byId = new Map(layout.placements.map((p) => [p.partId, p]));
      for (const [pid, entry] of this.partEntries) {
        const pl = byId.get(pid);
        if (pl) {
          const [rx, ry, rz] = pl.rotationDeg ?? [0, 0, 0];
          const [px, py, pz] = pl.position ?? [0, 0, 0];
          // Matches bed_packer.py / exporters.py rotation matrix R = Rz @ Ry @ Rx
          const euler = new THREE.Euler(
            THREE.MathUtils.degToRad(rx),
            THREE.MathUtils.degToRad(ry),
            THREE.MathUtils.degToRad(rz),
            "ZYX",
          );
          entry.group.quaternion.setFromEuler(euler);
          entry.group.position.set(px, py, pz);
        } else {
          entry.group.position.copy(entry.basePos);
          entry.group.quaternion.copy(entry.baseQuat);
        }
        if (this.overhangEnabled) this.rebuildOverhangForEntry(entry);
      }
    } else if (!show) {
      this.resetPartTransforms();
    }
    this.rebuildBedOverlay();
  }

  private rebuildBedOverlay(): void {
    while (this.bedGroup.children.length > 0) {
      const ch = this.bedGroup.children[0];
      this.bedGroup.remove(ch);
      if ((ch as THREE.Mesh).geometry) (ch as THREE.Mesh).geometry.dispose();
      const mat = (ch as THREE.Mesh).material;
      if (Array.isArray(mat)) mat.forEach((m) => m.dispose());
      else if (mat) mat.dispose();
    }

    if (!this.showBedOverlay || !this.bedLayout) return;
    const [bx, by, bz] = this.bedLayout.bedSizeMm;
    const isLight = this.currentTheme === "light";

    // Build plate surface rectangle centered at origin on Z = -0.05
    const plateGeo = new THREE.PlaneGeometry(bx, by);
    const plateMat = new THREE.MeshBasicMaterial({
      color: this.bedLayout.fits ? (isLight ? 0x3b82f6 : 0x1e3a5f) : 0xef4444,
      transparent: true,
      opacity: this.bedLayout.fits ? 0.14 : 0.18,
      side: THREE.DoubleSide,
      depthWrite: false,
    });
    const plate = new THREE.Mesh(plateGeo, plateMat);
    plate.position.set(0, 0, -0.04);
    this.bedGroup.add(plate);

    // Translucent build volume box wireframe
    const boxGeo = new THREE.BoxGeometry(bx, by, bz);
    const wireGeo = new THREE.EdgesGeometry(boxGeo);
    boxGeo.dispose();
    const wireMat = new THREE.LineBasicMaterial({
      color: this.bedLayout.fits ? 0x3b82f6 : 0xef4444,
      transparent: true,
      opacity: 0.58,
    });
    const wire = new THREE.LineSegments(wireGeo, wireMat);
    wire.position.set(0, 0, bz / 2);
    this.bedGroup.add(wire);

    // Bed perimeter bold frame
    const perimPts = [
      new THREE.Vector3(-bx / 2, -by / 2, 0.05),
      new THREE.Vector3(bx / 2, -by / 2, 0.05),
      new THREE.Vector3(bx / 2, by / 2, 0.05),
      new THREE.Vector3(-bx / 2, by / 2, 0.05),
      new THREE.Vector3(-bx / 2, -by / 2, 0.05),
    ];
    const perimGeo = new THREE.BufferGeometry().setFromPoints(perimPts);
    const perimMat = new THREE.LineBasicMaterial({
      color: this.bedLayout.fits ? 0x38bdf8 : 0xef4444,
    });
    this.bedGroup.add(new THREE.Line(perimGeo, perimMat));
  }

  setPinMarkers(pins: PinRecord[]): void {
    while (this.pinGroup.children.length > 0) {
      const ch = this.pinGroup.children[0];
      this.pinGroup.remove(ch);
      ch.traverse((obj) => {
        if ((obj as THREE.Mesh).geometry) (obj as THREE.Mesh).geometry.dispose();
        const m = (obj as THREE.Mesh).material;
        if (Array.isArray(m)) m.forEach((x) => x.dispose());
        else if (m) m.dispose();
      });
    }

    const size = new THREE.Vector3();
    this.assemblyBox.getSize(size);
    const scale = Math.max(2.2, Math.min(8, size.length() * 0.025));

    for (const pin of pins) {
      const g = new THREE.Group();
      const pos = new THREE.Vector3(pin.position[0] ?? 0, pin.position[1] ?? 0, pin.position[2] ?? 0);
      const norm = new THREE.Vector3(pin.normal[0] ?? 0, pin.normal[1] ?? 0, pin.normal[2] ?? 1).normalize();
      const tip = pos.clone().addScaledVector(norm, scale * 2.2);

      const lineGeo = new THREE.BufferGeometry().setFromPoints([pos, tip]);
      const lineMat = new THREE.LineBasicMaterial({ color: 0xf59e0b });
      const headGeo = new THREE.SphereGeometry(scale * 0.65, 16, 16);
      const headMat = new THREE.MeshBasicMaterial({ color: 0xf59e0b });
      const head = new THREE.Mesh(headGeo, headMat);
      head.position.copy(tip);

      g.add(new THREE.Line(lineGeo, lineMat), head);
      this.pinGroup.add(g);
    }
  }

  private applyMaterialAppearance(): void {
    const hasHighlight = this.highlightedPartIds !== null;
    for (const [id, entry] of this.partEntries) {
      const mat = entry.mesh.material;
      const isSelected = id === this.selectedPartId;
      const isDimmed = hasHighlight && !this.highlightedPartIds!.has(id);

      mat.wireframe = this.displayMode === "wireframe";
      if (this.displayMode === "xray") {
        mat.transparent = true;
        mat.opacity = isDimmed ? 0.1 : 0.34;
        mat.depthWrite = false;
      } else if (isDimmed) {
        mat.transparent = true;
        mat.opacity = 0.2;
        mat.depthWrite = false;
      } else {
        mat.transparent = false;
        mat.opacity = 1;
        mat.depthWrite = true;
      }

      if (isSelected) {
        mat.emissive.setHex(0x1d4ed8);
        mat.emissiveIntensity = 0.28;
      } else if (hasHighlight && !isDimmed) {
        mat.emissive.setHex(0x0ea5e9);
        mat.emissiveIntensity = 0.22;
      } else {
        mat.emissive.setHex(0x000000);
        mat.emissiveIntensity = 0;
      }

      entry.edges.visible =
        this.displayMode === "edges" ||
        this.displayMode === "xray" ||
        isSelected;
      mat.needsUpdate = true;
    }
  }

  toggleProjection(): boolean {
    if (!this.webglAvailable || !this.controls) return this.isOrtho;
    const prev = this.activeCamera;
    const target = this.controls.target.clone();
    const dist = prev.position.distanceTo(target);
    this.isOrtho = !this.isOrtho;

    if (this.isOrtho) {
      const w = Math.max(this.container.clientWidth, 1);
      const h = Math.max(this.container.clientHeight, 1);
      const aspect = w / h;
      const frustumHeight = 2 * dist * Math.tan(THREE.MathUtils.degToRad(this.perspCamera.fov / 2));
      this.orthoCamera.left = (-frustumHeight * aspect) / 2;
      this.orthoCamera.right = (frustumHeight * aspect) / 2;
      this.orthoCamera.top = frustumHeight / 2;
      this.orthoCamera.bottom = -frustumHeight / 2;
      this.orthoCamera.zoom = 1;
      this.orthoCamera.position.copy(prev.position);
      this.orthoCamera.up.set(0, 0, 1);
      this.orthoCamera.lookAt(target);
      this.orthoCamera.updateProjectionMatrix();
      this.activeCamera = this.orthoCamera;
    } else {
      this.perspCamera.position.copy(prev.position);
      this.perspCamera.up.set(0, 0, 1);
      this.perspCamera.lookAt(target);
      this.perspCamera.updateProjectionMatrix();
      this.activeCamera = this.perspCamera;
    }

    this.controls.object = this.activeCamera;
    this.controls.update();
    return this.isOrtho;
  }

  setCameraPreset(preset: CameraPreset, animate = true): void {
    if (!this.webglAvailable || !this.controls) return;
    const box = this.assemblyBox;
    const center = new THREE.Vector3();
    const size = new THREE.Vector3();
    box.getCenter(center);
    box.getSize(size);
    const maxDim = Math.max(size.x, size.y, size.z, 20);
    const dist = maxDim * 2.1;

    const dirs: Record<CameraPreset, THREE.Vector3> = {
      iso: new THREE.Vector3(1, -1.05, 0.82).normalize(),
      front: new THREE.Vector3(0, -1, 0),
      back: new THREE.Vector3(0, 1, 0),
      right: new THREE.Vector3(1, 0, 0),
      left: new THREE.Vector3(-1, 0, 0),
      top: new THREE.Vector3(0, -0.001, 1).normalize(),
      bottom: new THREE.Vector3(0, 0.001, -1).normalize(),
      fit: this.activeCamera.position.clone().sub(this.controls.target).normalize(),
    };

    const dir = dirs[preset];
    if (dir.lengthSq() < 1e-6) dir.set(1, -1, 0.8).normalize();
    const toPos = center.clone().addScaledVector(dir, dist);

    if (this.isOrtho) {
      const aspect = Math.max(this.container.clientWidth, 1) / Math.max(this.container.clientHeight, 1);
      const fh = Math.max(maxDim * 1.45, 25);
      this.orthoCamera.left = (-fh * aspect) / 2;
      this.orthoCamera.right = (fh * aspect) / 2;
      this.orthoCamera.top = fh / 2;
      this.orthoCamera.bottom = -fh / 2;
      this.orthoCamera.zoom = 1;
      this.orthoCamera.updateProjectionMatrix();
    }

    if (!animate) {
      this.activeCamera.position.copy(toPos);
      this.controls.target.copy(center);
      this.controls.update();
      return;
    }

    this.tween = {
      start: performance.now(),
      duration: 280,
      fromPos: this.activeCamera.position.clone(),
      toPos,
      fromTarget: this.controls.target.clone(),
      toTarget: center,
    };
  }

  focusPoint(point: [number, number, number], normal?: [number, number, number]): void {
    if (!this.controls) return;
    const p = new THREE.Vector3(point[0], point[1], point[2]);
    const n = normal
      ? new THREE.Vector3(normal[0], normal[1], normal[2]).normalize()
      : new THREE.Vector3(1, -1, 0.8).normalize();
    const size = new THREE.Vector3();
    this.assemblyBox.getSize(size);
    const dist = Math.max(size.length() * 0.75, 45);
    this.tween = {
      start: performance.now(),
      duration: 300,
      fromPos: this.activeCamera.position.clone(),
      toPos: p.clone().addScaledVector(n, dist),
      fromTarget: this.controls.target.clone(),
      toTarget: p,
    };
  }

  raycastPart(clientX: number, clientY: number): {
    partId: string;
    point: THREE.Vector3;
    normal: THREE.Vector3;
    object: THREE.Object3D;
  } | null {
    if (!this.renderer) return null;
    const rect = this.renderer.domElement.getBoundingClientRect();
    const ndc = new THREE.Vector2(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      -((clientY - rect.top) / rect.height) * 2 + 1,
    );
    this.raycaster.setFromCamera(ndc, this.activeCamera);

    const targets: THREE.Object3D[] = [];
    for (const entry of this.partEntries.values()) {
      if (entry.group.visible) targets.push(entry.mesh);
    }
    const hits = this.raycaster.intersectObjects(targets, false);
    if (!hits.length) return null;
    const hit = hits[0];
    const partId = String(hit.object.userData.partId ?? "");
    const worldNormal = new THREE.Vector3(0, 0, 1);
    if (hit.face) {
      worldNormal.copy(hit.face.normal).transformDirection(hit.object.matrixWorld).normalize();
    }
    return {
      partId,
      point: hit.point.clone(),
      normal: worldNormal,
      object: hit.object,
    };
  }

  projectToScreen(worldPos: THREE.Vector3): { x: number; y: number; visible: boolean } {
    const v = worldPos.clone().project(this.activeCamera);
    const w = this.container.clientWidth;
    const h = this.container.clientHeight;
    return {
      x: (v.x * 0.5 + 0.5) * w,
      y: (-v.y * 0.5 + 0.5) * h,
      visible: v.z >= -1 && v.z <= 1,
    };
  }

  captureSnapshotDataUrl(overlayCanvas?: HTMLCanvasElement | null): string | null {
    if (!this.renderer) return null;
    this.renderer.render(this.scene, this.activeCamera);
    const src = this.renderer.domElement;
    const maxW = 640;
    const scale = Math.min(1, maxW / Math.max(src.width, 1));
    const cw = Math.max(1, Math.round(src.width * scale));
    const ch = Math.max(1, Math.round(src.height * scale));
    const out = document.createElement("canvas");
    out.width = cw;
    out.height = ch;
    const ctx = out.getContext("2d");
    if (!ctx) return null;
    ctx.fillStyle = this.currentTheme === "light" ? "#e9eef5" : "#12171f";
    ctx.fillRect(0, 0, cw, ch);
    ctx.drawImage(src, 0, 0, cw, ch);
    if (overlayCanvas) {
      ctx.drawImage(overlayCanvas, 0, 0, cw, ch);
    }
    return out.toDataURL("image/png");
  }

  private handleResize(): void {
    if (!this.renderer) return;
    const w = Math.max(this.container.clientWidth, 1);
    const h = Math.max(this.container.clientHeight, 1);
    this.renderer.setSize(w, h, false);
    this.perspCamera.aspect = w / h;
    this.perspCamera.updateProjectionMatrix();

    const frustumH = this.orthoCamera.top - this.orthoCamera.bottom;
    const aspect = w / h;
    this.orthoCamera.left = (-frustumH * aspect) / 2;
    this.orthoCamera.right = (frustumH * aspect) / 2;
    this.orthoCamera.updateProjectionMatrix();
  }

  private updateViewCube(): void {
    if (!this.viewCubeEl) return;
    const inv = new THREE.Matrix4().copy(this.activeCamera.matrixWorldInverse);
    // Align Z-up CAD cube faces with CSS Y-up screen space
    const zUpToCss = new THREE.Matrix4().makeRotationX(-Math.PI / 2);
    const m = new THREE.Matrix4().multiplyMatrices(inv, zUpToCss);
    const e = m.elements;
    this.viewCubeEl.style.transform = `matrix3d(${e[0]},${-e[1]},${e[2]},0,${-e[4]},${e[5]},${-e[6]},0,${e[8]},${-e[9]},${e[10]},0,0,0,0,1)`;
  }

  private startLoop(): void {
    const tick = (now: number) => {
      if (this.disposed || !this.renderer) return;
      this.rafId = requestAnimationFrame(tick);
      const dt = Math.min(0.05, Math.max(0.001, (now - this.lastTime) / 1000));
      this.lastTime = now;

      if (this.tween && this.controls) {
        const u = Math.min(1, (now - this.tween.start) / this.tween.duration);
        const eased = 1 - Math.pow(1 - u, 3);
        this.activeCamera.position.lerpVectors(this.tween.fromPos, this.tween.toPos, eased);
        this.controls.target.lerpVectors(this.tween.fromTarget, this.tween.toTarget, eased);
        if (u >= 1) this.tween = null;
      }

      this.controls?.update();
      for (const cb of this.frameCallbacks) cb(dt);
      this.updateViewCube();
      this.renderer.render(this.scene, this.activeCamera);
    };
    this.rafId = requestAnimationFrame(tick);
  }

  dispose(): void {
    this.disposed = true;
    cancelAnimationFrame(this.rafId);
    this.resizeObserver?.disconnect();
    this.controls?.dispose();
    this.renderer?.dispose();
  }
}

/**
 * Extracts downward-facing triangles exceeding 45 deg overhang (nz < -cos(45°))
 * evaluated in the part's current orientation relative to its own minZ resting plane.
 */
function buildOverhangOverlayGeometry(
  positions: number[],
  indices: number[],
  quat?: THREE.Quaternion,
  offset?: THREE.Vector3,
): THREE.BufferGeometry {
  const threshold = -Math.cos(THREE.MathUtils.degToRad(45));
  const outPos: number[] = [];
  const aVec = new THREE.Vector3();
  const bVec = new THREE.Vector3();
  const cVec = new THREE.Vector3();
  const uVec = new THREE.Vector3();
  const vVec = new THREE.Vector3();
  const nVec = new THREE.Vector3();
  const rot = quat ?? new THREE.Quaternion();
  const off = offset ?? new THREE.Vector3();

  let minZ = Infinity;
  for (let i = 0; i + 2 < positions.length; i += 3) {
    aVec.set(positions[i], positions[i + 1], positions[i + 2]).applyQuaternion(rot).add(off);
    if (aVec.z < minZ) minZ = aVec.z;
  }
  if (!Number.isFinite(minZ)) minZ = 0;

  for (let i = 0; i + 2 < indices.length; i += 3) {
    const a = indices[i] * 3;
    const b = indices[i + 1] * 3;
    const c = indices[i + 2] * 3;
    const ax = positions[a], ay = positions[a + 1], az = positions[a + 2];
    const bx = positions[b], by = positions[b + 1], bz = positions[b + 2];
    const cx = positions[c], cy = positions[c + 1], cz = positions[c + 2];

    aVec.set(ax, ay, az).applyQuaternion(rot).add(off);
    bVec.set(bx, by, bz).applyQuaternion(rot).add(off);
    cVec.set(cx, cy, cz).applyQuaternion(rot).add(off);

    uVec.subVectors(bVec, aVec);
    vVec.subVectors(cVec, aVec);
    nVec.crossVectors(uVec, vVec);
    const len = nVec.length();
    if (len < 1e-8) continue;

    // Ignore triangles resting flat on this part's bottom plane (within 0.25 mm of minZ)
    const avgZ = (aVec.z + bVec.z + cVec.z) / 3;
    if (avgZ > minZ + 0.25 && nVec.z / len < threshold) {
      // Store local coordinates because overhangMesh sits inside entry.group
      outPos.push(ax, ay, az, bx, by, bz, cx, cy, cz);
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute("position", new THREE.Float32BufferAttribute(outPos, 3));
  return geo;
}
