"""Canonical localization schema, Ruling 4 header alias compatibility, and project path resolution."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.config import DEFAULT_GAMES_ROOT, WORKSPACE_ROOT, load_project_config, resolve_games_root, resolve_project_file
from core.io_utils import atomic_write_text, escape_tsv_field, read_text_smart, unescape_tsv_field

CANONICAL_HEADER = ("key", "context", "source", "target")
POTION_CRAFT_HEADER = ("key", "category", "en", "id")
OPTIONAL_COLUMNS = ("speaker", "note", "meta")

_SCHEMA_ALIASES = {
    "canonical": "canonical",
    "canonical_tsv": "canonical",
    "potion-craft": "potion-craft",
    "potion_craft": "potion-craft",
    "potion_craft_tsv": "potion-craft",
}


def normalize_schema_name(schema: str) -> str:
    """Normalize schema identifiers to 'canonical' or 'potion-craft'."""
    key = (schema or "canonical").strip().lower()
    if key not in _SCHEMA_ALIASES:
        raise ValueError(f"Unsupported TSV schema {schema!r}; expected 'canonical' or 'potion-craft'")
    return _SCHEMA_ALIASES[key]


def detect_tsv_schema(path: str | Path) -> str:
    """Detect whether a TSV file uses canonical or legacy 4-column (key/category/en/id) headers."""
    text, _ = read_text_smart(path)
    first_line = text.splitlines()[0] if text.splitlines() else ""
    cols = tuple(first_line.split("\t"))
    if cols[:4] == CANONICAL_HEADER:
        return "canonical"
    if cols[:4] == POTION_CRAFT_HEADER:
        return "potion-craft"
    raise ValueError(
        f"Unrecognized TSV header in {path}: {first_line!r} "
        f"(expected 'key\\tcontext\\tsource\\ttarget' or 'key\\tcategory\\ten\\tid')"
    )


def _parse_header(cols: list[str]) -> tuple[str, list[str]]:
    if tuple(cols[:4]) == CANONICAL_HEADER:
        return "canonical", cols[4:]
    if tuple(cols[:4]) == POTION_CRAFT_HEADER:
        return "potion-craft", cols[4:]
    raise ValueError(
        f"Invalid TSV header {cols!r}; expected {CANONICAL_HEADER!r} or {POTION_CRAFT_HEADER!r}"
    )


def read_master_tsv(path: str | Path) -> list[dict[str, Any]]:
    """Read canonical or legacy 4-column TSV into normalized record dicts."""
    text, _ = read_text_smart(path)
    lines = text.splitlines()
    if not lines:
        return []

    header_cols = lines[0].split("\t")
    _, extra_cols = _parse_header(header_cols)
    expected_len = len(header_cols)

    records: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(lines[1:], start=2):
        if not raw_line:
            continue
        cols = raw_line.split("\t")
        if len(cols) != expected_len:
            raise ValueError(
                f"{path}:{line_no}: expected {expected_len} tab-separated columns, got {len(cols)}"
            )
        record: dict[str, Any] = {
            "key": unescape_tsv_field(cols[0]),
            "context": unescape_tsv_field(cols[1]),
            "source": unescape_tsv_field(cols[2]),
            "target": unescape_tsv_field(cols[3]),
        }
        for idx, col_name in enumerate(extra_cols, start=4):
            val = unescape_tsv_field(cols[idx])
            if col_name == "meta" and val:
                try:
                    record["meta"] = json.loads(val)
                except ValueError:
                    record["meta"] = val
            elif val:
                record[col_name] = val
        records.append(record)
    return records


def write_master_tsv(
    path: str | Path,
    rows: list[dict[str, Any]],
    schema: str = "canonical",
) -> None:
    """Write normalized localization rows atomically using canonical or potion-craft headers."""
    norm_schema = normalize_schema_name(schema)
    header = CANONICAL_HEADER if norm_schema == "canonical" else POTION_CRAFT_HEADER

    extra_cols: list[str] = []
    if norm_schema == "canonical":
        for opt in OPTIONAL_COLUMNS:
            if any(row.get(opt) not in (None, "", {}) for row in rows):
                extra_cols.append(opt)

    lines = ["\t".join((*header, *extra_cols))]
    for row in rows:
        raw_key = row["key"]
        raw_context = row["context"] if "context" in row else row.get("category", "")
        raw_source = row["source"] if "source" in row else row.get("en", "")
        raw_target = row["target"] if "target" in row else row.get("id", "")
        key = "" if raw_key is None else str(raw_key)
        context = "" if raw_context is None else str(raw_context)
        source = "" if raw_source is None else str(raw_source)
        target = "" if raw_target is None else str(raw_target)
        cols = [
            escape_tsv_field(key),
            escape_tsv_field(context),
            escape_tsv_field(source),
            escape_tsv_field(target),
        ]
        for opt in extra_cols:
            val = row.get(opt, "")
            if opt == "meta" and isinstance(val, (dict, list)):
                val_str = json.dumps(val, ensure_ascii=False)
            elif val is None:
                val_str = ""
            else:
                val_str = str(val)
            cols.append(escape_tsv_field(val_str))
        lines.append("\t".join(cols))

    atomic_write_text(path, "\n".join(lines) + "\n", encoding="utf-8")


def find_project_paths(
    slug_or_dir: str | Path,
    games_root: str | Path | None = None,
) -> dict[str, Any]:
    """Resolve standard workspace paths for a project slug or project directory."""
    root = resolve_games_root(games_root)
    candidate = Path(slug_or_dir)

    if candidate.is_dir():
        game_dir = candidate.resolve()
    elif "/" in str(slug_or_dir) or "\\" in str(slug_or_dir) or candidate.is_absolute():
        game_dir = candidate.resolve()
    else:
        game_dir = (root / str(slug_or_dir)).resolve()

    if not game_dir.is_dir():
        raise FileNotFoundError(f"Project directory not found: {game_dir}")

    game_json_path = game_dir / "game.json"
    local_json_path = game_dir / "game.local.json"
    config = load_project_config(game_dir)

    files_cfg = config.get("files") if isinstance(config.get("files"), dict) else {}

    if "master_tsv" in files_cfg:
        master_tsv = resolve_project_file(game_dir, files_cfg["master_tsv"])
    elif isinstance(files_cfg.get("master"), str) and files_cfg["master"].lower().endswith(".tsv"):
        master_tsv = resolve_project_file(game_dir, files_cfg["master"])
    elif (game_dir / "data" / "master_en.tsv").is_file():
        master_tsv = (game_dir / "data" / "master_en.tsv").resolve()
    elif isinstance(files_cfg.get("template"), str):
        master_tsv = resolve_project_file(game_dir, files_cfg["template"])
    elif (game_dir / "data" / "id_template.tsv").is_file():
        master_tsv = (game_dir / "data" / "id_template.tsv").resolve()
    else:
        master_tsv = (game_dir / "data" / "master_en.tsv").resolve()

    if isinstance(files_cfg.get("translation"), str):
        target_tsv = resolve_project_file(game_dir, files_cfg["translation"])
    else:
        locale = str(config.get("target_locale") or "id")
        target_tsv = (game_dir / "data" / f"{locale}.tsv").resolve()

    shards_dir = resolve_project_file(game_dir, files_cfg.get("shards_dir", "data/shards"))
    progress_json = (game_dir / "state" / "progress.json").resolve()
    progress_md = (game_dir / "PROGRESS.md").resolve()
    glossary_json = resolve_project_file(game_dir, files_cfg.get("glossary", "data/glossary.json"))

    return {
        "game_dir": game_dir,
        "game_json": game_json_path,
        "local_json": local_json_path,
        "master_tsv": master_tsv,
        "target_tsv": target_tsv,
        "shards_dir": shards_dir,
        "progress_json": progress_json,
        "progress_md": progress_md,
        "glossary_json": glossary_json,
        "tag_profile": str(config.get("tag_profile") or "generic"),
        "source_schema": str(config.get("source_schema") or ""),
        "config": config,
    }
