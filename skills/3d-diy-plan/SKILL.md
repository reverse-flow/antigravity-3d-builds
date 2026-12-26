---
name: 3d-diy-plan
description: >-
  Generate practical DIY fabrication plans with bill of materials (BOM), cut
  lists, fastener schedules, 1:1 tiled SVG/PDF templates, and step-by-step
  assembly guides for 3D-printed, wood/plywood, cardboard, and sheet-material
  projects using cad_generate_build_plan. Use when the user wants a cut list,
  shopping list, woodworking plan, cardboard mockup template, or assembly guide.
---

# DIY Fabrication & Build Plan Workflow

Use `cad_generate_build_plan` to turn a verified 3D CAD project into an actionable shop guide covering `mode`: `"3d_print"`, `"wood"`, `"cardboard"`, or `"sheet"`.

## 1. Real-World Stock & Process Rules

### Woodworking (`mode: "wood"`)
- **Nominal vs actual lumber dimensions** (never confuse them in CAD or cut lists!):
  - `1×2`: `19 × 38 mm` (`¾ × 1½ in`)
  - `1×4`: `19 × 89 mm` (`¾ × 3½ in`)
  - `1×6`: `19 × 140 mm` (`¾ × 5½ in`)
  - `2×4`: `38 × 89 mm` (`1½ × 3½ in`)
  - `2×6`: `38 × 140 mm` (`1½ × 5½ in`)
  - Note actual plywood thicknesses too (e.g., nominal `¾ in` plywood is typically `18 mm` or `17.5–18.3 mm`; nominal `½ in` is `12 mm`; nominal `¼ in` is `5.5–6 mm`). Tell the user to caliper their sheet before cutting tight dadoes/slots!
- **Saw kerf allowance**: Reserve **`3.0–3.2 mm` (`⅛ in`)** per table-saw/circular-saw cut (or `~2.2 mm` track saw, `~0.8–1.2 mm` pull saw). Do not pack cut-list rectangles flush with zero kerf.
- **Grain direction**: Note which dimension runs along the grain on visible shelves, aprons, and load-bearing rails.

### Cardboard & Sheet Prototyping (`mode: "cardboard"` / `"sheet"`)
- Measure corrugated thickness honestly (E-flute `~1.5 mm`, B-flute `~3 mm`, C-flute `~4 mm`, double-wall `~6–7 mm`).
- **Fold & tab templates**: Add glue tabs (`12–18 mm` wide, tapered `15–20°`), score/fold lines distinct from cut lines, and bend allowance notes (`sheet`: `K ≈ 0.33–0.50` depending on material/radius).
- Enable `generate_templates: true` with `paper_size: "A4"` or `"Letter"` to export **1:1 SVG + tiled multi-page PDF** sheets with `10 mm` alignment crosses and row/column grid indices (`R1C1`, `R1C2`, …). Remind the user to print at **100% / Actual Size (no "Fit to Page")** and verify the 50 mm / 100 mm calibration bar with a ruler before cutting.

### 3D Printing (`mode: "3d_print"`)
- Pair with `cad_prepare_print_bed` first so filament mass, print time, printer bed size, and orientation match the plan.
- Call out recommended material, layer height, perimeter count, infill %, supports (if any), and print orientation (`xy` vs `z`).

## 2. BOM, Cut List & Fasteners

Build honest, measured entries (never invent unverified stock lengths or part numbers):
- **Stock parts / Cut list**: exact finished `L × W × T mm` measured from each `PartData.bbox.size`, quantity, material, grain/edge note, kerf allowance.
- **Fasteners & Hardware BOM**: screws/bolts (`M3/M4/M5` length = clamped stack + engagement), washers, heat-set inserts, wood glue, dowels/biscuits, hinges, adhesive, or rubber grip pads. Include quantity + brief purpose.

## 3. Assembly Steps & Staleness Management

Call `cad_generate_build_plan`:

```json
{
  "project_id": "plywood-organizer",
  "mode": "wood",
  "bom": [
    {"item": "Baltic birch plywood (12 mm actual)", "qty": 1, "spec": "600 × 400 mm sheet"},
    {"item": "Wood screws #6 × 25 mm", "qty": 12, "spec": "Countersunk, pilot-drilled"}
  ],
  "cut_list": [
    {"partId": "side_l", "material": "12 mm Birch Plywood", "qty": 2, "sizeMm": [240, 200, 12], "notes": "Grain vertical; 3 mm kerf"}
  ],
  "steps": [
    {"step": 1, "title": "Dry-fit panels", "description": "Verify dadoes match calipered sheet thickness before glue-up.", "highlightPartIds": ["side_l", "side_r", "base"]}
  ],
  "generate_templates": true,
  "paper_size": "A4"
}
```

### Handling `buildPlan.stale`
- Any geometry change (`cad_build_model`, `cad_edit_params`, or restoring an older version) sets **`buildPlan.stale = true`** automatically.
- Whenever `buildPlan.stale` is `true`, **warn the user before cutting/printing** and re-run `cad_generate_build_plan` (and `cad_generate_drawing` / `cad_prepare_print_bed` if affected) so the BOM, cut list, and 1:1 templates reflect the current CAD version.
