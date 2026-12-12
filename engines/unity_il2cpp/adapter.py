"""Unity IL2CPP engine adapter scaffold with REA-guided probe."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from engines.base import EngineAdapter


class UnityIl2CppAdapter(EngineAdapter):
    """Scaffold adapter for Unity IL2CPP games (GameAssembly.dll + global-metadata.dat)."""

    name = "unity-il2cpp"

    def probe(self, game_dir: Path) -> dict[str, Any]:
        root = Path(game_dir).resolve()
        has_game_assembly = any(
            p.is_file() and p.name.lower() == "gameassembly.dll"
            for p in root.iterdir()
        ) if root.is_dir() else False

        metadata_files = sorted(
            p.relative_to(root).as_posix()
            for p in root.rglob("global-metadata.dat")
        ) if root.is_dir() else []

        catalogs = sorted(
            p.relative_to(root).as_posix()
            for p in root.rglob("catalog.json")
        ) if root.is_dir() else []

        bundles = sorted(
            p.relative_to(root).as_posix()
            for p in root.rglob("*.bundle")
        ) if root.is_dir() else []

        return {
            "engine": self.name,
            "game_dir": str(root),
            "has_game_assembly": has_game_assembly,
            "has_global_metadata": bool(metadata_files),
            "metadata_files": metadata_files,
            "addressable_catalogs": catalogs,
            "bundles": bundles,
            "rea_guidance": [
                "inspect_il2cpp_metadata",
                "inspect_artifact",
                "inspect_binary_hardening",
            ],
            "notes": [
                "IL2CPP compiles C# to native GameAssembly.dll; Mono.Cecil IL patching is unavailable.",
                "Inspect Addressables/bundles or use BepInEx IL2CPP / native hook + font atlas verification.",
            ],
        }

    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, Any]]:
        raise NotImplementedError(
            "Unity IL2CPP extraction requires per-game asset/bundle inspection. "
            "Use REA (inspect_il2cpp_metadata / inspect_artifact) on GameAssembly.dll, "
            "global-metadata.dat, and StreamingAssets/*.bundle to write a game-specific extractor."
        )

    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        raise NotImplementedError(
            "Unity IL2CPP build requires a game-specific asset repacker or BepInEx IL2CPP plugin. "
            "Stage built artifacts inside project_dir/build/ before deploying."
        )
