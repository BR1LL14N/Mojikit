"""Font glyph coverage auditor using fontTools.ttLib.TTFont."""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fontTools.ttLib import TTFont


def _require_ttfont() -> Any:
    try:
        from fontTools.ttLib import TTFont
    except ImportError as exc:
        raise ImportError(
            "fontTools is required for TTF/OTF glyph auditing. "
            "Install with: pip install fonttools (or pip install -e .[fonts])"
        ) from exc
    return TTFont


def _extract_unicode_cmap(font: TTFont) -> dict[int, str]:
    cmap = font.getBestCmap()
    if cmap:
        return dict(cmap)
    merged: dict[int, str] = {}
    if "cmap" in font:
        for table in font["cmap"].tables:
            if table.isUnicode():
                merged.update(table.cmap)
    return merged


def _collect_printable_chars(texts: list[str]) -> list[str]:
    unique: set[str] = set()
    for text in texts:
        for ch in text:
            if unicodedata.category(ch) == "Cc" or not ch.isprintable():
                continue
            unique.add(ch)
    return sorted(unique, key=ord)


def audit_ttf_coverage(font_paths: list[str | Path], texts: list[str]) -> dict[str, Any]:
    """Check whether each font file covers all printable Unicode characters in texts."""
    ttfont_cls = _require_ttfont()
    unique_chars = _collect_printable_chars(texts)
    missing_by_font: dict[str, list[str]] = {}
    details: dict[str, dict[str, Any]] = {}

    for raw_path in font_paths:
        path = Path(raw_path)
        if not path.is_file():
            raise FileNotFoundError(f"Font file not found: {path}")

        open_kwargs: dict[str, Any] = {}
        if path.suffix.lower() == ".ttc":
            open_kwargs["fontNumber"] = 0

        with ttfont_cls(str(path), **open_kwargs) as font:
            cmap = _extract_unicode_cmap(font)

        missing = [ch for ch in unique_chars if ord(ch) not in cmap]
        key = str(raw_path)
        missing_by_font[key] = missing
        details[key] = {
            "glyph_count": len(cmap),
            "missing_count": len(missing),
            "missing_codepoints": [f"U+{ord(ch):04X}" for ch in missing],
            "covered": len(missing) == 0,
        }

    covered_all = bool(font_paths) and all(len(chars) == 0 for chars in missing_by_font.values())
    return {
        "fonts_checked": len(font_paths),
        "total_unique_chars": len(unique_chars),
        "missing_by_font": missing_by_font,
        "covered_all": covered_all,
        "details": details,
    }


def resolve_project_fonts(
    project_dir: str | Path,
    game_dir: str | Path | None = None,
    project_cfg: dict[str, Any] | None = None,
) -> list[Path]:
    """Resolve configured qa.fonts paths or auto-discover .ttf/.otf files under game_dir."""
    proj = Path(project_dir).resolve()
    qa_cfg = project_cfg.get("qa") if isinstance(project_cfg, dict) and isinstance(project_cfg.get("qa"), dict) else {}
    configured = qa_cfg.get("fonts")
    resolved: list[Path] = []

    if isinstance(configured, list):
        for raw in configured:
            text = str(raw).strip()
            if not text:
                continue
            cand = Path(text)
            if cand.is_absolute() and cand.is_file():
                resolved.append(cand.resolve())
                continue
            for base in ([proj] + ([Path(game_dir).resolve()] if game_dir else [])):
                full = (base / cand).resolve()
                if full.is_file():
                    resolved.append(full)
                    break
        return resolved

    if game_dir:
        gpath = Path(game_dir).resolve()
        if gpath.is_dir():
            for ext in ("*.ttf", "*.otf", "*.ttc"):
                resolved.extend(sorted(gpath.rglob(ext)))
    return resolved[:10]
