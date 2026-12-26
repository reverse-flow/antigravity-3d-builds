# `build123d` & `@cad.model` Parametric Patterns

All geometry created for `3d-builds` uses **`build123d` (0.13.x)** and optionally **`cad` (0.11.x)** in millimetres (`mm`), right-handed Z-up.

## 1. Script Contract (`PARAMS`, `load_sketch`, `BuildOutput`)

The `cad_adapter` runner injects:
- `PARAMS`: dict of current parameter values (overridden cleanly by `cad_edit_params`).
- `load_sketch(name: str)`: returns a sketch dict (`plane`, `unit`, `shapes`, `extrudeMm`) saved from the Studio 2D Sketch canvas.
- `PartSpec`, `JointSpec`, `BuildOutput`, `ParamDef` from `agy_3d_builds.models`.

Prefer returning a `BuildOutput` object so part names, colors, materials, joints, and parameter metadata travel cleanly into the viewer, physics engine, FEA solver, and print bed packer.

```python
import build123d as bd
from agy_3d_builds.models import BuildOutput, JointSpec, ParamDef, PartSpec

PARAMS = globals().get("PARAMS", {})
width = float(PARAMS.get("width", 80.0))
depth = float(PARAMS.get("depth", 40.0))
thickness = float(PARAMS.get("thickness", 6.0))
hole_d = float(PARAMS.get("hole_d", 4.4))  # M4 clearance

with bd.BuildPart() as plate_bp:
    with bd.BuildSketch(bd.Plane.XY):
        bd.Rectangle(width, depth, align=(bd.Align.MIN, bd.Align.MIN))
    bd.extrude(amount=thickness)
    top = plate_bp.faces().sort_by(bd.Axis.Z)[-1]
    with bd.Locations(top):
        with bd.GridLocations(width - 20.0, depth - 16.0, 2, 2):
            bd.Hole(radius=hole_d / 2.0)
    bd.fillet(plate_bp.edges().filter_by(bd.Axis.Z), radius=4.0)

def build() -> BuildOutput:
    return BuildOutput(
        parts=[
            PartSpec(
                id="base_plate",
                name="Base Plate",
                shape=plate_bp.part,
                color="#5B8DB8",
                material="PLA",
                fixed=True,
            )
        ],
        joints=[],
        params=[
            ParamDef(name="width", label="Width", value=width, min=40, max=200, step=1, unit="mm", part="base_plate"),
            ParamDef(name="depth", label="Depth", value=depth, min=24, max=150, step=1, unit="mm", part="base_plate"),
            ParamDef(name="thickness", label="Thickness", value=thickness, min=3, max=20, step=0.5, unit="mm", part="base_plate"),
            ParamDef(name="hole_d", label="Bolt Hole Ø", value=hole_d, min=2.2, max=10.5, step=0.1, unit="mm", part="base_plate"),
        ],
        description="Parametric mounting plate resting on Z=0 with bottom-left corner at origin.",
    )

result = build()
```

## 2. Using `@cad.model` and `cad.model.param`

When targeting native `cad` CLI scripts (`cad run`, `cad model dfm`, `cad model export`), declare numeric parameters at module top level:

```python
import cad.model
import build123d as bd

WALL = cad.model.param("wall", 2.5, min=1.2, max=8.0, step=0.1, unit="mm")
LENGTH = cad.model.param("length", 60.0, min=20.0, max=200.0, step=1.0, unit="mm")
```

Keep `cad.model.param(...)` declarations at top level (not buried inside functions) so the CAD engine extracts them cleanly.

## 3. Reading Studio Sketches (`load_sketch`)

```python
sketch = load_sketch("profile_1")  # returns None if absent
if sketch and sketch.get("shapes"):
    # Convert 2D sketch polygons/circles/rects into a BuildSketch profile
    with bd.BuildPart() as bp:
        with bd.BuildSketch(bd.Plane.XY):
            for sh in sketch["shapes"]:
                if sh["type"] == "rect":
                    rw = sh.get("width", sh.get("w", 10.0))
                    rh = sh.get("height", sh.get("h", 10.0))
                    with bd.Locations((sh["x"] + rw / 2, sh["y"] + rh / 2)):
                        bd.Rectangle(rw, rh)
                elif sh["type"] == "circle":
                    with bd.Locations((sh["cx"], sh["cy"])):
                        bd.Circle(sh["r"])
        bd.extrude(amount=float(sketch.get("extrudeMm") or 6.0))
```

## 4. Multi-Part Assemblies & Kinematic Joints

Use distinct `PartSpec` entries (with unique `id`s) and declare joints in **world mm** coordinates:

```python
joints = [
    JointSpec(
        name="hinge_pin_joint",
        type="revolute",  # "fixed" | "revolute" | "prismatic" | "ball" | "free"
        parent="leaf_a",
        child="leaf_b",
        anchor=[0.0, 20.0, 4.0],  # pin centerline point in mm
        axis=[0.0, 1.0, 0.0],     # unit hinge axis
        limits=[0.0, 180.0],      # degrees for revolute (or mm for prismatic)
        damping=0.05,
    )
]
```

Always check clearances in code (e.g., `pin_r = bore_r - clearance`) and avoid overlapping knuckles or collars at `0°` and across swept angles.

## 5. Geometry Hygiene Checklist

- **Origin & Z = 0**: Anchor the resting bottom face strictly at `Z = 0` via `align=(..., ..., bd.Align.MIN)` or `.move(bd.Location((0, 0, -bb.min.Z)))`.
- **Order of operations**: Build primary solid → shell/pocket → holes/slots → structural gussets/ribs → fillets/chamfers last (large fillets before small ones).
- **Avoid brittle topological selectors**: Filter by axis, plane coordinate, or `sort_by(bd.Axis.Z)` / `GeomType` rather than fragile face indices.
- **Avoid zero-thickness tangencies**: Extend boolean cutting tools `0.5–1.0 mm` past the target face (`through=True` or oversized extrude) to prevent coplanar OCCT artifacts.
- **Safe fillet radii**: Keep `radius < min_adjacent_wall * 0.45` and clamp via `min(requested_r, max_safe_r)` so parametric slider extremes never crash OCCT.
- **Clean solids**: Call `shape.is_valid` mentally / let `cad_build_model` verify `validSolids == True` and `interferenceCount == 0`.
