"""Godot engine adapter with PCK probe and loose CSV/Gettext PO extract + partial-safe build."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

from core.interchange import _format_po_field, parse_po_text
from core.io_utils import atomic_write_text, read_text_smart
from core.qa import load_protected_speakers, validate_tsv_file
from core.schema import read_master_tsv, write_master_tsv
from core.config import load_project_config
from engines.base import (
    EngineAdapter,
    resolve_source_tsv,
    resolve_tag_profile,
    resolve_target_locale,
)


def _find_loose_catalogs(root: Path) -> tuple[list[Path], list[Path]]:
    if not root.is_dir():
        return [], []
    csv_files = sorted(
        p for p in root.rglob("*.csv") if not p.relative_to(root).as_posix().startswith("build/")
    )
    po_files = sorted(
        p
        for ext in ("*.po", "*.pot")
        for p in root.rglob(ext)
        if not p.relative_to(root).as_posix().startswith("build/")
    )
    return csv_files, po_files


def _pick_source_column(headers: list[str], source_locale: str = "en") -> int:
    lowered = [h.strip().lower() for h in headers]
    for cand in (source_locale.lower(), "en", "en_us", "english", "source"):
        if cand in lowered:
            return lowered.index(cand)
    return 1 if len(headers) > 1 else 0


def _read_existing_targets(project_dir: Path) -> dict[tuple[str, str], str]:
    targets: dict[tuple[str, str], str] = {}
    for cand in (project_dir / "data" / "id.tsv", project_dir / "data" / "target.tsv"):
        if cand.is_file():
            for row in read_master_tsv(cand):
                tgt = str(row.get("target") or "")
                if tgt.strip():
                    targets[(row["key"], row.get("context", ""))] = tgt
            break
    return targets


class GodotAdapter(EngineAdapter):
    """Adapter for Godot (.pck probe; full extract/build on unpacked CSV & Gettext PO catalogs)."""

    name = "godot"

    def probe(self, game_dir: Path) -> dict[str, Any]:
        root = Path(game_dir).resolve()
        pcks: list[str] = []
        translations: list[str] = []
        has_project_godot = False

        if root.is_dir():
            pcks = sorted(p.relative_to(root).as_posix() for p in root.rglob("*.pck"))
            for ext in ("*.translation", "*.po", "*.pot", "*.csv"):
                translations.extend(p.relative_to(root).as_posix() for p in root.rglob(ext))
            translations = sorted(translations)
            has_project_godot = (root / "project.godot").is_file()

        return {
            "engine": self.name,
            "game_dir": str(root),
            "has_pck": bool(pcks),
            "pck_files": pcks,
            "has_project_godot": has_project_godot,
            "translation_files": translations,
            "rea_guidance": [
                "inspect_artifact",
                "extract_artifact",
            ],
            "notes": [
                "Supports extracting & building loose Godot CSV and Gettext .po/.pot catalogs.",
                "Binary .translation/.pck-only releases require unpacking .pck or inspecting via REA first.",
            ],
        }

    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, Any]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()
        csv_files, po_files = _find_loose_catalogs(root)
        if not csv_files and not po_files:
            raise NotImplementedError(
                "Extraction for 'godot' requires loose CSV or Gettext .po/.pot localization files "
                "(no loose catalogs found; binary .pck/.translation must be unpacked first)."
            )

        existing = _read_existing_targets(proj)
        locale = resolve_target_locale(proj, default="id")
        entries: list[dict[str, Any]] = []

        for csv_path in csv_files:
            rel = csv_path.relative_to(root).as_posix()
            text, _ = read_text_smart(csv_path)
            reader = list(csv.reader(io.StringIO(text)))
            if not reader:
                continue
            headers = reader[0]
            src_idx = _pick_source_column(headers)
            tgt_idx = headers.index(locale) if locale in headers else None
            for row_idx, row in enumerate(reader[1:], start=1):
                if src_idx >= len(row):
                    continue
                src_val = row[src_idx]
                if not src_val.strip():
                    continue
                key_id = row[0] if row else str(row_idx)
                key = f"csv:{rel}#{row_idx}#{key_id}"
                tgt_val = existing.get((key, rel), "")
                if not tgt_val and tgt_idx is not None and tgt_idx < len(row):
                    tgt_val = row[tgt_idx]
                entries.append(
                    {
                        "key": key,
                        "context": rel,
                        "source": src_val,
                        "target": tgt_val,
                    }
                )

        for po_path in po_files:
            rel = po_path.relative_to(root).as_posix()
            text, _ = read_text_smart(po_path)
            for idx, item in enumerate(parse_po_text(text), start=1):
                src_val = item["msgid"]
                if not src_val.strip():
                    continue
                key_id = item["msgctxt"] or str(idx)
                key = f"po:{rel}#{idx}#{key_id}"
                tgt_val = existing.get((key, rel), "") or item.get("msgstr", "")
                entries.append(
                    {
                        "key": key,
                        "context": rel,
                        "source": src_val,
                        "target": tgt_val,
                    }
                )

        master_out = proj / "data" / "master_en.tsv"
        write_master_tsv(master_out, entries, schema="canonical")
        return entries

    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()
        csv_files, po_files = _find_loose_catalogs(root)
        if not csv_files and not po_files:
            raise NotImplementedError(
                "Build for 'godot' requires loose CSV or .po/.pot catalogs to stage translations."
            )

        tsv_path = resolve_source_tsv(proj)
        profile = resolve_tag_profile(proj, default="generic")
        locale = resolve_target_locale(proj, default="id")
        cfg = load_project_config(proj)
        protected = load_protected_speakers(cfg, proj / "data" / "glossary.json")

        report = validate_tsv_file(
            tsv_path,
            profile=profile,
            allow_empty=partial,
            protected_speakers=protected,
        )
        if report["error_count"] > 0:
            preview = "; ".join(report["errors"][:5])
            raise ValueError(
                f"Godot TSV QA failed for {tsv_path} ({report['error_count']} errors): {preview}"
            )

        rows = read_master_tsv(tsv_path)
        by_key = {r["key"]: str(r.get("target") or "") for r in rows}
        mappings: list[tuple[str, str]] = []

        for csv_path in csv_files:
            rel = csv_path.relative_to(root).as_posix()
            text, _ = read_text_smart(csv_path)
            parsed_rows = list(csv.reader(io.StringIO(text)))
            if not parsed_rows:
                continue
            headers = list(parsed_rows[0])
            src_idx = _pick_source_column(headers)
            if locale in headers:
                tgt_idx = headers.index(locale)
            else:
                headers.append(locale)
                tgt_idx = len(headers) - 1

            out_table: list[list[str]] = [headers]
            for row_idx, row in enumerate(parsed_rows[1:], start=1):
                new_row = list(row)
                while len(new_row) < len(headers):
                    new_row.append("")
                key_id = row[0] if row else str(row_idx)
                key = f"csv:{rel}#{row_idx}#{key_id}"
                src_val = row[src_idx] if src_idx < len(row) else ""
                tgt_val = by_key.get(key, "")
                # Partial-safe fallback: use target when non-empty, else fall back to source
                new_row[tgt_idx] = tgt_val if tgt_val.strip() else src_val
                out_table.append(new_row)

            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n")
            writer.writerows(out_table)
            out_file = proj / "build" / rel
            atomic_write_text(out_file, buf.getvalue(), encoding="utf-8")
            mappings.append((f"build/{rel}", rel))

        for po_path in po_files:
            rel = po_path.relative_to(root).as_posix()
            text, _ = read_text_smart(po_path)
            po_items = parse_po_text(text)
            lines = [
                'msgid ""',
                'msgstr ""',
                f'"Language: {locale}\\n"',
                '"Content-Type: text/plain; charset=UTF-8\\n"',
                "",
            ]
            for idx, item in enumerate(po_items, start=1):
                src_val = item["msgid"]
                if not src_val.strip():
                    continue
                key_id = item["msgctxt"] or str(idx)
                key = f"po:{rel}#{idx}#{key_id}"
                tgt_val = by_key.get(key, "")
                if item["msgctxt"]:
                    lines.extend(_format_po_field("msgctxt", item["msgctxt"]))
                lines.extend(_format_po_field("msgid", src_val))
                lines.extend(_format_po_field("msgstr", tgt_val if tgt_val.strip() else item.get("msgstr", "")))
                lines.append("")

            out_rel = rel if rel.lower().endswith(".po") else f"{rel[:-4]}_{locale}.po"
            out_file = proj / "build" / out_rel
            atomic_write_text(out_file, "\n".join(lines), encoding="utf-8")
            mappings.append((f"build/{out_rel}", out_rel))

        return mappings
