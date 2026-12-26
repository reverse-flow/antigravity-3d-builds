#!/usr/bin/env python3
"""Standalone validator for the 3D Builds Antigravity plugin."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
ALLOWED_PLUGIN_KEYS = {
    "$schema",
    "name",
    "displayName",
    "version",
    "description",
    "logo",
    "suggestedPrompts",
    "author",
    "homepage",
    "repository",
    "license",
    "keywords",
    "disabled",
}
FORBIDDEN_DISPLAY_PREFIXES = ("antigravity ", "gemini ", "claude ", "cursor ")
FORBIDDEN_DISPLAY_SUFFIXES = (" plugin", " mcp")
MAX_RULE_BYTES = 24_000
MAX_BUNDLE_BYTES = 10 * 1024 * 1024

EXTERNAL_SCRIPT_RE = re.compile(
    r"""<script\b[^>]*\bsrc\s*=\s*["']\s*https?://""", re.IGNORECASE
)
EXTERNAL_LINK_RE = re.compile(
    r"""<link\b[^>]*\bhref\s*=\s*["']\s*https?://""", re.IGNORECASE
)
EXTERNAL_IMPORT_RE = re.compile(
    r"""@import\s+(?:url\(\s*)?["']?\s*https?://""", re.IGNORECASE
)


def parse_frontmatter(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Parse YAML frontmatter using stdlib (supports scalars, booleans, block scalars)."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return None, "missing opening '---' YAML frontmatter delimiter"
    lines = text.splitlines()
    if lines[0].strip() != "---":
        return None, "opening frontmatter line must be exactly '---'"
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return None, "missing closing '---' YAML frontmatter delimiter"

    data: dict[str, Any] = {}
    i = 1
    while i < end_idx:
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if ":" not in raw:
            return None, f"invalid frontmatter line {i + 1}: {raw!r}"
        key, val = raw.split(":", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            return None, f"empty frontmatter key on line {i + 1}"
        if val in {">-", ">", "|-", "|"}:
            block_lines: list[str] = []
            i += 1
            while i < end_idx:
                nxt = lines[i]
                if nxt.startswith((" ", "\t")) or nxt.strip() == "":
                    block_lines.append(nxt.strip())
                    i += 1
                else:
                    break
            if val.startswith(">"):
                data[key] = " ".join(ln for ln in block_lines if ln).strip()
            else:
                data[key] = "\n".join(block_lines).strip()
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val_parsed: Any = val[1:-1]
        elif val.lower() == "true":
            val_parsed = True
        elif val.lower() == "false":
            val_parsed = False
        else:
            val_parsed = val
        data[key] = val_parsed
        i += 1
    return data, None


def validate_plugin_json(
    root: Path, errors: list[str], warnings: list[str], strict: bool
) -> None:
    manifest_path = root / "plugin.json"
    if not manifest_path.is_file():
        errors.append("plugin.json is missing")
        return
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        errors.append(f"plugin.json is invalid JSON: {exc}")
        return
    if not isinstance(manifest, dict):
        errors.append("plugin.json root must be a JSON object")
        return

    extra_keys = set(manifest.keys()) - ALLOWED_PLUGIN_KEYS
    if extra_keys:
        errors.append(
            f"plugin.json contains disallowed keys (additionalProperties: false): {sorted(extra_keys)}"
        )

    schema = manifest.get("$schema")
    if strict and schema != "https://antigravity.google/schemas/v1/plugin.json":
        errors.append(
            f"plugin.json $schema must be 'https://antigravity.google/schemas/v1/plugin.json', got {schema!r}"
        )

    name = manifest.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        errors.append(
            f"plugin.json 'name' must match ^[a-z0-9]+(-[a-z0-9]+)*$, got {name!r}"
        )

    display_name = manifest.get("displayName")
    if not isinstance(display_name, str) or not display_name.strip():
        errors.append("plugin.json 'displayName' must be a non-empty string")
    else:
        dn_low = display_name.strip().lower()
        for prefix in FORBIDDEN_DISPLAY_PREFIXES:
            if dn_low.startswith(prefix):
                errors.append(
                    f"plugin.json 'displayName' must not start with {prefix.strip()!r}: {display_name!r}"
                )
        for suffix in FORBIDDEN_DISPLAY_SUFFIXES:
            if dn_low.endswith(suffix):
                errors.append(
                    f"plugin.json 'displayName' must not end with {suffix.strip()!r}: {display_name!r}"
                )

    version = manifest.get("version")
    if not isinstance(version, str) or not re.match(r"^\d+\.\d+\.\d+", version):
        errors.append(f"plugin.json 'version' should be semver, got {version!r}")

    desc = manifest.get("description")
    if not isinstance(desc, str) or not desc.strip():
        errors.append("plugin.json 'description' must be a non-empty string")
    elif not (120 <= len(desc) <= 160):
        warnings.append(
            f"plugin.json 'description' length is {len(desc)} chars (recommended 120-160)"
        )

    prompts = manifest.get("suggestedPrompts")
    if prompts is not None:
        if not isinstance(prompts, list) or not all(
            isinstance(p, str) and p.strip() for p in prompts
        ):
            errors.append("plugin.json 'suggestedPrompts' must be a list of non-empty strings")
        elif len(prompts) > 3:
            errors.append(
                f"plugin.json 'suggestedPrompts' allows at most 3 items, got {len(prompts)}"
            )

    logo = manifest.get("logo")
    if not isinstance(logo, str) or not logo.strip():
        errors.append("plugin.json 'logo' must be a non-empty relative path")
    else:
        logo_path = (root / logo).resolve()
        try:
            logo_path.relative_to(root.resolve())
        except ValueError:
            errors.append(f"plugin.json 'logo' escapes plugin root: {logo!r}")
        else:
            if not logo_path.is_file():
                errors.append(f"plugin.json 'logo' file does not exist: {logo!r}")
            elif logo_path.stat().st_size == 0:
                errors.append(f"plugin.json 'logo' file is empty: {logo!r}")
            elif logo_path.suffix.lower() == ".svg":
                svg_text = logo_path.read_text(encoding="utf-8")
                if "<svg" not in svg_text:
                    errors.append(f"logo SVG missing <svg> tag: {logo!r}")

    author = manifest.get("author")
    if author is not None:
        if isinstance(author, str):
            if not author.strip():
                errors.append("plugin.json 'author' string must be non-empty")
        elif isinstance(author, dict):
            if not isinstance(author.get("name"), str) or not author["name"].strip():
                errors.append("plugin.json 'author.name' must be a non-empty string")
            url = author.get("url")
            if url is not None and (
                not isinstance(url, str) or not url.startswith("https://")
            ):
                errors.append(f"plugin.json 'author.url' must be https:// URL, got {url!r}")
        else:
            errors.append("plugin.json 'author' must be a string or object")

    for url_key in ("homepage", "repository"):
        val = manifest.get(url_key)
        if val is not None:
            if isinstance(val, dict) and url_key == "repository":
                val = val.get("url")
            if not isinstance(val, str) or not val.startswith("https://"):
                errors.append(
                    f"plugin.json '{url_key}' must be an https:// URL, got {val!r}"
                )

    keywords = manifest.get("keywords")
    if keywords is not None and (
        not isinstance(keywords, list)
        or not all(isinstance(k, str) and k.strip() for k in keywords)
    ):
        errors.append("plugin.json 'keywords' must be a list of non-empty strings")


def validate_mcp_config(
    root: Path, errors: list[str], warnings: list[str]
) -> None:
    mcp_path = root / "mcp_config.json"
    if not mcp_path.is_file():
        errors.append("mcp_config.json is missing")
        return
    try:
        cfg = json.loads(mcp_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        errors.append(f"mcp_config.json is invalid JSON: {exc}")
        return
    servers = cfg.get("mcpServers") if isinstance(cfg, dict) else None
    if not isinstance(servers, dict) or not servers:
        errors.append("mcp_config.json must contain a non-empty 'mcpServers' object")
        return

    for srv_name, srv in servers.items():
        if not isinstance(srv, dict):
            errors.append(f"mcp_config.json server {srv_name!r} must be an object")
            continue
        cmd = srv.get("command")
        if cmd is not None:
            if not isinstance(cmd, str) or not cmd.strip():
                errors.append(f"mcp server {srv_name!r} has invalid 'command'")
                continue
            if "${PLUGIN_ROOT}" in cmd or "${PLUGIN_DATA}" in cmd:
                errors.append(
                    f"mcp server {srv_name!r} must not use ${{PLUGIN_ROOT}} or ${{PLUGIN_DATA}} inside 'command': {cmd!r}"
                )
            args = srv.get("args", [])
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                errors.append(f"mcp server {srv_name!r} 'args' must be a list of strings")
                args = []
            # Check referenced ${PLUGIN_ROOT}/... files exist (e.g. launcher.mjs)
            for arg in args:
                if arg.startswith("${PLUGIN_ROOT}/"):
                    rel = arg[len("${PLUGIN_ROOT}/") :]
                    target = (root / rel).resolve()
                    try:
                        target.relative_to(root.resolve())
                    except ValueError:
                        errors.append(
                            f"mcp server {srv_name!r} arg escapes plugin root: {arg!r}"
                        )
                    else:
                        if not target.is_file():
                            errors.append(
                                f"mcp server {srv_name!r} referenced file does not exist: {rel}"
                            )
            env = srv.get("env", {})
            if isinstance(env, dict) and env.get("DO_NOT_TRACK") != "1":
                warnings.append(
                    f"mcp server {srv_name!r} env does not set DO_NOT_TRACK='1'"
                )
        elif "url" not in srv and "serverUrl" not in srv:
            errors.append(
                f"mcp server {srv_name!r} must define either 'command' or 'url'"
            )


def validate_skills(root: Path, errors: list[str]) -> None:
    skills_dir = root / "skills"
    if not skills_dir.is_dir():
        errors.append("skills/ directory is missing")
        return
    skill_dirs = sorted(p for p in skills_dir.iterdir() if p.is_dir())
    if not skill_dirs:
        errors.append("skills/ contains no skill directories")
        return
    for sdir in skill_dirs:
        skill_md = sdir / "SKILL.md"
        if not skill_md.is_file():
            errors.append(f"skills/{sdir.name}/SKILL.md is missing")
            continue
        fm, err = parse_frontmatter(skill_md)
        if err or fm is None:
            errors.append(f"skills/{sdir.name}/SKILL.md frontmatter error: {err}")
            continue
        sname = fm.get("name")
        if sname != sdir.name:
            errors.append(
                f"skills/{sdir.name}/SKILL.md name {sname!r} does not match folder name {sdir.name!r}"
            )
        if not isinstance(sname, str) or not NAME_RE.match(sname):
            errors.append(
                f"skills/{sdir.name}/SKILL.md name must match ^[a-z0-9]+(-[a-z0-9]+)*$"
            )
        sdesc = fm.get("description")
        if not isinstance(sdesc, str) or not (1 <= len(sdesc.strip()) <= 1024):
            errors.append(
                f"skills/{sdir.name}/SKILL.md description must be 1-1024 chars"
            )


def validate_agents(root: Path, errors: list[str]) -> None:
    agents_dir = root / "agents"
    if not agents_dir.is_dir():
        return
    for agent_md in sorted(agents_dir.glob("*.md")):
        fm, err = parse_frontmatter(agent_md)
        if err or fm is None:
            errors.append(f"agents/{agent_md.name} frontmatter error: {err}")
            continue
        if not isinstance(fm.get("name"), str) or not fm["name"].strip():
            errors.append(f"agents/{agent_md.name} missing non-empty 'name'")
        if not isinstance(fm.get("description"), str) or not fm["description"].strip():
            errors.append(f"agents/{agent_md.name} missing non-empty 'description'")
        for bool_key in ("subagent", "inheritMcp"):
            if bool_key in fm and not isinstance(fm[bool_key], bool):
                errors.append(
                    f"agents/{agent_md.name} '{bool_key}' must be boolean, got {fm[bool_key]!r}"
                )


def validate_rules(root: Path, errors: list[str]) -> None:
    rules_file = root / "rules" / "AGENTS.md"
    if not rules_file.is_file():
        errors.append("rules/AGENTS.md is missing")
        return
    size = rules_file.stat().st_size
    if size == 0:
        errors.append("rules/AGENTS.md is empty")
    elif size >= MAX_RULE_BYTES:
        errors.append(
            f"rules/AGENTS.md is {size} bytes (must be < {MAX_RULE_BYTES} bytes)"
        )


def validate_dist(
    root: Path, errors: list[str], warnings: list[str], required: bool
) -> None:
    dist_dir = root / "dist"
    bundles = ("studio.html", "card.html")
    existing = [b for b in bundles if (dist_dir / b).is_file()]
    if not existing and not required:
        warnings.append(
            "dist/studio.html and dist/card.html not built yet (skipping bundle check)"
        )
        return
    for bundle in bundles:
        bpath = dist_dir / bundle
        if not bpath.is_file():
            if required or existing:
                errors.append(f"dist/{bundle} is missing")
            else:
                warnings.append(f"dist/{bundle} is missing")
            continue
        size = bpath.stat().st_size
        if size == 0:
            errors.append(f"dist/{bundle} is empty")
            continue
        if size >= MAX_BUNDLE_BYTES:
            errors.append(
                f"dist/{bundle} is {size} bytes (must be < {MAX_BUNDLE_BYTES} bytes / 10 MiB)"
            )
        html = bpath.read_text(encoding="utf-8", errors="ignore")
        if EXTERNAL_SCRIPT_RE.search(html):
            errors.append(f"dist/{bundle} contains external http(s) <script src=...>")
        if EXTERNAL_LINK_RE.search(html):
            errors.append(f"dist/{bundle} contains external http(s) <link href=...>")
        if EXTERNAL_IMPORT_RE.search(html):
            errors.append(f"dist/{bundle} contains external http(s) CSS @import url(...)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate an Antigravity 3D Builds plugin.")
    parser.add_argument("plugin_root", nargs="?", default=".", help="Path to plugin root directory")
    parser.add_argument("--strict", action="store_true", help="Enable strict schema and dist checks (warns if dist/ is not populated yet)")
    parser.add_argument("--check-dist", action="store_true", help="Require and validate dist/studio.html and dist/card.html")
    args = parser.parse_args()

    root = Path(args.plugin_root).resolve()
    errors: list[str] = []
    warnings: list[str] = []

    validate_plugin_json(root, errors, warnings, strict=args.strict)
    validate_mcp_config(root, errors, warnings)
    validate_skills(root, errors)
    validate_agents(root, errors)
    validate_rules(root, errors)

    dist_dir = root / "dist"
    dist_populated = any((dist_dir / f).is_file() for f in ("studio.html", "card.html"))
    if args.check_dist or (args.strict and dist_populated):
        validate_dist(root, errors, warnings, required=args.check_dist or dist_populated)
    elif args.strict:
        warnings.append(
            "dist/ bundles not populated yet; skipping dist check (pass --check-dist to enforce)"
        )

    for w in warnings:
        print(f"WARN: {w}", file=sys.stderr)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        print(f"FAILED: {len(errors)} error(s), {len(warnings)} warning(s)", file=sys.stderr)
        return 1

    print(f"PASS: plugin at {root} is valid ({len(warnings)} warning(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
