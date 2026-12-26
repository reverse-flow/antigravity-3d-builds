# FDM 3D Printing Tolerances & DFM Reference

Baseline guidance for a standard **0.4 mm nozzle**, **0.2 mm layer height**, calibrated desktop FDM printer (Bambu Lab, Prusa, Voron, Creality). Always tune slightly tighter for high-precision printers or looser for larger nozzles (`0.6–0.8 mm`) and flexible filaments (TPU).

## 1. Clearances & Fits (Radial / Per-Side Unless Noted)

| Fit Type | Radial Clearance | Typical Total Diametral Gap | Use Case |
| :--- | :--- | :--- | :--- |
| Press / interference fit | `0.00 – 0.05 mm` | `0.00 – 0.10 mm` | Dowel pins, magnets (with chamfer & slow press) |
| Snug / friction fit | `0.08 – 0.12 mm` | `0.16 – 0.24 mm` | Removable lids, snap caps, hex nut pockets |
| Sliding / clearance fit | `0.20 – 0.25 mm` | `0.40 – 0.50 mm` | Drawers, dovetails, removable pins |
| Print-in-place hinge / moving joint | `0.25 – 0.40 mm` | `0.50 – 0.80 mm` | Knuckle hinges, articulated links, print-in-place gears |
| Vertical axial Z gap (floating layers) | `0.20 – 0.30 mm` | `1–1.5 layers` | Captive rotating washers, bridged clearances |

Note: Horizontal holes shrink slightly due to polygonization and filament squishing—add `+0.15 to +0.25 mm` to nominal diameter for tight bolts, or use a **teardrop profile** (45° roof) on holes larger than `8 mm` to prevent sagging without supports.

## 2. Walls, Ribs & Floor/Ceiling Thickness

| Feature | Minimum | Recommended Structural | Notes |
| :--- | :--- | :--- | :--- |
| Vertical wall (0.4 mm nozzle) | `1.2 mm` (3 perimeters) | `2.0 – 3.2 mm` (5–8 perimeters) | Perimeters add far more bending strength than high infill |
| Bottom / top solid thickness | `0.8 mm` (4 layers) | `1.2 – 1.6 mm` (6–8 layers) | Keeps screw heads & magnets from punching through |
| Structural gusset / rib | `1.6 mm` | `60–80%` of adjacent wall | Add `R2–R4 mm` root fillet to cut stress concentration |
| Embossed text height | `0.6 mm` | `0.8 – 1.0 mm` | Stroke width `>= 0.8 mm` for crisp legibility |
| Debossed (engraved) text depth | `0.4 mm` | `0.6 – 0.8 mm` | Avoid bottom-face overhangs larger than `2 mm` |

## 3. Overhangs, Bridges & Chamfers

- **Max support-free overhang angle**: `45°` from vertical (`40°` for glossy/silky PLA or curved outward overhangs).
- **Bottom-edge finish**: Use a **45° chamfer** (`0.6–1.5 mm`) on bed-touching edges instead of a fillet—chamfers eliminate elephant's-foot lip and avoid shallow bottom-layer overhangs.
- **Bridging span**: Keep unsupported straight bridges `<= 25 mm` (up to `40 mm` with strong part cooling in PLA). Add sacrificial `0.2 mm` bridge membranes under suspended bolt counterbores instead of supports.
- **Internal corners**: Add `R1–R3 mm` vertical fillets where possible to lower peak corner stress and let the nozzle decelerate smoothly.

## 4. Metric Fasteners & Heat-Set Inserts (mm)

| Thread | Clearance Hole (Medium) | Heat-Set Insert Bore Ø | Insert Min Wall Around Bore | Socket Cap Counterbore Ø × Depth |
| :--- | :--- | :--- | :--- | :--- |
| M2 | `2.4 mm` | `3.2 mm` | `>= 1.8 mm` | `4.4 × 2.4 mm` |
| M3 | `3.4 mm` | `4.0 mm` | `>= 2.0 mm` | `6.0 × 3.4 mm` |
| M4 | `4.5 mm` | `5.6 mm` | `>= 2.5 mm` | `7.6 × 4.4 mm` |
| M5 | `5.5 mm` | `6.4 mm` | `>= 3.0 mm` | `9.2 × 5.4 mm` |
| M6 | `6.6 mm` | `8.0 mm` | `>= 3.5 mm` | `10.8 × 6.4 mm` |

Verify insert OD against the exact brass insert brand (Ruthex, CNC Kitchen, McMaster-Carr) before printing production parts.

## 5. Orientation & Anisotropy

- **Inter-layer (Z) strength** is typically **40–65% lower** than in-plane (XY) tensile/bending strength for PLA/PETG/ABS.
- Orient hooks, U-clamps, cantilever arms, and snap tabs **on their side** so continuous perimeter loops wrap around the bending stress path rather than stacking layers across it.
- Keep tall thin parts (`height / min_base > 3`) wide-based or recommend a brim in the build plan notes.

## 6. Material Selection Quick Guide

| Material | Strength / Stiffness | Heat Resistance | Creep / Outdoor | Best For |
| :--- | :--- | :--- | :--- | :--- |
| **PLA** | High stiffness, brittle | Low (~55 °C) | High creep under constant load | Indoor jigs, prototypes, low-temp brackets |
| **PETG** | Tough, slightly flexible | Medium (~75 °C) | Lower creep than PLA | Desk clamps, hinges, enclosures, light outdoor |
| **ABS / ASA** | Tough, impact resistant | High (~95 °C) | ASA is UV-stable | Automotive/outdoor mounts, functional housings |
| **Nylon (PA12)** | High toughness & fatigue | High (~110 °C+) | Hygroscopic (dry first) | Gears, wear parts, living hinges |
| **TPU (95A)** | Elastic, high impact | Medium | Flexible | Feet, gaskets, dampers, cable strain reliefs |
