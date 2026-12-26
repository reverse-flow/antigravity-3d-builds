---
name: 3d-build
description: >-
  Design, iterate, inspect, simulate, pack, and export parametric 3D CAD models
  and multi-part assemblies using the 3d-builds MCP tools (build123d and cad CLI).
  Use when the user asks to create, edit, import, inspect, animate, print-pack,
  or export a 3D-printable part, mechanical assembly, enclosure, bracket, hinge,
  or DIY build.
---

# 3D Builds Workflow

Follow this workflow to produce verified, watertight, parametric 3D CAD models with the `3d-builds` MCP server.

## 1. Safety Boundaries (Check First)

Refuse requests to design:
- Weapons, firearms, receivers, silencers/suppressors, magazines, ammunition components, or illegal/dangerous devices.
- Exact copyrighted characters, trademarked figurines, or branded IP replicas.

When refusing, keep it brief and offer a safe, generic functional alternative if appropriate.

## 2. Clarify Key Inputs Before Modeling

If critical requirements are ambiguous and cannot be safely inferred, confirm (or state sensible defaults explicitly as editable `PARAMS`):
- **Purpose & loads**: light decorative, clamping, hinged, or load-bearing?
- **Key dimensions & interfaces**: mating part sizes, tabletop/wall thickness, bolt sizes (e.g., M3/M4/M5), mounting hole spacing.
- **Fabrication & material**: FDM 3D print (PLA/PETG/ABS/ASA/Nylon/TPU), CNC/metal (Aluminum 6061, Mild Steel), plywood/wood, or cardboard/sheet.
- **Printer / bed size** (if 3D printing): e.g., Bambu Lab A1 (`256×256×256 mm`), Prusa MK4S, Voron, or custom.

## 3. MCP Tool Reference

Use the model-facing `3d-builds` tools (exact names):

| Tool | Purpose |
| :--- | :--- |
| `cad_open_studio(project_id?)` | Opens the interactive 3D Builds Studio pane (accepts `{}` on cold start). |
| `cad_build_model(project_id, name?, code, params?, description?, render_section?)` | Executes parametric `build123d` / `@cad.model` code, runs topology/interference/DFM checks, saves a new version, and returns a 4-view quad PNG (+ optional section PNG). |
| `cad_edit_params(project_id, updates)` | Updates named parameter values (rebuilds geometry, saves a new version, marks `buildPlan.stale = true`, returns updated 4-view PNG). |
| `cad_run_physics(project_id, duration_s?, impulse?, crank_rpm?, gravity?)` | Runs MuJoCo rigid-body/joint simulation and stores keyframed replay in the studio. |
| `cad_run_stress_test(project_id, part_id?, material?, infill_percent?, layer_direction?, fixed_faces?, loads?, backend?)` | Runs linear-elastic static FEA (`cad` / `scikit-fem` P2 tet / `calculix`) with FDM knockdown and analytical hand-calc check. See the `3d-stress-test` skill. |
| `cad_prepare_print_bed(project_id, printer_id?, auto_orient?, gap_mm?)` | Auto-orients parts flat, nests them onto a printer bed (28+ presets), and estimates filament mass/time. |
| `cad_export_files(project_id, formats, output_dir?)` | Exports `"step"`, `"stl"`, `"3mf"`, `"glb"`, `"obj"`, and/or `"standalone_html"`. |
| `cad_generate_drawing(project_id, part_id?, sheet_size?, formats?, title?, material?)` | Generates projected orthographic Vector PDF and 1:1 layered DXF drawings. See the `3d-drawing` skill. |
| `cad_generate_build_plan(project_id, mode, bom?, cut_list?, steps?, generate_templates?, paper_size?)` | Generates BOM, cut list, step-by-step instructions, and tiled templates (`"3d_print"`, `"wood"`, `"cardboard"`, `"sheet"`). See the `3d-diy-plan` skill. |
| `cad_import_file(file_path, project_id?, name?)` | Imports `.step`, `.stp`, `.stl`, `.3mf`, `.obj`, `.dxf`, or `.svg` files. |
| `cad_manage_versions(project_id, action, version?, compare_with?)` | Lists, diffs, or restores immutable versions (`"list"`, `"diff"`, `"restore"`). |
| `cad_show_summary_card(project_id)` | Displays a compact inline summary card inside the chat stream. |

## 4. Write Clean Parametric Code

Consult [build123d-patterns.md](./references/build123d-patterns.md) for idioms and [fdm-tolerances.md](./references/fdm-tolerances.md) for clearances, wall thicknesses, and fastener fits.

- Units are strictly **millimetres (`mm`)**, Z-up. Place the primary resting face at `Z = 0` with a clean datum corner or symmetry axis at `(0, 0, 0)`.
- Declare top-level editable parameters via `PARAMS` dict and/or `cad.model.param(...)`.
- Reference user-drawn 2D studio sketches via `load_sketch("sketch_name")`.
- Return multi-part assemblies and kinematics cleanly using `BuildOutput(parts=[PartSpec(...)], joints=[JointSpec(...)], params=[...], description=...)` (or `@cad.model` scripts).
- Pass `params` metadata (`name`, `label`, `value`, `min`, `max`, `step`, `unit`, `part`) so the Studio sidebar renders live sliders.
- For hollow enclosures, channels, or internal bores, pass `render_section=True` on `cad_build_model`.

## 5. Mandatory Visual Self-Inspection

After **every** `cad_build_model`, `cad_edit_params`, or `cad_import_file`:
1. Inspect the returned **4-view quad PNG** (Iso, Front, Top, Right) and section PNG if generated.
2. Check:
   - Overall proportions, silhouette, and resting plane (`Z = 0`).
   - Through-holes, counterbores, ribs, fillets, and wall continuity.
   - Multi-part alignment, zero floating fragments, and `metrics.validSolids == true`.
   - `metrics.interferenceCount == 0` (no unintended overlaps `> 1e-3 mm³`) and acceptable `minWallMm` / `overhangPct`.
3. If anything looks wrong, fix the code or parameters and rebuild before reporting completion to the user.

## 6. Pin-to-Edit Requests

When the user drops a 3D pin in the studio, it records:
- `partId`: target body identifier
- `position`: `[x, y, z]` world coordinates in `mm`
- `normal`: `[nx, ny, nz]` outward face normal at the clicked spot
- `comment`: requested change (e.g., "add M4 counterbore here", "round this edge R4")
- `lasso`: optional list of `[x, y, z]` surface points outlining a region

Resolve the pin against the parametric model (`PARAMS` and feature coordinates) rather than hacking a mesh: locate the matching face/edge in `build123d` using `position` and `normal`, update the script, call `cad_build_model`, and visually verify the edited region in the new 4-view PNG.

## 7. Downstream Steps

- **Mechanisms**: call `cad_run_physics` and check motion across the full travel (e.g., `0°..180°` for hinges).
- **Load-bearing parts**: follow the `3d-stress-test` skill via `cad_run_stress_test` and always include the safety disclaimer.
- **3D printing**: call `cad_prepare_print_bed` and export `3mf` (preferred for colors + bed placement) or `stl` / `step`.
- **Dimensioned drawings**: follow the `3d-drawing` skill.
- **Wood/cardboard/sheet/DIY builds**: follow the `3d-diy-plan` skill.
- Call `cad_show_summary_card(project_id)` for a concise inline snapshot when helpful.

## 8. Standalone Generative UI HTML Fallback (Headless / Remote Chats)

If the current chat surface cannot render MCP App iframes (`ui://3d-builds/studio.html` aux pane or inline card), provide an interactive fallback:
1. Call `cad_export_files(project_id=project_id, formats=["standalone_html"])` to generate a self-contained single-file HTML viewer embedding the active geometry, params, FEA heatmap, physics replay, bed layout, and build plan (zero external CDN requests).
2. Copy or save that HTML file directly into the conversation's artifact directory (`<appDataDir>/brain/<conversation-id>/<project_id>_studio.html`) with `ArtifactMetadata` set to `UserFacing: true` and `RequestFeedback: false`.
3. Optionally embed a compact preview inline using `<agent-embed src="file://<artifact_path>"></agent-embed>`, and summarize key dimensions, DFM metrics, and exported file paths in chat.
