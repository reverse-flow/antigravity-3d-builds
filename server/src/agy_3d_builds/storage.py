"""Workspace-first atomic project storage and immutable version history."""

from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    """Convert arbitrary text into a safe filesystem slug."""
    s = _SLUG_RE.sub("-", (text or "project").strip().lower()).strip("-")
    if not s:
        return "project"
    return s[:64].strip("-") or "project"


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, payload: Any) -> None:
    encoded = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
    _atomic_write_bytes(path, encoded)


def atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def read_json(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _is_dir_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


class ProjectStore:
    """Manages 3D Builds projects under ./3d-builds/<slug>/ with ${PLUGIN_DATA}/builds fallback."""

    def __init__(
        self,
        workspace_dir: Path | str | None = None,
        data_dir: Path | str | None = None,
        prefer_data_dir: bool = False,
    ) -> None:
        env_ws = os.environ.get("AGY_3D_WORKSPACE_DIR")
        env_data = os.environ.get("AGY_3D_DATA_DIR")

        self.workspace_dir = Path(workspace_dir or env_ws or Path.cwd()).resolve()
        self.data_dir = Path(
            data_dir or env_data or (Path.home() / ".local" / "share" / "agy-3d-builds")
        ).resolve()

        ws_builds = self.workspace_dir / "3d-builds"
        data_builds = self.data_dir / "builds"

        if prefer_data_dir or str(self.workspace_dir) == "/":
            self.root = data_builds
            self.fallback_root = ws_builds
        elif _is_dir_writable(ws_builds):
            self.root = ws_builds
            self.fallback_root = data_builds
        else:
            data_builds.mkdir(parents=True, exist_ok=True)
            self.root = data_builds
            self.fallback_root = ws_builds

        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Path helpers
    # ------------------------------------------------------------------

    def _safe_id(self, project_id: str) -> str:
        sid = slugify(project_id)
        target = (self.root / sid).resolve()
        if target.parent != self.root.resolve():
            raise ValueError(f"Invalid project id: {project_id!r}")
        return sid

    def project_dir(self, project_id: str) -> Path:
        sid = self._safe_id(project_id)
        primary = self.root / sid
        if primary.exists():
            return primary
        alt = self.fallback_root / sid
        if alt.exists() and alt.is_dir():
            return alt
        return primary

    def project_exists(self, project_id: str) -> bool:
        try:
            d = self.project_dir(project_id)
            return (d / "project.json").is_file()
        except ValueError:
            return False

    def ensure_project(self, project_id: str, name: str | None = None, description: str = "") -> Path:
        sid = self._safe_id(project_id)
        d = self.project_dir(sid)
        for sub in ("versions", "exports", "cache", "cache/parts", "imports"):
            (d / sub).mkdir(parents=True, exist_ok=True)
        meta_path = d / "project.json"
        if not meta_path.is_file():
            now = utc_now_iso()
            meta = {
                "id": sid,
                "name": name or project_id,
                "description": description,
                "version": 0,
                "createdAt": now,
                "updatedAt": now,
            }
            atomic_write_json(meta_path, meta)
        else:
            meta = read_json(meta_path, {})
            changed = False
            if name and meta.get("name") != name:
                meta["name"] = name
                changed = True
            if description and meta.get("description") != description:
                meta["description"] = description
                changed = True
            if changed:
                meta["updatedAt"] = utc_now_iso()
                atomic_write_json(meta_path, meta)
        return d

    def list_projects(self) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        roots = [self.root]
        if self.fallback_root != self.root and self.fallback_root.is_dir():
            roots.append(self.fallback_root)
        for r in roots:
            if not r.is_dir():
                continue
            for child in r.iterdir():
                if not child.is_dir():
                    continue
                meta = read_json(child / "project.json")
                if not isinstance(meta, dict):
                    continue
                pid = str(meta.get("id") or child.name)
                if pid in seen:
                    continue
                seen[pid] = {
                    "id": pid,
                    "name": str(meta.get("name") or pid),
                    "version": int(meta.get("version") or 0),
                    "updatedAt": str(meta.get("updatedAt") or ""),
                }
        return sorted(seen.values(), key=lambda x: x.get("updatedAt", ""), reverse=True)

    # ------------------------------------------------------------------
    # Metadata & source files
    # ------------------------------------------------------------------

    def load_meta(self, project_id: str) -> dict[str, Any]:
        d = self.project_dir(project_id)
        return read_json(
            d / "project.json",
            {"id": self._safe_id(project_id), "name": project_id, "description": "", "version": 0, "updatedAt": ""},
        )

    def save_meta(self, project_id: str, meta: dict[str, Any]) -> None:
        d = self.ensure_project(project_id)
        meta["updatedAt"] = utc_now_iso()
        atomic_write_json(d / "project.json", meta)

    def touch(self, project_id: str) -> None:
        meta = self.load_meta(project_id)
        self.save_meta(project_id, meta)

    def load_model_code(self, project_id: str) -> str:
        p = self.project_dir(project_id) / "model.py"
        return p.read_text(encoding="utf-8") if p.is_file() else ""

    def save_model_code(self, project_id: str, code: str) -> Path:
        d = self.ensure_project(project_id)
        p = d / "model.py"
        atomic_write_text(p, code)
        self.mark_build_plan_stale(project_id)
        return p

    def load_params(self, project_id: str) -> list[dict[str, Any]]:
        data = read_json(self.project_dir(project_id) / "params.json", [])
        return data if isinstance(data, list) else []

    def save_params(self, project_id: str, params: list[dict[str, Any]], mark_stale: bool = True) -> None:
        d = self.ensure_project(project_id)
        atomic_write_json(d / "params.json", params)
        if mark_stale:
            self.mark_build_plan_stale(project_id)

    def load_sketches(self, project_id: str) -> list[dict[str, Any]]:
        data = read_json(self.project_dir(project_id) / "sketches.json", [])
        return data if isinstance(data, list) else []

    def save_sketches(self, project_id: str, sketches: list[dict[str, Any]], mark_stale: bool = True) -> None:
        d = self.ensure_project(project_id)
        atomic_write_json(d / "sketches.json", sketches)
        if mark_stale:
            self.mark_build_plan_stale(project_id)

    def load_pins(self, project_id: str) -> list[dict[str, Any]]:
        data = read_json(self.project_dir(project_id) / "pins.json", [])
        return data if isinstance(data, list) else []

    def save_pins(self, project_id: str, pins: list[dict[str, Any]]) -> None:
        d = self.ensure_project(project_id)
        atomic_write_json(d / "pins.json", pins)
        self.touch(project_id)

    def load_build_plan(self, project_id: str) -> dict[str, Any] | None:
        data = read_json(self.project_dir(project_id) / "build_plan.json", None)
        return data if isinstance(data, dict) else None

    def save_build_plan(self, project_id: str, plan: dict[str, Any]) -> None:
        d = self.ensure_project(project_id)
        atomic_write_json(d / "build_plan.json", plan)
        self.touch(project_id)

    def mark_build_plan_stale(self, project_id: str) -> None:
        plan = self.load_build_plan(project_id)
        if plan is not None and not plan.get("stale"):
            plan["stale"] = True
            d = self.ensure_project(project_id)
            atomic_write_json(d / "build_plan.json", plan)

    def load_drawing(self, project_id: str) -> dict[str, Any] | None:
        data = read_json(self.project_dir(project_id) / "drawing.json", None)
        return data if isinstance(data, dict) else None

    def save_drawing(self, project_id: str, drawing: dict[str, Any] | None) -> None:
        d = self.ensure_project(project_id)
        p = d / "drawing.json"
        if drawing is None:
            p.unlink(missing_ok=True)
        else:
            atomic_write_json(p, drawing)

    # ------------------------------------------------------------------
    # Cache & exported files
    # ------------------------------------------------------------------

    def cache_dir(self, project_id: str) -> Path:
        d = self.ensure_project(project_id) / "cache"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def parts_cache_dir(self, project_id: str) -> Path:
        d = self.cache_dir(project_id) / "parts"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def exports_dir(self, project_id: str) -> Path:
        d = self.ensure_project(project_id) / "exports"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def imports_dir(self, project_id: str) -> Path:
        d = self.ensure_project(project_id) / "imports"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def clear_parts_cache(self, project_id: str) -> None:
        pc = self.parts_cache_dir(project_id)
        if pc.is_dir():
            shutil.rmtree(pc)
        pc.mkdir(parents=True, exist_ok=True)
        # Clear stale analysis caches tied to old geometry
        for fname in ("fea.json", "print_bed.json", "physics.json"):
            (self.cache_dir(project_id) / fname).unlink(missing_ok=True)

    def save_cache(self, project_id: str, name: str, data: Any) -> Path:
        p = self.cache_dir(project_id) / name
        atomic_write_json(p, data)
        return p

    def load_cache(self, project_id: str, name: str, default: Any = None) -> Any:
        return read_json(self.cache_dir(project_id) / name, default)

    # ------------------------------------------------------------------
    # Immutable version snapshots
    # ------------------------------------------------------------------

    def list_versions(self, project_id: str) -> list[dict[str, Any]]:
        vdir = self.project_dir(project_id) / "versions"
        if not vdir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for child in vdir.iterdir():
            if not child.is_dir() or not child.name.startswith("v"):
                continue
            meta = read_json(child / "meta.json")
            if isinstance(meta, dict):
                out.append(
                    {
                        "version": int(meta.get("version") or 0),
                        "timestamp": str(meta.get("timestamp") or ""),
                        "summary": str(meta.get("summary") or ""),
                        "volumeMm3": float(meta.get("volumeMm3") or 0.0),
                    }
                )
        return sorted(out, key=lambda x: x["version"])

    def create_version(
        self,
        project_id: str,
        summary: str,
        volume_mm3: float = 0.0,
        metrics: dict[str, Any] | None = None,
    ) -> int:
        d = self.ensure_project(project_id)
        existing = self.list_versions(project_id)
        next_v = (existing[-1]["version"] + 1) if existing else 1
        snap = d / "versions" / f"v{next_v}"
        snap.mkdir(parents=True, exist_ok=True)

        for fname in ("model.py", "params.json", "sketches.json", "pins.json"):
            src = d / fname
            if src.is_file():
                shutil.copy2(src, snap / fname)
            elif fname == "model.py":
                atomic_write_text(snap / fname, "")
            else:
                atomic_write_json(snap / fname, [])

        if metrics is not None:
            atomic_write_json(snap / "metrics.json", metrics)

        ts = utc_now_iso()
        atomic_write_json(
            snap / "meta.json",
            {
                "version": next_v,
                "timestamp": ts,
                "summary": summary,
                "volumeMm3": round(float(volume_mm3), 4),
            },
        )
        meta = self.load_meta(project_id)
        meta["version"] = next_v
        meta["updatedAt"] = ts
        atomic_write_json(d / "project.json", meta)
        return next_v

    def get_version_dir(self, project_id: str, version: int) -> Path:
        snap = self.project_dir(project_id) / "versions" / f"v{int(version)}"
        if not snap.is_dir() or not (snap / "meta.json").is_file():
            raise FileNotFoundError(f"Version v{version} not found for project {project_id!r}")
        return snap

    def diff_versions(self, project_id: str, version_a: int, version_b: int) -> dict[str, Any]:
        snap_a = self.get_version_dir(project_id, version_a)
        snap_b = self.get_version_dir(project_id, version_b)
        meta_a = read_json(snap_a / "meta.json", {})
        meta_b = read_json(snap_b / "meta.json", {})

        params_a = {p["name"]: p.get("value") for p in read_json(snap_a / "params.json", []) if "name" in p}
        params_b = {p["name"]: p.get("value") for p in read_json(snap_b / "params.json", []) if "name" in p}
        all_keys = sorted(set(params_a) | set(params_b))
        param_diffs = [
            {"name": k, "from": params_a.get(k), "to": params_b.get(k)}
            for k in all_keys
            if params_a.get(k) != params_b.get(k)
        ]

        code_a = (snap_a / "model.py").read_text(encoding="utf-8") if (snap_a / "model.py").is_file() else ""
        code_b = (snap_b / "model.py").read_text(encoding="utf-8") if (snap_b / "model.py").is_file() else ""
        code_diff = "".join(
            difflib.unified_diff(
                code_a.splitlines(keepends=True),
                code_b.splitlines(keepends=True),
                fromfile=f"v{version_a}/model.py",
                tofile=f"v{version_b}/model.py",
                n=2,
            )
        )
        if len(code_diff) > 12000:
            code_diff = code_diff[:12000] + "\n... (diff truncated)\n"

        vol_a = float(meta_a.get("volumeMm3") or 0.0)
        vol_b = float(meta_b.get("volumeMm3") or 0.0)
        return {
            "projectId": self._safe_id(project_id),
            "versionA": int(version_a),
            "versionB": int(version_b),
            "volumeDeltaMm3": round(vol_b - vol_a, 4),
            "volumeA": vol_a,
            "volumeB": vol_b,
            "paramDiffs": param_diffs,
            "codeDiff": code_diff,
            "summaryA": meta_a.get("summary", ""),
            "summaryB": meta_b.get("summary", ""),
        }

    def restore_version(self, project_id: str, version: int) -> dict[str, Any]:
        snap = self.get_version_dir(project_id, version)
        d = self.ensure_project(project_id)
        for fname in ("model.py", "params.json", "sketches.json", "pins.json"):
            src = snap / fname
            if src.is_file():
                shutil.copy2(src, d / fname)
        self.mark_build_plan_stale(project_id)
        meta = self.load_meta(project_id)
        snap_meta = read_json(snap / "meta.json", {})
        meta["version"] = int(version)
        meta["updatedAt"] = utc_now_iso()
        atomic_write_json(d / "project.json", meta)
        return {
            "restoredVersion": int(version),
            "summary": snap_meta.get("summary", ""),
            "timestamp": snap_meta.get("timestamp", ""),
            "code": self.load_model_code(project_id),
            "params": self.load_params(project_id),
        }
