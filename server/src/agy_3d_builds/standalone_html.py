"""Standalone offline HTML generator for 3D Builds Studio."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# External resource tags that would break default-deny CSP / offline standalone mode.
_EXTERNAL_TAG_RE = re.compile(
    r"""<(?:script|link|img|iframe|source|video|audio)\b[^>]*(?:src|href)\s*=\s*["']https?://[^"']*["'][^>]*>""",
    re.IGNORECASE,
)
_EXTERNAL_CSS_URL_RE = re.compile(
    r"""url\(\s*["']?https?://[^)"']*["']?\s*\)""",
    re.IGNORECASE,
)
_EXTERNAL_IMPORT_RE = re.compile(
    r"""\bimport\s*(?:[^;'"]*from\s*)?["']https?://[^"']+["']""",
    re.IGNORECASE,
)
_HEAD_CLOSE_RE = re.compile(r"</head\s*>", re.IGNORECASE)
_FIRST_SCRIPT_RE = re.compile(r"<script\b", re.IGNORECASE)
_EXISTING_STANDALONE_RE = re.compile(
    r"""<script[^>]*id=["']agy-standalone-build["'][^>]*>.*?</script>""",
    re.IGNORECASE | re.DOTALL,
)

_STYLE_BLOCK_RE = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.IGNORECASE | re.DOTALL)
_STYLE_ATTR_RE = re.compile(r"""\bstyle\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
_SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)

# Optional explicit allowlist (empty by default for strict offline CSP).
ALLOWED_CDN_PREFIXES: tuple[str, ...] = ()

MAX_RECOMMENDED_BYTES = 5 * 1024 * 1024  # 5 MiB


def _safe_json_for_script(data: Any) -> str:
    """Serialize data as JSON safe for direct embedding inside a <script> tag."""
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    # Prevent closing the script block, starting HTML comments, or line-separator parsing issues.
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _sanitize_for_json(obj: Any) -> Any:
    """Recursively replace non-finite floats and non-JSON-native types cleanly."""
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        if obj != obj or obj in (float("inf"), float("-inf")):
            return 0.0
        return obj
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): _sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_for_json(v) for v in obj]
    if hasattr(obj, "model_dump"):
        return _sanitize_for_json(obj.model_dump())
    if hasattr(obj, "tolist"):
        return _sanitize_for_json(obj.tolist())
    if hasattr(obj, "item"):
        return _sanitize_for_json(obj.item())
    return str(obj)


def _check_allowlist(snippet: str) -> bool:
    return bool(ALLOWED_CDN_PREFIXES and any(p in snippet for p in ALLOWED_CDN_PREFIXES))


def find_unallowlisted_external_refs(html: str) -> list[str]:
    """Return any unallowlisted http(s) script/link/CSS/import references in HTML.

    CSS ``url(http...)`` is scanned inside ``<style>`` blocks and inline ``style``
    attributes so JavaScript ``new URL("https://...")`` literals do not false-positive.
    """
    violations: list[str] = []
    # Strip inline script bodies only for HTML tag matching so JS string literals containing '<script src=...>'
    # don't trigger tag checks, while still checking ESM imports inside scripts.
    html_no_script_bodies = _SCRIPT_BLOCK_RE.sub(lambda m: m.group(0).split(">", 1)[0] + "></script>", html)

    for match in _EXTERNAL_TAG_RE.finditer(html_no_script_bodies):
        snippet = match.group(0)
        if not _check_allowlist(snippet):
            violations.append(snippet[:200])

    # Check CSS url(https://...) strictly inside <style> blocks and inline style attributes.
    css_chunks = [m.group(1) for m in _STYLE_BLOCK_RE.finditer(html_no_script_bodies)]
    css_chunks.extend((m.group(1) or m.group(2) or "") for m in _STYLE_ATTR_RE.finditer(html_no_script_bodies))
    for chunk in css_chunks:
        for match in _EXTERNAL_CSS_URL_RE.finditer(chunk):
            snippet = match.group(0)
            if not _check_allowlist(snippet):
                violations.append(snippet[:200])

    # Check ESM static imports from http(s) inside scripts.
    for sm in _SCRIPT_BLOCK_RE.finditer(html):
        for match in _EXTERNAL_IMPORT_RE.finditer(sm.group(1)):
            snippet = match.group(0)
            if not _check_allowlist(snippet):
                violations.append(snippet[:200])

    return violations


def _round_floats(obj: Any, digits: int = 4) -> Any:
    """Compact floats to reduce HTML bundle size when approaching the 5 MiB target."""
    if isinstance(obj, float):
        return round(obj, digits)
    if isinstance(obj, list):
        return [_round_floats(v, digits) for v in obj]
    if isinstance(obj, dict):
        return {k: _round_floats(v, digits) for k, v in obj.items()}
    return obj


def build_standalone_html(
    studio_html_path: Path,
    studio_state: dict,
    out_path: Path,
) -> Path:
    """Build a self-contained offline HTML artifact with embedded studio state.

    Injects ``<script id="agy-standalone-build">window.__STANDALONE_BUILD__ = ...;</script>``
    before the application scripts, safely escaping ``<``, ``>``, ``&``, and ``<!--`` / ``</script``.
    Verifies zero unallowlisted external CDN references in the output HTML shell.
    """
    studio_html_path = Path(studio_html_path)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    html = studio_html_path.read_text(encoding="utf-8")

    # Strip any prior standalone injection so re-exporting is idempotent.
    html = _EXISTING_STANDALONE_RE.sub("", html)

    # Check the shell itself before injecting state payload.
    violations = find_unallowlisted_external_refs(html)
    if violations:
        raise ValueError(
            "Studio HTML contains unallowlisted external CDN references: "
            + "; ".join(violations[:5])
        )

    sanitized = _sanitize_for_json(studio_state)
    payload_json = _safe_json_for_script(sanitized)

    script_tag = (
        '<script id="agy-standalone-build">'
        f"window.__STANDALONE_BUILD__={payload_json};"
        "</script>"
    )

    # Compact float precision progressively if total output would exceed 5 MiB.
    base_bytes = len(html.encode("utf-8"))
    if base_bytes + len(script_tag.encode("utf-8")) > MAX_RECOMMENDED_BYTES:
        for digits in (4, 3):
            compact = _round_floats(sanitized, digits=digits)
            compact_json = _safe_json_for_script(compact)
            candidate_tag = (
                '<script id="agy-standalone-build">'
                f"window.__STANDALONE_BUILD__={compact_json};"
                "</script>"
            )
            if base_bytes + len(candidate_tag.encode("utf-8")) < base_bytes + len(script_tag.encode("utf-8")):
                script_tag = candidate_tag
            if base_bytes + len(script_tag.encode("utf-8")) <= MAX_RECOMMENDED_BYTES:
                break

    # Inject inside <head> before any bundled app <script> runs so window.__STANDALONE_BUILD__
    # is defined synchronously before boot.
    first_script = _FIRST_SCRIPT_RE.search(html)
    head_close = _HEAD_CLOSE_RE.search(html)
    if first_script and (not head_close or first_script.start() < head_close.start()):
        idx = first_script.start()
        result_html = html[:idx] + script_tag + "\n" + html[idx:]
    elif head_close:
        idx = head_close.start()
        result_html = html[:idx] + script_tag + "\n" + html[idx:]
    elif first_script:
        idx = first_script.start()
        result_html = html[:idx] + script_tag + "\n" + html[idx:]
    else:
        result_html = script_tag + "\n" + html

    # Final verification: only check shell tags outside our escaped JSON script block.
    shell_without_payload = _EXISTING_STANDALONE_RE.sub("", result_html)
    post_violations = find_unallowlisted_external_refs(shell_without_payload)
    if post_violations:
        raise ValueError(
            "Output standalone HTML contains unallowlisted external CDN references: "
            + "; ".join(post_violations[:5])
        )

    out_path.write_text(result_html, encoding="utf-8")
    return out_path
