"""Unity Mono engine adapter (config-driven Managed IL patches + StreamingAssets TSV/JSON)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from core.config import load_project_config
from core.io_utils import atomic_write_text
from core.qa import load_protected_speakers, validate_tsv_file
from core.schema import read_master_tsv, write_master_tsv
from engines.base import EngineAdapter, resolve_source_tsv, resolve_tag_profile


def _find_unity_data_dirs(game_dir: Path) -> list[Path]:
    if not game_dir.is_dir():
        return []
    return sorted(
        (p for p in game_dir.iterdir() if p.is_dir() and p.name.lower().endswith("_data")),
        key=lambda p: p.name.lower(),
    )


def _load_unity_mono_config(project_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    cfg = load_project_config(project_dir)
    um_cfg = cfg.get("unity_mono")
    return cfg, (um_cfg if isinstance(um_cfg, dict) else {})


def _detect_data_dir_name(game_dir: Path, project_cfg: dict[str, Any], um_cfg: dict[str, Any]) -> str:
    configured = str(um_cfg.get("data_dir_name") or "").strip()
    if configured:
        return configured
    data_dirs = _find_unity_data_dirs(game_dir)
    if data_dirs:
        return data_dirs[0].name
    title = str(project_cfg.get("title") or "").strip()
    if title:
        return f"{title}_Data"
    return "Game_Data"


class UnityMonoAdapter(EngineAdapter):
    """Adapter for Unity Mono games (including Potion Craft)."""

    name = "unity-mono"

    def probe(self, game_dir: Path) -> dict[str, Any]:
        root = Path(game_dir).resolve()
        data_dirs = _find_unity_data_dirs(root)
        managed_dirs: list[str] = []
        streaming_dirs: list[str] = []
        assemblies: list[str] = []
        bundles: list[str] = []
        localization_files: list[str] = []

        for ddir in data_dirs:
            managed = ddir / "Managed"
            if managed.is_dir():
                managed_dirs.append(managed.relative_to(root).as_posix())
                for dll in sorted(managed.glob("*.dll")):
                    low = dll.name.lower()
                    if "assembly-csharp" in low or "scripts" in low or "potioncraft" in low:
                        assemblies.append(dll.relative_to(root).as_posix())

            streaming = ddir / "StreamingAssets"
            if streaming.is_dir():
                streaming_dirs.append(streaming.relative_to(root).as_posix())
                for bundle in sorted(streaming.rglob("*.bundle")):
                    bundles.append(bundle.relative_to(root).as_posix())
                for ext in ("*.tsv", "*.csv", "*.json"):
                    for loc in sorted(streaming.rglob(ext)):
                        rel = loc.relative_to(root).as_posix()
                        if "localization" in rel.lower() or "lang" in rel.lower():
                            localization_files.append(rel)

        return {
            "engine": self.name,
            "game_dir": str(root),
            "data_dirs": [d.relative_to(root).as_posix() for d in data_dirs],
            "managed_dirs": managed_dirs,
            "streaming_assets_dirs": streaming_dirs,
            "assemblies": assemblies,
            "bundles": bundles,
            "localization_files": localization_files,
            "notes": [
                "Unity Mono runtime detected; inspect Managed/*.dll and StreamingAssets/aa/*.bundle.",
            ],
        }

    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, Any]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()

        # Preserve Potion Craft's existing authoritative TSVs without mutating data/id.tsv or live game files
        if _is_potion_craft_project(proj):
            existing_tsv = None
            for cand in (proj / "data" / "id.tsv", proj / "data" / "id_template.tsv"):
                if cand.is_file():
                    existing_tsv = cand
                    break
            if existing_tsv is not None:
                return read_master_tsv(existing_tsv)
            raise NotImplementedError(
                "Potion Craft TSV not found; run games/potion-craft/tools/extract_localization.py "
                "against the game bundle to generate data/id_template.tsv."
            )

        # Generic Unity Mono: inspect loose StreamingAssets localization JSON/TSV if present
        probe_info = self.probe(root)
        records: list[dict[str, Any]] = []
        for rel_loc in probe_info["localization_files"]:
            fpath = root / rel_loc
            suffix = fpath.suffix.lower()
            if suffix == ".tsv":
                try:
                    records.extend(read_master_tsv(fpath))
                except ValueError:
                    continue
            elif suffix == ".json":
                try:
                    payload = json.loads(fpath.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    continue
                if isinstance(payload, dict):
                    for k, v in payload.items():
                        if isinstance(v, str) and v.strip():
                            records.append(
                                {
                                    "key": f"{rel_loc}#{k}",
                                    "context": rel_loc,
                                    "source": v,
                                    "target": "",
                                }
                            )

        if records:
            master_out = proj / "data" / "master_en.tsv"
            write_master_tsv(master_out, records, schema="canonical")
            return records

        raise NotImplementedError(
            "No loose StreamingAssets localization JSON/TSV found for Unity Mono target. "
            "Binary UnityFS bundles/resources.assets require a game-specific extractor "
            "(e.g. tools/extract_strings.py or REA inspect_artifact)."
        )

    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()
        cfg, um_cfg = _load_unity_mono_config(proj)
        tsv_path = resolve_source_tsv(proj)
        default_profile = str(um_cfg.get("default_tag_profile") or "unity_tmp")
        profile = resolve_tag_profile(proj, default=default_profile)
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
                f"TSV QA validation failed for {tsv_path} ({report['error_count']} errors): {preview}"
            )

        data_dir_name = _detect_data_dir_name(root, cfg, um_cfg)
        build_dir = proj / "build"
        build_dir.mkdir(parents=True, exist_ok=True)

        mappings: list[tuple[str, str]] = []
        raw_patches = um_cfg.get("managed_patches")
        if isinstance(raw_patches, list):
            for entry in raw_patches:
                if not isinstance(entry, dict):
                    continue
                src_rel = str(entry.get("source") or "").replace("\\", "/").strip()
                tgt_rel = str(entry.get("target") or "").replace("\\", "/").strip()
                if not src_rel or not tgt_rel:
                    raise ValueError(f"Invalid unity_mono.managed_patches entry in game.json: {entry!r}")
                src_abs = (proj / src_rel).resolve()
                if not src_abs.is_relative_to(proj):
                    raise ValueError(f"Managed patch source escapes project directory: {src_rel!r}")
                if not src_abs.is_file():
                    raise FileNotFoundError(
                        f"Missing pre-built managed patch artifact: {src_abs}"
                    )
                mappings.append((src_rel, f"{data_dir_name}/{tgt_rel.lstrip('/')}"))

        stage_tsv_as = str(um_cfg.get("stage_tsv_as") or "").replace("\\", "/").strip()
        loc_target = str(um_cfg.get("localization_target") or "").replace("\\", "/").strip()
        if stage_tsv_as or loc_target:
            rel_stage = stage_tsv_as or f"build/{tsv_path.name}"
            staged_tsv = (proj / rel_stage).resolve()
            if not staged_tsv.is_relative_to(proj):
                raise ValueError(f"unity_mono.stage_tsv_as escapes project directory: {rel_stage!r}")
            staged_tsv.parent.mkdir(parents=True, exist_ok=True)
            if tsv_path.resolve() != staged_tsv:
                content = tsv_path.read_text(encoding="utf-8-sig")
                atomic_write_text(staged_tsv, content, encoding="utf-8")
            rel_target = loc_target or f"StreamingAssets/Localization/{tsv_path.name}"
            mappings.append((rel_stage, f"{data_dir_name}/{rel_target.lstrip('/')}"))
            return mappings

        staged_loc_dir = build_dir / "Localization"
        staged_loc_dir.mkdir(parents=True, exist_ok=True)
        staged_tsv = staged_loc_dir / tsv_path.name
        shutil.copy2(tsv_path, staged_tsv)
        mappings.append(
            (
                f"build/Localization/{tsv_path.name}",
                f"{data_dir_name}/StreamingAssets/Localization/{tsv_path.name}",
            )
        )
        return mappings
