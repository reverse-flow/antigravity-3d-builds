import * as THREE from "three";
import * as CANNON from "cannon-es";
import type { PhysicsBody, PhysicsJoint, PhysicsState } from "../types";
import type { CadScene } from "./scene";

export type PhysicsMode = "idle" | "live" | "replay";

interface SimBodyLink {
  partId: string;
  body: CANNON.Body;
  comMm: THREE.Vector3;
  initPosMm: THREE.Vector3;
  initQuat: THREE.Quaternion;
}

const MM_TO_M = 0.001;
const M_TO_MM = 1000;

export class PhysicsController {
  private cadScene: CadScene;
  private mode: PhysicsMode = "idle";
  private physicsState: PhysicsState | null = null;

  // Tier 1: cannon-es
  private world: CANNON.World | null = null;
  private links = new Map<string, SimBodyLink>();
  private paused = false;
  private dragBody: CANNON.Body | null = null;
  private dragTarget: CANNON.Body | null = null;
  private dragConstraint: CANNON.PointToPointConstraint | null = null;
  private dragPlane = new THREE.Plane();
  private raycaster = new THREE.Raycaster();

  // Tier 2: MuJoCo replay
  private replayTime = 0;
  private replaySpeed = 1;
  private replayPlaying = false;
  private replayPosScale = 1; // auto-detect meters vs mm
  private onReplayTick?: (t: number, duration: number) => void;

  constructor(cadScene: CadScene) {
    this.cadScene = cadScene;
    this.attachDragHandlers();
    this.cadScene.onFrame((dt) => this.step(dt));
  }

  setOnReplayTick(cb: (t: number, duration: number) => void): void {
    this.onReplayTick = cb;
  }

  setPhysicsState(state: PhysicsState | null): void {
    this.physicsState = state;
    if (state?.mujocoFrames?.length) {
      // Detect whether MuJoCo frame positions are in meters or mm relative to assembly size
      const size = new THREE.Vector3();
      this.cadScene.getAssemblyBox().getSize(size);
      const maxAssy = Math.max(size.x, size.y, size.z, 1);
      let maxFrameMag = 0;
      for (const f of state.mujocoFrames.slice(0, 8)) {
        for (const pose of Object.values(f.poses ?? {})) {
          maxFrameMag = Math.max(
            maxFrameMag,
            Math.abs(pose.pos[0]),
            Math.abs(pose.pos[1]),
            Math.abs(pose.pos[2]),
          );
        }
      }
      this.replayPosScale = maxAssy > 5 && maxFrameMag > 0 && maxFrameMag < 5 ? M_TO_MM : 1;
    }
    if (this.mode === "live") {
      this.buildCannonWorld();
    }
  }

  getMode(): PhysicsMode {
    return this.mode;
  }

  isPaused(): boolean {
    return this.paused;
  }

  getReplayDuration(): number {
    const frames = this.physicsState?.mujocoFrames;
    if (!frames?.length) return 0;
    return frames[frames.length - 1].t || this.physicsState?.durationS || frames.length / (this.physicsState?.fps || 30);
  }

  getReplayTime(): number {
    return this.replayTime;
  }

  isReplayPlaying(): boolean {
    return this.replayPlaying;
  }

  startLive(): void {
    this.mode = "live";
    this.paused = false;
    this.replayPlaying = false;
    this.cadScene.resetPartTransforms();
    this.buildCannonWorld();
  }

  startReplay(): boolean {
    if (!this.physicsState?.mujocoFrames?.length) return false;
    this.mode = "replay";
    this.replayTime = 0;
    this.replayPlaying = true;
    this.applyReplayAt(0);
    return true;
  }

  stop(): void {
    this.mode = "idle";
    this.paused = false;
    this.replayPlaying = false;
    this.clearDrag();
    this.cadScene.resetPartTransforms();
    this.cadScene.setOrbitEnabled(true);
  }

  togglePause(): boolean {
    if (this.mode === "live") {
      this.paused = !this.paused;
      return this.paused;
    }
    if (this.mode === "replay") {
      this.replayPlaying = !this.replayPlaying;
      return !this.replayPlaying;
    }
    return false;
  }

  setReplayPlaying(playing: boolean): void {
    if (this.mode !== "replay" && this.physicsState?.mujocoFrames?.length) {
      this.mode = "replay";
    }
    this.replayPlaying = playing;
  }

  setReplaySpeed(speed: number): void {
    this.replaySpeed = speed;
  }

  seekReplay(t: number): void {
    if (!this.physicsState?.mujocoFrames?.length) return;
    this.mode = "replay";
    const dur = this.getReplayDuration();
    this.replayTime = Math.max(0, Math.min(dur, t));
    this.applyReplayAt(this.replayTime);
  }

  reset(): void {
    if (this.mode === "live") {
      this.paused = false;
      this.cadScene.resetPartTransforms();
      this.buildCannonWorld();
    } else if (this.mode === "replay") {
      this.replayTime = 0;
      this.applyReplayAt(0);
    } else {
      this.cadScene.resetPartTransforms();
    }
  }

  dropTest(): void {
    if (this.mode !== "live") this.startLive();
    const box = this.cadScene.getAssemblyBox();
    const liftMm = Math.max(40, (box.max.z - box.min.z) * 1.1);
    for (const link of this.links.values()) {
      if (link.body.type === CANNON.Body.STATIC) continue;
      link.body.position.set(
        link.comMm.x * MM_TO_M,
        link.comMm.y * MM_TO_M,
        (link.comMm.z + liftMm) * MM_TO_M,
      );
      link.body.velocity.setZero();
      link.body.angularVelocity.setZero();
      link.body.quaternion.set(0, 0, 0, 1);
      link.body.wakeUp();
    }
  }

  tipTest(): void {
    if (this.mode !== "live") this.startLive();
    for (const link of this.links.values()) {
      if (link.body.type === CANNON.Body.STATIC) continue;
      const impulse = new CANNON.Vec3(link.body.mass * 0.9, 0, 0);
      link.body.applyImpulse(impulse, new CANNON.Vec3(0, 0, 0.04));
      link.body.wakeUp();
    }
  }

  pushImpulse(): void {
    if (this.mode !== "live") this.startLive();
    for (const link of this.links.values()) {
      if (link.body.type === CANNON.Body.STATIC) continue;
      const impulse = new CANNON.Vec3(
        link.body.mass * 0.75,
        link.body.mass * 0.35,
        link.body.mass * 0.55,
      );
      link.body.applyImpulse(impulse);
      link.body.wakeUp();
    }
  }

  private buildCannonWorld(): void {
    const world = new CANNON.World();
    world.gravity.set(0, 0, -9.81);
    world.broadphase = new CANNON.NaiveBroadphase();
    world.allowSleep = true;
    world.defaultContactMaterial.friction = 0.48;
    world.defaultContactMaterial.restitution = 0.16;

    // Ground plane at Z = minZ (or 0) facing +Z
    const minZ = Math.min(0, this.cadScene.getAssemblyBox().min.z) * MM_TO_M;
    const ground = new CANNON.Body({
      type: CANNON.Body.STATIC,
      shape: new CANNON.Plane(),
      position: new CANNON.Vec3(0, 0, minZ),
    });
    // CANNON.Plane faces +Z natively — matches Three.js Z-up!
    world.addBody(ground);

    this.links.clear();
    const entries = this.cadScene.getPartEntries();
    const bodySpecs = new Map<string, PhysicsBody>();
    for (const b of this.physicsState?.bodies ?? []) {
      bodySpecs.set(b.partId, b);
    }

    for (const [partId, entry] of entries) {
      if (!entry.group.visible) continue;
      const spec = bodySpecs.get(partId);
      const box = new THREE.Box3().setFromObject(entry.mesh);
      const sizeMm = new THREE.Vector3();
      const centerMm = new THREE.Vector3();
      box.getSize(sizeMm);
      box.getCenter(centerMm);

      const comMm = spec?.com
        ? new THREE.Vector3(spec.com[0], spec.com[1], spec.com[2])
        : centerMm.clone();

      const massKg = Math.max(
        0.005,
        spec?.massKg ?? spec?.mass ?? (spec?.massG ?? entry.data.massG ?? 25) * 0.001,
      );
      const isStatic = Boolean(spec?.fixed);

      const shape = this.buildShapeForBody(spec, sizeMm, centerMm, comMm);
      const body = new CANNON.Body({
        mass: isStatic ? 0 : massKg,
        type: isStatic ? CANNON.Body.STATIC : CANNON.Body.DYNAMIC,
        position: new CANNON.Vec3(comMm.x * MM_TO_M, comMm.y * MM_TO_M, comMm.z * MM_TO_M),
        linearDamping: 0.04,
        angularDamping: 0.08,
      });
      body.addShape(shape, this.getShapeOffset(spec, centerMm, comMm));
      world.addBody(body);

      this.links.set(partId, {
        partId,
        body,
        comMm: comMm.clone(),
        initPosMm: entry.basePos.clone(),
        initQuat: entry.baseQuat.clone(),
      });
    }

    // Add joints (hinge/revolute, fixed, gear approximation)
    for (const j of this.physicsState?.joints ?? []) {
      this.addJoint(world, j);
    }

    this.world = world;
  }

  private buildShapeForBody(
    spec: PhysicsBody | undefined,
    sizeMm: THREE.Vector3,
    _centerMm: THREE.Vector3,
    comMm: THREE.Vector3,
  ): CANNON.Shape {
    // Use simplified convex hull if valid and clean, else box collider (robust & fast)
    if (
      spec?.hullVertices &&
      spec.hullIndices &&
      spec.hullVertices.length >= 12 &&
      spec.hullIndices.length >= 12 &&
      spec.hullVertices.length / 3 <= 64
    ) {
      try {
        const verts: CANNON.Vec3[] = [];
        for (let i = 0; i + 2 < spec.hullVertices.length; i += 3) {
          verts.push(
            new CANNON.Vec3(
              (spec.hullVertices[i] - comMm.x) * MM_TO_M,
              (spec.hullVertices[i + 1] - comMm.y) * MM_TO_M,
              (spec.hullVertices[i + 2] - comMm.z) * MM_TO_M,
            ),
          );
        }
        const faces: number[][] = [];
        for (let i = 0; i + 2 < spec.hullIndices.length; i += 3) {
          faces.push([spec.hullIndices[i], spec.hullIndices[i + 1], spec.hullIndices[i + 2]]);
        }
        return new CANNON.ConvexPolyhedron({ vertices: verts, faces });
      } catch {
        // Fallback to box below
      }
    }
    return new CANNON.Box(
      new CANNON.Vec3(
        Math.max(0.002, (sizeMm.x * 0.5) * MM_TO_M),
        Math.max(0.002, (sizeMm.y * 0.5) * MM_TO_M),
        Math.max(0.002, (sizeMm.z * 0.5) * MM_TO_M),
      ),
    );
  }

  private getShapeOffset(
    spec: PhysicsBody | undefined,
    centerMm: THREE.Vector3,
    comMm: THREE.Vector3,
  ): CANNON.Vec3 {
    if (spec?.hullVertices?.length && spec.hullVertices.length / 3 <= 64) {
      return new CANNON.Vec3(0, 0, 0);
    }
    return new CANNON.Vec3(
      (centerMm.x - comMm.x) * MM_TO_M,
      (centerMm.y - comMm.y) * MM_TO_M,
      (centerMm.z - comMm.z) * MM_TO_M,
    );
  }

  private addJoint(world: CANNON.World, joint: PhysicsJoint): void {
    const childLink = this.links.get(joint.child);
    if (!childLink) return;
    const parentLink = joint.parent === "world" ? null : this.links.get(joint.parent);

    if (joint.type === "fixed" && parentLink) {
      world.addConstraint(new CANNON.LockConstraint(parentLink.body, childLink.body));
      return;
    }

    if ((joint.type === "hinge" || joint.type === "revolute") && parentLink) {
      const anchor = joint.anchor ?? [childLink.comMm.x, childLink.comMm.y, childLink.comMm.z];
      const axis = joint.axis ?? [0, 0, 1];
      const pivotA = new CANNON.Vec3(
        (anchor[0] - parentLink.comMm.x) * MM_TO_M,
        (anchor[1] - parentLink.comMm.y) * MM_TO_M,
        (anchor[2] - parentLink.comMm.z) * MM_TO_M,
      );
      const pivotB = new CANNON.Vec3(
        (anchor[0] - childLink.comMm.x) * MM_TO_M,
        (anchor[1] - childLink.comMm.y) * MM_TO_M,
        (anchor[2] - childLink.comMm.z) * MM_TO_M,
      );
      const cAxis = new CANNON.Vec3(axis[0], axis[1], axis[2]);
      world.addConstraint(
        new CANNON.HingeConstraint(parentLink.body, childLink.body, {
          pivotA,
          pivotB,
          axisA: cAxis,
          axisB: cAxis,
        }),
      );
    }
  }

  private attachDragHandlers(): void {
    const dom = this.cadScene.renderer?.domElement;
    if (!dom) return;

    dom.addEventListener("pointerdown", (e) => {
      if (this.mode !== "live" || e.button !== 0 || !this.world) return;
      const hit = this.cadScene.raycastPart(e.clientX, e.clientY);
      if (!hit) return;
      const link = this.links.get(hit.partId);
      if (!link || link.body.type === CANNON.Body.STATIC) return;

      this.cadScene.setOrbitEnabled(false);
      this.dragBody = link.body;
      const camDir = new THREE.Vector3();
      this.cadScene.getCamera().getWorldDirection(camDir);
      this.dragPlane.setFromNormalAndCoplanarPoint(camDir.negate(), hit.point);

      this.dragTarget = new CANNON.Body({ mass: 0, type: CANNON.Body.KINEMATIC });
      const hp = new CANNON.Vec3(hit.point.x * MM_TO_M, hit.point.y * MM_TO_M, hit.point.z * MM_TO_M);
      this.dragTarget.position.copy(hp);
      this.world.addBody(this.dragTarget);

      const localPivot = link.body.pointToLocalFrame(hp);
      this.dragConstraint = new CANNON.PointToPointConstraint(
        link.body,
        localPivot,
        this.dragTarget,
        new CANNON.Vec3(0, 0, 0),
        Math.max(10, link.body.mass * 30),
      );
      this.world.addConstraint(this.dragConstraint);
      link.body.wakeUp();
    });

    window.addEventListener("pointermove", (e) => {
      if (!this.dragTarget || !this.cadScene.renderer) return;
      const rect = this.cadScene.renderer.domElement.getBoundingClientRect();
      const ndc = new THREE.Vector2(
        ((e.clientX - rect.left) / rect.width) * 2 - 1,
        -((e.clientY - rect.top) / rect.height) * 2 + 1,
      );
      this.raycaster.setFromCamera(ndc, this.cadScene.getCamera());
      const out = new THREE.Vector3();
      if (this.raycaster.ray.intersectPlane(this.dragPlane, out)) {
        this.dragTarget.position.set(out.x * MM_TO_M, out.y * MM_TO_M, out.z * MM_TO_M);
      }
    });

    window.addEventListener("pointerup", () => {
      if (this.dragBody) {
        this.clearDrag();
        this.cadScene.setOrbitEnabled(true);
      }
    });
  }

  private clearDrag(): void {
    if (this.world && this.dragConstraint) this.world.removeConstraint(this.dragConstraint);
    if (this.world && this.dragTarget) this.world.removeBody(this.dragTarget);
    this.dragBody = null;
    this.dragTarget = null;
    this.dragConstraint = null;
  }

  private step(dt: number): void {
    if (this.mode === "live" && this.world && !this.paused) {
      this.world.step(1 / 60, dt, 3);
      for (const link of this.links.values()) {
        const entry = this.cadScene.getPartEntries().get(link.partId);
        if (!entry) continue;
        const q = new THREE.Quaternion(
          link.body.quaternion.x,
          link.body.quaternion.y,
          link.body.quaternion.z,
          link.body.quaternion.w,
        );
        // Apply body transform relative to initial COM offset so geometry rotates about COM
        const bodyPosMm = new THREE.Vector3(
          link.body.position.x * M_TO_MM,
          link.body.position.y * M_TO_MM,
          link.body.position.z * M_TO_MM,
        );
        const rotatedCom = link.comMm.clone().applyQuaternion(q);
        entry.group.quaternion.copy(q);
        entry.group.position.copy(bodyPosMm).sub(rotatedCom);
      }
      return;
    }

    if (this.mode === "replay" && this.physicsState?.mujocoFrames?.length) {
      const dur = this.getReplayDuration();
      if (this.replayPlaying && dur > 0) {
        this.replayTime = (this.replayTime + dt * this.replaySpeed) % dur;
        this.applyReplayAt(this.replayTime);
        this.onReplayTick?.(this.replayTime, dur);
      }
    }
  }

  private applyReplayAt(t: number): void {
    const frames = this.physicsState?.mujocoFrames;
    if (!frames?.length) return;

    let f0 = frames[0];
    let f1 = frames[frames.length - 1];
    for (let i = 0; i < frames.length - 1; i++) {
      if (t >= frames[i].t && t <= frames[i + 1].t) {
        f0 = frames[i];
        f1 = frames[i + 1];
        break;
      }
    }
    const span = Math.max(1e-6, f1.t - f0.t);
    const alpha = Math.max(0, Math.min(1, (t - f0.t) / span));

    const p0 = new THREE.Vector3();
    const p1 = new THREE.Vector3();
    const q0 = new THREE.Quaternion();
    const q1 = new THREE.Quaternion();

    for (const [partId, pose0] of Object.entries(f0.poses ?? {})) {
      const entry = this.cadScene.getPartEntries().get(partId);
      if (!entry) continue;
      const pose1 = f1.poses?.[partId] ?? pose0;
      p0.set(pose0.pos[0], pose0.pos[1], pose0.pos[2]).multiplyScalar(this.replayPosScale);
      p1.set(pose1.pos[0], pose1.pos[1], pose1.pos[2]).multiplyScalar(this.replayPosScale);
      q0.set(pose0.quat[0], pose0.quat[1], pose0.quat[2], pose0.quat[3]).normalize();
      q1.set(pose1.quat[0], pose1.quat[1], pose1.quat[2], pose1.quat[3]).normalize();
      p0.lerp(p1, alpha);
      q0.slerp(q1, alpha);

      entry.group.position.copy(p0);
      entry.group.quaternion.copy(q0);
    }
  }
}
