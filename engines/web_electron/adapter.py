"""Electron / NW.js game adapter scaffold with REA-guided probe."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from engines.base import EngineAdapter


class WebElectronAdapter(EngineAdapter):
    """Scaffold adapter for Electron (app.asar) and NW.js (package.nw) games."""

    name = "electron-nwjs"

    def probe(self, game_dir: Path) -> dict[str, Any]:
        root = Path(game_dir).resolve()
        asar_path = root / "resources" / "app.asar"
        app_pkg = root / "resources" / "app" / "package.json"
        nw_pkg = root / "package.nw"
        loose_pkg = root / "package.json"

        bundles: list[str] = []
        for cand in (asar_path, app_pkg, nw_pkg, loose_pkg):
            if cand.exists():
                bundles.append(cand.relative_to(root).as_posix())

        return {
            "engine": self.name,
            "game_dir": str(root),
            "has_asar": asar_path.is_file(),
            "has_package_nw": nw_pkg.exists(),
            "has_unpacked_app": app_pkg.is_file(),
            "bundles": bundles,
            "rea_guidance": [
                "inspect_electron_fuses",
                "analyze_javascript_application",
                "inspect_artifact",
            ],
            "notes": [
                "Inspect Electron integrity fuses before modifying app.asar; check i18n JSON bundles inside app/.",
            ],
        }

    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, Any]]:
        raise NotImplementedError(
            "Electron/NW.js extraction requires unpacking app.asar or package.nw and locating "
            "the app's i18n/dialogue JS or JSON bundles. Run REA inspect_electron_fuses and "
            "analyze_javascript_application first."
        )

    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        raise NotImplementedError(
            "Electron/NW.js build requires game-specific bundle patching/repacking after verifying "
            "ASAR integrity fuse constraints."
        )
