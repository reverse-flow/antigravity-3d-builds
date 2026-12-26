#!/usr/bin/env bash
set -euo pipefail

export DO_NOT_TRACK=1

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
REBUILD_UI=0

for arg in "$@"; do
  case "$arg" in
    --rebuild-ui)
      REBUILD_UI=1
      ;;
    -h|--help)
      echo "Usage: $0 [--rebuild-ui]"
      echo "Builds the 3D Builds MCP App UI (if needed) and pre-warms server/.venv via uv."
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

echo "==> Setting up 3D Builds plugin at: $REPO_ROOT"

# 1. Build single-file MCP App UI bundles if missing or requested.
UI_DIR="$REPO_ROOT/ui"
DIST_STUDIO="$REPO_ROOT/dist/studio.html"
DIST_CARD="$REPO_ROOT/dist/card.html"

if [[ -f "$UI_DIR/package.json" ]]; then
  if [[ "$REBUILD_UI" -eq 1 || ! -f "$DIST_STUDIO" || ! -f "$DIST_CARD" ]]; then
    if ! command -v npm >/dev/null 2>&1; then
      echo "ERROR: npm is required to build ui/ bundles." >&2
      exit 1
    fi
    echo "==> Building UI bundles in ui/..."
    (
      cd "$UI_DIR"
      npm install
      npm run build
    )
  else
    echo "==> Prebuilt UI bundles found in dist/ (pass --rebuild-ui to rebuild)."
  fi
else
  echo "==> Skipping UI build (ui/package.json not present)."
fi

# 2. Pre-warm Python environment at server/.venv with telemetry disabled.
SERVER_DIR="$REPO_ROOT/server"
VENV_DIR="$SERVER_DIR/.venv"
VENV_PY="$VENV_DIR/bin/python"

if [[ -f "$SERVER_DIR/pyproject.toml" ]]; then
  if command -v uv >/dev/null 2>&1; then
    echo "==> Provisioning server/.venv with uv (DO_NOT_TRACK=1)..."
    if [[ ! -x "$VENV_PY" ]]; then
      uv venv --python 3.12 "$VENV_DIR"
    fi
    uv pip install --python "$VENV_PY" -e "$SERVER_DIR"
  else
    echo "==> uv not found; falling back to python3 -m venv + pip (install uv for faster setup)."
    if [[ ! -x "$VENV_PY" ]]; then
      python3 -m venv "$VENV_DIR"
    fi
    "$VENV_PY" -m pip install --upgrade pip
    "$VENV_PY" -m pip install -e "$SERVER_DIR"
  fi
  echo "==> Verifying installed backend imports..."
  DO_NOT_TRACK=1 "$VENV_PY" -c "import agy_3d_builds, build123d, cad, mujoco, ezdxf, reportlab, trimesh; print('Backend OK')"
else
  echo "ERROR: server/pyproject.toml not found." >&2
  exit 1
fi

# 3. Validate plugin structure.
if [[ -f "$REPO_ROOT/scripts/validate_plugin.py" ]]; then
  echo "==> Running plugin validator..."
  python3 "$REPO_ROOT/scripts/validate_plugin.py" --strict "$REPO_ROOT"
fi

cat <<EOF

Setup complete!

Install this plugin in Antigravity with:
  agy plugin install "$REPO_ROOT"

Or after installing, manage it with:
  agy plugin list
  agy plugin enable 3d-builds
  agy plugin disable 3d-builds

Note: Telemetry for the wrapped cad CLI is disabled via DO_NOT_TRACK=1.
EOF
