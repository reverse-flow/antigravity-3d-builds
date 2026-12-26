"""End-to-end MCP JSON-RPC stdio protocol & Shared Wire Contract tests."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from conftest import REPO_ROOT

MODEL_STUDIO_TOOLS = {
    "cad_open_studio",
    "cad_build_model",
    "cad_edit_params",
    "cad_run_physics",
    "cad_run_stress_test",
    "cad_prepare_print_bed",
    "cad_export_files",
    "cad_generate_drawing",
    "cad_generate_build_plan",
    "cad_import_file",
    "cad_manage_versions",
}

APP_ONLY_TOOLS = {
    "app_get_studio_state",
    "app_update_params",
    "app_save_sketch",
    "app_save_pin",
    "app_restore_version",
    "app_run_mujoco_replay",
    "app_run_stress_preset",
    "app_pack_bed",
    "app_convert_file_blob",
    "app_export_artifact",
    "app_mark_plan_updated",
}

MAX_MODEL_RESULT_BYTES = 1024 * 1024  # 1 MiB
MAX_UI_HTML_BYTES = 10 * 1024 * 1024  # 10 MiB


class MCPStdioClient:
    """Minimal newline-delimited JSON-RPC 2.0 client over stdio."""

    def __init__(self, cmd: list[str], cwd: Path) -> None:
        self.proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._next_id = 1

    def send(self, msg: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any] | None = None, timeout_lines: int = 500) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        self.send(payload)

        assert self.proc.stdout is not None
        for _ in range(timeout_lines):
            line = self.proc.stdout.readline()
            if not line:
                stderr = self.proc.stderr.read() if self.proc.stderr else ""
                raise RuntimeError(f"MCP server closed stdout prematurely on {method}. STDERR:\n{stderr}")
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AssertionError(f"Non-JSON line leaked onto MCP stdout during {method}: {line!r} ({exc})") from exc
            if data.get("id") == req_id:
                if "error" in data:
                    raise RuntimeError(f"MCP error on {method}: {data['error']}")
                return data["result"]
        raise TimeoutError(f"No JSON-RPC response received for {method} (id={req_id})")

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self.send(payload)

    def close(self) -> None:
        if self.proc.stdin:
            try:
                self.proc.stdin.close()
            except Exception:
                pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


@pytest.fixture
def mcp_client(tmp_path: Path):
    data_dir = tmp_path / "mcp_data"
    ws_dir = tmp_path / "workspace"
    data_dir.mkdir(parents=True, exist_ok=True)
    ws_dir.mkdir(parents=True, exist_ok=True)
    launcher = REPO_ROOT / "scripts" / "launcher.mjs"
    assert launcher.exists(), "scripts/launcher.mjs is missing"

    client = MCPStdioClient(
        ["node", str(launcher), "--plugin-root", str(REPO_ROOT), "--data-dir", str(data_dir)],
        cwd=ws_dir,
    )
    client.workspace_dir = ws_dir  # type: ignore[attr-defined]
    try:
        init_res = client.request(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {
                    "extensions": {
                        "io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]},
                        "com.google.antigravity/ui": {
                            "entrypoints": ["aux_pane", "global", "file"],
                        },
                    }
                },
                "clientInfo": {"name": "pytest-verifier", "version": "0.1.0"},
            },
        )
        assert "serverInfo" in init_res
        client.notify("notifications/initialized")
        yield client
    finally:
        client.close()


def test_tools_list_wire_contract(mcp_client: MCPStdioClient) -> None:
    """Verify exact Shared Wire Contract tool names, _meta.ui, and Antigravity entrypoints."""
    res = mcp_client.request("tools/list")
    tools = {t["name"]: t for t in res["tools"]}

    for name in MODEL_STUDIO_TOOLS:
        assert name in tools, f"Missing model-facing studio tool: {name}"
        meta = tools[name].get("_meta", {})
        assert meta.get("ui", {}).get("resourceUri") == "ui://3d-builds/studio.html", (
            f"{name} wrong resourceUri: {meta}"
        )
        ag_meta = meta.get("com.google.antigravity/ui", {})
        eps = ag_meta.get("entrypoints", [])
        assert any(
            ep.get("type") == "aux_pane" and ep.get("tabKey") == "resourceUri" for ep in eps
        ), f"{name} missing aux_pane entrypoint with tabKey='resourceUri': {eps}"
        if name == "cad_open_studio":
            assert any(ep.get("type") == "global" for ep in eps), f"cad_open_studio missing global entrypoint: {eps}"
        else:
            assert not any(ep.get("type") == "global" for ep in eps), f"{name} must NOT declare global entrypoint: {eps}"

    # Inline-only summary card
    assert "cad_show_summary_card" in tools
    card_meta = tools["cad_show_summary_card"].get("_meta", {})
    assert card_meta.get("ui", {}).get("resourceUri") == "ui://3d-builds/card.html"
    card_eps = card_meta.get("com.google.antigravity/ui", {}).get("entrypoints", [])
    assert not any(ep.get("type") in ("aux_pane", "global") for ep in card_eps), (
        f"cad_show_summary_card must be inline-only, got entrypoints: {card_eps}"
    )

    # Custom file viewer
    assert "cad_view_file" in tools
    vf_meta = tools["cad_view_file"].get("_meta", {})
    assert vf_meta.get("ui", {}).get("resourceUri") == "ui://3d-builds/studio.html"
    vf_eps = vf_meta.get("com.google.antigravity/ui", {}).get("entrypoints", [])
    file_ep = next((ep for ep in vf_eps if ep.get("type") == "file"), None)
    assert file_ep is not None, f"cad_view_file missing file entrypoint: {vf_eps}"
    exts = set(file_ep.get("extensions", []))
    assert {".step", ".stp", ".stl", ".3mf", ".obj"}.issubset(exts), f"Missing extensions: {exts}"

    # App-only helper tools
    for name in APP_ONLY_TOOLS:
        assert name in tools, f"Missing app-only tool: {name}"
        vis = tools[name].get("_meta", {}).get("ui", {}).get("visibility", [])
        assert vis == ["app"], f"{name} must have _meta.ui.visibility == ['app'], got {vis}"


def test_ui_resources_read(mcp_client: MCPStdioClient) -> None:
    """Verify studio.html and card.html resources serve MCP App HTML < 10 MiB with zero external CDNs."""
    for uri in ("ui://3d-builds/studio.html", "ui://3d-builds/card.html"):
        res = mcp_client.request("resources/read", {"uri": uri})
        contents = res["contents"]
        assert len(contents) >= 1
        item = contents[0]
        assert item["mimeType"] == "text/html;profile=mcp-app"
        html = item["text"]
        assert len(html.encode("utf-8")) < MAX_UI_HTML_BYTES
        assert not re.search(r'<script[^>]+src=["\']https?://', html, re.I), f"External script in {uri}"
        assert not re.search(r'<link[^>]+href=["\']https?://', html, re.I), f"External link in {uri}"
        assert not re.search(r'@import\s+url\(\s*["\']?https?://', html, re.I), f"External @import in {uri}"


def test_end_to_end_tool_workflow_and_payload_limits(mcp_client: MCPStdioClient, tmp_path: Path) -> None:
    """Cold start -> build -> state -> update -> FEA -> physics -> bed -> drawing -> export -> card."""

    def call_model_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        res = mcp_client.request("tools/call", {"name": name, "arguments": args})
        assert not res.get("isError"), f"{name} returned isError: {res}"
        raw_size = len(json.dumps(res).encode("utf-8"))
        assert raw_size < MAX_MODEL_RESULT_BYTES, f"{name} payload {raw_size} bytes exceeds 1 MiB cap"
        return res

    # 1. Cold start cad_open_studio({}) must NOT eagerly create ./3d-builds/
    open_res = call_model_tool("cad_open_studio", {})
    assert "content" in open_res
    assert not (mcp_client.workspace_dir / "3d-builds").exists(), "cad_open_studio eagerly created ./3d-builds/"  # type: ignore[attr-defined]

    # 2. Build a simple parametric cantilever bracket (including noisy print() to verify stdout stays pure JSON-RPC)
    code = """
import build123d as bd

print("NOISY DEBUG STDOUT FROM MODEL.PY")
L = float(PARAMS.get("length", 60.0))
W = float(PARAMS.get("width", 20.0))
H = float(PARAMS.get("height", 8.0))

with bd.BuildPart() as bp:
    with bd.Locations((L / 2.0, W / 2.0, H / 2.0)):
        bd.Box(L, W, H)

result = BuildOutput(
    parts=[PartSpec(id="bar", name="Test Bar", shape=bp.part, color="#3b82f6", material="PLA")]
)
"""
    params = [
        {"name": "length", "label": "Length", "value": 60.0, "min": 30.0, "max": 120.0, "step": 1.0, "unit": "mm"},
        {"name": "width", "label": "Width", "value": 20.0, "min": 10.0, "max": 40.0, "step": 1.0, "unit": "mm"},
        {"name": "height", "label": "Height", "value": 8.0, "min": 4.0, "max": 20.0, "step": 1.0, "unit": "mm"},
    ]
    pid = "e2e-test-bar"
    call_model_tool("cad_build_model", {"project_id": pid, "name": "E2E Bar", "code": code, "params": params})

    # 3. app_get_studio_state
    state_res = mcp_client.request("tools/call", {"name": "app_get_studio_state", "arguments": {"project_id": pid}})
    assert not state_res.get("isError")
    state = state_res.get("structuredContent") or json.loads(state_res["content"][0]["text"])
    assert state["activeProject"]["id"] == pid
    assert len(state["activeProject"]["parts"]) == 1

    # 4. app_update_params
    upd_res = mcp_client.request(
        "tools/call",
        {"name": "app_update_params", "arguments": {"project_id": pid, "updates": {"length": 75.0}}},
    )
    assert not upd_res.get("isError")

    # 5. cad_run_stress_test
    call_model_tool(
        "cad_run_stress_test",
        {
            "project_id": pid,
            "part_id": "bar",
            "material": "PLA",
            "infill_percent": 40.0,
            "layer_direction": "xy",
            "fixed_faces": [{"selector": "min_x"}],
            "loads": [{"type": "force", "selector": "max_x", "vector_N": [0.0, 0.0, -15.0]}],
        },
    )

    # 6. cad_run_physics
    call_model_tool("cad_run_physics", {"project_id": pid, "duration_s": 0.5})

    # 7. cad_prepare_print_bed
    call_model_tool("cad_prepare_print_bed", {"project_id": pid, "printer_id": "bambu_a1", "auto_orient": True})

    # 8. cad_generate_drawing
    call_model_tool("cad_generate_drawing", {"project_id": pid, "part_id": "bar", "formats": ["pdf", "dxf"]})

    # 9. cad_export_files
    export_dir = tmp_path / "e2e_exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    call_model_tool(
        "cad_export_files",
        {
            "project_id": pid,
            "formats": ["step", "stl", "3mf", "glb", "standalone_html"],
            "output_dir": str(export_dir),
        },
    )
    exported_exts = {p.suffix.lower() for p in export_dir.iterdir() if p.is_file()}
    assert {".step", ".stl", ".3mf", ".glb", ".html"}.issubset(exported_exts), f"Missing exports: {exported_exts}"

    # 10. cad_show_summary_card
    call_model_tool("cad_show_summary_card", {"project_id": pid})

    # 11. Concurrent requests on the same project (step export + state read + param update)
    req_ids: list[int] = []
    for tool_name, tool_args in (
        ("app_export_artifact", {"project_id": pid, "format": "step"}),
        ("app_get_studio_state", {"project_id": pid}),
        ("app_update_params", {"project_id": pid, "updates": {"length": 80.0}}),
    ):
        rid = mcp_client._next_id
        mcp_client._next_id += 1
        req_ids.append(rid)
        mcp_client.send({"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": tool_name, "arguments": tool_args}})

    seen: dict[int, dict[str, Any]] = {}
    assert mcp_client.proc.stdout is not None
    while len(seen) < len(req_ids):
        raw_line = mcp_client.proc.stdout.readline()
        assert raw_line, "MCP server closed stdout prematurely during concurrent calls"
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        msg = json.loads(raw_line)  # Fails immediately if any non-JSON leaks onto stdout
        if msg.get("id") in req_ids:
            assert "error" not in msg, f"JSON-RPC error: {msg}"
            assert not msg["result"].get("isError"), f"Tool error: {msg['result']}"
            seen[msg["id"]] = msg["result"]
