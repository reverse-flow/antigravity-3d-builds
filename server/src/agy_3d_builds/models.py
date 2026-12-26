"""Shared Pydantic v2 wire-contract models and CAD build specs for 3D Builds."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class WireModel(BaseModel):
    """Base model configured for exact camelCase wire serialization."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")


# ---------------------------------------------------------------------------
# Mesh & geometry primitives
# ---------------------------------------------------------------------------


class BBox(WireModel):
    min: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    max: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    size: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])


class MeshData(WireModel):
    """Indexed triangle mesh in millimetres (flat lists for compact JSON)."""

    positions: list[float] = Field(default_factory=list)
    normals: list[float] = Field(default_factory=list)
    indices: list[int] = Field(default_factory=list)


class PartData(WireModel):
    id: str
    name: str
    color: str = "#6E8FA8"
    material: str = "PLA"
    visible: bool = True
    bbox: BBox = Field(default_factory=BBox)
    volumeMm3: float = 0.0
    massG: float = 0.0
    com: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    inertia: list[float] | None = None
    stepPath: str | None = None
    stlPath: str | None = None
    mesh: MeshData = Field(default_factory=MeshData)


# ---------------------------------------------------------------------------
# Parameters, sketches, pins, versions
# ---------------------------------------------------------------------------


class ParamDef(WireModel):
    name: str
    label: str = ""
    value: float | int | str | bool
    min: float | None = None
    max: float | None = None
    step: float | None = None
    unit: str = ""
    part: str = ""


class SketchRecord(WireModel):
    name: str
    plane: str = "XY"
    unit: str = "mm"
    shapes: list[dict[str, Any]] = Field(default_factory=list)
    extrudeMm: float | None = None


class PinRecord(WireModel):
    id: str
    partId: str = ""
    position: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    normal: list[float] = Field(default_factory=lambda: [0.0, 0.0, 1.0])
    comment: str = ""
    lasso: list[list[float]] | None = None
    createdAt: str = ""


class VersionSummary(WireModel):
    version: int
    timestamp: str
    summary: str = ""
    volumeMm3: float = 0.0


class ProjectSummary(WireModel):
    id: str
    name: str
    version: int = 0
    updatedAt: str = ""


# ---------------------------------------------------------------------------
# Metrics & interference
# ---------------------------------------------------------------------------


class InterferenceItem(WireModel):
    partA: str
    partB: str
    volumeMm3: float
    bbox: BBox | None = None


class ModelMetrics(WireModel):
    validSolids: bool = True
    interferenceCount: int = 0
    interferences: list[InterferenceItem] = Field(default_factory=list)
    minWallMm: float | None = None
    overhangPct: float = 0.0
    warnings: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Physics (MuJoCo)
# ---------------------------------------------------------------------------


class PhysicsBody(WireModel):
    partId: str
    name: str
    massG: float = 1.0
    com: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    inertia: list[float] | None = None
    fixed: bool = False


class PhysicsJoint(WireModel):
    name: str
    type: Literal["fixed", "revolute", "hinge", "prismatic", "slider", "gear", "ball", "free"] = "fixed"
    parent: str = "world"
    child: str
    anchor: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    axis: list[float] = Field(default_factory=lambda: [0.0, 0.0, 1.0])
    limits: list[float] | None = None
    damping: float = 0.1
    stiffness: float = 0.0
    ratio: float | None = None
    jointA: str | None = None
    jointB: str | None = None


class PhysicsState(WireModel):
    bodies: list[dict[str, Any]] = Field(default_factory=list)
    joints: list[dict[str, Any]] = Field(default_factory=list)
    mujocoFrames: list[dict[str, Any]] = Field(default_factory=list)
    fps: float = 30.0
    durationS: float = 0.0


# ---------------------------------------------------------------------------
# FEA stress testing
# ---------------------------------------------------------------------------


class FEAHandCalc(WireModel):
    formula: str = ""
    stressMPa: float = 0.0
    deflectionMm: float = 0.0
    deltaPct: float = 0.0


class FEAMeshData(WireModel):
    positions: list[float] = Field(default_factory=list)
    normals: list[float] = Field(default_factory=list)
    indices: list[int] = Field(default_factory=list)
    vonMisesMPa: list[float] = Field(default_factory=list)
    displacements: list[float] = Field(default_factory=list)


class FEAResult(WireModel):
    backend: str = "scikit-fem"
    partId: str = ""
    material: str = "PLA"
    infillPercent: float = 100.0
    layerDirection: str = "flat"
    peakVonMisesMPa: float = 0.0
    yieldMPa: float = 0.0
    effectiveYieldMPa: float = 0.0
    safetyFactor: float = 0.0
    maxDeflectionMm: float = 0.0
    peakLocation: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    handCalc: FEAHandCalc = Field(default_factory=FEAHandCalc)
    mesh: FEAMeshData = Field(default_factory=FEAMeshData)
    disclaimer: str = (
        "Indicative linear-elastic static FEA; FDM anisotropy and infill are approximated via knockdown factors."
    )


# ---------------------------------------------------------------------------
# Print bed layout
# ---------------------------------------------------------------------------


class BedPlacement(WireModel):
    partId: str
    position: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    rotationDeg: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    overhangPct: float = 0.0


class PrintBedLayout(WireModel):
    printerId: str = "bambu_a1"
    printerName: str = "Bambu Lab A1"
    bedSizeMm: list[float] = Field(default_factory=lambda: [256.0, 256.0, 256.0])
    fits: bool = True
    placements: list[BedPlacement] = Field(default_factory=list)
    estimatedFilamentG: float = 0.0
    estimatedMinutes: float = 0.0
    warnings: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Build plan & engineering drawing
# ---------------------------------------------------------------------------


class BuildStep(WireModel):
    step: int
    title: str
    description: str = ""
    highlightPartIds: list[str] = Field(default_factory=list)


class BuildTemplate(WireModel):
    name: str
    svgPath: str | None = None
    pdfPath: str | None = None


class BuildPlan(WireModel):
    mode: Literal["3d_print", "wood", "cardboard", "sheet"] = "3d_print"
    stale: bool = False
    bom: list[dict[str, Any]] = Field(default_factory=list)
    cutList: list[dict[str, Any]] = Field(default_factory=list)
    steps: list[BuildStep] = Field(default_factory=list)
    templates: list[BuildTemplate] = Field(default_factory=list)


class DrawingInfo(WireModel):
    partId: str = ""
    sheetSize: str = "A3"
    title: str = ""
    material: str = ""
    pdfPath: str | None = None
    dxfPath: str | None = None


# ---------------------------------------------------------------------------
# Studio state (served to UI over app_get_studio_state)
# ---------------------------------------------------------------------------


class ActiveProjectState(WireModel):
    id: str
    name: str
    description: str = ""
    version: int = 0
    versions: list[VersionSummary] = Field(default_factory=list)
    params: list[ParamDef] = Field(default_factory=list)
    sketches: list[SketchRecord] = Field(default_factory=list)
    pins: list[PinRecord] = Field(default_factory=list)
    parts: list[PartData] = Field(default_factory=list)
    metrics: ModelMetrics = Field(default_factory=ModelMetrics)
    physics: PhysicsState = Field(default_factory=PhysicsState)
    fea: FEAResult | None = None
    printBed: PrintBedLayout | None = None
    buildPlan: BuildPlan | None = None
    drawing: DrawingInfo | None = None


class StudioState(WireModel):
    projects: list[ProjectSummary] = Field(default_factory=list)
    activeProject: ActiveProjectState | None = None


# ---------------------------------------------------------------------------
# Authoring specs for build123d model scripts
# ---------------------------------------------------------------------------


class PartSpec(WireModel):
    """Metadata attached to a solid/shape returned by a model script."""

    id: str | None = None
    name: str
    shape: Any = None
    color: str = "#6E8FA8"
    material: str = "PLA"
    fixed: bool = False
    visible: bool = True

    model_config = ConfigDict(arbitrary_types_allowed=True, populate_by_name=True, extra="allow")


class JointSpec(WireModel):
    """Kinematic joint declaration between two named parts."""

    name: str
    type: Literal["fixed", "revolute", "hinge", "prismatic", "slider", "gear", "ball", "free"] = "revolute"
    parent: str = "world"
    child: str
    anchor: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    axis: list[float] = Field(default_factory=lambda: [0.0, 0.0, 1.0])
    limits: list[float] | None = None
    damping: float = 0.1
    stiffness: float = 0.0
    ratio: float | None = None
    jointA: str | None = None
    jointB: str | None = None


class BuildOutput(WireModel):
    """Structured return object from a user or agent model script."""

    parts: list[PartSpec] = Field(default_factory=list)
    joints: list[JointSpec] = Field(default_factory=list)
    params: list[ParamDef] = Field(default_factory=list)
    description: str = ""

    model_config = ConfigDict(arbitrary_types_allowed=True, populate_by_name=True, extra="allow")


# Material properties (density g/cm^3, Young's modulus MPa, Poisson ratio, yield MPa, default color)
MATERIAL_LIBRARY: dict[str, dict[str, Any]] = {
    "PLA": {"densityGCm3": 1.24, "E_MPa": 3500.0, "nu": 0.36, "yieldMPa": 50.0, "color": "#5B8DB8"},
    "PETG": {"densityGCm3": 1.27, "E_MPa": 2100.0, "nu": 0.38, "yieldMPa": 48.0, "color": "#4C9F70"},
    "ABS": {"densityGCm3": 1.04, "E_MPa": 2300.0, "nu": 0.35, "yieldMPa": 40.0, "color": "#D47A42"},
    "ASA": {"densityGCm3": 1.07, "E_MPa": 2100.0, "nu": 0.35, "yieldMPa": 42.0, "color": "#C96A55"},
    "NYLON": {"densityGCm3": 1.14, "E_MPa": 1700.0, "nu": 0.39, "yieldMPa": 55.0, "color": "#A3A8B0"},
    "TPU": {"densityGCm3": 1.21, "E_MPa": 45.0, "nu": 0.48, "yieldMPa": 25.0, "color": "#7B68A6"},
    "PC": {"densityGCm3": 1.20, "E_MPa": 2400.0, "nu": 0.37, "yieldMPa": 60.0, "color": "#8EA9B8"},
    "ALUMINUM": {"densityGCm3": 2.70, "E_MPa": 69000.0, "nu": 0.33, "yieldMPa": 276.0, "color": "#B8C2CC"},
    "AL6061": {"densityGCm3": 2.70, "E_MPa": 68900.0, "nu": 0.33, "yieldMPa": 276.0, "color": "#B8C2CC"},
    "STEEL": {"densityGCm3": 7.85, "E_MPa": 200000.0, "nu": 0.30, "yieldMPa": 250.0, "color": "#7A848E"},
    "STAINLESS": {"densityGCm3": 8.00, "E_MPa": 193000.0, "nu": 0.29, "yieldMPa": 215.0, "color": "#9AA4AE"},
    "BRASS": {"densityGCm3": 8.50, "E_MPa": 100000.0, "nu": 0.34, "yieldMPa": 125.0, "color": "#C9A654"},
    "PLYWOOD": {"densityGCm3": 0.60, "E_MPa": 8000.0, "nu": 0.30, "yieldMPa": 30.0, "color": "#C79E6B"},
    "OAK": {"densityGCm3": 0.72, "E_MPa": 11000.0, "nu": 0.35, "yieldMPa": 40.0, "color": "#A67C52"},
    "PINE": {"densityGCm3": 0.50, "E_MPa": 9000.0, "nu": 0.30, "yieldMPa": 32.0, "color": "#D4B483"},
    "CARDBOARD": {"densityGCm3": 0.28, "E_MPa": 1200.0, "nu": 0.30, "yieldMPa": 8.0, "color": "#B8956A"},
}


def get_material_props(name: str | None) -> dict[str, Any]:
    """Return approximate isotropic properties for a material name."""
    if not name:
        return MATERIAL_LIBRARY["PLA"]
    key = name.strip().upper().replace(" ", "").replace("-", "")
    if key in MATERIAL_LIBRARY:
        return MATERIAL_LIBRARY[key]
    for lib_key, props in MATERIAL_LIBRARY.items():
        if lib_key in key or key in lib_key:
            return props
    return MATERIAL_LIBRARY["PLA"]
