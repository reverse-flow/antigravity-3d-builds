"""MCP stdio server for Antigravity 3D Builds (model-facing + app-only + file viewer)."""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import logging
import mimetypes
import sys
import threading
from pathlib import Path
from typing import Any

import build123d as bd
import mcp.server.apps as mcp_apps
import mcp.types as types
import trimesh
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from .cad_adapter import (
    analyze_parts,
    build_sketch_extrude_code,
    execute_model_code,
    export_obj_text,
)
from .exporters import silence_occt_messenger
from .importer import import_cad_file, write_base64_blob_to_file
from .models import BuildPlan, PartSpec, StudioState, get_material_props
from .renderer import render_4view_sheet, render_section_view
from .storage import ProjectStore, slugify, utc_now_iso

logging.basicConfig(
    level=logging.INFO,
    format="[3d-builds] %(levelname)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("agy_3d_builds.server")
for _noisy in ("build123d", "ezdxf", "OCP"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

PLUGIN_VERSION = "0.1.0"
STUDIO_URI = "ui://3d-builds/studio.html"
CARD_URI = "ui://3d-builds/card.html"
APP_MIME_TYPE = "text/html;profile=mcp-app"
MAX_RESOURCE_BYTES = 10 * 1024 * 1024
MAX_MODEL_PAYLOAD_BYTES = 900_000

STUDIO_TOOL_META: dict[str, Any] = {
    "ui": {"resourceUri": STUDIO_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "3D Builds Studio", "tabKey": "resourceUri"}
        ]
    },
}

OPEN_STUDIO_META: dict[str, Any] = {
    "ui": {"resourceUri": STUDIO_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "3D Builds Studio", "tabKey": "resourceUri"},
            {"type": "global", "title": "3D Builds Studio"},
        ]
    },
}

CARD_TOOL_META: dict[str, Any] = {
    "ui": {"resourceUri": CARD_URI},
}

FILE_VIEWER_META: dict[str, Any] = {
    "ui": {"resourceUri": STUDIO_URI, "visibility": ["app"]},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {
                "type": "file",
                "title": "3D Builds Viewer",
                "extensions": [".step", ".stp", ".stl", ".3mf", ".obj"],
            }
        ]
    },
}

APP_ONLY_META: dict[str, Any] = {
    "ui": {"visibility": ["app"]},
}

_MIME_BY_FORMAT: dict[str, str] = {
    "step": "application/step",
    "stl": "model/stl",
    "3mf": "model/3mf",
    "glb": "model/gltf-binary",
    "obj": "text/plain; charset=utf-8",
    "standalone_html": "text/html; charset=utf-8",
    "pdf": "application/pdf",
    "dxf": "application/dxf",
}


def _to_plain(obj: Any) -> Any:
    """Convert Pydantic models or nested containers to JSON-safe plain Python objects."""
    if hasattr(obj, "model_dump"):
        return obj.model_dump(by_alias=True, exclude_none=False)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_plain(v) for v in obj]
    return obj


def _compact_parts_summary(parts_data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip heavy mesh vertex arrays for model-facing tool results."""
    out: list[dict[str, Any]] = []
    for p in parts_data:
        out.append(
            {
                "id": p.get("id"),
                "name": p.get("name"),
                "color": p.get("color"),
                "material": p.get("material"),
                "bbox": p.get("bbox"),
                "volumeMm3": p.get("volumeMm3"),
                "massG": p.get("massG"),
                "overhangPct": p.get("overhangPct"),
                "watertight": p.get("watertight"),
            }
        )
    return out


def _overall_bbox(parts_data: list[dict[str, Any]]) -> dict[str, list[float]]:
    if not parts_data:
        return {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0], "size": [0.0, 0.0, 0.0]}
    mins = [p["bbox"]["min"] for p in parts_data if p.get("bbox")]
    maxs = [p["bbox"]["max"] for p in parts_data if p.get("bbox")]
    if not mins:
        return {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0], "size": [0.0, 0.0, 0.0]}
    mn = [round(min(b[i] for b in mins), 3) for i in range(3)]
    mx = [round(max(b[i] for b in maxs), 3) for i in range(3)]
    sz = [round(mx[i] - mn[i], 3) for i in range(3)]
    return {"min": mn, "max": mx, "size": sz}


def _downscale_png_bytes(png: bytes, max_width: int) -> bytes:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(png)) as img:
            if img.width <= max_width:
                buf = io.BytesIO()
                img.save(buf, format="PNG", optimize=True)
                return buf.getvalue()
            new_h = max(1, int(round(img.height * (max_width / img.width))))
            resized = img.resize((max_width, new_h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            resized.save(buf, format="PNG", optimize=True)
            return buf.getvalue()
    except Exception:
        return png


def _model_result(
    summary_text: str,
    structured: dict[str, Any],
    images: list[bytes] | None = None,
) -> types.CallToolResult:
    plain = _to_plain(structured)
    text_bytes = len(summary_text.encode("utf-8"))
    struct_bytes = len(json.dumps(plain, ensure_ascii=False).encode("utf-8"))
    valid_imgs = [png for png in (images or []) if png]
    b64_imgs = [base64.b64encode(png).decode("ascii") for png in valid_imgs]
    img_bytes = sum(len(s) for s in b64_imgs)

    if text_bytes + struct_bytes + img_bytes > MAX_MODEL_PAYLOAD_BYTES:
        logger.warning(
            "Model payload exceeds budget (%d text + %d structured + %d images > %d); compacting",
            text_bytes,
            struct_bytes,
            img_bytes,
            MAX_MODEL_PAYLOAD_BYTES,
        )
        plain = {
            k: v
            for k, v in plain.items()
            if k not in ("mesh", "mujocoFrames", "positions", "normals", "indices", "parts")
        }
        plain["truncated"] = True
        struct_bytes = len(json.dumps(plain, ensure_ascii=False).encode("utf-8"))

        # If images still blow past the budget, progressively downscale, then drop secondary images.
        for target_w in (960, 640, 480):
            if text_bytes + struct_bytes + img_bytes <= MAX_MODEL_PAYLOAD_BYTES:
                break
            valid_imgs = [_downscale_png_bytes(png, target_w) for png in valid_imgs]
            b64_imgs = [base64.b64encode(png).decode("ascii") for png in valid_imgs]
            img_bytes = sum(len(s) for s in b64_imgs)
        while len(b64_imgs) > 1 and text_bytes + struct_bytes + img_bytes > MAX_MODEL_PAYLOAD_BYTES:
            removed = b64_imgs.pop()
            img_bytes -= len(removed)
        if b64_imgs and text_bytes + struct_bytes + img_bytes > MAX_MODEL_PAYLOAD_BYTES:
            b64_imgs = []
            plain["imagesOmitted"] = True

    content: list[types.ContentBlock] = [types.TextContent(type="text", text=summary_text)]
    for b64 in b64_imgs:
        content.append(
            types.ImageContent(
                type="image",
                data=b64,
                mime_type="image/png",
            )
        )
    return types.CallToolResult(content=content, structured_content=plain, is_error=False)


def _app_result(payload: dict[str, Any]) -> types.CallToolResult:
    plain = _to_plain(payload)
    # Keep text fallback concise while full payload lives in structuredContent for MCP Apps
    text = json.dumps({"ok": True, "keys": list(plain.keys())})
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=plain,
        is_error=False,
    )


def _error_result(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=f"Error: {message}")],
        structured_content={"error": message},
        is_error=True,
    )


class StudioRuntime:
    """Holds project storage, plugin paths, and thread-safe in-memory geometry caches."""

    def __init__(self, plugin_root: Path, data_dir: Path | None = None, workspace_dir: Path | None = None) -> None:
        self.plugin_root = plugin_root.resolve()
        self.dist_dir = self.plugin_root / "dist"
        self.store = ProjectStore(workspace_dir=workspace_dir, data_dir=data_dir)
        self._shapes: dict[str, dict[str, Any]] = {}
        self._trimeshes: dict[str, dict[str, trimesh.Trimesh]] = {}
        self._joints: dict[str, list[dict[str, Any]]] = {}
        self._cache_lock = threading.RLock()
        self._locks_guard = threading.Lock()
        self._project_locks: dict[str, threading.RLock] = {}

    def project_lock(self, project_id: str | None) -> threading.RLock:
        key = slugify(project_id) if project_id else "__global__"
        with self._locks_guard:
            lock = self._project_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._project_locks[key] = lock
            return lock

    def read_ui_resource(self, uri: str) -> str:
        if uri == STUDIO_URI:
            p = self.dist_dir / "studio.html"
        elif uri == CARD_URI:
            p = self.dist_dir / "card.html"
        else:
            raise FileNotFoundError(f"Unknown UI resource: {uri}")
        if not p.is_file():
            raise FileNotFoundError(
                f"UI bundle missing at {p}. Build with `cd ui && npm run build` or `scripts/setup.sh`."
            )
        size = p.stat().st_size
        if size > MAX_RESOURCE_BYTES:
            raise ValueError(f"UI bundle {p.name} exceeds 10 MiB limit ({size} bytes).")
        return p.read_text(encoding="utf-8")

    # ------------------------------------------------------------------
    # Geometry cache loading & persistence
    # ------------------------------------------------------------------

    def _persist_build(
        self,
        project_id: str,
        parts_data: list[dict[str, Any]],
        joints_dicts: list[dict[str, Any]],
        metrics: dict[str, Any],
        shapes_map: dict[str, Any],
        trimeshes: dict[str, trimesh.Trimesh],
    ) -> dict[str, Any]:
        sid = slugify(project_id)
        with self._cache_lock:
            self._shapes[sid] = shapes_map
            self._trimeshes[sid] = trimeshes
            self._joints[sid] = joints_dicts

        self.store.save_cache(project_id, "parts.json", parts_data)
        self.store.save_cache(project_id, "joints.json", joints_dicts)
        self.store.save_cache(project_id, "metrics.json", metrics)

        # Build lightweight Tier-1 physics scene (cannon-es convex hulls) automatically
        physics_scene: dict[str, Any] = {"bodies": [], "joints": joints_dicts, "mujocoFrames": [], "fps": 30.0}
        try:
            from . import physics_engine

            scene = physics_engine.build_physics_scene(parts_data, joints_dicts)
            physics_scene["bodies"] = scene.get("bodies", [])
            physics_scene["joints"] = scene.get("joints", joints_dicts)
        except Exception as exc:
            logger.warning("physics_engine.build_physics_scene skipped: %s", exc)
        self.store.save_cache(project_id, "physics.json", physics_scene)
        return physics_scene

    def _load_parts_data(self, project_id: str) -> list[dict[str, Any]]:
        data = self.store.load_cache(project_id, "parts.json", [])
        return data if isinstance(data, list) else []

    def _load_joints(self, project_id: str) -> list[dict[str, Any]]:
        sid = slugify(project_id)
        with self._cache_lock:
            if sid in self._joints:
                return list(self._joints[sid])
        data = self.store.load_cache(project_id, "joints.json", [])
        return data if isinstance(data, list) else []

    def _load_shapes(self, project_id: str) -> dict[str, Any]:
        sid = slugify(project_id)
        with self._cache_lock:
            if sid in self._shapes and self._shapes[sid]:
                return dict(self._shapes[sid])
        loaded: dict[str, Any] = {}
        parts = self._load_parts_data(project_id)
        for p in parts:
            sp = p.get("stepPath")
            if sp and Path(sp).is_file():
                try:
                    with silence_occt_messenger():
                        loaded[p["id"]] = bd.import_step(sp)
                except Exception as exc:
                    logger.warning("Failed loading cached STEP %s: %s", sp, exc)
        with self._cache_lock:
            self._shapes[sid] = loaded
        return dict(loaded)

    def _load_trimeshes(self, project_id: str) -> dict[str, trimesh.Trimesh]:
        sid = slugify(project_id)
        with self._cache_lock:
            if sid in self._trimeshes and self._trimeshes[sid]:
                return dict(self._trimeshes[sid])
        loaded: dict[str, trimesh.Trimesh] = {}
        parts = self._load_parts_data(project_id)
        for p in parts:
            pid = p["id"]
            lp = p.get("stlPath")
            if lp and Path(lp).is_file():
                try:
                    tm = trimesh.load(lp, force="mesh")
                    if isinstance(tm, trimesh.Trimesh):
                        loaded[pid] = tm
                        continue
                except Exception:
                    pass
            mesh = p.get("mesh") or {}
            pos = mesh.get("positions") or []
            idx = mesh.get("indices") or []
            if len(pos) >= 9 and len(idx) >= 3:
                import numpy as np

                loaded[pid] = trimesh.Trimesh(
                    vertices=np.array(pos, dtype=np.float64).reshape(-1, 3),
                    faces=np.array(idx, dtype=np.int64).reshape(-1, 3),
                    process=False,
                )
        with self._cache_lock:
            self._trimeshes[sid] = loaded
        return dict(loaded)

    def _rebuild_from_disk(self, project_id: str, summary: str, render_section: bool = False) -> dict[str, Any]:
        code = self.store.load_model_code(project_id)
        if not code.strip():
            raise ValueError(f"Project '{project_id}' has no model.py to rebuild.")
        params = self.store.load_params(project_id)
        sketches = self.store.load_sketches(project_id)
        meta = self.store.load_meta(project_id)

        self.store.clear_parts_cache(project_id)
        res = execute_model_code(
            code=code,
            params=params,
            sketches=sketches,
            project_name=meta.get("name") or project_id,
            parts_cache_dir=self.store.parts_cache_dir(project_id),
            project_dir=self.store.project_dir(project_id),
        )
        if res.params:
            self.store.save_params(project_id, res.params, mark_stale=True)
        joints_dicts = [_to_plain(j) for j in res.joints]
        self._persist_build(project_id, res.parts_data, joints_dicts, res.metrics, res.shapes_map, res.trimeshes)

        total_vol = sum(float(p.get("volumeMm3") or 0.0) for p in res.parts_data)
        version = self.store.create_version(project_id, summary=summary, volume_mm3=total_vol, metrics=res.metrics)

        preview_path = self.store.cache_dir(project_id) / "preview_4view.png"
        png_bytes = render_4view_sheet(res.parts_data, out_path=preview_path)
        section_bytes: bytes | None = None
        if render_section:
            sec_path = self.store.cache_dir(project_id) / "preview_section.png"
            section_bytes = render_section_view(res.parts_data, out_path=sec_path)

        return {
            "version": version,
            "parts": res.parts_data,
            "metrics": res.metrics,
            "params": self.store.load_params(project_id),
            "joints": joints_dicts,
            "totalVolumeMm3": round(total_vol, 3),
            "png": png_bytes,
            "sectionPng": section_bytes,
        }

    # ------------------------------------------------------------------
    # State assembly
    # ------------------------------------------------------------------

    def get_studio_state(self, project_id: str | None = None) -> dict[str, Any]:
        projects = self.store.list_projects()
        target_id = slugify(project_id) if project_id else (projects[0]["id"] if projects else None)

        active: dict[str, Any] | None = None
        if target_id and self.store.project_exists(target_id):
            meta = self.store.load_meta(target_id)
            parts = self._load_parts_data(target_id)
            metrics = self.store.load_cache(
                target_id,
                "metrics.json",
                {
                    "validSolids": True,
                    "interferenceCount": 0,
                    "interferences": [],
                    "minWallMm": None,
                    "overhangPct": 0.0,
                    "warnings": [],
                },
            )
            physics = self.store.load_cache(
                target_id,
                "physics.json",
                {"bodies": [], "joints": [], "mujocoFrames": [], "fps": 30.0},
            )
            active = {
                "id": meta.get("id", target_id),
                "name": meta.get("name", target_id),
                "description": meta.get("description", ""),
                "version": int(meta.get("version") or 0),
                "versions": self.store.list_versions(target_id),
                "params": self.store.load_params(target_id),
                "sketches": self.store.load_sketches(target_id),
                "pins": self.store.load_pins(target_id),
                "parts": parts,
                "metrics": metrics,
                "physics": physics,
                "fea": self.store.load_cache(target_id, "fea.json", None),
                "printBed": self.store.load_cache(target_id, "print_bed.json", None),
                "buildPlan": self.store.load_build_plan(target_id),
                "drawing": self.store.load_drawing(target_id),
            }

        printers: list[dict[str, Any]] = []
        try:
            from . import bed_packer

            printers = _to_plain(bed_packer.list_printers())
        except Exception:
            printers = []

        state = StudioState(projects=projects, activeProject=active).model_dump(by_alias=True)
        state["printers"] = printers
        return state

    def get_summary_card(self, project_id: str) -> dict[str, Any]:
        sid = slugify(project_id)
        if not self.store.project_exists(sid):
            raise FileNotFoundError(f"Project '{project_id}' not found.")
        meta = self.store.load_meta(sid)
        parts = self._load_parts_data(sid)
        metrics = self.store.load_cache(sid, "metrics.json", {})
        fea = self.store.load_cache(sid, "fea.json", None)
        return {
            "projectId": sid,
            "name": meta.get("name", sid),
            "version": int(meta.get("version") or 0),
            "partCount": len(parts),
            "bbox": _overall_bbox(parts),
            "volumeMm3": round(sum(float(p.get("volumeMm3") or 0.0) for p in parts), 2),
            "massG": round(sum(float(p.get("massG") or 0.0) for p in parts), 2),
            "validSolids": bool(metrics.get("validSolids", True)),
            "interferenceCount": int(metrics.get("interferenceCount", 0)),
            "overhangPct": float(metrics.get("overhangPct", 0.0)),
            "safetyFactor": float(fea["safetyFactor"]) if isinstance(fea, dict) and "safetyFactor" in fea else None,
            "warnings": list(metrics.get("warnings") or [])[:5],
        }

    # ------------------------------------------------------------------
    # Core operations shared by model-facing and app-only tools
    # ------------------------------------------------------------------

    def build_model(
        self,
        project_id: str,
        code: str,
        name: str | None = None,
        params: list[dict[str, Any]] | None = None,
        description: str = "",
        render_section: bool = False,
    ) -> dict[str, Any]:
        self.store.ensure_project(project_id, name=name or project_id, description=description)
        self.store.save_model_code(project_id, code)
        if params is not None:
            self.store.save_params(project_id, params, mark_stale=True)
        return self._rebuild_from_disk(
            project_id,
            summary=description or f"Build {name or project_id}",
            render_section=render_section,
        )

    def edit_params(self, project_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        if not self.store.project_exists(project_id):
            raise FileNotFoundError(f"Project '{project_id}' not found.")
        params = self.store.load_params(project_id)
        by_name = {p["name"]: p for p in params if "name" in p}
        changed: list[str] = []
        for k, v in updates.items():
            if k in by_name:
                old = by_name[k].get("value")
                by_name[k]["value"] = v
                changed.append(f"{k}: {old} -> {v}")
            else:
                params.append(
                    {
                        "name": k,
                        "label": k.replace("_", " ").title(),
                        "value": v,
                        "unit": "",
                        "part": "",
                    }
                )
                changed.append(f"{k} = {v}")
        self.store.save_params(project_id, params, mark_stale=True)
        summary = "Updated params: " + (", ".join(changed) if changed else "none")
        return self._rebuild_from_disk(project_id, summary=summary)

    def run_physics(
        self,
        project_id: str,
        duration_s: float = 2.0,
        impulse: dict[str, Any] | None = None,
        crank_rpm: float = 0.0,
        gravity: list[float] | None = None,
    ) -> dict[str, Any]:
        from . import physics_engine

        parts = self._load_parts_data(project_id)
        if not parts:
            raise ValueError(f"Project '{project_id}' has no built parts.")
        joints = self._load_joints(project_id)
        stl_paths = {p["id"]: Path(p["stlPath"]) for p in parts if p.get("stlPath") and Path(p["stlPath"]).is_file()}
        res = _to_plain(
            physics_engine.run_mujoco_simulation(
                parts_data=parts,
                joints=joints,
                stl_paths=stl_paths,
                duration_s=duration_s,
                impulse=impulse,
                crank_rpm=crank_rpm,
                gravity=gravity,
            )
        )
        # Keep existing tier-1 bodies if solver omitted them
        if "bodies" not in res or not res["bodies"]:
            prev = self.store.load_cache(project_id, "physics.json", {})
            res["bodies"] = prev.get("bodies", [])
        if "joints" not in res or not res["joints"]:
            res["joints"] = joints
        self.store.save_cache(project_id, "physics.json", res)
        return res

    def run_stress_test(
        self,
        project_id: str,
        part_id: str | None = None,
        material: str | None = None,
        infill_percent: float = 100.0,
        layer_direction: str = "xy",
        fixed_faces: list[dict[str, Any]] | None = None,
        loads: list[dict[str, Any]] | None = None,
        backend: str = "auto",
    ) -> dict[str, Any]:
        from . import fea_solver

        parts = self._load_parts_data(project_id)
        if not parts:
            raise ValueError(f"Project '{project_id}' has no built parts.")
        target = parts[0]
        if part_id:
            target_slug = slugify(part_id)
            matches = [
                p
                for p in parts
                if p["id"] == part_id or p["name"] == part_id or slugify(p["id"]) == target_slug
            ]
            if not matches:
                raise ValueError(f"Part '{part_id}' not found in project '{project_id}'.")
            target = matches[0]
        step_path = Path(target["stepPath"]) if target.get("stepPath") else None
        if not step_path or not step_path.is_file():
            # Rebuild STEP cache from shapes if missing
            shapes = self._load_shapes(project_id)
            shape = shapes.get(target["id"])
            if shape is None:
                raise FileNotFoundError(f"No STEP file cached for part '{target['id']}'.")
            step_path = self.store.parts_cache_dir(project_id) / f"{target['id']}.step"
            with silence_occt_messenger():
                bd.export_step(shape, str(step_path))
            target["stepPath"] = str(step_path)

        mat = material or target.get("material") or "PLA"
        res = _to_plain(
            fea_solver.run_stress_test(
                step_path=step_path,
                part_id=target["id"],
                material=mat,
                infill_percent=float(infill_percent),
                layer_direction=layer_direction,
                fixed_faces=fixed_faces or [{"selector": "min_x"}],
                loads=loads or [{"type": "force", "selector": "max_x", "vector_N": [0, 0, -20]}],
                backend=backend,
            )
        )
        self.store.save_cache(project_id, "fea.json", res)
        return res

    def prepare_print_bed(
        self,
        project_id: str,
        printer_id: str = "bambu_a1",
        auto_orient: bool = True,
        gap_mm: float = 6.0,
    ) -> dict[str, Any]:
        from . import bed_packer

        parts = self._load_parts_data(project_id)
        if not parts:
            raise ValueError(f"Project '{project_id}' has no built parts.")
        meshes = self._load_trimeshes(project_id)
        layout = _to_plain(
            bed_packer.pack_print_bed(
                parts_data=parts,
                meshes=meshes,
                printer_id=printer_id,
                auto_orient=auto_orient,
                gap_mm=float(gap_mm),
            )
        )
        self.store.save_cache(project_id, "print_bed.json", layout)
        return layout

    def export_files(
        self,
        project_id: str,
        formats: list[str],
        output_dir: str | None = None,
    ) -> dict[str, Any]:
        from . import exporters, standalone_html

        parts = [p for p in self._load_parts_data(project_id) if p.get("visible", True)]
        if not parts:
            raise ValueError(f"Project '{project_id}' has no active parts to export.")
        out_dir = Path(output_dir).expanduser().resolve() if output_dir else self.store.exports_dir(project_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        sid = slugify(project_id)
        shapes_map = self._load_shapes(project_id)
        meshes_map = self._load_trimeshes(project_id)
        bed_layout = self.store.load_cache(project_id, "print_bed.json", None)

        parts_meshes_list = [
            {
                "id": p["id"],
                "name": p["name"],
                "color": p.get("color", "#6E8FA8"),
                "material": p.get("material", "PLA"),
                "mesh": meshes_map[p["id"]],
            }
            for p in parts
            if p["id"] in meshes_map and not meshes_map[p["id"]].is_empty
        ]
        shapes_list = [(p["name"], shapes_map[p["id"]]) for p in parts if p["id"] in shapes_map]

        exported: list[dict[str, Any]] = []
        for fmt in formats:
            f = fmt.strip().lower()
            if f == "step":
                if not shapes_list:
                    raise ValueError("No B-Rep shapes available for STEP export (mesh-only import).")
                out_path = out_dir / f"{sid}.step"
                res_path = exporters.export_step(shapes_list, out_path)
            elif f == "stl":
                out_path = out_dir / f"{sid}.stl"
                res_path = exporters.export_stl([m["mesh"] for m in parts_meshes_list], out_path)
            elif f == "3mf":
                out_path = out_dir / f"{sid}.3mf"
                res_path = exporters.export_3mf(parts_meshes_list, bed_layout, out_path)
            elif f == "glb":
                out_path = out_dir / f"{sid}.glb"
                res_path = exporters.export_glb(parts_meshes_list, out_path)
            elif f == "obj":
                out_path = out_dir / f"{sid}.obj"
                out_path.write_text(export_obj_text(parts), encoding="utf-8")
                res_path = out_path
            elif f == "standalone_html":
                out_path = out_dir / f"{sid}_studio.html"
                state = self.get_studio_state(project_id)
                studio_html = self.dist_dir / "studio.html"
                res_path = standalone_html.build_standalone_html(studio_html, state, out_path)
            elif f in ("pdf", "dxf"):
                drawing = self.generate_drawing(project_id, formats=[f])
                key = "pdfPath" if f == "pdf" else "dxfPath"
                p_str = drawing.get(key)
                if not p_str:
                    raise RuntimeError(f"Drawing export did not produce {f}.")
                res_path = Path(p_str)
            else:
                raise ValueError(f"Unsupported export format: {fmt!r}")

            rp = Path(res_path)
            exported.append({"format": f, "path": str(rp), "bytes": rp.stat().st_size if rp.is_file() else 0})

        return {"projectId": sid, "files": exported}

    def generate_drawing(
        self,
        project_id: str,
        part_id: str | None = None,
        sheet_size: str = "A3",
        formats: list[str] | None = None,
        title: str = "",
        material: str = "",
    ) -> dict[str, Any]:
        from . import exporters

        parts = self._load_parts_data(project_id)
        if not parts:
            raise ValueError(f"Project '{project_id}' has no built parts.")
        target = parts[0]
        if part_id:
            target_slug = slugify(part_id)
            matches = [
                p
                for p in parts
                if p["id"] == part_id or p["name"] == part_id or slugify(p["id"]) == target_slug
            ]
            if not matches:
                raise ValueError(f"Part '{part_id}' not found.")
            target = matches[0]
        shapes = self._load_shapes(project_id)
        shape = shapes.get(target["id"])
        if shape is None:
            raise ValueError(f"No B-Rep solid available for drawing of '{target['name']}'.")
        out_dir = self.store.exports_dir(project_id) / "drawings"
        out_dir.mkdir(parents=True, exist_ok=True)
        res = _to_plain(
            exporters.generate_drawing(
                shape=shape,
                part_name=target["name"],
                out_dir=out_dir,
                sheet_size=sheet_size,
                formats=formats or ["pdf", "dxf"],
                title=title or target["name"],
                material=material or target.get("material", "PLA"),
            )
        )
        drawing_info = {
            "partId": target["id"],
            "sheetSize": sheet_size,
            "title": title or target["name"],
            "material": material or target.get("material", "PLA"),
            "scale": res.get("scale"),
            "pdfPath": str(res.get("pdf") or res.get("pdfPath") or "") or None,
            "dxfPath": str(res.get("dxf") or res.get("dxfPath") or "") or None,
            "dimensionsMm": res.get("dimensionsMm") or res.get("dimensions"),
        }
        self.store.save_drawing(project_id, drawing_info)
        return drawing_info

    def generate_build_plan(
        self,
        project_id: str,
        mode: str,
        bom: list[dict[str, Any]] | None = None,
        cut_list: list[dict[str, Any]] | None = None,
        steps: list[dict[str, Any]] | None = None,
        generate_templates: bool = False,
        paper_size: str = "A4",
    ) -> dict[str, Any]:
        parts = self._load_parts_data(project_id)
        if not parts:
            raise ValueError(f"Project '{project_id}' has no built parts.")

        auto_bom = bom if bom is not None else [
            {
                "item": p["name"],
                "qty": 1,
                "material": p.get("material", "PLA"),
                "massG": p.get("massG", 0.0),
                "sizeMm": p["bbox"]["size"],
            }
            for p in parts
        ]
        auto_cut_list = cut_list if cut_list is not None else [
            {
                "part": p["name"],
                "material": p.get("material", "PLA"),
                "widthMm": p["bbox"]["size"][0],
                "depthMm": p["bbox"]["size"][1],
                "thicknessMm": p["bbox"]["size"][2],
                "qty": 1,
            }
            for p in parts
        ]
        auto_steps = steps if steps is not None else [
            {
                "step": i + 1,
                "title": f"Prepare {p['name']}",
                "description": f"Fabricate and inspect {p['name']} ({p['bbox']['size'][0]:.1f}×{p['bbox']['size'][1]:.1f}×{p['bbox']['size'][2]:.1f} mm).",
                "highlightPartIds": [p["id"]],
            }
            for i, p in enumerate(parts)
        ]

        templates: list[dict[str, Any]] = []
        if generate_templates:
            from . import exporters

            shapes = self._load_shapes(project_id)
            shapes_list = [(p["name"], shapes[p["id"]]) for p in parts if p["id"] in shapes]
            if shapes_list:
                tdir = self.store.exports_dir(project_id) / "templates"
                tdir.mkdir(parents=True, exist_ok=True)
                raw_templates = exporters.generate_diy_templates(shapes_list, tdir, paper_size=paper_size)
                templates = _to_plain(raw_templates)

        plan = BuildPlan(
            mode=mode,  # type: ignore[arg-type]
            stale=False,
            bom=auto_bom,
            cutList=auto_cut_list,
            steps=auto_steps,
            templates=templates,
        ).model_dump(by_alias=True)
        self.store.save_build_plan(project_id, plan)
        return plan

    def import_file_into_project(
        self,
        file_path: Path | str,
        project_id: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        src = Path(file_path).expanduser().resolve()
        model_name = name or src.stem
        pid = slugify(project_id or model_name)
        self.store.ensure_project(pid, name=model_name, description=f"Imported from {src.name}")

        # Copy source into project's imports/ for reproducibility
        import shutil

        dest_src = self.store.imports_dir(pid) / src.name
        if src != dest_src:
            shutil.copy2(src, dest_src)

        imported = import_cad_file(dest_src, name=model_name)
        self.store.clear_parts_cache(pid)

        if imported["partSpecs"]:
            parts_data, trimeshes, shapes_map, metrics = analyze_parts(
                imported["partSpecs"],
                parts_cache_dir=self.store.parts_cache_dir(pid),
            )
            # Save portable wrapper model.py so rebuilds/version restores work across moved workspaces
            wrapper = (
                "from pathlib import Path\n"
                "from agy_3d_builds.importer import import_cad_file\n"
                "from agy_3d_builds.models import BuildOutput\n\n"
                "_base = Path(PROJECT_DIR) if 'PROJECT_DIR' in globals() and PROJECT_DIR else Path(__file__).resolve().parent\n"
                f"_imp = import_cad_file(_base / 'imports' / {dest_src.name!r}, name={model_name!r})\n"
                "result = BuildOutput(parts=_imp['partSpecs'], description='Imported CAD file')\n"
            )
            self.store.save_model_code(pid, wrapper)
        else:
            parts_data = imported["partsData"]
            trimeshes = imported["trimeshes"]
            shapes_map = {}
            for p in parts_data:
                tm = trimeshes.get(p["id"])
                if tm is not None and not tm.is_empty:
                    lp = self.store.parts_cache_dir(pid) / f"{p['id']}.stl"
                    tm.export(str(lp), file_type="stl")
                    p["stlPath"] = str(lp)
            metrics = {
                "validSolids": True,
                "interferenceCount": 0,
                "interferences": [],
                "minWallMm": None,
                "overhangPct": round(max((float(p.get("overhangPct") or 0.0) for p in parts_data), default=0.0), 2),
                "warnings": ["Mesh-only import: B-Rep STEP/FEA/drawing require a solid STEP/DXF/SVG file."],
            }

        self._persist_build(pid, parts_data, [], metrics, shapes_map, trimeshes)
        total_vol = sum(float(p.get("volumeMm3") or 0.0) for p in parts_data)
        version = self.store.create_version(pid, summary=f"Imported {src.name}", volume_mm3=total_vol, metrics=metrics)
        preview_path = self.store.cache_dir(pid) / "preview_4view.png"
        png = render_4view_sheet(parts_data, out_path=preview_path)
        return {
            "projectId": pid,
            "name": model_name,
            "version": version,
            "parts": parts_data,
            "metrics": metrics,
            "totalVolumeMm3": round(total_vol, 3),
            "png": png,
        }


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------


def _build_tool_list() -> list[types.Tool]:
    return [
        # --- Model-facing Studio tools ---
        types.Tool(
            name="cad_open_studio",
            description="Open the interactive 3D Builds Studio pane (works cold with {} or loads an existing project).",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "Optional project slug/id to open."},
                },
                "required": [],
            },
            meta=OPEN_STUDIO_META,
        ),
        types.Tool(
            name="cad_build_model",
            description=(
                "Build or update a parametric 3D model from build123d / @cad.model Python code. "
                "Injects PARAMS, load_sketch(name), PartSpec, JointSpec, BuildOutput. "
                "Runs validity, volume, mass, interference, min-wall, and overhang checks, creates a version snapshot, "
                "and returns a 4-view rendered PNG for visual self-inspection."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "name": {"type": "string"},
                    "code": {"type": "string", "description": "Parametric build123d Python script."},
                    "params": {"type": "array", "items": {"type": "object"}},
                    "description": {"type": "string"},
                    "render_section": {"type": "boolean", "default": False},
                },
                "required": ["project_id", "code"],
            },
            meta=STUDIO_TOOL_META,
        ),
        types.Tool(
            name="cad_edit_params",
            description="Update one or more parametric values on a project, rebuild geometry, save a new version, and return a 4-view PNG.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "updates": {
                        "type": "object",
                        "additionalProperties": {"type": ["number", "string", "boolean"]},
                    },
                },
                "required": ["project_id", "updates"],
            },
            meta=STUDIO_TOOL_META,
        ),
        types.Tool(
            name="cad_run_physics",
            description="Run MuJoCo rigid-body physics simulation (gravity drop, impulse, or crank RPM) and cache keyframes for Studio replay.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "duration_s": {"type": "number", "default": 2.0},
                    "impulse": {"type": "object"},
                    "crank_rpm": {"type": "number", "default": 0.0},
                    "gravity": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
                },
                "required": ["project_id"],
            },
            meta=STUDIO_TOOL_META,
        ),
        types.Tool(
            name="cad_run_stress_test",
            description="Run indicative linear-static FEA stress testing (Von Mises stress, deflection, safety factor, FDM infill/layer knockdown, hand-calc check).",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "part_id": {"type": "string"},
                    "material": {"type": "string"},
                    "infill_percent": {"type": "number", "default": 100.0},
                    "layer_direction": {"type": "string", "default": "xy"},
                    "fixed_faces": {"type": "array", "items": {"type": "object"}},
                    "loads": {"type": "array", "items": {"type": "object"}},
                    "backend": {"type": "string", "default": "auto"},
                },
                "required": ["project_id"],
            },
            meta=STUDIO_TOOL_META,
        ),
        types.Tool(
            name="cad_prepare_print_bed",
            description="Auto-orient and nest active parts onto a 3D printer build plate (28+ presets) with overhang, filament mass, and time estimates.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "printer_id": {"type": "string", "default": "bambu_a1"},
                    "auto_orient": {"type": "boolean", "default": True},
                    "gap_mm": {"type": "number", "default": 6.0},
                },
                "required": ["project_id"],
            },
            meta=STUDIO_TOOL_META,
        ),
        types.Tool(
            name="cad_export_files",
            description="Export active parts to STEP, STL, 3MF, GLB, OBJ, or self-contained standalone_html.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "formats": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": ["step", "stl", "3mf", "glb", "obj", "standalone_html"],
                        },
                    },
                    "output_dir": {"type": "string"},
                },
                "required": ["project_id", "formats"],
            },
            meta=STUDIO_TOOL_META,
        ),
        types.Tool(
            name="cad_generate_drawing",
            description="Generate projected orthographic 2D engineering drawings (Vector PDF and 1:1 layered DXF) from a B-Rep part.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "part_id": {"type": "string"},
                    "sheet_size": {"type": "string", "default": "A3"},
                    "formats": {"type": "array", "items": {"type": "string", "enum": ["pdf", "dxf"]}},
                    "title": {"type": "string"},
                    "material": {"type": "string"},
                },
                "required": ["project_id"],
            },
            meta=STUDIO_TOOL_META,
        ),
        types.Tool(
            name="cad_generate_build_plan",
            description="Generate or update a fabrication build plan (3d_print, wood, cardboard, sheet) with BOM, cut list, assembly steps, and optional 1:1 SVG/PDF templates.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "mode": {"type": "string", "enum": ["3d_print", "wood", "cardboard", "sheet"]},
                    "bom": {"type": "array", "items": {"type": "object"}},
                    "cut_list": {"type": "array", "items": {"type": "object"}},
                    "steps": {"type": "array", "items": {"type": "object"}},
                    "generate_templates": {"type": "boolean", "default": False},
                    "paper_size": {"type": "string", "default": "A4"},
                },
                "required": ["project_id", "mode"],
            },
            meta=STUDIO_TOOL_META,
        ),
        types.Tool(
            name="cad_import_file",
            description="Import a CAD or mesh file (.step, .stp, .stl, .3mf, .obj, .dxf, .svg) into a project and return geometry metrics + 4-view PNG.",
            input_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "project_id": {"type": "string"},
                    "name": {"type": "string"},
                },
                "required": ["file_path"],
            },
            meta=STUDIO_TOOL_META,
        ),
        types.Tool(
            name="cad_manage_versions",
            description="List, diff, or restore immutable project versions (v1..vN).",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "action": {"type": "string", "enum": ["list", "diff", "restore"]},
                    "version": {"type": "integer"},
                    "compare_with": {"type": "integer"},
                },
                "required": ["project_id", "action"],
            },
            meta=STUDIO_TOOL_META,
        ),
        # --- Inline-only summary card ---
        types.Tool(
            name="cad_show_summary_card",
            description="Show a compact inline summary card for a 3D Builds project (part count, bbox, volume, interference, FEA safety factor).",
            input_schema={
                "type": "object",
                "properties": {"project_id": {"type": "string"}},
                "required": ["project_id"],
            },
            meta=CARD_TOOL_META,
        ),
        # --- Host-invoked Custom File Viewer ---
        types.Tool(
            name="cad_view_file",
            description="Open a .step/.stp/.stl/.3mf/.obj file inside the 3D Builds Custom File Viewer.",
            input_schema={
                "type": "object",
                "properties": {"file": {"type": "object"}},
                "required": [],
            },
            meta=FILE_VIEWER_META,
        ),
        # --- App-only helper tools ---
        types.Tool(
            name="app_get_studio_state",
            description="Fetch full StudioState including meshes, physics frames, FEA results, print bed layout, and printer list.",
            input_schema={
                "type": "object",
                "properties": {"project_id": {"type": "string"}},
                "required": [],
            },
            meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_update_params",
            description="Persist slider parameter updates from the Studio UI and rebuild geometry.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "updates": {"type": "object"},
                },
                "required": ["project_id", "updates"],
            },
            meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_save_sketch",
            description="Save a 2D CAD sketch and optionally extrude it into the active project model.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "sketch": {"type": "object"},
                    "extrude_mm": {"type": "number"},
                },
                "required": ["project_id", "sketch"],
            },
            meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_save_pin",
            description="Persist a Pin-to-Edit annotation from the 3D viewport.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "pin": {"type": "object"},
                },
                "required": ["project_id", "pin"],
            },
            meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_restore_version",
            description="Restore an immutable snapshot version and rebuild Studio state.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "version": {"type": "integer"},
                },
                "required": ["project_id", "version"],
            },
            meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_run_mujoco_replay",
            description="Run MuJoCo replay physics directly from the Try tab and return full keyframes.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "duration_s": {"type": "number"},
                    "impulse": {"type": "object"},
                    "crank_rpm": {"type": "number"},
                },
                "required": ["project_id"],
            },
            meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_run_stress_preset",
            description="Run an FEA stress preset directly from the Try tab and return full Von Mises mesh.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "part_id": {"type": "string"},
                    "material": {"type": "string"},
                    "infill_percent": {"type": "number"},
                    "layer_direction": {"type": "string", "default": "xy"},
                    "load_n": {"type": "number"},
                    "load_axis": {"type": "array", "items": {"type": "number"}},
                    "fixed_selector": {"type": "string"},
                    "load_selector": {"type": "string"},
                },
                "required": ["project_id"],
            },
            meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_pack_bed",
            description="Re-pack the print bed for the chosen printer preset.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "printer_id": {"type": "string"},
                    "auto_orient": {"type": "boolean"},
                    "gap_mm": {"type": "number"},
                },
                "required": ["project_id", "printer_id"],
            },
            meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_convert_file_blob",
            description="Convert a base64 CAD/mesh blob (from Custom File Viewer or drag-drop) into renderable mesh data.",
            input_schema={
                "type": "object",
                "properties": {
                    "filename": {"type": "string"},
                    "base64_data": {"type": "string"},
                    "import_as_project": {"type": "boolean"},
                },
                "required": ["filename", "base64_data"],
            },
            meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_export_artifact",
            description="Export a project artifact and return base64 bytes for instant browser download.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "format": {"type": "string"},
                },
                "required": ["project_id", "format"],
            },
            meta=APP_ONLY_META,
        ),
        types.Tool(
            name="app_mark_plan_updated",
            description="Mark the project's build plan fresh and optionally replace step instructions.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "steps": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["project_id"],
            },
            meta=APP_ONLY_META,
        ),
    ]


# ---------------------------------------------------------------------------
# Server factory
# ---------------------------------------------------------------------------


def create_server(plugin_root: Path, data_dir: Path | None = None, workspace_dir: Path | None = None) -> Server:
    runtime = StudioRuntime(plugin_root=plugin_root, data_dir=data_dir, workspace_dir=workspace_dir)
    tools = _build_tool_list()

    async def on_list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    async def on_list_resources(_ctx: Any, _params: Any) -> types.ListResourcesResult:
        return types.ListResourcesResult(
            resources=[
                types.Resource(
                    name="3D Builds Studio",
                    uri=STUDIO_URI,
                    description="Interactive Three.js CAD Studio, physics sandbox, FEA heatmap, and print-bed slicer UI.",
                    mime_type=APP_MIME_TYPE,
                ),
                types.Resource(
                    name="3D Builds Summary Card",
                    uri=CARD_URI,
                    description="Compact inline summary card for a 3D Builds project.",
                    mime_type=APP_MIME_TYPE,
                ),
            ]
        )

    async def on_read_resource(_ctx: Any, params: types.ReadResourceRequestParams) -> types.ReadResourceResult:
        uri = str(params.uri)
        html = runtime.read_ui_resource(uri)
        return types.ReadResourceResult(
            contents=[
                types.TextResourceContents(
                    uri=uri,
                    mime_type=APP_MIME_TYPE,
                    text=html,
                )
            ]
        )

    async def on_call_tool(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        name = params.name
        args = dict(params.arguments or {})
        try:
            return await asyncio.to_thread(_dispatch_tool, runtime, name, args)
        except Exception as exc:
            logger.exception("Tool %s failed", name)
            return _error_result(str(exc))

    return Server(
        "3d-builds",
        version=PLUGIN_VERSION,
        instructions=(
            "Parametric 3D CAD, physics, stress testing, print bed nesting, engineering drawings, and DIY build plans. "
            "Always visually inspect the 4-view PNG returned by cad_build_model / cad_edit_params and include safety disclaimers on stress tests."
        ),
        on_list_tools=on_list_tools,
        on_list_resources=on_list_resources,
        on_read_resource=on_read_resource,
        on_call_tool=on_call_tool,
    )


def _dispatch_tool(rt: StudioRuntime, name: str, args: dict[str, Any]) -> types.CallToolResult:
    pid = args.get("project_id")
    if isinstance(pid, str) and pid.strip():
        with rt.project_lock(pid):
            return _dispatch_tool_unlocked(rt, name, args)
    return _dispatch_tool_unlocked(rt, name, args)


def _dispatch_tool_unlocked(rt: StudioRuntime, name: str, args: dict[str, Any]) -> types.CallToolResult:
    # ---------------- Model-facing tools ----------------
    if name == "cad_open_studio":
        pid = args.get("project_id")
        projects = rt.store.list_projects()
        active_id = slugify(pid) if pid else (projects[0]["id"] if projects else None)
        payload = {
            "opened": True,
            "projectId": active_id,
            "projectCount": len(projects),
            "projects": projects[:20],
        }
        if active_id and rt.store.project_exists(active_id):
            msg = f"Opened 3D Builds Studio on project '{active_id}' ({len(projects)} total)."
        elif projects:
            msg = f"Opened 3D Builds Studio ({len(projects)} saved projects)."
        else:
            msg = "Opened 3D Builds Studio (empty workspace — ready to build your first model)."
        return _model_result(msg, payload)

    if name == "cad_build_model":
        res = rt.build_model(
            project_id=args["project_id"],
            code=args["code"],
            name=args.get("name"),
            params=args.get("params"),
            description=args.get("description") or "",
            render_section=bool(args.get("render_section", False)),
        )
        imgs = [res["png"]]
        if res.get("sectionPng"):
            imgs.append(res["sectionPng"])
        payload = {
            "projectId": slugify(args["project_id"]),
            "version": res["version"],
            "partCount": len(res["parts"]),
            "parts": _compact_parts_summary(res["parts"]),
            "bbox": _overall_bbox(res["parts"]),
            "totalVolumeMm3": res["totalVolumeMm3"],
            "metrics": res["metrics"],
            "params": res["params"],
            "joints": res["joints"],
        }
        m = res["metrics"]
        text = (
            f"Built '{slugify(args['project_id'])}' v{res['version']}: "
            f"{len(res['parts'])} part(s), volume {res['totalVolumeMm3']:.1f} mm³, "
            f"valid={m['validSolids']}, interferences={m['interferenceCount']}, "
            f"minWall={m['minWallMm']} mm, overhang={m['overhangPct']}%."
        )
        if m["warnings"]:
            text += " Warnings: " + "; ".join(m["warnings"][:3])
        return _model_result(text, payload, images=imgs)

    if name == "cad_edit_params":
        res = rt.edit_params(args["project_id"], args["updates"])
        payload = {
            "projectId": slugify(args["project_id"]),
            "version": res["version"],
            "partCount": len(res["parts"]),
            "parts": _compact_parts_summary(res["parts"]),
            "bbox": _overall_bbox(res["parts"]),
            "totalVolumeMm3": res["totalVolumeMm3"],
            "metrics": res["metrics"],
            "params": res["params"],
        }
        text = (
            f"Updated params on '{slugify(args['project_id'])}' -> v{res['version']}: "
            f"volume {res['totalVolumeMm3']:.1f} mm³, interferences={res['metrics']['interferenceCount']}."
        )
        return _model_result(text, payload, images=[res["png"]])

    if name == "cad_run_physics":
        res = rt.run_physics(
            project_id=args["project_id"],
            duration_s=float(args.get("duration_s", 2.0)),
            impulse=args.get("impulse"),
            crank_rpm=float(args.get("crank_rpm", 0.0)),
            gravity=args.get("gravity"),
        )
        frames = res.get("mujocoFrames") or []
        payload = {
            "projectId": slugify(args["project_id"]),
            "fps": res.get("fps", 30),
            "durationS": res.get("durationS", args.get("duration_s", 2.0)),
            "frameCount": len(frames),
            "bodyCount": len(res.get("bodies") or []),
            "jointCount": len(res.get("joints") or []),
            "warnings": res.get("warnings") or [],
        }
        text = (
            f"MuJoCo simulation complete for '{slugify(args['project_id'])}': "
            f"{len(frames)} frames ({payload['durationS']}s @ {payload['fps']} fps)."
        )
        return _model_result(text, payload)

    if name == "cad_run_stress_test":
        res = rt.run_stress_test(
            project_id=args["project_id"],
            part_id=args.get("part_id"),
            material=args.get("material"),
            infill_percent=float(args.get("infill_percent", 100.0)),
            layer_direction=str(args.get("layer_direction", "xy")),
            fixed_faces=args.get("fixed_faces"),
            loads=args.get("loads"),
            backend=str(args.get("backend", "auto")),
        )
        # Strip heavy FEA mesh arrays from model-facing structuredContent
        compact = {k: v for k, v in res.items() if k != "mesh"}
        compact["projectId"] = slugify(args["project_id"])
        text = (
            f"FEA ({res.get('backend')}) on '{res.get('partId')}' ({res.get('material')}, "
            f"{res.get('infillPercent')}% infill, {res.get('layerDirection')}): "
            f"peak Von Mises = {res.get('peakVonMisesMPa')} MPa, "
            f"effective yield = {res.get('effectiveYieldMPa')} MPa, "
            f"SF = {res.get('safetyFactor')}, max deflection = {res.get('maxDeflectionMm')} mm. "
            f"{res.get('disclaimer', '')}"
        )
        return _model_result(text, compact)

    if name == "cad_prepare_print_bed":
        layout = rt.prepare_print_bed(
            project_id=args["project_id"],
            printer_id=str(args.get("printer_id", "bambu_a1")),
            auto_orient=bool(args.get("auto_orient", True)),
            gap_mm=float(args.get("gap_mm", 6.0)),
        )
        text = (
            f"Print bed ({layout.get('printerName')}): fits={layout.get('fits')}, "
            f"{len(layout.get('placements') or [])} part(s), "
            f"~{layout.get('estimatedFilamentG')} g, ~{layout.get('estimatedMinutes')} min."
        )
        return _model_result(text, {"projectId": slugify(args["project_id"]), **layout})

    if name == "cad_export_files":
        res = rt.export_files(
            project_id=args["project_id"],
            formats=list(args["formats"]),
            output_dir=args.get("output_dir"),
        )
        lines = [f"{f['format']}: {f['path']} ({f['bytes']} bytes)" for f in res["files"]]
        return _model_result("Exported " + "; ".join(lines), res)

    if name == "cad_generate_drawing":
        res = rt.generate_drawing(
            project_id=args["project_id"],
            part_id=args.get("part_id"),
            sheet_size=str(args.get("sheet_size", "A3")),
            formats=args.get("formats"),
            title=str(args.get("title", "")),
            material=str(args.get("material", "")),
        )
        text = (
            f"Generated {res['sheetSize']} drawing for '{res['partId']}': "
            f"pdf={res.get('pdfPath')}, dxf={res.get('dxfPath')}."
        )
        return _model_result(text, {"projectId": slugify(args["project_id"]), **res})

    if name == "cad_generate_build_plan":
        plan = rt.generate_build_plan(
            project_id=args["project_id"],
            mode=str(args["mode"]),
            bom=args.get("bom"),
            cut_list=args.get("cut_list"),
            steps=args.get("steps"),
            generate_templates=bool(args.get("generate_templates", False)),
            paper_size=str(args.get("paper_size", "A4")),
        )
        text = (
            f"Generated {plan['mode']} build plan: {len(plan['bom'])} BOM item(s), "
            f"{len(plan['steps'])} step(s), {len(plan['templates'])} template(s)."
        )
        return _model_result(text, {"projectId": slugify(args["project_id"]), **plan})

    if name == "cad_import_file":
        res = rt.import_file_into_project(
            file_path=args["file_path"],
            project_id=args.get("project_id"),
            name=args.get("name"),
        )
        payload = {
            "projectId": res["projectId"],
            "name": res["name"],
            "version": res["version"],
            "partCount": len(res["parts"]),
            "parts": _compact_parts_summary(res["parts"]),
            "bbox": _overall_bbox(res["parts"]),
            "totalVolumeMm3": res["totalVolumeMm3"],
            "metrics": res["metrics"],
        }
        text = f"Imported '{res['name']}' into project '{res['projectId']}' ({len(res['parts'])} part(s))."
        return _model_result(text, payload, images=[res["png"]])

    if name == "cad_manage_versions":
        pid = args["project_id"]
        action = str(args["action"]).lower()
        if action == "list":
            versions = rt.store.list_versions(pid)
            return _model_result(
                f"{len(versions)} version(s) for '{slugify(pid)}'.",
                {"projectId": slugify(pid), "versions": versions},
            )
        if action == "diff":
            v1 = int(args["version"])
            v2 = int(args["compare_with"])
            diff = rt.store.diff_versions(pid, v1, v2)
            return _model_result(
                f"Diff v{v1} -> v{v2}: ΔV = {diff['volumeDeltaMm3']} mm³, {len(diff['paramDiffs'])} param change(s).",
                diff,
            )
        if action == "restore":
            v = int(args["version"])
            restored = rt.store.restore_version(pid, v)
            rebuilt = rt._rebuild_from_disk(pid, summary=f"Restored v{v}") if restored.get("code") else None
            # Keep restored version id accurately reported
            payload: dict[str, Any] = {
                "projectId": slugify(pid),
                "restoredVersion": v,
                "params": restored["params"],
            }
            imgs = []
            if rebuilt:
                payload["rebuiltVolumeMm3"] = rebuilt["totalVolumeMm3"]
                payload["metrics"] = rebuilt["metrics"]
                imgs.append(rebuilt["png"])
            return _model_result(f"Restored '{slugify(pid)}' to v{v}.", payload, images=imgs)
        raise ValueError(f"Unknown version action: {action!r}")

    # ---------------- Inline summary card ----------------
    if name == "cad_show_summary_card":
        card = rt.get_summary_card(args["project_id"])
        text = (
            f"{card['name']} (v{card['version']}): {card['partCount']} part(s), "
            f"{card['volumeMm3']} mm³, interferences={card['interferenceCount']}."
        )
        return _model_result(text, card)

    # ---------------- Custom File Viewer ----------------
    if name == "cad_view_file":
        f = args.get("file") or {}
        return _app_result({"mode": "file_viewer", "file": f})

    # ---------------- App-only helper tools ----------------
    if name == "app_get_studio_state":
        return _app_result(rt.get_studio_state(args.get("project_id")))

    if name == "app_update_params":
        pid = args["project_id"]
        rt.edit_params(pid, args["updates"])
        return _app_result(rt.get_studio_state(pid))

    if name == "app_save_sketch":
        pid = args["project_id"]
        rt.store.ensure_project(pid)
        sketch = dict(args["sketch"])
        sketches = rt.store.load_sketches(pid)
        sname = str(sketch.get("name") or f"sketch_{len(sketches) + 1}")
        sketch["name"] = sname
        replaced = False
        for i, existing in enumerate(sketches):
            if existing.get("name") == sname:
                sketches[i] = sketch
                replaced = True
                break
        if not replaced:
            sketches.append(sketch)
        rt.store.save_sketches(pid, sketches, mark_stale=True)

        extrude_mm = args.get("extrude_mm")
        if extrude_mm is not None and float(extrude_mm) > 0:
            code = build_sketch_extrude_code(sketch, extrude_mm=float(extrude_mm))
            existing_params = rt.store.load_params(pid)
            extrude_def = {
                "name": "extrude_mm",
                "label": "Extrude Depth",
                "value": float(extrude_mm),
                "min": 1,
                "max": 200,
                "step": 1,
                "unit": "mm",
                "part": sname,
            }
            merged_params = []
            found = False
            for p in existing_params:
                if p.get("name") == "extrude_mm":
                    merged_params.append({**p, **extrude_def})
                    found = True
                else:
                    merged_params.append(p)
            if not found:
                merged_params.append(extrude_def)
            rt.build_model(pid, code=code, params=merged_params, description=f"Extruded sketch {sname}")
        return _app_result(rt.get_studio_state(pid))

    if name == "app_save_pin":
        pid = args["project_id"]
        rt.store.ensure_project(pid)
        pin = dict(args["pin"])
        pins = rt.store.load_pins(pid)
        pin.setdefault("id", f"pin_{len(pins) + 1}")
        pin.setdefault("createdAt", utc_now_iso())
        pins.append(pin)
        rt.store.save_pins(pid, pins)
        return _app_result({"pin": pin, "pins": pins})

    if name == "app_restore_version":
        pid = args["project_id"]
        v = int(args["version"])
        restored = rt.store.restore_version(pid, v)
        if restored.get("code"):
            rt._rebuild_from_disk(pid, summary=f"Restored v{v}")
        return _app_result(rt.get_studio_state(pid))

    if name == "app_run_mujoco_replay":
        res = rt.run_physics(
            project_id=args["project_id"],
            duration_s=float(args.get("duration_s", 2.0)),
            impulse=args.get("impulse"),
            crank_rpm=float(args.get("crank_rpm", 0.0)),
        )
        return _app_result(res)

    if name == "app_run_stress_preset":
        load_n = float(args.get("load_n", 50.0))
        axis = args.get("load_axis") or [0.0, 0.0, -1.0]
        mag = max((sum(float(a) ** 2 for a in axis)) ** 0.5, 1e-9)
        vec = [float(a) / mag * load_n for a in axis]
        fixed_sel = str(args.get("fixed_selector") or "min_x")
        load_sel = str(args.get("load_selector") or "max_x")
        layer_dir = str(args.get("layer_direction") or "xy")
        res = rt.run_stress_test(
            project_id=args["project_id"],
            part_id=args.get("part_id"),
            material=args.get("material"),
            infill_percent=float(args.get("infill_percent", 100.0)),
            layer_direction=layer_dir,
            fixed_faces=[{"selector": fixed_sel}],
            loads=[{"type": "force", "selector": load_sel, "vector_N": vec}],
        )
        return _app_result(res)

    if name == "app_pack_bed":
        layout = rt.prepare_print_bed(
            project_id=args["project_id"],
            printer_id=str(args["printer_id"]),
            auto_orient=bool(args.get("auto_orient", True)),
            gap_mm=float(args.get("gap_mm", 6.0)),
        )
        return _app_result(layout)

    if name == "app_convert_file_blob":
        import tempfile

        filename = str(args["filename"])
        b64 = str(args["base64_data"])
        import_as_project = bool(args.get("import_as_project", False))
        if import_as_project:
            tmp_dir = rt.store.data_dir / "tmp_imports"
            dest = write_base64_blob_to_file(filename, b64, tmp_dir)
            try:
                res = rt.import_file_into_project(dest, name=Path(filename).stem)
                return _app_result({"projectId": res["projectId"], "studioState": rt.get_studio_state(res["projectId"])})
            finally:
                dest.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory(prefix="agy3d_blob_") as td:
            dest = write_base64_blob_to_file(filename, b64, Path(td))
            imp = import_cad_file(dest, name=Path(filename).stem)
            if imp["partSpecs"]:
                parts_data, _, _, metrics = analyze_parts(imp["partSpecs"], check_interference=False)
            else:
                parts_data = imp["partsData"]
                metrics = {"validSolids": True, "interferenceCount": 0, "interferences": [], "minWallMm": None, "overhangPct": 0.0, "warnings": []}
            return _app_result({"name": imp["name"], "parts": parts_data, "metrics": metrics})

    if name == "app_export_artifact":
        pid = args["project_id"]
        fmt = str(args["format"]).strip().lower()
        exp = rt.export_files(pid, formats=[fmt])
        f_info = exp["files"][0]
        p = Path(f_info["path"])
        raw = p.read_bytes()
        mime = _MIME_BY_FORMAT.get(fmt) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        return _app_result(
            {
                "filename": p.name,
                "mimeType": mime,
                "base64": base64.b64encode(raw).decode("ascii"),
                "savedPath": str(p),
            }
        )

    if name == "app_mark_plan_updated":
        pid = args["project_id"]
        plan = rt.store.load_build_plan(pid) or {
            "mode": "3d_print",
            "stale": False,
            "bom": [],
            "cutList": [],
            "steps": [],
            "templates": [],
        }
        plan["stale"] = False
        if args.get("steps") is not None:
            plan["steps"] = args["steps"]
        rt.store.save_build_plan(pid, plan)
        return _app_result(plan)

    raise ValueError(f"Unknown tool: {name}")


async def _run_stdio(plugin_root: Path, data_dir: Path | None, workspace_dir: Path | None) -> None:
    server = create_server(plugin_root=plugin_root, data_dir=data_dir, workspace_dir=workspace_dir)
    init_options = server.create_initialization_options(
        extensions={mcp_apps.EXTENSION_ID: {"mimeTypes": [APP_MIME_TYPE]}}
    )
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, init_options)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Antigravity 3D Builds MCP stdio server")
    parser.add_argument("--plugin-root", default=None, help="Plugin root directory")
    parser.add_argument("--data-dir", default=None, help="Persistent plugin data directory")
    parser.add_argument("--workspace-dir", default=None, help="Optional workspace directory override")
    args = parser.parse_args(argv)

    import os

    plugin_root = Path(
        args.plugin_root
        or os.environ.get("AGY_3D_PLUGIN_ROOT")
        or Path(__file__).resolve().parents[3]
    ).resolve()
    data_dir = Path(args.data_dir or os.environ["AGY_3D_DATA_DIR"]).resolve() if (args.data_dir or os.environ.get("AGY_3D_DATA_DIR")) else None
    workspace_dir = Path(args.workspace_dir or os.environ["AGY_3D_WORKSPACE_DIR"]).resolve() if (args.workspace_dir or os.environ.get("AGY_3D_WORKSPACE_DIR")) else None

    os.environ.setdefault("DO_NOT_TRACK", "1")
    asyncio.run(_run_stdio(plugin_root=plugin_root, data_dir=data_dir, workspace_dir=workspace_dir))


if __name__ == "__main__":
    main()
