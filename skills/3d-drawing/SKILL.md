---
name: 3d-drawing
description: >-
  Generate dimensioned orthographic 2D engineering drawings as Vector PDF and
  1:1 layered DXF files from 3D CAD parts using cad_generate_drawing. Use when
  the user asks for blueprints, technical drawings, shop drawings, 2D laser/CNC
  profiles, DXF exports, tolerances, or dimensioned PDF sheets.
---

# 2D Engineering Drawings Workflow

Generate crisp, fabrication-ready orthographic drawings directly from the active 3D B-Rep solid using `cad_generate_drawing`.

## 1. Strict Rule: Never Invent Dimensions

- Every dimension, hole callout, overall size, title-block mass, and tolerance note **must** come from the actual 3D solid (B-Rep projection via OpenCascade HLR) or explicit user inputs.
- Never fabricate missing tolerance classes, threads, surface finishes, or unseen hidden dimensions. If a thread callout (e.g., `M4×0.7`) is not modeled, note it as a nominal bore diameter measured from the solid plus an explicit user-confirmed tap/clearance note.

## 2. Pre-Flight Check

Before generating a drawing:
1. Ensure the target project/part exists and `metrics.validSolids == true`.
2. Visually inspect the 4-view quad PNG from `cad_build_model` / `cad_edit_params` to verify the part is oriented sensibly relative to X/Y/Z axes (Front, Top, Right projections derive directly from global axes).
3. Decide sheet size based on overall part size:
   - `"A4"` (210 × 297 mm): small brackets, hinges, plates `< ~120 mm`.
   - `"A3"` (297 × 420 mm): medium parts, multi-view assemblies, clearer callout room (recommended default).
   - `"A2"` / `"Letter"` / `"Tabloid"` if supported and appropriate.

## 3. Generate Vector PDF + 1:1 Layered DXF

Call `cad_generate_drawing`:

```json
{
  "project_id": "desk-headphone-hook",
  "part_id": "hook_body",
  "sheet_size": "A3",
  "formats": ["pdf", "dxf"],
  "title": "Desk Headphone Clamp — Main Body",
  "material": "PETG (40% infill, print on side)"
}
```

### Expected Outputs

- **Vector PDF**: Orthographic Front / Top / Right / Isometric projected views (visible + hidden lines), real overall dimensions, and title block (`title`, `part_id`, `material`, units `mm`, sheet size, scale).
- **1:1 Layered DXF**:
  - Units: **millimetres** (`$INSUNITS = 4`).
  - Standard CAD layers: `OUTLINE`, `HIDDEN`, `CENTER`, `DIMENSIONS`, `HATCH`, `TITLEBLOCK`.
  - Real `DIMENSION` entities (not flattened fake text) passing `ezdxf` `doc.audit()` with `0` errors.

## 4. Review & Deliver

1. Report the exact saved paths for both PDF and DXF files.
2. Summarize the overall measured bounding box (`W × D × H mm`), material, sheet size, and projection scale.
3. Remind CNC/laser-cutter operators to import the DXF at **1:1 mm scale** and disable any unneeded layers (`HIDDEN`, `CENTER`, `DIMENSIONS`, `TITLEBLOCK`) before toolpath generation so only `OUTLINE` (and cutouts) are cut.
4. For multi-part assemblies, generate separate drawings per manufactured part if needed rather than crowding everything onto one tiny sheet.
