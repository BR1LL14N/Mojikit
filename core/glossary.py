"""Glossary rule loading and consistency checking for localization QA."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def _contains_term(text: str, term: str) -> bool:
    clean = term.strip()
    if not clean:
        return False
    # Use word/token boundaries when term starts or ends with ASCII word chars
    left_boundary = r"(?<![A-Za-z0-9_])" if re.match(r"^[A-Za-z0-9_]", clean) else ""
    right_boundary = r"(?![A-Za-z0-9_])" if re.search(r"[A-Za-z0-9_]$", clean) else ""
    pattern = re.compile(f"{left_boundary}{re.escape(clean)}{right_boundary}", re.IGNORECASE)
    return bool(pattern.search(text))


def load_glossary_rules(glossary_path: str | Path | None) -> dict[str, Any]:
    """Load canonical term mappings and do-not-translate tokens from glossary.json."""
    term_map: dict[str, str] = {}
    dnt: list[str] = []

    if not glossary_path:
        return {"term_map": term_map, "do_not_translate": dnt}

    path = Path(glossary_path)
    if not path.is_file():
        return {"term_map": term_map, "do_not_translate": dnt}

    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"term_map": term_map, "do_not_translate": dnt}

    if not isinstance(data, dict):
        return {"term_map": term_map, "do_not_translate": dnt}

    for section in ("world_terms", "ui_terms", "terms"):
        block = data.get(section)
        if not isinstance(block, dict):
            continue
        for src, tgt in block.items():
            src_s = str(src).strip()
            if not src_s or src_s.startswith("_") or len(src_s) < 2:
                continue
            if isinstance(tgt, str):
                tgt_s = tgt.strip()
                if tgt_s:
                    term_map[src_s] = tgt_s

    chars_block = data.get("characters")
    if isinstance(chars_block, dict):
        for src, meta in chars_block.items():
            src_s = str(src).strip()
            if not src_s or src_s.startswith("_") or len(src_s) < 2:
                continue
            if isinstance(meta, str) and meta.strip():
                term_map[src_s] = meta.strip()
            elif isinstance(meta, dict):
                disp = str(meta.get("target") or meta.get("display_name") or "").strip()
                if disp and disp != "Protagonist":
                    term_map[src_s] = disp

    raw_dnt = data.get("do_not_translate")
    if isinstance(raw_dnt, list):
        for item in raw_dnt:
            tok = str(item).strip()
            if tok and not tok.startswith("_") and tok not in dnt:
                dnt.append(tok)

    return {"term_map": term_map, "do_not_translate": dnt}


def check_glossary_consistency(
    key: str,
    source: str,
    target: str,
    rules: dict[str, Any] | None,
    strict: bool = False,
) -> tuple[list[str], list[str]]:
    """Verify canonical glossary translations and do_not_translate tokens on one entry."""
    errors: list[str] = []
    warnings: list[str] = []
    if not rules or not source.strip() or not target.strip():
        return errors, warnings

    term_map: dict[str, str] = rules.get("term_map") or {}
    dnt: list[str] = rules.get("do_not_translate") or []

    for token in dnt:
        if _contains_term(source, token) and not _contains_term(target, token):
            msg = f"{key!r}: do-not-translate token {token!r} missing in target"
            (errors if strict else warnings).append(msg)

    for src_term in sorted(term_map.keys(), key=len, reverse=True):
        tgt_term = term_map[src_term]
        if _contains_term(source, src_term) and not _contains_term(target, tgt_term):
            msg = f"{key!r}: glossary term {src_term!r} expects {tgt_term!r} in target"
            (errors if strict else warnings).append(msg)

    return errors, warnings
