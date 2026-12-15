// First-person engineer tools for the Three.js viewport:
// - Welding Torch: handheld 3D MIG/TIG nozzle, flickering blue-white arc PointLight,
//   ballistic velocity-stretched additive sparks under gravity, rising smoke wisps,
//   and persistent hot-to-cool glowing weld beads (matching `ada_effects` visual design).
// - Hard-Hat Headlamp: camera-mounted SpotLight for dark enclosed compartments / trunks.
// - Target Metadata Resolver: O(1) lookup of beam/plate/girder name, profile, material & mass.
//
// Everything added to the Three.js scene is tagged `userData.isOverlay = true` so Walk physics
// never collides with its own effects, and every geometry/material/texture/light is cleanly
// disposed when the Walk session ends.

import * as THREE from "three";

import { requestRender } from "@/state/perfStore";
import { useLineageStore } from "@/state/lineageStore";
import { loadedSourceGroups } from "@/state/modelState";
import { useTreeViewStore } from "@/state/treeViewStore";
import { getViewerRuntime } from "@/state/viewerRuntime";
import type { WalkTargetInfo, WalkTool } from "@/state/walkModeStore";
import type { Vec3 } from "@/utils/camera/walkController";
import {
  addWalkCutBox,
  clearWalkCutBoxes,
  getWalkCutBoxes,
  MAX_WALK_CUT_HOLES,
} from "./threeWalkCollision";
import type { WorldRayHit } from "./viewportApi";

export const WELD_REACH_METERS = 3.5;
export const GRIND_REACH_METERS = 3.2;
/** Half-extents (width/2, height/2, depth/2) of each straight rectangular grinder cut (metres). */
export const GRIND_CUT_HALF_EXTENTS: readonly [number, number, number] = [0.48, 0.58, 0.35];
const GRIND_CUT_HOLD_S = 0.2;
const GRIND_MIN_SPACING = 0.38;
const CUT_EDGE_COOL_S = 5.5;

// Shared uniforms for real-time non-destructive straight rectangular Angle Grinder cuts
// across all patched model solid materials AND black edge-line ShaderMaterials.
const sharedCutUniforms = {
  uAdaWalkCutCount: { value: 0 },
  uAdaWalkCutCenter: {
    value: Array.from({ length: MAX_WALK_CUT_HOLES }, () => new THREE.Vector3()),
  },
  uAdaWalkCutU: {
    value: Array.from({ length: MAX_WALK_CUT_HOLES }, () => new THREE.Vector3(1, 0, 0)),
  },
  uAdaWalkCutV: {
    value: Array.from({ length: MAX_WALK_CUT_HOLES }, () => new THREE.Vector3(0, 0, 1)),
  },
  uAdaWalkCutN: {
    value: Array.from({ length: MAX_WALK_CUT_HOLES }, () => new THREE.Vector3(0, 1, 0)),
  },
  uAdaWalkCutHalf: {
    value: Array.from({ length: MAX_WALK_CUT_HOLES }, () => new THREE.Vector3()),
  },
  uAdaWalkCutHeat: {
    value: new Float32Array(MAX_WALK_CUT_HOLES),
  },
};

const CUT_BOX_UNIFORM_DECLS = `
varying vec3 vAdaWalkWorldPos;
uniform int uAdaWalkCutCount;
uniform vec3 uAdaWalkCutCenter[${MAX_WALK_CUT_HOLES}];
uniform vec3 uAdaWalkCutU[${MAX_WALK_CUT_HOLES}];
uniform vec3 uAdaWalkCutV[${MAX_WALK_CUT_HOLES}];
uniform vec3 uAdaWalkCutN[${MAX_WALK_CUT_HOLES}];
uniform vec3 uAdaWalkCutHalf[${MAX_WALK_CUT_HOLES}];
uniform float uAdaWalkCutHeat[${MAX_WALK_CUT_HOLES}];`;

const CUT_BOX_SDF_FRAG = `
float adaWalkCutGlow = 0.0;
for (int i = 0; i < ${MAX_WALK_CUT_HOLES}; i++) {
  if (i >= uAdaWalkCutCount) break;
  vec3 rel = vAdaWalkWorldPos - uAdaWalkCutCenter[i];
  vec3 h = uAdaWalkCutHalf[i];
  float du = abs(dot(rel, uAdaWalkCutU[i])) - h.x;
  float dv = abs(dot(rel, uAdaWalkCutV[i])) - h.y;
  float dn = abs(dot(rel, uAdaWalkCutN[i])) - h.z;
  float d = max(max(du, dv), dn);
  if (d < 0.0) discard;
  if (d < 0.045) {
    float edge = 1.0 - (d / 0.045);
    adaWalkCutGlow = max(adaWalkCutGlow, edge * (0.24 + 0.76 * uAdaWalkCutHeat[i]));
  }
}`;

const CUT_BOX_DISCARD_ONLY_FRAG = `
for (int i = 0; i < ${MAX_WALK_CUT_HOLES}; i++) {
  if (i >= uAdaWalkCutCount) break;
  vec3 rel = vAdaWalkWorldPos - uAdaWalkCutCenter[i];
  vec3 h = uAdaWalkCutHalf[i];
  float du = abs(dot(rel, uAdaWalkCutU[i])) - h.x;
  float dv = abs(dot(rel, uAdaWalkCutV[i])) - h.y;
  float dn = abs(dot(rel, uAdaWalkCutN[i])) - h.z;
  if (max(max(du, dv), dn) < 0.012) discard;
}`;

function attachCutUniforms(target: Record<string, THREE.IUniform>): void {
  target.uAdaWalkCutCount = sharedCutUniforms.uAdaWalkCutCount;
  target.uAdaWalkCutCenter = sharedCutUniforms.uAdaWalkCutCenter;
  target.uAdaWalkCutU = sharedCutUniforms.uAdaWalkCutU;
  target.uAdaWalkCutV = sharedCutUniforms.uAdaWalkCutV;
  target.uAdaWalkCutN = sharedCutUniforms.uAdaWalkCutN;
  target.uAdaWalkCutHalf = sharedCutUniforms.uAdaWalkCutHalf;
  target.uAdaWalkCutHeat = sharedCutUniforms.uAdaWalkCutHeat;
}

function patchMaterialForWalkCuts(mat: THREE.Material, isLine = false): void {
  if (!mat || !mat.visible || mat.userData?.__adaWalkCutBoxPatched) return;

  // Custom ShaderMaterial (e.g. CustomBatchedMesh black edge-line overlay in EdgeShaderHelper.ts)
  if (mat instanceof THREE.ShaderMaterial) {
    if (
      typeof mat.vertexShader === "string" &&
      typeof mat.fragmentShader === "string" &&
      mat.fragmentShader.includes("#include <clipping_planes_fragment>") &&
      mat.vertexShader.includes("void main()")
    ) {
      mat.userData.__adaWalkCutBoxPatched = true;
      attachCutUniforms(mat.uniforms);
      if (!mat.vertexShader.includes("vAdaWalkWorldPos")) {
        mat.vertexShader = mat.vertexShader
          .replace(
            "#include <clipping_planes_pars_vertex>",
            "#include <clipping_planes_pars_vertex>\nvarying vec3 vAdaWalkWorldPos;",
          )
          .replace(
            "#include <clipping_planes_vertex>",
            "#include <clipping_planes_vertex>\nvAdaWalkWorldPos = (modelMatrix * vec4(position, 1.0)).xyz;",
          );
      }
      if (!mat.fragmentShader.includes("uAdaWalkCutCount")) {
        mat.fragmentShader = mat.fragmentShader
          .replace(
            "#include <clipping_planes_pars_fragment>",
            `#include <clipping_planes_pars_fragment>${CUT_BOX_UNIFORM_DECLS}`,
          )
          .replace(
            "#include <clipping_planes_fragment>",
            `#include <clipping_planes_fragment>${CUT_BOX_DISCARD_ONLY_FRAG}`,
          );
      }
      mat.needsUpdate = true;
    }
    return;
  }

  // Standard Three.js mesh & line materials
  if (
    !(mat instanceof THREE.MeshStandardMaterial) &&
    !(mat instanceof THREE.MeshLambertMaterial) &&
    !(mat instanceof THREE.MeshBasicMaterial) &&
    !(mat instanceof THREE.MeshPhongMaterial) &&
    !(mat instanceof THREE.LineBasicMaterial)
  ) {
    return;
  }
  mat.userData.__adaWalkCutBoxPatched = true;
  const prevCompile = mat.onBeforeCompile?.bind(mat);
  const prevCacheKey = mat.customProgramCacheKey?.bind(mat);
  mat.customProgramCacheKey = () => `${prevCacheKey ? prevCacheKey() : mat.type}|adaWalkCutBoxV2`;
  mat.onBeforeCompile = (shader, renderer) => {
    if (prevCompile) prevCompile(shader, renderer);
    attachCutUniforms(shader.uniforms);

    if (!shader.vertexShader.includes("vAdaWalkWorldPos")) {
      shader.vertexShader = shader.vertexShader
        .replace(
          "#include <common>",
          "#include <common>\nvarying vec3 vAdaWalkWorldPos;",
        )
        .replace(
          "#include <worldpos_vertex>",
          "#include <worldpos_vertex>\nvAdaWalkWorldPos = (modelMatrix * vec4(transformed, 1.0)).xyz;",
        );
    }

    if (!shader.fragmentShader.includes("uAdaWalkCutCount")) {
      shader.fragmentShader = shader.fragmentShader
        .replace("#include <common>", `#include <common>${CUT_BOX_UNIFORM_DECLS}`)
        .replace(
          "#include <clipping_planes_fragment>",
          `#include <clipping_planes_fragment>${isLine ? CUT_BOX_DISCARD_ONLY_FRAG : CUT_BOX_SDF_FRAG}`,
        );
      if (!isLine) {
        shader.fragmentShader = shader.fragmentShader.replace(
          "#include <dithering_fragment>",
          `if (adaWalkCutGlow > 0.001) {
  vec3 cutCol = mix(vec3(0.42, 0.12, 0.03), vec3(1.0, 0.65, 0.14), adaWalkCutGlow);
  gl_FragColor.rgb = mix(gl_FragColor.rgb, cutCol, clamp(adaWalkCutGlow * 1.15, 0.0, 0.96));
}
#include <dithering_fragment>`,
        );
      }
    }
  };
  mat.needsUpdate = true;
}

function patchSceneModelsForWalkCuts(): void {
  const visit = (root: THREE.Object3D) => {
    root.traverse((obj) => {
      const isMesh = !!(obj as THREE.Mesh).isMesh;
      const isLine = !!(obj as THREE.LineSegments).isLineSegments || !!(obj as THREE.Line).isLine;
      if (!isMesh && !isLine) return;
      if (obj.userData?.isOverlay || obj.userData?.isHelper || obj.userData?.isGizmo) return;
      const mat = (obj as THREE.Mesh | THREE.LineSegments).material;
      if (Array.isArray(mat)) {
        for (const m of mat) patchMaterialForWalkCuts(m, isLine);
      } else if (mat) {
        patchMaterialForWalkCuts(mat, isLine);
      }
    });
  };
  for (const grp of loadedSourceGroups.values()) visit(grp);
  const modelMap = getViewerRuntime().modelKeyMap.current;
  if (modelMap) {
    for (const root of modelMap.values()) {
      if (root) visit(root);
    }
  }
  const scene = getViewerRuntime().scene.current;
  if (scene) {
    scene.traverse((obj) => {
      if (obj.userData?.isOverlay || obj.userData?.isHelper || obj.userData?.isGizmo) return;
      if (
        ((obj as THREE.Mesh).isMesh && obj.userData?.__cellId !== undefined) ||
        (obj as THREE.LineSegments).isLineSegments
      ) {
        visit(obj);
      }
    });
  }
}

function syncCutUniforms(nowS: number): boolean {
  const boxes = getWalkCutBoxes();
  const n = Math.min(boxes.length, MAX_WALK_CUT_HOLES);
  sharedCutUniforms.uAdaWalkCutCount.value = n;
  const cArr = sharedCutUniforms.uAdaWalkCutCenter.value;
  const uArr = sharedCutUniforms.uAdaWalkCutU.value;
  const vArr = sharedCutUniforms.uAdaWalkCutV.value;
  const nArr = sharedCutUniforms.uAdaWalkCutN.value;
  const hArr = sharedCutUniforms.uAdaWalkCutHalf.value;
  const heatArr = sharedCutUniforms.uAdaWalkCutHeat.value;
  let anyCooling = false;
  for (let i = 0; i < n; i++) {
    const b = boxes[i];
    cArr[i].set(b.center[0], b.center[1], b.center[2]);
    uArr[i].set(b.uAxis[0], b.uAxis[1], b.uAxis[2]);
    vArr[i].set(b.vAxis[0], b.vAxis[1], b.vAxis[2]);
    nArr[i].set(b.nAxis[0], b.nAxis[1], b.nAxis[2]);
    hArr[i].set(b.half[0], b.half[1], b.half[2]);
    const age = Math.max(0, nowS - b.bornAt);
    const heat = Math.max(0, 1 - age / CUT_EDGE_COOL_S);
    heatArr[i] = heat;
    if (heat > 0) anyCooling = true;
  }
  return anyCooling;
}

const MAX_SPARKS = 260;
const MAX_SMOKE = 80;
const MAX_BEAD_SEGMENTS = 1600;
const BEAD_COOL_DURATION_S = 7.0;
const BEAD_STEP_METERS = 0.025;

interface Spark {
  alive: boolean;
  age: number;
  life: number;
  x: number;
  y: number;
  z: number;
  vx: number;
  vy: number;
  vz: number;
  floorDot: number;
}

interface SmokePuff {
  alive: boolean;
  age: number;
  life: number;
  x: number;
  y: number;
  z: number;
  vx: number;
  vy: number;
  vz: number;
}

interface BeadSegment {
  bornAt: number;
  ax: number;
  ay: number;
  az: number;
  bx: number;
  by: number;
  bz: number;
}

function makeRadialGlowTexture(
  innerColor: string,
  midColor: string,
  outerColor: string,
  size = 64,
): THREE.CanvasTexture | null {
  if (typeof document === "undefined") return null;
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const r = size / 2;
  const grad = ctx.createRadialGradient(r, r, 0, r, r, r);
  grad.addColorStop(0.0, innerColor);
  grad.addColorStop(0.32, midColor);
  grad.addColorStop(1.0, outerColor);
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, size, size);
  const tex = new THREE.CanvasTexture(canvas);
  tex.needsUpdate = true;
  return tex;
}

function markOverlayRecursive(obj: THREE.Object3D): void {
  obj.traverse((child) => {
    child.userData.isOverlay = true;
    child.frustumCulled = false;
  });
}

/** Map normalized cooling progress `u` in [0..1] (0 = fresh molten, 1 = cooled weld metal) to linear RGB. */
export function weldCoolingColor(u: number): [number, number, number] {
  const t = Math.max(0, Math.min(1, u));
  if (t < 0.08) {
    // Incandescent white-yellow -> bright molten yellow-orange
    const k = t / 0.08;
    return [1.0, 0.98 - k * 0.28, 0.85 - k * 0.7];
  }
  if (t < 0.3) {
    // Molten orange -> hot orange-red
    const k = (t - 0.08) / 0.22;
    return [1.0, 0.7 - k * 0.45, 0.15 - k * 0.12];
  }
  if (t < 0.7) {
    // Cherry red -> dull dark red
    const k = (t - 0.3) / 0.4;
    return [1.0 - k * 0.65, 0.25 - k * 0.17, 0.03 + k * 0.03];
  }
  // Dull red -> cooled dark weld metal
  const k = (t - 0.7) / 0.3;
  return [0.35 - k * 0.11, 0.08 + k * 0.18, 0.06 + k * 0.22];
}

/** Deterministic smooth-ish arc flicker matching `effects.py` PointLight feel (0.45 .. 1.0). */
function arcFlicker(timeS: number): number {
  const s1 = Math.sin(timeS * 83.0) * 0.5 + 0.5;
  const s2 = Math.sin(timeS * 197.3 + 1.4) * 0.5 + 0.5;
  const s3 = Math.sin(timeS * 41.7 + 2.9) * 0.5 + 0.5;
  return 0.42 + 0.58 * (s1 * 0.45 + s2 * 0.35 + s3 * 0.2);
}

/** Resolve structural member name, profile, material, thickness, and mass for a raycast hit. */
export function resolveWalkTargetInfo(hit: WorldRayHit): WalkTargetInfo {
  let name: string | null = null;
  let type: string | null = null;
  let section: string | null = null;
  let material: string | null = null;
  let thickness: string | null = null;
  let massKg: number | null = null;

  if (hit.ref) {
    const node = useTreeViewStore.getState().findNodeByRangeId(hit.ref.model, hit.ref.id);
    if (node?.name) name = node.name;
    if (name) {
      for (const entry of useLineageStore.getState().entries.values()) {
        const meta = entry.cad?.metadataByName.get(name);
        if (!meta) continue;
        if (typeof meta.type === "string") type = meta.type;
        if (typeof meta.section === "string") section = meta.section;
        else if (typeof meta.sec_str === "string") section = meta.sec_str;
        if (typeof meta.material === "string") material = meta.material;
        else if (typeof meta.mat_name === "string") material = meta.mat_name;
        if (typeof meta.thickness === "number" && Number.isFinite(meta.thickness)) {
          thickness = `${(meta.thickness * 1000).toFixed(0)} mm`;
        } else if (typeof meta.t === "number" && Number.isFinite(meta.t)) {
          thickness = `${(meta.t * 1000).toFixed(0)} mm`;
        }
        if (typeof meta.mass === "number" && Number.isFinite(meta.mass)) {
          massKg = meta.mass;
        }
        break;
      }
    }
  }

  return {
    distance: hit.distance,
    point: [hit.point[0], hit.point[1], hit.point[2]],
    name,
    type,
    section,
    material,
    thickness,
    massKg,
  };
}

export interface WalkToolsUpdateInput {
  dt: number;
  nowS: number;
  eye: Vec3;
  forward: Vec3;
  right: Vec3;
  up: Vec3;
  activeTool: WalkTool;
  headlampOn: boolean;
  weldingMaskOn: boolean;
  welding: boolean;
  grinding: boolean;
  aimHit: WorldRayHit | null;
}

export interface WalkToolsFx {
  update: (input: WalkToolsUpdateInput) => {
    beadCount: number;
    cutCount: number;
    arcActive: boolean;
    needsRender: boolean;
  };
  clearWelds: () => void;
  clearCuts: () => void;
  dispose: () => void;
}

/**
 * Create the Three.js scene effects for First-Person engineer tools (Welding Torch, Angle Grinder & Headlamp).
 * Safe no-op when no Three.js scene is mounted (e.g. unit tests or Native WebGPU viewport).
 */
export function createThreeWalkToolsFx(): WalkToolsFx {
  const scene = getViewerRuntime().scene.current;
  if (!scene) {
    return {
      update: () => ({ beadCount: 0, cutCount: 0, arcActive: false, needsRender: false }),
      clearWelds: () => {},
      clearCuts: () => {},
      dispose: () => {},
    };
  }

  const root = new THREE.Group();
  root.name = "__ada_walk_tools_fx__";
  root.userData.isOverlay = true;
  scene.add(root);

  const disposables: { dispose: () => void }[] = [];

  // ── 1) Hard-hat headlamp SpotLight ─────────────────────────────────────────
  const headlamp = new THREE.SpotLight(0xfff6e8, 0, 32, Math.PI / 4.8, 0.5, 1.3);
  headlamp.visible = false;
  headlamp.userData.isOverlay = true;
  const headlampTarget = new THREE.Object3D();
  headlampTarget.userData.isOverlay = true;
  headlamp.target = headlampTarget;
  root.add(headlamp);
  root.add(headlampTarget);

  // ── 2) Handheld 3D MIG/TIG Welding Torch model ─────────────────────────────
  const torchGroup = new THREE.Group();
  torchGroup.visible = false;
  const gripMat = new THREE.MeshStandardMaterial({ color: 0x22262c, roughness: 0.75, metalness: 0.25 });
  const accentMat = new THREE.MeshStandardMaterial({ color: 0xd97706, roughness: 0.45, metalness: 0.4 });
  const steelMat = new THREE.MeshStandardMaterial({ color: 0x9ca3af, roughness: 0.3, metalness: 0.85 });
  const copperMat = new THREE.MeshStandardMaterial({
    color: 0xd97745,
    roughness: 0.25,
    metalness: 0.9,
    emissive: 0x000000,
    emissiveIntensity: 0,
  });
  disposables.push(gripMat, accentMat, steelMat, copperMat);

  // Oriented along -Z in local torch space (so lookAt points the tip straight at the weld spot).
  const handleGeo = new THREE.CylinderGeometry(0.017, 0.02, 0.16, 12);
  handleGeo.rotateX(Math.PI * 0.62);
  const handleMesh = new THREE.Mesh(handleGeo, gripMat);
  handleMesh.position.set(0, -0.055, 0.06);
  torchGroup.add(handleMesh);

  const collarGeo = new THREE.CylinderGeometry(0.016, 0.018, 0.035, 12);
  collarGeo.rotateX(Math.PI / 2);
  const collarMesh = new THREE.Mesh(collarGeo, accentMat);
  collarMesh.position.set(0, 0, -0.02);
  torchGroup.add(collarMesh);

  const neckGeo = new THREE.CylinderGeometry(0.0085, 0.011, 0.14, 12);
  neckGeo.rotateX(Math.PI / 2);
  const neckMesh = new THREE.Mesh(neckGeo, steelMat);
  neckMesh.position.set(0, 0, -0.1);
  torchGroup.add(neckMesh);

  const shroudGeo = new THREE.CylinderGeometry(0.011, 0.014, 0.052, 14);
  shroudGeo.rotateX(Math.PI / 2);
  const shroudMesh = new THREE.Mesh(shroudGeo, copperMat);
  shroudMesh.position.set(0, 0, -0.185);
  torchGroup.add(shroudMesh);

  const tipGeo = new THREE.CylinderGeometry(0.0022, 0.0038, 0.028, 8);
  tipGeo.rotateX(Math.PI / 2);
  const tipMesh = new THREE.Mesh(tipGeo, copperMat);
  tipMesh.position.set(0, 0, -0.22);
  torchGroup.add(tipMesh);

  disposables.push(handleGeo, collarGeo, neckGeo, shroudGeo, tipGeo);
  markOverlayRecursive(torchGroup);
  root.add(torchGroup);

  // ── 2b) Handheld 3D Angle Grinder model (Tool 5) ───────────────────────────
  const grinderGroup = new THREE.Group();
  grinderGroup.visible = false;
  const grinderBodyMat = new THREE.MeshStandardMaterial({ color: 0x0f766e, roughness: 0.55, metalness: 0.35 });
  const grinderGuardMat = new THREE.MeshStandardMaterial({ color: 0x374151, roughness: 0.4, metalness: 0.75 });
  const grinderDiscMat = new THREE.MeshStandardMaterial({
    color: 0x7c2d12,
    roughness: 0.7,
    metalness: 0.25,
    emissive: 0x000000,
    emissiveIntensity: 0,
  });
  disposables.push(grinderBodyMat, grinderGuardMat, grinderDiscMat);

  const motorGeo = new THREE.CylinderGeometry(0.028, 0.025, 0.2, 14);
  motorGeo.rotateX(Math.PI / 2);
  const motorMesh = new THREE.Mesh(motorGeo, grinderBodyMat);
  motorMesh.position.set(0, 0, -0.02);
  grinderGroup.add(motorMesh);

  const gearGeo = new THREE.CylinderGeometry(0.032, 0.028, 0.045, 14);
  const gearMesh = new THREE.Mesh(gearGeo, steelMat);
  gearMesh.position.set(0, 0.005, -0.13);
  grinderGroup.add(gearMesh);

  const sideHandleGeo = new THREE.CylinderGeometry(0.011, 0.013, 0.11, 10);
  sideHandleGeo.rotateZ(Math.PI / 2);
  const sideHandleMesh = new THREE.Mesh(sideHandleGeo, gripMat);
  sideHandleMesh.position.set(-0.075, 0.005, -0.12);
  grinderGroup.add(sideHandleMesh);

  const guardGeo = new THREE.CylinderGeometry(0.076, 0.076, 0.018, 18, 1, false, Math.PI * 0.15, Math.PI * 1.15);
  const guardMesh = new THREE.Mesh(guardGeo, grinderGuardMat);
  guardMesh.position.set(0, -0.012, -0.145);
  grinderGroup.add(guardMesh);

  const discGeo = new THREE.CylinderGeometry(0.07, 0.07, 0.004, 24);
  const discMesh = new THREE.Mesh(discGeo, grinderDiscMat);
  discMesh.position.set(0, -0.02, -0.155);
  grinderGroup.add(discMesh);

  // Visual notch on disc so spinning is unmistakably visible
  const notchGeo = new THREE.BoxGeometry(0.13, 0.005, 0.008);
  const notchMesh = new THREE.Mesh(notchGeo, steelMat);
  discMesh.add(notchMesh);

  disposables.push(motorGeo, gearGeo, sideHandleGeo, guardGeo, discGeo, notchGeo);
  markOverlayRecursive(grinderGroup);
  root.add(grinderGroup);

  let grindHoldAccum = 0;
  let lastCutPos: Vec3 | null = null;
  let materialsPatched = false;

  // ── 3) Welding Arc PointLight + glowing core sprite ────────────────────────
  const arcLight = new THREE.PointLight(0x88ccff, 0, 8.5, 2.0);
  arcLight.visible = false;
  arcLight.userData.isOverlay = true;
  root.add(arcLight);

  const arcTex = makeRadialGlowTexture(
    "rgba(255,255,255,1)",
    "rgba(130,210,255,0.85)",
    "rgba(40,120,255,0)",
  );
  if (arcTex) disposables.push(arcTex);
  const arcSpriteMat = new THREE.SpriteMaterial({
    map: arcTex ?? undefined,
    color: 0xd8f0ff,
    transparent: true,
    opacity: 0.95,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  });
  disposables.push(arcSpriteMat);
  const arcSprite = new THREE.Sprite(arcSpriteMat);
  arcSprite.visible = false;
  arcSprite.userData.isOverlay = true;
  root.add(arcSprite);

  // Subtle plasma jet line connecting torch tip to contact point while welding
  const arcBeamPos = new Float32Array(6);
  const arcBeamGeo = new THREE.BufferGeometry();
  arcBeamGeo.setAttribute("position", new THREE.BufferAttribute(arcBeamPos, 3));
  const arcBeamMat = new THREE.LineBasicMaterial({
    color: 0xc2ecff,
    transparent: true,
    opacity: 0.9,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  });
  disposables.push(arcBeamGeo, arcBeamMat);
  const arcBeam = new THREE.Line(arcBeamGeo, arcBeamMat);
  arcBeam.visible = false;
  arcBeam.userData.isOverlay = true;
  arcBeam.frustumCulled = false;
  root.add(arcBeam);

  // ── 4) Ballistic velocity-stretched sparks (LineSegments, additive) ────────
  const sparks: Spark[] = Array.from({ length: MAX_SPARKS }, () => ({
    alive: false,
    age: 0,
    life: 0.5,
    x: 0,
    y: 0,
    z: 0,
    vx: 0,
    vy: 0,
    vz: 0,
    floorDot: -1e9,
  }));
  let sparkCursor = 0;
  let sparkSpawnAccum = 0;

  const sparkPositions = new Float32Array(MAX_SPARKS * 6);
  const sparkColors = new Float32Array(MAX_SPARKS * 6);
  const sparkGeo = new THREE.BufferGeometry();
  sparkGeo.setAttribute("position", new THREE.BufferAttribute(sparkPositions, 3));
  sparkGeo.setAttribute("color", new THREE.BufferAttribute(sparkColors, 3));
  sparkGeo.setDrawRange(0, 0);
  const sparkMat = new THREE.LineBasicMaterial({
    vertexColors: true,
    transparent: true,
    opacity: 0.95,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
  });
  disposables.push(sparkGeo, sparkMat);
  const sparkLines = new THREE.LineSegments(sparkGeo, sparkMat);
  sparkLines.userData.isOverlay = true;
  sparkLines.frustumCulled = false;
  root.add(sparkLines);

  // ── 5) Rising soft welding smoke/fume puffs ────────────────────────────────
  const smokePool: SmokePuff[] = Array.from({ length: MAX_SMOKE }, () => ({
    alive: false,
    age: 0,
    life: 1.4,
    x: 0,
    y: 0,
    z: 0,
    vx: 0,
    vy: 0,
    vz: 0,
  }));
  let smokeCursor = 0;
  let smokeSpawnAccum = 0;

  const smokeTex = makeRadialGlowTexture(
    "rgba(205,215,228,0.42)",
    "rgba(165,178,195,0.20)",
    "rgba(140,150,165,0)",
  );
  if (smokeTex) disposables.push(smokeTex);
  const smokePositions = new Float32Array(MAX_SMOKE * 3);
  const smokeColors = new Float32Array(MAX_SMOKE * 3);
  const smokeGeo = new THREE.BufferGeometry();
  smokeGeo.setAttribute("position", new THREE.BufferAttribute(smokePositions, 3));
  smokeGeo.setAttribute("color", new THREE.BufferAttribute(smokeColors, 3));
  smokeGeo.setDrawRange(0, 0);
  const smokeMat = new THREE.PointsMaterial({
    map: smokeTex ?? undefined,
    size: 0.22,
    sizeAttenuation: true,
    vertexColors: true,
    transparent: true,
    opacity: 0.45,
    depthWrite: false,
  });
  disposables.push(smokeGeo, smokeMat);
  const smokePoints = new THREE.Points(smokeGeo, smokeMat);
  smokePoints.userData.isOverlay = true;
  smokePoints.frustumCulled = false;
  root.add(smokePoints);

  // ── 6) Persistent cooling 3D weld bead trail (LineSegments + hot beads) ────
  const beads: BeadSegment[] = [];
  let lastBeadPt: Vec3 | null = null;
  let wasWelding = false;

  const beadPositions = new Float32Array(MAX_BEAD_SEGMENTS * 6);
  const beadColors = new Float32Array(MAX_BEAD_SEGMENTS * 6);
  const beadGeo = new THREE.BufferGeometry();
  beadGeo.setAttribute("position", new THREE.BufferAttribute(beadPositions, 3));
  beadGeo.setAttribute("color", new THREE.BufferAttribute(beadColors, 3));
  beadGeo.setDrawRange(0, 0);
  const beadMat = new THREE.LineBasicMaterial({
    vertexColors: true,
    depthWrite: true,
  });
  disposables.push(beadGeo, beadMat);
  const beadLines = new THREE.LineSegments(beadGeo, beadMat);
  beadLines.userData.isOverlay = true;
  beadLines.frustumCulled = false;
  root.add(beadLines);

  // Glowing hot droplets along the bead (Points so weld seam reads thickly even on WebGL 1px lines)
  const beadDotPositions = new Float32Array(MAX_BEAD_SEGMENTS * 3);
  const beadDotColors = new Float32Array(MAX_BEAD_SEGMENTS * 3);
  const beadDotGeo = new THREE.BufferGeometry();
  beadDotGeo.setAttribute("position", new THREE.BufferAttribute(beadDotPositions, 3));
  beadDotGeo.setAttribute("color", new THREE.BufferAttribute(beadDotColors, 3));
  beadDotGeo.setDrawRange(0, 0);
  const beadDotMat = new THREE.PointsMaterial({
    map: arcTex ?? undefined,
    size: 0.036,
    sizeAttenuation: true,
    vertexColors: true,
    transparent: true,
    opacity: 0.96,
    depthWrite: false,
  });
  disposables.push(beadDotGeo, beadDotMat);
  const beadDots = new THREE.Points(beadDotGeo, beadDotMat);
  beadDots.userData.isOverlay = true;
  beadDots.frustumCulled = false;
  root.add(beadDots);

  // Scratch vectors to avoid per-frame allocations
  const _vPos = new THREE.Vector3();
  const _vLook = new THREE.Vector3();
  const _vUp = new THREE.Vector3();
  const _vTipWorld = new THREE.Vector3();

  const spawnSpark = (
    ox: number,
    oy: number,
    oz: number,
    nx: number,
    ny: number,
    nz: number,
    up: Vec3,
  ) => {
    const sp = sparks[sparkCursor];
    sparkCursor = (sparkCursor + 1) % MAX_SPARKS;
    // Random tangent basis around surface normal
    const ax = Math.abs(nx) < 0.8 ? 1 : 0;
    const ay = Math.abs(nx) < 0.8 ? 0 : 1;
    let tx = ny * 0 - nz * ay;
    let ty = nz * ax - nx * 0;
    let tz = nx * ay - ny * ax;
    const tLen = Math.hypot(tx, ty, tz) || 1;
    tx /= tLen;
    ty /= tLen;
    tz /= tLen;
    const bx = ny * tz - nz * ty;
    const by = nz * tx - nx * tz;
    const bz = nx * ty - ny * tx;

    const phi = Math.random() * Math.PI * 2;
    const cone = 0.25 + Math.random() * 0.95; // wide lively cone
    const speed = 1.6 + Math.random() * 4.4;
    const sinC = Math.sin(cone);
    const cosC = Math.cos(cone);
    const dx = nx * cosC + (tx * Math.cos(phi) + bx * Math.sin(phi)) * sinC;
    const dy = ny * cosC + (ty * Math.cos(phi) + by * Math.sin(phi)) * sinC;
    const dz = nz * cosC + (tz * Math.cos(phi) + bz * Math.sin(phi)) * sinC;

    sp.alive = true;
    sp.age = 0;
    sp.life = 0.24 + Math.random() * 0.52;
    sp.x = ox;
    sp.y = oy;
    sp.z = oz;
    sp.vx = dx * speed;
    sp.vy = dy * speed;
    sp.vz = dz * speed;
    // Approximate floor plane just below spark origin for realistic bounces on decks
    sp.floorDot = ox * up[0] + oy * up[1] + oz * up[2] - 0.01;
  };

  const spawnSmoke = (ox: number, oy: number, oz: number, up: Vec3) => {
    const sm = smokePool[smokeCursor];
    smokeCursor = (smokeCursor + 1) % MAX_SMOKE;
    sm.alive = true;
    sm.age = 0;
    sm.life = 0.9 + Math.random() * 0.9;
    sm.x = ox + (Math.random() - 0.5) * 0.04;
    sm.y = oy + (Math.random() - 0.5) * 0.04;
    sm.z = oz + (Math.random() - 0.5) * 0.04;
    const rise = 0.45 + Math.random() * 0.45;
    sm.vx = up[0] * rise + (Math.random() - 0.5) * 0.22;
    sm.vy = up[1] * rise + (Math.random() - 0.5) * 0.22;
    sm.vz = up[2] * rise + (Math.random() - 0.5) * 0.22;
  };

  const clearWelds = () => {
    beads.length = 0;
    lastBeadPt = null;
    beadGeo.setDrawRange(0, 0);
    beadDotGeo.setDrawRange(0, 0);
    requestRender();
  };

  const clearCuts = () => {
    clearWalkCutBoxes();
    sharedCutUniforms.uAdaWalkCutCount.value = 0;
    lastCutPos = null;
    grindHoldAccum = 0;
    requestRender();
  };

  const update = (
    input: WalkToolsUpdateInput,
  ): { beadCount: number; cutCount: number; arcActive: boolean; needsRender: boolean } => {
    const {
      dt,
      nowS,
      eye,
      forward,
      right,
      up,
      activeTool,
      headlampOn,
      weldingMaskOn,
      welding,
      grinding,
      aimHit,
    } = input;
    let needsRender = false;

    // 1) Headlamp
    if (headlampOn) {
      headlamp.visible = true;
      headlamp.intensity = 5.5;
      headlamp.position.set(
        eye[0] + up[0] * 0.12,
        eye[1] + up[1] * 0.12,
        eye[2] + up[2] * 0.12,
      );
      headlampTarget.position.set(
        eye[0] + forward[0] * 8,
        eye[1] + forward[1] * 8,
        eye[2] + forward[2] * 8,
      );
      headlampTarget.updateMatrixWorld();
    } else if (headlamp.visible) {
      headlamp.visible = false;
      headlamp.intensity = 0;
      needsRender = true;
    }

    // 2) Handheld Welding Torch positioning
    const showTorch = activeTool === "weld";
    const activeWeldHit =
      showTorch && welding && aimHit && aimHit.distance <= WELD_REACH_METERS ? aimHit : null;

    // 2b) Handheld Angle Grinder positioning
    const showGrinder = activeTool === "grind";
    const activeGrindHit =
      showGrinder && grinding && aimHit && aimHit.distance <= GRIND_REACH_METERS ? aimHit : null;

    if (showTorch) {
      torchGroup.visible = true;
      const swayX = Math.sin(nowS * 2.1) * 0.004;
      const swayY = Math.cos(nowS * 3.4) * 0.003;
      const fwdOff = activeWeldHit ? 0.38 : 0.34;
      const rightOff = 0.21 + swayX;
      const downOff = -0.17 + swayY;
      _vPos.set(
        eye[0] + forward[0] * fwdOff + right[0] * rightOff + up[0] * downOff,
        eye[1] + forward[1] * fwdOff + right[1] * rightOff + up[1] * downOff,
        eye[2] + forward[2] * fwdOff + right[2] * rightOff + up[2] * downOff,
      );
      torchGroup.position.copy(_vPos);
      _vUp.set(up[0], up[1], up[2]);
      torchGroup.up.copy(_vUp);
      if (activeWeldHit) {
        _vLook.set(activeWeldHit.point[0], activeWeldHit.point[1], activeWeldHit.point[2]);
      } else {
        _vLook.set(
          eye[0] + forward[0] * 3.0,
          eye[1] + forward[1] * 3.0,
          eye[2] + forward[2] * 3.0,
        );
      }
      _vLook.set(
        2 * _vPos.x - _vLook.x,
        2 * _vPos.y - _vLook.y,
        2 * _vPos.z - _vLook.z,
      );
      torchGroup.lookAt(_vLook);
      torchGroup.updateMatrixWorld(true);
      needsRender = true;
    } else if (torchGroup.visible) {
      torchGroup.visible = false;
      needsRender = true;
    }

    if (showGrinder) {
      grinderGroup.visible = true;
      const vib = activeGrindHit ? (Math.random() - 0.5) * 0.005 : 0;
      const swayX = Math.sin(nowS * 2.3) * 0.004 + vib;
      const swayY = Math.cos(nowS * 3.1) * 0.003 + vib;
      const fwdOff = activeGrindHit ? 0.42 : 0.35;
      const rightOff = 0.22 + swayX;
      const downOff = -0.18 + swayY;
      _vPos.set(
        eye[0] + forward[0] * fwdOff + right[0] * rightOff + up[0] * downOff,
        eye[1] + forward[1] * fwdOff + right[1] * rightOff + up[1] * downOff,
        eye[2] + forward[2] * fwdOff + right[2] * rightOff + up[2] * downOff,
      );
      grinderGroup.position.copy(_vPos);
      _vUp.set(up[0], up[1], up[2]);
      grinderGroup.up.copy(_vUp);
      if (activeGrindHit) {
        _vLook.set(activeGrindHit.point[0], activeGrindHit.point[1], activeGrindHit.point[2]);
      } else {
        _vLook.set(
          eye[0] + forward[0] * 3.0,
          eye[1] + forward[1] * 3.0,
          eye[2] + forward[2] * 3.0,
        );
      }
      _vLook.set(
        2 * _vPos.x - _vLook.x,
        2 * _vPos.y - _vLook.y,
        2 * _vPos.z - _vLook.z,
      );
      grinderGroup.lookAt(_vLook);
      discMesh.rotation.y += dt * (activeGrindHit ? 52 : 7);
      if (activeGrindHit) {
        grinderDiscMat.emissive.setRGB(0.95, 0.35, 0.05);
        grinderDiscMat.emissiveIntensity = 1.2;
      } else {
        grinderDiscMat.emissive.setRGB(0, 0, 0);
        grinderDiscMat.emissiveIntensity = 0;
      }
      grinderGroup.updateMatrixWorld(true);
      needsRender = true;
    } else if (grinderGroup.visible) {
      grinderGroup.visible = false;
      needsRender = true;
    }

    // 3) Active welding arc OR angle grinder cutting sparks + real-time cut opening
    if (activeWeldHit) {
      const flick = arcFlicker(nowS);
      const px = activeWeldHit.point[0] + activeWeldHit.normal[0] * 0.012;
      const py = activeWeldHit.point[1] + activeWeldHit.normal[1] * 0.012;
      const pz = activeWeldHit.point[2] + activeWeldHit.normal[2] * 0.012;

      arcLight.color.setHex(0x88ccff);
      arcLight.visible = true;
      arcLight.position.set(
        activeWeldHit.point[0] + activeWeldHit.normal[0] * 0.08,
        activeWeldHit.point[1] + activeWeldHit.normal[1] * 0.08,
        activeWeldHit.point[2] + activeWeldHit.normal[2] * 0.08,
      );
      arcLight.intensity = 4.0 + flick * 7.5;

      arcSpriteMat.color.setHex(weldingMaskOn ? 0xffe4b5 : 0xd8f0ff);
      arcSpriteMat.opacity = weldingMaskOn ? 0.48 : 0.95;
      arcSprite.visible = true;
      arcSprite.position.set(px, py, pz);
      // Through the auto-darkening welding helmet, suppress the blinding white flare so fine
      // molten puddle and weld bead details stay crisp and legible.
      const s = weldingMaskOn ? 0.055 + flick * 0.035 : 0.14 + flick * 0.14;
      arcSprite.scale.set(s, s, 1);

      copperMat.emissive.setRGB(0.6 * flick, 0.28 * flick, 0.08 * flick);
      copperMat.emissiveIntensity = 1.4;

      _vTipWorld.set(0, 0, -0.235).applyMatrix4(torchGroup.matrixWorld);
      arcBeamPos[0] = _vTipWorld.x;
      arcBeamPos[1] = _vTipWorld.y;
      arcBeamPos[2] = _vTipWorld.z;
      arcBeamPos[3] = px;
      arcBeamPos[4] = py;
      arcBeamPos[5] = pz;
      (arcBeamGeo.attributes.position as THREE.BufferAttribute).needsUpdate = true;
      arcBeam.visible = activeWeldHit.distance <= 1.25;

      sparkSpawnAccum += dt * 220;
      const nSparks = Math.min(18, Math.floor(sparkSpawnAccum));
      sparkSpawnAccum -= nSparks;
      for (let i = 0; i < nSparks; i++) {
        spawnSpark(
          px,
          py,
          pz,
          activeWeldHit.normal[0],
          activeWeldHit.normal[1],
          activeWeldHit.normal[2],
          up,
        );
      }

      smokeSpawnAccum += dt * 28;
      const nSmoke = Math.min(4, Math.floor(smokeSpawnAccum));
      smokeSpawnAccum -= nSmoke;
      for (let i = 0; i < nSmoke; i++) {
        spawnSmoke(px, py, pz, up);
      }

      const curPt: Vec3 = [
        activeWeldHit.point[0] + activeWeldHit.normal[0] * 0.008,
        activeWeldHit.point[1] + activeWeldHit.normal[1] * 0.008,
        activeWeldHit.point[2] + activeWeldHit.normal[2] * 0.008,
      ];
      if (!wasWelding || !lastBeadPt) {
        lastBeadPt = curPt;
      } else {
        const d = Math.hypot(
          curPt[0] - lastBeadPt[0],
          curPt[1] - lastBeadPt[1],
          curPt[2] - lastBeadPt[2],
        );
        if (d >= BEAD_STEP_METERS && d <= 0.45) {
          if (beads.length >= MAX_BEAD_SEGMENTS) beads.shift();
          beads.push({
            bornAt: nowS,
            ax: lastBeadPt[0],
            ay: lastBeadPt[1],
            az: lastBeadPt[2],
            bx: curPt[0],
            by: curPt[1],
            bz: curPt[2],
          });
          lastBeadPt = curPt;
        } else if (d > 0.45) {
          lastBeadPt = curPt;
        }
      }
      wasWelding = true;
      grindHoldAccum = 0;
      needsRender = true;
    } else if (activeGrindHit) {
      const flick = arcFlicker(nowS * 1.4);
      const px = activeGrindHit.point[0] + activeGrindHit.normal[0] * 0.015;
      const py = activeGrindHit.point[1] + activeGrindHit.normal[1] * 0.015;
      const pz = activeGrindHit.point[2] + activeGrindHit.normal[2] * 0.015;

      // Bright warm orange grinder contact flash
      arcLight.color.setHex(0xff9c38);
      arcLight.visible = true;
      arcLight.position.set(
        activeGrindHit.point[0] + activeGrindHit.normal[0] * 0.1,
        activeGrindHit.point[1] + activeGrindHit.normal[1] * 0.1,
        activeGrindHit.point[2] + activeGrindHit.normal[2] * 0.1,
      );
      arcLight.intensity = 3.2 + flick * 5.0;

      arcSpriteMat.color.setHex(0xffbb55);
      arcSpriteMat.opacity = 0.92;
      arcSprite.visible = true;
      arcSprite.position.set(px, py, pz);
      const s = 0.16 + flick * 0.12;
      arcSprite.scale.set(s, s, 1);
      arcBeam.visible = false;

      // Intense spray of grinder sparks (320/sec)
      sparkSpawnAccum += dt * 320;
      const nSparks = Math.min(24, Math.floor(sparkSpawnAccum));
      sparkSpawnAccum -= nSparks;
      for (let i = 0; i < nSparks; i++) {
        spawnSpark(
          px,
          py,
          pz,
          activeGrindHit.normal[0],
          activeGrindHit.normal[1],
          activeGrindHit.normal[2],
          up,
        );
      }

      smokeSpawnAccum += dt * 16;
      const nSmoke = Math.min(3, Math.floor(smokeSpawnAccum));
      smokeSpawnAccum -= nSmoke;
      for (let i = 0; i < nSmoke; i++) {
        spawnSmoke(px, py, pz, up);
      }

      // Carve a real-time straight rectangular visible + walkable cut opening after holding briefly (~0.2 s)
      grindHoldAccum += dt;
      const pt: Vec3 = [activeGrindHit.point[0], activeGrindHit.point[1], activeGrindHit.point[2]];
      const farEnough =
        !lastCutPos ||
        Math.hypot(pt[0] - lastCutPos[0], pt[1] - lastCutPos[1], pt[2] - lastCutPos[2]) >=
          GRIND_MIN_SPACING;
      if (grindHoldAccum >= GRIND_CUT_HOLD_S && farEnough) {
        if (!materialsPatched) {
          patchSceneModelsForWalkCuts();
          materialsPatched = true;
        }
        addWalkCutBox(pt, activeGrindHit.normal, up, GRIND_CUT_HALF_EXTENTS, nowS);
        lastCutPos = pt;
        grindHoldAccum = 0;
        syncCutUniforms(nowS);
      }
      wasWelding = false;
      lastBeadPt = null;
      needsRender = true;
    } else {
      if (arcLight.visible || arcSprite.visible || arcBeam.visible) {
        arcLight.visible = false;
        arcLight.intensity = 0;
        arcSprite.visible = false;
        arcBeam.visible = false;
        copperMat.emissive.setRGB(0, 0, 0);
        copperMat.emissiveIntensity = 0;
        needsRender = true;
      }
      wasWelding = false;
      lastBeadPt = null;
      grindHoldAccum = 0;
      if (!grinding) lastCutPos = null;
    }

    // Update cooling glow on cut-opening rims
    if (getWalkCutBoxes().length > 0 && syncCutUniforms(nowS)) {
      needsRender = true;
    }

    // 4) Step sparks
    let activeSparks = 0;
    const drag = Math.max(0, 1 - dt * 1.4);
    for (let i = 0; i < MAX_SPARKS; i++) {
      const sp = sparks[i];
      if (!sp.alive) continue;
      sp.age += dt;
      if (sp.age >= sp.life) {
        sp.alive = false;
        continue;
      }
      sp.vx = (sp.vx - up[0] * 9.81 * dt) * drag;
      sp.vy = (sp.vy - up[1] * 9.81 * dt) * drag;
      sp.vz = (sp.vz - up[2] * 9.81 * dt) * drag;
      const nx = sp.x + sp.vx * dt;
      const ny = sp.y + sp.vy * dt;
      const nz = sp.z + sp.vz * dt;

      // Simple deck bounce along world up
      const elev = nx * up[0] + ny * up[1] + nz * up[2];
      if (elev < sp.floorDot) {
        const vn = sp.vx * up[0] + sp.vy * up[1] + sp.vz * up[2];
        if (vn < 0) {
          sp.vx -= 1.45 * vn * up[0];
          sp.vy -= 1.45 * vn * up[1];
          sp.vz -= 1.45 * vn * up[2];
        }
      }

      const tail = 0.022;
      const o = activeSparks * 6;
      sparkPositions[o] = sp.x;
      sparkPositions[o + 1] = sp.y;
      sparkPositions[o + 2] = sp.z;
      sparkPositions[o + 3] = sp.x - sp.vx * tail;
      sparkPositions[o + 4] = sp.y - sp.vy * tail;
      sparkPositions[o + 5] = sp.z - sp.vz * tail;

      const u = sp.age / sp.life;
      const fade = 1 - u;
      const r = 1.0 * fade;
      const g = Math.max(0, (0.95 - u * 0.72) * fade);
      const b = Math.max(0, (0.75 - u * 1.4) * fade);
      sparkColors[o] = r;
      sparkColors[o + 1] = g;
      sparkColors[o + 2] = b;
      sparkColors[o + 3] = r * 0.55;
      sparkColors[o + 4] = g * 0.35;
      sparkColors[o + 5] = b * 0.2;

      sp.x = nx;
      sp.y = ny;
      sp.z = nz;
      activeSparks++;
    }
    if (activeSparks > 0 || sparkGeo.drawRange.count > 0) {
      sparkGeo.setDrawRange(0, activeSparks * 2);
      (sparkGeo.attributes.position as THREE.BufferAttribute).needsUpdate = true;
      (sparkGeo.attributes.color as THREE.BufferAttribute).needsUpdate = true;
      needsRender = true;
    }

    // 5) Step smoke wisps
    let activeSmoke = 0;
    for (let i = 0; i < MAX_SMOKE; i++) {
      const sm = smokePool[i];
      if (!sm.alive) continue;
      sm.age += dt;
      if (sm.age >= sm.life) {
        sm.alive = false;
        continue;
      }
      sm.x += sm.vx * dt;
      sm.y += sm.vy * dt;
      sm.z += sm.vz * dt;
      sm.vx *= 1 - dt * 0.6;
      sm.vy *= 1 - dt * 0.6;
      sm.vz *= 1 - dt * 0.6;
      const u = sm.age / sm.life;
      const fade = Math.sin(Math.min(1, u) * Math.PI) * 0.8;
      const o = activeSmoke * 3;
      smokePositions[o] = sm.x;
      smokePositions[o + 1] = sm.y;
      smokePositions[o + 2] = sm.z;
      smokeColors[o] = 0.72 * fade;
      smokeColors[o + 1] = 0.76 * fade;
      smokeColors[o + 2] = 0.82 * fade;
      activeSmoke++;
    }
    if (activeSmoke > 0 || smokeGeo.drawRange.count > 0) {
      smokeGeo.setDrawRange(0, activeSmoke);
      (smokeGeo.attributes.position as THREE.BufferAttribute).needsUpdate = true;
      (smokeGeo.attributes.color as THREE.BufferAttribute).needsUpdate = true;
      needsRender = true;
    }

    // 6) Update cooling weld beads
    let anyCooling = false;
    const nBeads = beads.length;
    if (nBeads > 0) {
      for (let i = 0; i < nBeads; i++) {
        const b = beads[i];
        const age = nowS - b.bornAt;
        if (age < BEAD_COOL_DURATION_S + 0.2) anyCooling = true;
        const [cr, cg, cb] = weldCoolingColor(age / BEAD_COOL_DURATION_S);
        const o6 = i * 6;
        beadPositions[o6] = b.ax;
        beadPositions[o6 + 1] = b.ay;
        beadPositions[o6 + 2] = b.az;
        beadPositions[o6 + 3] = b.bx;
        beadPositions[o6 + 4] = b.by;
        beadPositions[o6 + 5] = b.bz;
        beadColors[o6] = cr;
        beadColors[o6 + 1] = cg;
        beadColors[o6 + 2] = cb;
        beadColors[o6 + 3] = cr;
        beadColors[o6 + 4] = cg;
        beadColors[o6 + 5] = cb;

        const o3 = i * 3;
        beadDotPositions[o3] = b.bx;
        beadDotPositions[o3 + 1] = b.by;
        beadDotPositions[o3 + 2] = b.bz;
        beadDotColors[o3] = cr;
        beadDotColors[o3 + 1] = cg;
        beadDotColors[o3 + 2] = cb;
      }
      if (anyCooling || beadGeo.drawRange.count !== nBeads * 2) {
        beadGeo.setDrawRange(0, nBeads * 2);
        (beadGeo.attributes.position as THREE.BufferAttribute).needsUpdate = true;
        (beadGeo.attributes.color as THREE.BufferAttribute).needsUpdate = true;
        beadDotGeo.setDrawRange(0, nBeads);
        (beadDotGeo.attributes.position as THREE.BufferAttribute).needsUpdate = true;
        (beadDotGeo.attributes.color as THREE.BufferAttribute).needsUpdate = true;
        needsRender = true;
      }
    }

    if (needsRender) requestRender();
    return {
      beadCount: nBeads,
      cutCount: getWalkCutBoxes().length,
      arcActive: !!activeWeldHit,
      needsRender,
    };
  };

  const dispose = () => {
    clearCuts();
    scene.remove(root);
    for (const d of disposables) d.dispose();
    requestRender();
  };

  return { update, clearWelds, clearCuts, dispose };
}
