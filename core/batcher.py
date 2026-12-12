"""Resumable chunk manager ('Sistem Cicil'): split, next, checkpoint, and merge."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import to_portable_path
from core.io_utils import atomic_write_json, atomic_write_text
from core.planner import TIER_ORDER, estimate_workload
from core.qa import validate_entry
from core.schema import detect_tsv_schema, read_master_tsv, write_master_tsv


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _infer_project_root(progress_json_path: str | Path) -> Path:
    prog = Path(progress_json_path).resolve()
    if prog.parent.name == "state":
        return prog.parent.parent
    return prog.parent


def _load_existing_shards(
    shards_dir: Path,
) -> tuple[dict[tuple[str, str], str], dict[str, str], dict[str, tuple[tuple[str, str], ...]]]:
    by_pair: dict[tuple[str, str], str] = {}
    by_key: dict[str, str] = {}
    passed_sigs: dict[str, tuple[tuple[str, str], ...]] = {}

    if not shards_dir.is_dir():
        return by_pair, by_key, passed_sigs

    for shard_file in sorted(shards_dir.glob("*.json")):
        try:
            data = json.loads(shard_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            continue

        sig: list[tuple[str, str]] = []
        for entry in entries:
            if not isinstance(entry, dict) or "key" not in entry:
                continue
            raw_key = entry["key"]
            raw_ctx = entry.get("context") if "context" in entry else entry.get("category")
            raw_tgt = entry.get("target") if "target" in entry else entry.get("id")
            key = "" if raw_key is None else str(raw_key)
            ctx = "" if raw_ctx is None else str(raw_ctx)
            tgt = "" if raw_tgt is None else str(raw_tgt)
            sig.append((key, ctx))
            if tgt.strip():
                by_pair[(key, ctx)] = tgt
                by_key[key] = tgt

        chunk_id = str(data.get("chunk_id") or shard_file.stem)
        if data.get("status") == "qa_passed" and sig:
            passed_sigs[chunk_id] = tuple(sig)

    return by_pair, by_key, passed_sigs


def _extract_glossary_pairs(glossary_path: str | Path | None) -> list[tuple[str, str]]:
    if glossary_path is None:
        return []
    path = Path(glossary_path)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []

    pairs: list[tuple[str, str]] = []

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        for k, v in node.items():
            if str(k).startswith("_"):
                continue
            if isinstance(v, str) and v.strip():
                pairs.append((str(k), v))
            elif isinstance(v, dict):
                if isinstance(v.get("display_name"), str) and v["display_name"].strip():
                    pairs.append((str(k), v["display_name"]))
                else:
                    _walk(v)

    for section_name, section_val in data.items():
        if section_name in {"metadata", "potion_naming_rules"}:
            continue
        _walk(section_val)

    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for src, tgt in pairs:
        if src not in seen:
            seen.add(src)
            unique.append((src, tgt))
    return unique


def _match_glossary_hits(
    entries: list[dict[str, Any]],
    pairs: list[tuple[str, str]],
) -> dict[str, str]:
    if not pairs or not entries:
        return {}
    blob = "\n".join(str(e.get("source") or "") for e in entries).lower()
    hits: dict[str, str] = {}
    for src, tgt in pairs:
        src_l = src.strip().lower()
        if not src_l:
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(src_l)}(?![a-z0-9])", blob):
            hits[src] = tgt
    return hits


def _render_progress_md(progress: dict[str, Any]) -> str:
    total_keys = progress.get("total_keys", 0)
    translated_keys = progress.get("translated_keys", 0)
    percent = progress.get("percent", 0.0)
    chunks = progress.get("chunks", [])

    tier_stats: dict[str, list[int]] = {}
    for ch in chunks:
        t = ch["tier"]
        stat = tier_stats.setdefault(t, [0, 0])
        stat[0] += ch.get("translated_count", 0)
        stat[1] += ch.get("entry_count", 0)

    lines = [
        "# Localization Progress Dashboard",
        "",
        f"- **Overall**: `{translated_keys} / {total_keys}` keys translated (`{percent:.1f}%`)",
        f"- **Shards**: `{len(chunks)}` total (`{sum(1 for c in chunks if c['status'] == 'qa_passed')}` qa_passed)",
        f"- **Updated**: `{progress.get('updated_at', '')}`",
        "",
        "## Tier Breakdown",
        "",
    ]
    for tier, (done_cnt, all_cnt) in tier_stats.items():
        pct = (done_cnt / all_cnt * 100.0) if all_cnt else 0.0
        lines.append(f"- `{tier}`: {done_cnt}/{all_cnt} ({pct:.1f}%)")

    lines.extend([
        "",
        "## Shards",
        "",
        "| Chunk ID | Tier | Status | Translated | Words | Est. Tokens | Contexts |",
        "| --- | --- | --- | ---: | ---: | ---: | --- |",
    ])
    for ch in chunks:
        ctx_preview = ", ".join(ch.get("contexts", [])[:3])
        if len(ch.get("contexts", [])) > 3:
            ctx_preview += f" (+{len(ch['contexts']) - 3})"
        lines.append(
            f"| `{ch['chunk_id']}` | `{ch['tier']}` | `{ch['status']}` | "
            f"{ch.get('translated_count', 0)}/{ch.get('entry_count', 0)} | "
            f"{ch.get('word_count', 0)} | {ch.get('est_tokens', 0)} | {ctx_preview} |"
        )

    lines.extend([
        "",
        "## Resume Commands",
        "",
        "```bash",
        "python loc.py next <slug> --count 1",
        "python loc.py checkpoint <slug>",
        "python loc.py merge <slug> --partial",
        "python loc.py merge <slug>",
        "```",
        "",
    ])
    return "\n".join(lines)


def _refresh_progress_totals(progress: dict[str, Any]) -> dict[str, Any]:
    chunks = progress.get("chunks", [])
    total_keys = sum(int(c.get("entry_count", 0)) for c in chunks)
    translated_keys = sum(int(c.get("translated_count", 0)) for c in chunks)
    percent = round((translated_keys / total_keys * 100.0), 2) if total_keys else 0.0
    progress["total_keys"] = total_keys
    progress["translated_keys"] = translated_keys
    progress["percent"] = percent
    progress["updated_at"] = _utc_now_iso()
    return progress


def plan_and_split(
    master_path: str | Path,
    shards_dir: str | Path,
    progress_json_path: str | Path,
    progress_md_path: str | Path,
    max_words: int = 6000,
    preserve_existing: bool = True,
    glossary_path: str | Path | None = None,
    tier_keywords: dict[str, list[str] | tuple[str, ...]] | None = None,
) -> dict[str, Any]:
    """Plan tiered chunks and write resumable shard JSONs plus progress dashboards."""
    shards_path = Path(shards_dir)
    project_root = _infer_project_root(progress_json_path)
    by_pair: dict[tuple[str, str], str] = {}
    by_key: dict[str, str] = {}
    passed_sigs: dict[str, tuple[tuple[str, str], ...]] = {}

    if preserve_existing and shards_path.is_dir():
        by_pair, by_key, passed_sigs = _load_existing_shards(shards_path)

    plan = estimate_workload(master_path, max_words=max_words, tier_keywords=tier_keywords)
    glossary_pairs = _extract_glossary_pairs(glossary_path)
    shards_path.mkdir(parents=True, exist_ok=True)

    new_filenames: set[str] = set()
    progress_chunks: list[dict[str, Any]] = []

    for chunk in plan["chunks"]:
        chunk_id = chunk["id"]
        entries = chunk["entries"]

        if preserve_existing and (by_pair or by_key):
            for entry in entries:
                pair = (entry["key"], entry["context"])
                if pair in by_pair:
                    entry["target"] = by_pair[pair]
                elif entry["key"] in by_key:
                    entry["target"] = by_key[entry["key"]]

        translated_count = sum(1 for e in entries if str(e.get("target") or "").strip())
        empty_count = sum(
            1
            for e in entries
            if str(e.get("source") or "").strip() and not str(e.get("target") or "").strip()
        )
        entry_count = len(entries)
        sig = tuple((e["key"], e["context"]) for e in entries)

        if translated_count == 0 and empty_count > 0:
            status = "pending"
        elif empty_count == 0 and passed_sigs.get(chunk_id) == sig:
            status = "qa_passed"
        elif empty_count == 0 and translated_count == 0:
            status = "qa_passed" if passed_sigs.get(chunk_id) == sig else "pending"
        else:
            status = "in_progress"

        glossary_hits = _match_glossary_hits(entries, glossary_pairs)
        filename = f"{chunk_id}.json"
        new_filenames.add(filename)
        shard_file = shards_path / filename

        shard_payload = {
            "chunk_id": chunk_id,
            "tier": chunk["tier"],
            "status": status,
            "contexts": chunk["contexts"],
            "entry_count": entry_count,
            "translated_count": translated_count,
            "word_count": chunk["word_count"],
            "est_tokens": chunk["est_tokens"],
            "glossary_hits": glossary_hits,
            "entries": entries,
        }
        atomic_write_json(shard_file, shard_payload)

        progress_chunks.append({
            "chunk_id": chunk_id,
            "filename": filename,
            "path": to_portable_path(shard_file, project_root),
            "tier": chunk["tier"],
            "status": status,
            "contexts": chunk["contexts"],
            "entry_count": entry_count,
            "translated_count": translated_count,
            "word_count": chunk["word_count"],
            "est_tokens": chunk["est_tokens"],
            "glossary_hits": glossary_hits,
            "error_count": 0,
        })

    # Clean obsolete shard files from previous splits
    for existing_file in shards_path.glob("*.json"):
        if existing_file.name not in new_filenames:
            existing_file.unlink()

    progress = _refresh_progress_totals({
        "master_path": to_portable_path(master_path, project_root),
        "shards_dir": to_portable_path(shards_path, project_root),
        "chunks": progress_chunks,
    })
    atomic_write_json(progress_json_path, progress)
    atomic_write_text(progress_md_path, _render_progress_md(progress), encoding="utf-8")

    return progress


def get_next_chunks(progress_json_path: str | Path, count: int = 1) -> list[dict[str, Any]]:
    """Return the next unfinished chunks ordered P1 -> P2 -> P3."""
    if count <= 0:
        return []
    project_root = _infer_project_root(progress_json_path)
    progress = json.loads(Path(progress_json_path).read_text(encoding="utf-8-sig"))
    chunks = progress.get("chunks", [])
    pending = [
        (TIER_ORDER.get(ch.get("tier", "P3_story_extra"), 99), idx, ch)
        for idx, ch in enumerate(chunks)
        if ch.get("status") != "qa_passed"
    ]
    pending.sort(key=lambda item: (item[0], item[1]))
    results: list[dict[str, Any]] = []
    for _, _, ch in pending[:count]:
        ch_copy = dict(ch)
        raw_path = str(ch_copy.get("path", "") or "")
        if raw_path and not Path(raw_path).is_absolute():
            ch_copy["path"] = str((project_root / raw_path).resolve())
        results.append(ch_copy)
    return results


def checkpoint_chunk(
    chunk_path: str | Path,
    progress_json_path: str | Path,
    progress_md_path: str | Path,
    qa_profile: str = "generic",
    protected_speakers: frozenset[str] | set[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Validate a shard JSON, update its status, and refresh progress files."""
    shard_file = Path(chunk_path)
    data = json.loads(shard_file.read_text(encoding="utf-8-sig"))
    entries = data.get("entries", [])

    errors: list[str] = []
    translated_count = 0
    empty_count = 0

    for entry in entries:
        raw_key = entry.get("key")
        raw_source = entry.get("source") if "source" in entry else entry.get("en")
        raw_target = entry.get("target") if "target" in entry else entry.get("id")
        key = "" if raw_key is None else str(raw_key)
        source = "" if raw_source is None else str(raw_source)
        target = "" if raw_target is None else str(raw_target)

        has_target = bool(target.strip())
        if has_target:
            translated_count += 1
        elif source.strip():
            empty_count += 1

        row_errs = validate_entry(
            key,
            source,
            target,
            profile=qa_profile,
            allow_empty=True,
            protected_speakers=protected_speakers,
        )
        for err in row_errs:
            errors.append(f"{key!r}: {err}")

    if errors:
        status = "qa_failed"
    elif empty_count == 0:
        status = "qa_passed"
    elif translated_count > 0:
        status = "in_progress"
    else:
        status = "pending"

    data["status"] = status
    data["translated_count"] = translated_count
    data["error_count"] = len(errors)
    data["errors"] = errors
    atomic_write_json(shard_file, data)

    prog_path = Path(progress_json_path)
    project_root = _infer_project_root(prog_path)
    if prog_path.is_file():
        progress = json.loads(prog_path.read_text(encoding="utf-8-sig"))
    else:
        progress = {"shards_dir": to_portable_path(shard_file.parent, project_root), "chunks": []}

    chunk_id = str(data.get("chunk_id") or shard_file.stem)
    portable_shard = to_portable_path(shard_file, project_root)
    updated = False
    for ch in progress.get("chunks", []):
        existing_raw = str(ch.get("path", "") or "")
        existing_resolved = (
            Path(existing_raw).resolve()
            if existing_raw and Path(existing_raw).is_absolute()
            else ((project_root / existing_raw).resolve() if existing_raw else None)
        )
        if ch.get("chunk_id") == chunk_id or existing_resolved == shard_file.resolve():
            ch["status"] = status
            ch["translated_count"] = translated_count
            ch["error_count"] = len(errors)
            ch["path"] = portable_shard
            updated = True
            break

    if not updated:
        progress.setdefault("chunks", []).append({
            "chunk_id": chunk_id,
            "filename": shard_file.name,
            "path": portable_shard,
            "tier": data.get("tier", "P3_story_extra"),
            "status": status,
            "contexts": data.get("contexts", []),
            "entry_count": len(entries),
            "translated_count": translated_count,
            "word_count": data.get("word_count", 0),
            "est_tokens": data.get("est_tokens", 0),
            "glossary_hits": data.get("glossary_hits", {}),
            "error_count": len(errors),
        })

    _refresh_progress_totals(progress)
    atomic_write_json(prog_path, progress)
    atomic_write_text(progress_md_path, _render_progress_md(progress), encoding="utf-8")

    return {
        "chunk_id": chunk_id,
        "status": status,
        "entry_count": len(entries),
        "translated_count": translated_count,
        "empty_count": empty_count,
        "error_count": len(errors),
        "errors": errors,
    }


def merge_chunks(
    master_path: str | Path,
    shards_dir: str | Path,
    out_tsv: str | Path,
    partial: bool = False,
    qa_profile: str = "generic",
    protected_speakers: frozenset[str] | set[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Merge shard JSON translations back onto master_path order with QA validation."""
    master_rows = read_master_tsv(master_path)
    schema = detect_tsv_schema(master_path)

    shards_path = Path(shards_dir)
    if not shards_path.is_dir():
        raise FileNotFoundError(f"Shards directory not found: {shards_path}")

    shard_files = sorted(shards_path.glob("*.json"))
    if not shard_files:
        raise FileNotFoundError(f"No shard JSON files found in: {shards_path}")

    by_pair: dict[tuple[str, str], str] = {}
    by_key: dict[str, str] = {}

    for shard_file in shard_files:
        data = json.loads(shard_file.read_text(encoding="utf-8-sig"))
        for entry in data.get("entries", []):
            raw_key = entry["key"]
            raw_ctx = entry.get("context") if "context" in entry else entry.get("category")
            raw_tgt = entry.get("target") if "target" in entry else entry.get("id")
            key = "" if raw_key is None else str(raw_key)
            ctx = "" if raw_ctx is None else str(raw_ctx)
            tgt = "" if raw_tgt is None else str(raw_tgt)
            pair = (key, ctx)
            if pair in by_pair:
                raise ValueError(f"Duplicate entry across shards: {pair!r}")
            by_pair[pair] = tgt
            if key not in by_key or tgt.strip():
                by_key[key] = tgt

    merged_rows: list[dict[str, Any]] = []
    errors: list[str] = []
    translated = 0
    empty = 0

    for row in master_rows:
        key = row["key"]
        ctx = row.get("context", "")
        source = row.get("source", "")
        pair = (key, ctx)
        if pair in by_pair:
            target = by_pair[pair]
        elif key in by_key:
            target = by_key[key]
        else:
            target = row.get("target", "")

        if target.strip():
            translated += 1
        elif source.strip():
            empty += 1

        row_errs = validate_entry(
            key,
            source,
            target,
            profile=qa_profile,
            allow_empty=partial,
            protected_speakers=protected_speakers,
        )
        for err in row_errs:
            errors.append(f"{key!r}: {err}")

        merged_row = dict(row)
        merged_row["target"] = target
        merged_rows.append(merged_row)

    if errors:
        preview = "; ".join(errors[:5])
        suffix = f" (+{len(errors) - 5} more)" if len(errors) > 5 else ""
        raise ValueError(f"Merge QA validation failed ({len(errors)} fatal errors): {preview}{suffix}")

    write_master_tsv(out_tsv, merged_rows, schema=schema)
    return {
        "out_tsv": str(out_tsv),
        "schema": schema,
        "total": len(merged_rows),
        "translated": translated,
        "empty": empty,
        "error_count": 0,
        "errors": [],
    }
