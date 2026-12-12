"""Base interface and shared helpers for engine localization adapters."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


def resolve_target_locale(project_dir: str | Path, default: str = "id") -> str:
    """Read target_locale from project game.json (default: 'id')."""
    game_json = Path(project_dir) / "game.json"
    if game_json.is_file():
        try:
            cfg = json.loads(game_json.read_text(encoding="utf-8-sig"))
            loc = str(cfg.get("target_locale") or "").strip().lower()
            if loc:
                return loc
        except (OSError, ValueError):
            pass
    return default


def resolve_source_tsv(project_dir: str | Path) -> Path:
    """Resolve the active localization TSV for a project."""
    proj = Path(project_dir).resolve()
    game_json = proj / "game.json"
    candidates: list[Path] = []
    locale = "id"

    if game_json.is_file():
        try:
            cfg = json.loads(game_json.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            cfg = {}
        files_cfg = cfg.get("files") if isinstance(cfg.get("files"), dict) else {}
        if isinstance(files_cfg.get("translation"), str):
            candidates.append(proj / files_cfg["translation"])
        locale = str(cfg.get("target_locale") or "id").strip().lower() or "id"

    candidates.extend(
        [
            proj / "data" / f"{locale}.tsv",
            proj / "data" / "id.tsv",
            proj / "data" / "target.tsv",
            proj / "data" / "master_en.tsv",
        ]
    )

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()

    tried = ", ".join(str(c) for c in candidates)
    raise FileNotFoundError(f"No localization TSV found in {proj} (checked: {tried})")


def resolve_tag_profile(project_dir: str | Path, default: str = "generic") -> str:
    """Read tag_profile from project game.json, falling back to default."""
    game_json = Path(project_dir) / "game.json"
    if game_json.is_file():
        try:
            cfg = json.loads(game_json.read_text(encoding="utf-8-sig"))
            profile = str(cfg.get("tag_profile") or "").strip()
            if profile:
                return profile
        except (OSError, ValueError):
            pass
    return default


class EngineAdapter(ABC):
    """Abstract base class for read-only probe, string extraction, and partial-safe runtime build."""

    name: str = "base"

    @abstractmethod
    def probe(self, game_dir: Path) -> dict[str, Any]:
        """Inspect game_dir (read-only) and return engine capabilities, archives, and notes."""

    @abstractmethod
    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, Any]]:
        """Extract canonical localization entries [{key, context, source, target}] into project_dir."""

    @abstractmethod
    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        """Build runtime patch artifacts in project_dir/build and return [(local_rel, game_rel), ...]."""
