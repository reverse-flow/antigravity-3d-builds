# 3D Builds

![3D Builds logo](assets/logo.svg)

A native **Antigravity MCP App plugin** for parametric 3D CAD, multi-part assemblies, rigid-body physics replay, linear-elastic FEA stress testing, print bed nesting, 2D engineering drawings, and DIY fabrication plans — built on **`build123d` / OpenCascade** and **`earthtojake/text-to-cad`** (`cad`).

All geometry, simulation, rendering, and bundle assets run locally with **telemetry disabled (`DO_NOT_TRACK=1`)**.

## Highlights & Feature Parity

| Capability | Claude 3D Builds | Antigravity `3d-builds` |
| :--- | :--- | :--- |
| Parametric solid CAD (`build123d` / OCCT) | Yes | Yes (`PARAMS`, `cad.model.param`, `BuildOutput`) |
| Multi-part assemblies & clearance checks | Yes | Yes (pairwise B-Rep overlap `> 1e-3 mm³`) |
| Interactive 3D Studio viewer | Yes | Yes (MCP App `ui://3d-builds/studio.html` aux pane + `global` entry) |
| Custom file viewer (`.step`, `.stp`, `.stl`, `.3mf`, `.obj`) | — | Yes (`cad_view_file` file entrypoint) |
| Inline chat summary card | — | Yes (`cad_show_summary_card` / `ui://3d-builds/card.html`) |
| Headless 4-view + section PNG self-inspection | Yes | Yes (NumPy/Pillow Z-buffer Phong + crease edges, no OpenGL needed) |
| Pin-to-Edit (`[x, y, z]`, normal, partId, comment) | Yes | Yes (with optional surface lasso) |
| 2D Sketch canvas fed into CAD (`load_sketch`) | Yes | Yes |
| Real-time & offline physics replay | Browser | Browser `cannon-es` + server **MuJoCo** MJCF simulation |
| Linear static FEA stress tests | Yes | **`cad` / `scikit-fem` P2 tet / optional CalculiX** + FDM knockdown + hand-calc cross-check |
| Print bed packing & auto-orientation | Yes | 28+ printer presets, 2D MaxRects nesting, mass/time estimate |
| Exports | STEP / STL / 3MF | Clean active-part **STEP**, binary **STL**, colored **3MF**, **GLB**, **OBJ**, **standalone HTML** |
| 2D engineering drawings | PDF | Vector **PDF** + 1:1 layered **DXF** (`$INSUNITS = 4`, real `DIMENSION` entities) |
| DIY build plans & tiled templates | Yes | 3D print, wood, cardboard, sheet + BOM, cut list, 1:1 tiled SVG/PDF |
| Immutable version history, diff & restore | Yes | Yes (`versions/v1..vN/`, `buildPlan.stale` tracking) |
| Remote / headless fallback viewer | — | Yes (`standalone_html` single-file Generative UI artifact, zero CDNs) |

## Architecture

```mermaid
flowchart LR
    U[User / Agent] --> MCP["MCP stdio server\nscripts/launcher.mjs -> agy_3d_builds.server"]
    MCP --> CAD["cad_adapter.py\nbuild123d + cad CLI\n(DO_NOT_TRACK=1)"]
    MCP --> REN["renderer.py\n4-view & Section PNG"]
    MCP --> SIM["physics_engine.py (MuJoCo)\nfea_solver.py (gmsh + scikit-fem P2)"]
    MCP --> EXP["bed_packer.py (28+ printers)\nexporters.py (STEP/STL/3MF/GLB/PDF/DXF)\nstandalone_html.py"]
    MCP --> STORE["storage.py\n./3d-builds/<slug>/ or $PLUGIN_DATA/builds/"]
    MCP <--> UI["Prebuilt single-file MCP Apps\ndist/studio.html & dist/card.html\n(zero external CDNs, < 10 MiB)"]
```

## Quickstart

### Prerequisites
- **Node.js >= 20** (for `scripts/launcher.mjs` and building `ui/`)
- **Python 3.12+** and **[`uv`](https://docs.astral.sh/uv/)** (recommended; `setup.sh` falls back to `python3 -m venv` + `pip`)

### 1. Build UI bundles & pre-warm the Python backend

```bash
git clone https://github.com/reverse-flow/antigravity-3d-builds.git
cd antigravity-3d-builds
./scripts/setup.sh
```

`scripts/setup.sh` builds `dist/studio.html` and `dist/card.html` (if missing or when passed `--rebuild-ui`), creates `server/.venv` with `DO_NOT_TRACK=1`, verifies backend imports, and runs `scripts/validate_plugin.py --strict .`.

### 2. Install into Antigravity

```bash
agy plugin install /path/to/antigravity-3d-builds
```

Restart or reload Antigravity if prompted, then ask for a design (e.g., *"Design a parametric desk headphone clamp for a 25 mm tabletop and stress-test it under a 2 kg load"*).

### 3. Validate the plugin manifest & bundles

```bash
python3 scripts/validate_plugin.py --strict .
# Or require built dist/ bundles explicitly:
python3 scripts/validate_plugin.py --strict --check-dist .
```

## MCP Tools

**Model-facing tools** (compact text + `< 100 KB` `structuredContent`; heavy geometry/FEA/physics arrays load inside the studio via `app_*` helpers):

- `cad_open_studio(project_id?)` — Open 3D Builds Studio (`aux_pane` + `global` launcher; accepts `{}`).
- `cad_build_model(project_id, name?, code, params?, description?, render_section?)` — Execute parametric `build123d` / `@cad.model` code, check solids/interferences, return 4-view PNG.
- `cad_edit_params(project_id, updates)` — Update named parameters, rebuild, snapshot new version, mark `buildPlan.stale = true`.
- `cad_run_physics(project_id, duration_s?, impulse?, crank_rpm?, gravity?)` — Run MuJoCo rigid-body & articulated-joint simulation.
- `cad_run_stress_test(project_id, part_id?, material?, infill_percent?, layer_direction?, fixed_faces?, loads?, backend?)` — Static linear-elastic FEA with FDM knockdowns & hand-calc check.
- `cad_prepare_print_bed(project_id, printer_id?, auto_orient?, gap_mm?)` — Auto-orient flat & nest onto 28+ printer presets.
- `cad_export_files(project_id, formats, output_dir?)` — Export `step`, `stl`, `3mf`, `glb`, `obj`, `standalone_html`.
- `cad_generate_drawing(project_id, part_id?, sheet_size?, formats?, title?, material?)` — Projected Vector PDF + 1:1 layered DXF (`$INSUNITS = 4`).
- `cad_generate_build_plan(project_id, mode, bom?, cut_list?, steps?, generate_templates?, paper_size?)` — BOM, cut list, steps, and tiled SVG/PDF templates (`3d_print`, `wood`, `cardboard`, `sheet`).
- `cad_import_file(file_path, project_id?, name?)` — Import `.step`, `.stp`, `.stl`, `.3mf`, `.obj`, `.dxf`, `.svg`.
- `cad_manage_versions(project_id, action, version?, compare_with?)` — `list`, `diff`, or `restore` immutable versions.
- `cad_show_summary_card(project_id)` — Inline summary card (`ui://3d-builds/card.html`).

**Host-invoked custom file viewer** (hidden from model): `cad_view_file` (`.step`, `.stp`, `.stl`, `.3mf`, `.obj`).

## Skills, Rules & Review Agent

| Component | Path | Purpose |
| :--- | :--- | :--- |
| Primary workflow | `skills/3d-build/SKILL.md` | End-to-end CAD modeling, visual self-inspection, Pin-to-Edit, safety boundaries, standalone HTML fallback |
| `build123d` reference | `skills/3d-build/references/build123d-patterns.md` | `PARAMS`, `load_sketch`, `BuildOutput`, joints, geometry hygiene |
| FDM tolerances | `skills/3d-build/references/fdm-tolerances.md` | Clearances, walls, overhangs, metric bolts/inserts, materials |
| Stress testing | `skills/3d-stress-test/SKILL.md` | Static + 3× dynamic loads, infill/layer knockdowns, hand-calc check, disclaimers |
| Drawings | `skills/3d-drawing/SKILL.md` | Vector PDF + 1:1 layered DXF workflow (never invent dimensions) |
| DIY plans | `skills/3d-diy-plan/SKILL.md` | Nominal vs actual lumber, kerf, cardboard fold/tab templates, BOM, staleness |
| Guardrails | `rules/AGENTS.md` | Always-on engineering, inspection, `DO_NOT_TRACK=1`, and safety rules |
| Reviewer subagent | `agents/cad-reviewer.md` | Read-only DFM, clearance, FEA, and deliverable reviewer |

## Standalone Generative UI Fallback

In remote or headless chat surfaces where interactive MCP App iframes (`ui://3d-builds/studio.html`) are not rendered, call:

```python
cad_export_files(project_id="my-part", formats=["standalone_html"])
```

The resulting self-contained HTML file embeds the entire studio viewer, geometry, live parameters, FEA Von Mises stress heatmap, physics replay, bed layout, and build plan with **zero external CDN links**, ready to be saved as a `UserFacing: true` HTML artifact or opened offline in any browser.

## Safety & Stress-Test Disclaimer

> Estimate only — unverified linear static simulation. Single-part evaluation omits joints, tipping, impacts, creep, and full FDM anisotropy/infill. Physically test any load-bearing or safety-critical part.

This plugin refuses weapon/firearm designs and exact copyrighted character replicas.

## License & Attribution

Licensed under the [MIT License](LICENSE).

This plugin wraps and integrates with **`cad`** from [`earthtojake/text-to-cad`](https://github.com/earthtojake/text-to-cad) (MIT License).
