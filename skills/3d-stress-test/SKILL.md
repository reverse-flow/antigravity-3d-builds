---
name: 3d-stress-test
description: >-
  Run linear-elastic static FEA stress tests on 3D CAD parts with FDM infill and
  layer-direction knockdowns, verify results against analytical hand
  calculations, and communicate safety factors and disclaimers. Use when the
  user asks whether a part is strong enough, asks to stress-test or run FEA,
  specifies a load/weight/force, or designs a load-bearing bracket, clamp, or
  hook.
---

# 3D Stress-Test & FEA Verification Workflow

Use `cad_run_stress_test` to evaluate single-part elastic stress and deflection, then always cross-check with a hand calculation and report honest caveats.

## 1. Define Load Cases

Always evaluate at least:
1. **Static service load**: real mass × `9.81 m/s²` (e.g., `2 kg` headphones ≈ `19.62 N`), applied on the actual contact patch (`selector` or `bbox`/`point`), never an arbitrary point corner.
2. **Dynamic / accidental load (`3×` factor)**: bumps, drops, tugs, or sudden clamping forces (`3 × static`). For human-adjacent or cyclic loads, recommend even higher design margins (`SF >= 3–5` on dynamic/effective yield).

## 2. Select Material, Infill % & Layer Direction

Match the target fabrication process accurately:
- **Supported materials**: `PLA`, `PETG`, `ABS`, `ASA`, `Nylon-PA12`, `TPU`, `PC`, `Aluminum-6061`, `Mild-Steel`, `Stainless-304`, `Brass`, `Birch-Plywood`, `Oak`, `Pine-Wood`, `Cardboard`.
- **FDM `infill_percent`**: pass realistic infill (`15–40%` typical, `60–100%` for structural hooks/brackets; `100%` for CNC metal/solid wood). Partial infill lowers both effective Young's modulus `E` and `effectiveYieldMPa`.
- **`layer_direction`**:
  - `"xy"` (in-plane / flat / side-printed): load runs parallel to continuous filament layers (stronger).
  - `"z"` (vertical / cross-layer): tension/bending pulls layers apart (significant Z-layer strength knockdown!).
  - When unsure which orientation will print strongest, test both `"xy"` and `"z"` and tell the user the print orientation required to achieve the safer number.

## 3. Run `cad_run_stress_test`

```json
{
  "project_id": "desk-headphone-hook",
  "part_id": "hook_body",
  "material": "PETG",
  "infill_percent": 40,
  "layer_direction": "xy",
  "fixed_faces": [{"selector": "min_x"}],
  "loads": [{"type": "force", "selector": "max_x", "vector_N": [0, 0, -58.86]}],
  "backend": "auto"
}
```

Supported selectors:
- Named extremes: `{"selector": "min_x" | "max_x" | "min_y" | "max_y" | "min_z" | "max_z"}`
- Region box: `{"bbox": [xmin, ymin, zmin, xmax, ymax, zmax]}`
- Local patch: `{"point": [x, y, z], "radius": r}`

Supported load types:
- Force: `{"type": "force", "selector": "...", "vector_N": [fx, fy, fz]}`
- Pressure: `{"type": "pressure", "selector": "...", "pressure_MPa": 0.5}`
- Gravity: `{"type": "gravity", "vector_g": [0, 0, -1]}`

Backends: `"auto"` (tries `cad` / `scikit-fem` P2 quadratic tetrahedral solver / optional `calculix`).

## 4. Verify FEA Against Analytical Hand-Calc

Never trust a raw FEA number blindly:
1. Check `handCalc` returned by `cad_run_stress_test` (`formula`, `stressMPa`, `deflectionMm`, `deltaPct`).
2. Sanity-check independently:
   - **Cantilever beam** (length `L`, width `b`, thickness `h` along load axis):
     - `I = b * h³ / 12`
     - `σ_max = F * L * (h / 2) / I`
     - `δ_max = F * L³ / (3 * E * I)`
   - **Axial bar / plate with hole**:
     - `σ_nom = F / A_net`
     - `σ_peak ≈ K_t * σ_nom` (for central circular hole in finite strip, `K_t ≈ 2.2–3.0` depending on `d / W`).
3. Note **stress singularities**: sharp re-entrant 90° corners inflate peak mesh Von Mises stress as mesh refines. Recommend fillets (`R2–R5 mm`) and report both peak and nominal section stress when relevant.
4. Flag any discrepancy `> 15%` between FEA and hand-calc (check units, fixed face selection, load direction, or missing constraints).

## 5. Mandatory Safety Disclaimer

Include this caveat verbatim (or preserving every element) in every stress-test summary:

> Estimate only — unverified linear static simulation. Single-part evaluation omits joints, tipping, impacts, creep, and full FDM anisotropy/infill. Physically test any load-bearing or safety-critical part.

Never state that a part is "certified", "guaranteed safe", or "cannot break". For structural repairs, overhead rigging, automotive, medical, or safety-critical parts, explicitly recommend qualified engineering review and physical proof-testing.
