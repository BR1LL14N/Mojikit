"""Translation Memory (TM) export/apply and master-version diff synchronization."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from core.io_utils import atomic_write_json
from core.schema import detect_tsv_schema, read_master_tsv, write_master_tsv


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def export_tm_from_tsv(
    tsv_path: str | Path,
    out_json: str | Path,
    engine: str = "",
    target_locale: str = "id",
) -> dict[str, Any]:
    """Export non-empty source->target pairs from a TSV file into a portable TM JSON."""
    rows = read_master_tsv(tsv_path)
    seen_sources: dict[str, dict[str, str]] = {}
    for row in rows:
        src = str(row.get("source") or "")
        tgt = str(row.get("target") or "")
        if not src.strip() or not tgt.strip():
            continue
        if src not in seen_sources:
            seen_sources[src] = {
                "source": src,
                "target": tgt,
                "context": str(row.get("context") or ""),
            }

    payload: dict[str, Any] = {
        "version": 1,
        "engine": engine,
        "target_locale": target_locale,
        "count": len(seen_sources),
        "entries": list(seen_sources.values()),
    }
    atomic_write_json(out_json, payload)
    return {
        "out_json": str(Path(out_json).resolve()),
        "exported": len(seen_sources),
        "total_rows": len(rows),
    }


def apply_tm_to_tsv(
    source_tsv: str | Path,
    tm_path: str | Path,
    out_tsv: str | Path,
    normalized: bool = False,
    overwrite: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Pre-fill translations in source_tsv (preserving out_tsv targets) using a TM JSON."""
    tm_payload = json.loads(Path(tm_path).read_text(encoding="utf-8-sig"))
    raw_entries = tm_payload.get("entries") if isinstance(tm_payload, dict) else None
    if not isinstance(raw_entries, list):
        raise ValueError(f"Invalid TM JSON schema in {tm_path}: missing 'entries' list")

    exact_map: dict[str, str] = {}
    norm_map: dict[str, str] = {}
    for item in raw_entries:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source") or "")
        tgt = str(item.get("target") or "")
        if not src.strip() or not tgt.strip():
            continue
        exact_map.setdefault(src, tgt)
        norm_key = _norm_text(src)
        if norm_key:
            norm_map.setdefault(norm_key, tgt)

    base_path = Path(source_tsv)
    out_path = Path(out_tsv)
    schema = detect_tsv_schema(base_path)
    base_rows = read_master_tsv(base_path)

    existing_targets: dict[tuple[str, str], str] = {}
    if out_path.is_file() and out_path.resolve() != base_path.resolve():
        for erow in read_master_tsv(out_path):
            etgt = str(erow.get("target") or "")
            if etgt.strip():
                existing_targets[(erow["key"], erow.get("context", ""))] = etgt

    exact_hits = 0
    norm_hits = 0
    preserved = 0
    updated_rows: list[dict[str, Any]] = []

    for row in base_rows:
        merged = dict(row)
        pair = (row["key"], row.get("context", ""))
        cur_target = str(row.get("target") or "")
        if not cur_target.strip() and pair in existing_targets:
            cur_target = existing_targets[pair]

        if cur_target.strip() and not overwrite:
            merged["target"] = cur_target
            preserved += 1
            updated_rows.append(merged)
            continue

        src = str(row.get("source") or "")
        if src in exact_map:
            merged["target"] = exact_map[src]
            exact_hits += 1
        elif normalized and _norm_text(src) in norm_map:
            merged["target"] = norm_map[_norm_text(src)]
            norm_hits += 1
        else:
            merged["target"] = cur_target
        updated_rows.append(merged)

    if not dry_run:
        write_master_tsv(out_path, updated_rows, schema=schema)

    return {
        "out_tsv": str(out_path.resolve()),
        "total": len(updated_rows),
        "exact_hits": exact_hits,
        "normalized_hits": norm_hits,
        "preserved": preserved,
        "dry_run": dry_run,
    }


def sync_master_update(
    new_master_tsv: str | Path,
    existing_target_tsv: str | Path,
    out_target_tsv: str | Path,
) -> dict[str, Any]:
    """Synchronize existing translations onto a new master TSV after a game update."""
    new_path = Path(new_master_tsv)
    schema = detect_tsv_schema(new_path)
    new_rows = read_master_tsv(new_path)

    old_by_pair: dict[tuple[str, str], dict[str, str]] = {}
    old_by_key: dict[str, dict[str, str]] = {}
    old_rows: list[dict[str, str]] = []
    if Path(existing_target_tsv).is_file():
        old_rows = read_master_tsv(existing_target_tsv)
        for r in old_rows:
            old_by_pair[(r["key"], r.get("context", ""))] = r
            old_by_key.setdefault(r["key"], r)

    preserved = 0
    modified = 0
    added = 0
    modified_keys: list[str] = []
    seen_old_pairs: set[tuple[str, str]] = set()
    synced_rows: list[dict[str, Any]] = []

    for nrow in new_rows:
        row_out = dict(nrow)
        pair = (nrow["key"], nrow.get("context", ""))
        matched = old_by_pair.get(pair) or old_by_key.get(nrow["key"])
        if matched is None:
            added += 1
            row_out["target"] = str(nrow.get("target") or "")
            synced_rows.append(row_out)
            continue

        seen_old_pairs.add((matched["key"], matched.get("context", "")))
        old_src = str(matched.get("source") or "")
        new_src = str(nrow.get("source") or "")
        old_tgt = str(matched.get("target") or "")
        if old_src == new_src:
            row_out["target"] = old_tgt
            if old_tgt.strip():
                preserved += 1
        else:
            row_out["target"] = ""
            modified += 1
            modified_keys.append(nrow["key"])
        synced_rows.append(row_out)

    removed = sum(
        1 for r in old_rows if (r["key"], r.get("context", "")) not in seen_old_pairs
    )
    write_master_tsv(out_target_tsv, synced_rows, schema=schema)
    return {
        "out_tsv": str(Path(out_target_tsv).resolve()),
        "total": len(synced_rows),
        "preserved": preserved,
        "modified": modified,
        "added": added,
        "removed": removed,
        "modified_keys": modified_keys,
    }
