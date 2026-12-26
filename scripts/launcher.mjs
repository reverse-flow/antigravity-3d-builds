#!/usr/bin/env node
/**
 * Cross-platform stdio launcher for Antigravity 3D Builds MCP server.
 *
 * Python resolution order:
 *   1. $AGY_3D_PYTHON
 *   2. ${PLUGIN_DATA}/venv
 *   3. ${PLUGIN_ROOT}/server/.venv
 *
 * If no valid venv matches the SHA-256 of server/pyproject.toml, auto-bootstraps
 * into ${PLUGIN_DATA}/venv using `uv` (fallback: `python3 -m venv`).
 * ALL launcher/bootstrap output goes strictly to stderr so stdout stays pure JSON-RPC.
 */

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const DEFAULT_PLUGIN_ROOT = path.resolve(__dirname, "..");

function parseArgs(argv) {
  const opts = {
    pluginRoot: process.env.AGY_3D_PLUGIN_ROOT || DEFAULT_PLUGIN_ROOT,
    dataDir: process.env.AGY_3D_DATA_DIR || "",
  };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--plugin-root" && i + 1 < argv.length) {
      opts.pluginRoot = path.resolve(argv[++i]);
    } else if (arg === "--data-dir" && i + 1 < argv.length) {
      opts.dataDir = path.resolve(argv[++i]);
    }
  }
  if (!opts.dataDir) {
    const home = process.env.HOME || process.env.USERPROFILE || "/tmp";
    opts.dataDir = path.join(home, ".local", "share", "agy-3d-builds");
  }
  return opts;
}

function log(msg) {
  process.stderr.write(`[3d-builds launcher] ${msg}\n`);
}

function venvPython(venvDir) {
  return process.platform === "win32"
    ? path.join(venvDir, "Scripts", "python.exe")
    : path.join(venvDir, "bin", "python");
}

function isRunnablePython(pyPath) {
  if (!pyPath || !fs.existsSync(pyPath)) return false;
  const res = spawnSync(pyPath, ["-c", "import agy_3d_builds.server"], {
    stdio: "ignore",
    env: { ...process.env, DO_NOT_TRACK: "1" },
  });
  return res.status === 0;
}

function sha256File(filePath) {
  const hash = crypto.createHash("sha256");
  hash.update(fs.readFileSync(filePath));
  return hash.digest("hex");
}

function sleepSync(ms) {
  const sab = new SharedArrayBuffer(4);
  const ia = new Int32Array(sab);
  Atomics.wait(ia, 0, 0, ms);
}

function acquireLock(lockPath, timeoutMs = 120_000) {
  fs.mkdirSync(path.dirname(lockPath), { recursive: true });
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const fd = fs.openSync(lockPath, "wx");
      fs.writeFileSync(fd, String(process.pid));
      fs.closeSync(fd);
      return true;
    } catch (err) {
      if (err && err.code !== "EEXIST") throw err;
      sleepSync(250);
    }
  }
  return false;
}

function releaseLock(lockPath) {
  try {
    fs.unlinkSync(lockPath);
  } catch {
    // ignore
  }
}

function findCommand(candidates) {
  for (const cmd of candidates) {
    const res = spawnSync(cmd, ["--version"], { stdio: "ignore" });
    if (res.status === 0) return cmd;
  }
  return null;
}

function bootstrapVenv(pluginRoot, dataDir) {
  const serverDir = path.join(pluginRoot, "server");
  const pyproject = path.join(serverDir, "pyproject.toml");
  const targetVenv = path.join(dataDir, "venv");
  const stampFile = path.join(targetVenv, ".pyproject.sha256");
  const lockFile = path.join(dataDir, ".venv-bootstrap.lock");
  const expectedHash = fs.existsSync(pyproject) ? sha256File(pyproject) : "";

  const py = venvPython(targetVenv);
  if (
    expectedHash &&
    fs.existsSync(stampFile) &&
    fs.readFileSync(stampFile, "utf8").trim() === expectedHash &&
    isRunnablePython(py)
  ) {
    return py;
  }

  log(`Bootstrapping Python environment at ${targetVenv}...`);
  if (!acquireLock(lockFile)) {
    throw new Error("Timed out waiting for venv bootstrap lock.");
  }

  try {
    // Re-check after acquiring lock in case another process finished bootstrapping
    if (
      expectedHash &&
      fs.existsSync(stampFile) &&
      fs.readFileSync(stampFile, "utf8").trim() === expectedHash &&
      isRunnablePython(py)
    ) {
      return py;
    }

    const uvCmd = findCommand(["uv", "/opt/pipx/bin/uv"]);
    const env = { ...process.env, DO_NOT_TRACK: "1" };

    if (uvCmd) {
      log(`Using ${uvCmd} to create venv and install ${serverDir}`);
      let r = spawnSync(uvCmd, ["venv", "--python", "3.12", targetVenv], {
        stdio: ["ignore", process.stderr, process.stderr],
        env,
      });
      if (r.status !== 0) {
        r = spawnSync(uvCmd, ["venv", targetVenv], {
          stdio: ["ignore", process.stderr, process.stderr],
          env,
        });
      }
      if (r.status !== 0) {
        throw new Error(`uv venv failed with exit code ${r.status}`);
      }
      const install = spawnSync(uvCmd, ["pip", "install", "--python", py, "-e", serverDir], {
        stdio: ["ignore", process.stderr, process.stderr],
        env,
      });
      if (install.status !== 0) {
        throw new Error(`uv pip install failed with exit code ${install.status}`);
      }
    } else {
      const sysPy = findCommand(["python3", "python"]);
      if (!sysPy) {
        throw new Error("Neither `uv` nor `python3` was found on PATH.");
      }
      log(`Using ${sysPy} -m venv (uv not found)`);
      const v = spawnSync(sysPy, ["-m", "venv", targetVenv], {
        stdio: ["ignore", process.stderr, process.stderr],
        env,
      });
      if (v.status !== 0) {
        throw new Error(`python3 -m venv failed with exit code ${v.status}`);
      }
      const pip = spawnSync(py, ["-m", "pip", "install", "-e", serverDir], {
        stdio: ["ignore", process.stderr, process.stderr],
        env,
      });
      if (pip.status !== 0) {
        throw new Error(`pip install failed with exit code ${pip.status}`);
      }
    }

    if (expectedHash) {
      fs.writeFileSync(stampFile, `${expectedHash}\n`, "utf8");
    }
    return py;
  } finally {
    releaseLock(lockFile);
  }
}

function resolvePython(pluginRoot, dataDir) {
  // 1. Explicit override
  if (process.env.AGY_3D_PYTHON && fs.existsSync(process.env.AGY_3D_PYTHON)) {
    return process.env.AGY_3D_PYTHON;
  }

  // 2. Data-dir venv (if already synced to pyproject hash)
  const pyproject = path.join(pluginRoot, "server", "pyproject.toml");
  const expectedHash = fs.existsSync(pyproject) ? sha256File(pyproject) : "";
  const dataVenv = path.join(dataDir, "venv");
  const dataPy = venvPython(dataVenv);
  const dataStamp = path.join(dataVenv, ".pyproject.sha256");
  if (
    fs.existsSync(dataPy) &&
    (!expectedHash ||
      (fs.existsSync(dataStamp) && fs.readFileSync(dataStamp, "utf8").trim() === expectedHash)) &&
    isRunnablePython(dataPy)
  ) {
    return dataPy;
  }

  // 3. Repo/plugin-local server/.venv
  const localPy = venvPython(path.join(pluginRoot, "server", ".venv"));
  if (isRunnablePython(localPy)) {
    return localPy;
  }

  // 4. Auto-bootstrap into ${PLUGIN_DATA}/venv
  return bootstrapVenv(pluginRoot, dataDir);
}

function main() {
  const { pluginRoot, dataDir } = parseArgs(process.argv.slice(2));
  let py;
  try {
    py = resolvePython(pluginRoot, dataDir);
  } catch (err) {
    log(`FATAL: ${err instanceof Error ? err.message : String(err)}`);
    process.exit(1);
  }

  const serverArgs = [
    "-m",
    "agy_3d_builds.server",
    "--plugin-root",
    pluginRoot,
    "--data-dir",
    dataDir,
  ];
  const child = spawn(py, serverArgs, {
    stdio: "inherit",
    env: {
      ...process.env,
      DO_NOT_TRACK: "1",
      AGY_3D_PLUGIN_ROOT: pluginRoot,
      AGY_3D_DATA_DIR: dataDir,
      PYTHONUNBUFFERED: "1",
    },
  });

  const forward = (sig) => {
    if (!child.killed) {
      try {
        child.kill(sig);
      } catch {
        // ignore
      }
    }
  };
  process.on("SIGINT", () => forward("SIGINT"));
  process.on("SIGTERM", () => forward("SIGTERM"));
  process.on("SIGHUP", () => forward("SIGHUP"));

  child.on("error", (err) => {
    log(`Failed to spawn server: ${err.message}`);
    process.exit(1);
  });

  child.on("exit", (code, signal) => {
    if (signal) {
      process.kill(process.pid, signal);
      return;
    }
    process.exit(code ?? 1);
  });
}

main();
