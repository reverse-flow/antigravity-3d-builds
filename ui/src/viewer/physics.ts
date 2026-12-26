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
  private worldAnchor: CANNON.Body | null = null;
  private links = new Map<string, SimBodyLink>();
  private sliders: Array<{ link: SimBodyLink; axis: THREE.Vector3; initPosMm: THREE.Vector3; limits: [number, number] | null }> = [];
  private gears: Array<{ bodyA: SimBodyLink; bodyB: SimBodyLink; axis: THREE.Vector3; ratio: number }> = [];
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
  private replayPosScale = 1; // backend always emits mm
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
    // Backend physics_engine.py always outputs mujocoFrames positions in millimeters.
    this.replayPosScale = 1;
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

  getReplaySpeed(): number {
    return this.replaySpeed;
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

    // Static world anchor at origin for ground-pinned joints.
    const worldAnchor = new CANNON.Body({ mass: 0, type: CANNON.Body.STATIC });
    world.addBody(worldAnchor);
    this.worldAnchor = worldAnchor;

    this.links.clear();
    this.sliders = [];
    this.gears = [];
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

      const { shape, offset } = this.buildShapeAndOffset(spec, sizeMm, centerMm, comMm);
      const body = new CANNON.Body({
        mass: isStatic ? 0 : massKg,
        type: isStatic ? CANNON.Body.STATIC : CANNON.Body.DYNAMIC,
        position: new CANNON.Vec3(comMm.x * MM_TO_M, comMm.y * MM_TO_M, comMm.z * MM_TO_M),
        linearDamping: 0.04,
        angularDamping: 0.08,
      });
      body.addShape(shape, offset);
      world.addBody(body);

      this.links.set(partId, {
        partId,
        body,
        comMm: comMm.clone(),
        initPosMm: entry.basePos.clone(),
        initQuat: entry.baseQuat.clone(),
      });
    }

    // Add joints (fixed, hinge/revolute, ball, slider/prismatic, gear, including parent === "world")
    for (const j of this.physicsState?.joints ?? []) {
      this.addJoint(world, j);
    }

    this.world = world;
  }

  private buildShapeAndOffset(
    spec: PhysicsBody | undefined,
    sizeMm: THREE.Vector3,
    centerMm: THREE.Vector3,
    comMm: THREE.Vector3,
  ): { shape: CANNON.Shape; offset: CANNON.Vec3 } {
    const zeroOffset = new CANNON.Vec3(0, 0, 0);

    // Server physics_engine.py emits spec.hull = { vertices: [x,y,z][], faces: [i,j,k][] }
    if (
      spec?.hull?.vertices &&
      spec.hull.faces &&
      spec.hull.vertices.length >= 4 &&
      spec.hull.faces.length >= 4 &&
      spec.hull.vertices.length <= 64
    ) {
      try {
        const verts = spec.hull.vertices.map(
          (v) =>
            new CANNON.Vec3(
              (v[0] - comMm.x) * MM_TO_M,
              (v[1] - comMm.y) * MM_TO_M,
              (v[2] - comMm.z) * MM_TO_M,
            ),
        );
        const faces = spec.hull.faces.map((f) => [f[0], f[1], f[2]]);
        return {
          shape: new CANNON.ConvexPolyhedron({ vertices: verts, faces }),
          offset: zeroOffset,
        };
      } catch {
        // Fallback to box below with consistent box center offset
      }
    }

    // Legacy flat hullVertices / hullIndices format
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
        return {
          shape: new CANNON.ConvexPolyhedron({ vertices: verts, faces }),
          offset: zeroOffset,
        };
      } catch {
        // Fallback to box below with consistent box center offset
      }
    }

    return {
      shape: new CANNON.Box(
        new CANNON.Vec3(
          Math.max(0.002, (sizeMm.x * 0.5) * MM_TO_M),
          Math.max(0.002, (sizeMm.y * 0.5) * MM_TO_M),
          Math.max(0.002, (sizeMm.z * 0.5) * MM_TO_M),
        ),
      ),
      offset: new CANNON.Vec3(
        (centerMm.x - comMm.x) * MM_TO_M,
        (centerMm.y - comMm.y) * MM_TO_M,
        (centerMm.z - comMm.z) * MM_TO_M,
      ),
    };
  }

  private addJoint(world: CANNON.World, joint: PhysicsJoint): void {
    const childLink = this.links.get(joint.child);
    if (!childLink) return;
    const isWorldParent = !joint.parent || joint.parent === "world";
    const parentLink = isWorldParent ? null : this.links.get(joint.parent);
    const parentBody = parentLink ? parentLink.body : isWorldParent ? this.worldAnchor : null;
    if (!parentBody) return;
    const parentComMm = parentLink ? parentLink.comMm : new THREE.Vector3(0, 0, 0);

    const anchor = joint.anchor ?? [childLink.comMm.x, childLink.comMm.y, childLink.comMm.z];
    const axisArr = joint.axis ?? [0, 0, 1];
    const axisVec = new THREE.Vector3(axisArr[0], axisArr[1], axisArr[2]);
    if (axisVec.lengthSq() < 1e-8) axisVec.set(0, 0, 1);
    else axisVec.normalize();

    if (joint.type === "fixed") {
      world.addConstraint(new CANNON.LockConstraint(parentBody, childLink.body));
      return;
    }

    if (joint.type === "hinge" || joint.type === "revolute") {
      const pivotA = new CANNON.Vec3(
        (anchor[0] - parentComMm.x) * MM_TO_M,
        (anchor[1] - parentComMm.y) * MM_TO_M,
        (anchor[2] - parentComMm.z) * MM_TO_M,
      );
      const pivotB = new CANNON.Vec3(
        (anchor[0] - childLink.comMm.x) * MM_TO_M,
        (anchor[1] - childLink.comMm.y) * MM_TO_M,
        (anchor[2] - childLink.comMm.z) * MM_TO_M,
      );
      const cAxis = new CANNON.Vec3(axisVec.x, axisVec.y, axisVec.z);
      world.addConstraint(
        new CANNON.HingeConstraint(parentBody, childLink.body, {
          pivotA,
          pivotB,
          axisA: cAxis,
          axisB: cAxis,
        }),
      );
      return;
    }

    if (joint.type === "ball") {
      const pivotA = new CANNON.Vec3(
        (anchor[0] - parentComMm.x) * MM_TO_M,
        (anchor[1] - parentComMm.y) * MM_TO_M,
        (anchor[2] - parentComMm.z) * MM_TO_M,
      );
      const pivotB = new CANNON.Vec3(
        (anchor[0] - childLink.comMm.x) * MM_TO_M,
        (anchor[1] - childLink.comMm.y) * MM_TO_M,
        (anchor[2] - childLink.comMm.z) * MM_TO_M,
      );
      world.addConstraint(
        new CANNON.PointToPointConstraint(parentBody, pivotA, childLink.body, pivotB),
      );
      return;
    }

    if (joint.type === "prismatic" || joint.type === "slider") {
      childLink.body.angularFactor.set(0, 0, 0);
      this.sliders.push({
        link: childLink,
        axis: axisVec,
        initPosMm: childLink.comMm.clone(),
        limits: joint.limits ?? null,
      });
      return;
    }

    if (joint.type === "gear" && parentLink) {
      this.gears.push({
        bodyA: parentLink,
        bodyB: childLink,
        axis: axisVec,
        ratio: Number.isFinite(joint.ratio) ? Number(joint.ratio) : -1,
      });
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

      // Enforce prismatic/slider axes & limits
      for (const s of this.sliders) {
        const b = s.link.body;
        const initM = s.initPosMm.clone().multiplyScalar(MM_TO_M);
        const rel = new THREE.Vector3(
          b.position.x - initM.x,
          b.position.y - initM.y,
          b.position.z - initM.z,
        );
        let proj = rel.dot(s.axis);
        let velProj = new THREE.Vector3(b.velocity.x, b.velocity.y, b.velocity.z).dot(s.axis);
        if (s.limits) {
          const minM = s.limits[0] * MM_TO_M;
          const maxM = s.limits[1] * MM_TO_M;
          if (proj < minM) {
            proj = minM;
            velProj = Math.max(0, velProj);
          } else if (proj > maxM) {
            proj = maxM;
            velProj = Math.min(0, velProj);
          }
        }
        b.position.set(
          initM.x + s.axis.x * proj,
          initM.y + s.axis.y * proj,
          initM.z + s.axis.z * proj,
        );
        b.velocity.set(s.axis.x * velProj, s.axis.y * velProj, s.axis.z * velProj);
        b.angularVelocity.setZero();
      }

      // Approximate gear ratio coupling along the shared axis
      for (const g of this.gears) {
        const wa = new THREE.Vector3(
          g.bodyA.body.angularVelocity.x,
          g.bodyA.body.angularVelocity.y,
          g.bodyA.body.angularVelocity.z,
        ).dot(g.axis);
        const wbTarget = wa * g.ratio;
        g.bodyB.body.angularVelocity.set(
          g.axis.x * wbTarget,
          g.axis.y * wbTarget,
          g.axis.z * wbTarget,
        );
      }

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
