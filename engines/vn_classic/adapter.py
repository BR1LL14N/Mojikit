"""Classic VN engines (KiriKiri/KAG, Artemis, TyranoBuilder) with loose .ks extract/build."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.config import load_project_config
from core.io_utils import atomic_write_text, read_text_smart
from core.qa import load_protected_speakers, validate_tsv_file
from core.schema import read_master_tsv, write_master_tsv
from engines.base import EngineAdapter, resolve_source_tsv, resolve_tag_profile

_TAG_STRIP_RE = re.compile(r"\[[^\]\r\n]*\]")


def _extract_ks_entries(rel_path: str, content: str) -> list[dict[str, str]]:
    """Extract dialogue/narration lines from loose KiriKiri/Tyrano .ks scenario scripts."""
    entries: list[dict[str, str]] = []
    in_iscript = False

    for lineno, raw_line in enumerate(content.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if "[iscript]" in lower or lower.startswith("@iscript"):
            in_iscript = True
            continue
        if "[endscript]" in lower or lower.startswith("@endscript"):
            in_iscript = False
            continue
        if in_iscript:
            continue
        if stripped.startswith(";") or stripped.startswith("*") or stripped.startswith("@"):
            continue
        # Skip pure command/tag-only lines such as [cm] or [bg storage=...]
        plain = _TAG_STRIP_RE.sub("", stripped).strip()
        if not plain:
            continue
        entries.append(
            {
                "key": f"ks:{rel_path}:{lineno}",
                "context": rel_path,
                "source": stripped,
                "target": "",
            }
        )
    return entries


class VnClassicAdapter(EngineAdapter):
    """Adapter for KiriKiri/KAG (.xp3), Artemis (.pfs), and TyranoBuilder (.ks)."""

    def __init__(self, engine_name: str = "kirikiri-kag") -> None:
        self.name = engine_name

    def probe(self, game_dir: Path) -> dict[str, Any]:
        root = Path(game_dir).resolve()
        archives: list[str] = []
        scripts: list[str] = []

        if root.is_dir():
            for ext in ("*.xp3", "*.pfs"):
                archives.extend(
                    p.relative_to(root).as_posix() for p in sorted(root.rglob(ext))
                )
            for ext in ("*.ks", "*.tjs", "*.ast"):
                scripts.extend(
                    p.relative_to(root).as_posix() for p in sorted(root.rglob(ext))
                )

        has_tyrano = (root / "tyrano").is_dir()
        detected_variant = (
            "tyranobuilder"
            if has_tyrano or any(s.lower().startswith("data/scenario/") for s in scripts)
            else ("artemis" if any(a.lower().endswith(".pfs") for a in archives) else "kirikiri-kag")
        )

        return {
            "engine": self.name,
            "detected_variant": detected_variant,
            "game_dir": str(root),
            "archives": archives,
            "scripts": scripts,
            "has_tyrano_dir": has_tyrano,
            "encoding_hint": "utf-8" if detected_variant == "tyranobuilder" else "cp932 (Shift-JIS) / utf-8",
            "rea_guidance": [
                "inspect_artifact",
                "extract_artifact",
            ],
            "notes": [
                "Supports loose .ks extract & partial-safe build when unpacked scenarios exist.",
                "Verify CP932 (Shift-JIS) vs UTF-8 encoding and preserve engine tag delimiters ([r], [p], @commands).",
            ],
        }

    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, Any]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()
        ks_files = sorted(root.rglob("*.ks")) if root.is_dir() else []
        if not ks_files:
            raise NotImplementedError(
                f"Extraction for '{self.name}' requires loose .ks scripts or unpacking engine archives "
                "(.xp3/.pfs). Use REA inspect_artifact / extract_artifact to unpack archives first."
            )

        existing: dict[tuple[str, str], str] = {}
        for cand in (proj / "data" / "id.tsv", proj / "data" / "target.tsv"):
            if cand.is_file():
                for row in read_master_tsv(cand):
                    if str(row.get("target") or "").strip():
                        existing[(row["key"], row.get("context", ""))] = row["target"]
                break

        entries: list[dict[str, Any]] = []
        for ks_path in ks_files:
            rel = ks_path.relative_to(root).as_posix()
            text, _enc = read_text_smart(ks_path)
            for rec in _extract_ks_entries(rel, text):
                prev = existing.get((rec["key"], rec["context"]))
                if prev:
                    rec["target"] = prev
                entries.append(rec)

        write_master_tsv(proj / "data" / "master_en.tsv", entries, schema="canonical")
        return entries

    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()
        ks_files = sorted(root.rglob("*.ks")) if root.is_dir() else []
        if not ks_files:
            raise NotImplementedError(
                f"Build for '{self.name}' requires loose .ks scenario scripts or an archive packer."
            )

        tsv_path = resolve_source_tsv(proj)
        profile = resolve_tag_profile(proj, default="kirikiri")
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
                f"{self.name} TSV QA failed for {tsv_path} ({report['error_count']} errors): {preview}"
            )

        rows = read_master_tsv(tsv_path)
        by_key = {r["key"]: str(r.get("target") or "") for r in rows}
        mappings: list[tuple[str, str]] = []

        for ks_path in ks_files:
            rel = ks_path.relative_to(root).as_posix()
            text, _enc = read_text_smart(ks_path)
            orig_lines = text.splitlines()
            out_lines: list[str] = []
            changed = False

            for lineno, raw_line in enumerate(orig_lines, start=1):
                key = f"ks:{rel}:{lineno}"
                tgt = by_key.get(key, "")
                if tgt.strip():
                    leading_ws = raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]
                    out_lines.append(f"{leading_ws}{tgt}")
                    changed = True
                else:
                    out_lines.append(raw_line)

            if changed or not partial:
                out_file = proj / "build" / rel
                atomic_write_text(out_file, "\n".join(out_lines) + "\n", encoding="utf-8")
                mappings.append((f"build/{rel}", rel))

        return mappings
