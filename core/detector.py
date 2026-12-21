"""Read-only game engine detector and project scaffolder."""

from __future__ import annotations

import json
import os
import re
from collections import deque
from pathlib import Path
from typing import Any

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = WORKSPACE_ROOT / "templates"
DEFAULT_GAMES_ROOT = WORKSPACE_ROOT / "games"

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

_SKIP_WRAPPER_DIRS = {
    "__pycache__",
    "__macosx",
    ".git",
    ".svn",
    "backup",
    "codex",
    "crack",
    "crack backup",
    "directx",
    "node_modules",
    "redist",
    "_commonredist",
}

_INTERNAL_ENGINE_DIRS = {
    "binaries",
    "content",
    "engine",
    "managed",
    "monobleedingedge",
    "paks",
    "plugins",
    "renpy",
    "resources",
    "streamingassets",
    "tyrano",
    "www",
}

_HELPER_EXE_PREFIXES = (
    "unitycrashhandler",
    "crashpad_handler",
    "notification_helper",
    "unins",
    "dxsetup",
    "vc_redist",
)

_SCRIPT_EXTENSIONS = {
    ".asar",
    ".bundle",
    ".ks",
    ".locres",
    ".pak",
    ".pck",
    ".pfs",
    ".rgss2a",
    ".rgss3a",
    ".rgssad",
    ".rpa",
    ".rpy",
    ".rpyc",
    ".rvdata",
    ".rvdata2",
    ".rxdata",
    ".utoc",
    ".xp3",
}

_SCRIPT_FILENAMES = {
    "assembly-csharp.dll",
    "catalog.json",
    "gameassembly.dll",
    "global-metadata.dat",
    "package.nw",
    "param.pak",
    "project.godot",
    "script.pak",
    "system.json",
}

_FONT_EXTENSIONS = {".otf", ".ttc", ".ttf", ".ufont", ".woff", ".woff2"}

_TAG_PROFILE_MAP = {
    "unity-mono": "unity_tmp",
    "unity-il2cpp": "unity_tmp",
    "renpy": "renpy",
    "rpgmaker-mv-mz": "rpgmaker",
    "rpgmaker-classic": "rpgmaker",
    "kirikiri-kag": "kirikiri",
    "lucasystem": "lucasystem",
    "unreal": "unreal",
    "godot": "generic",
}


def _iter_children(directory: Path) -> list[Path]:
    try:
        return sorted(directory.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []


def _find_child_ci(directory: Path, name_lower: str) -> Path | None:
    for child in _iter_children(directory):
        if child.name.lower() == name_lower:
            return child
    return None


def _has_ext_in_dir(directory: Path, exts: set[str]) -> bool:
    for child in _iter_children(directory):
        if child.is_file() and child.suffix.lower() in exts:
            return True
    return False


def _find_unity_data_dirs(root: Path) -> list[Path]:
    return [
        child
        for child in _iter_children(root)
        if child.is_dir() and child.name.lower().endswith("_data")
    ]


def _detect_engine_at_root(root: Path) -> str:
    """Inspect a single candidate root directory without descending into wrappers."""
    unity_data_dirs = _find_unity_data_dirs(root)

    # 1. Unity IL2CPP (wins over Managed/ if both exist)
    if _find_child_ci(root, "gameassembly.dll") is not None:
        return "unity-il2cpp"
    for data_dir in unity_data_dirs:
        il2cpp_dir = _find_child_ci(data_dir, "il2cpp_data")
        if il2cpp_dir is not None and il2cpp_dir.is_dir():
            meta_dir = _find_child_ci(il2cpp_dir, "metadata")
            if meta_dir is not None and _find_child_ci(meta_dir, "global-metadata.dat") is not None:
                return "unity-il2cpp"

    # 2. Unity Mono
    if _find_child_ci(root, "unityplayer.dll") is not None:
        return "unity-mono"
    for data_dir in unity_data_dirs:
        managed = _find_child_ci(data_dir, "managed")
        if managed is not None and managed.is_dir():
            return "unity-mono"

    # 3. Ren'Py
    renpy_dir = _find_child_ci(root, "renpy")
    if renpy_dir is not None and renpy_dir.is_dir():
        return "renpy"
    game_sub = _find_child_ci(root, "game")
    if game_sub is not None and game_sub.is_dir():
        if _has_ext_in_dir(game_sub, {".rpa", ".rpyc", ".rpy"}):
            return "renpy"

    # 4. RPG Maker MV / MZ
    www_dir = _find_child_ci(root, "www")
    if www_dir is not None and www_dir.is_dir():
        www_data = _find_child_ci(www_dir, "data")
        if www_data is not None and _find_child_ci(www_data, "system.json") is not None:
            return "rpgmaker-mv-mz"
    data_dir = _find_child_ci(root, "data")
    if data_dir is not None and data_dir.is_dir():
        if _find_child_ci(data_dir, "system.json") is not None:
            return "rpgmaker-mv-mz"

    # 5. RPG Maker Classic (XP / VX / VX Ace)
    for rgss_name in ("game.rgss3a", "game.rgss2a", "game.rgssad"):
        if _find_child_ci(root, rgss_name) is not None:
            return "rpgmaker-classic"

    # 6. TyranoBuilder (check before Electron/NW.js since Tyrano can wrap in Electron/NW)
    tyrano_dir = _find_child_ci(root, "tyrano")
    if tyrano_dir is not None and tyrano_dir.is_dir():
        return "tyranobuilder"
    if data_dir is not None and data_dir.is_dir():
        scenario_dir = _find_child_ci(data_dir, "scenario")
        if scenario_dir is not None and scenario_dir.is_dir() and _has_ext_in_dir(scenario_dir, {".ks"}):
            return "tyranobuilder"

    # 7. KiriKiri / KAG
    if _has_ext_in_dir(root, {".xp3"}):
        return "kirikiri-kag"

    # 8. Artemis Engine
    if _has_ext_in_dir(root, {".pfs"}):
        return "artemis"

    # 9. Godot
    if _find_child_ci(root, "project.godot") is not None:
        return "godot"
    if _has_ext_in_dir(root, {".pck"}):
        has_exe = any(
            child.is_file() and child.suffix.lower() in {".exe", ".x86_64", ".arm64"}
            for child in _iter_children(root)
        )
        if has_exe:
            return "godot"

    # 9.5. LucaSystem / PROTOTYPE (files/SCRIPT.PAK + files/PARAM.PAK)
    files_dir = _find_child_ci(root, "files")
    if files_dir is not None and files_dir.is_dir():
        script_pak = _find_child_ci(files_dir, "script.pak")
        param_pak = _find_child_ci(files_dir, "param.pak")
        if script_pak is not None and param_pak is not None:
            return "lucasystem"

    # 9.6. Unreal Engine 4 / 5 (Engine/ + <Project>/Content/Paks/*.pak or *.utoc)
    engine_dir = _find_child_ci(root, "engine")
    if engine_dir is not None and engine_dir.is_dir():
        has_ue_paks = False
        for child in _iter_children(root):
            if not child.is_dir() or child.name.lower() == "engine":
                continue
            content_dir = _find_child_ci(child, "content")
            if content_dir is not None and content_dir.is_dir():
                paks_dir = _find_child_ci(content_dir, "paks")
                if paks_dir is not None and paks_dir.is_dir():
                    if _has_ext_in_dir(paks_dir, {".pak", ".utoc"}):
                        has_ue_paks = True
                        break
        if has_ue_paks:
            return "unreal"
        eng_bin = _find_child_ci(engine_dir, "binaries")
        eng_cfg = _find_child_ci(engine_dir, "config")
        if eng_bin is not None and eng_bin.is_dir() and eng_cfg is not None and eng_cfg.is_dir():
            return "unreal"

    # 10. Electron / NW.js
    if _find_child_ci(root, "package.nw") is not None:
        return "electron-nwjs"
    resources_dir = _find_child_ci(root, "resources")
    if resources_dir is not None and resources_dir.is_dir():
        if _find_child_ci(resources_dir, "app.asar") is not None:
            return "electron-nwjs"
        app_dir = _find_child_ci(resources_dir, "app")
        if app_dir is not None and app_dir.is_dir():
            if _find_child_ci(app_dir, "package.json") is not None:
                return "electron-nwjs"

    return "unknown"


def _score_candidate(root: Path, engine: str) -> tuple[int, int]:
    """Rank candidate game roots at the same wrapper depth."""
    has_exe = any(
        child.is_file()
        and child.suffix.lower() == ".exe"
        and not child.stem.lower().startswith(_HELPER_EXE_PREFIXES)
        for child in _iter_children(root)
    )
    is_il2cpp_bonus = 1 if engine == "unity-il2cpp" else 0
    return (1 if has_exe else 0, is_il2cpp_bonus)


def _resolve_game_root(base_dir: Path, max_depth: int = 3) -> tuple[Path, str]:
    """Resolve nested wrapper directories up to max_depth to find the actual game root."""
    queue: deque[tuple[Path, int]] = deque([(base_dir, 0)])
    current_depth = 0
    matches: list[tuple[tuple[int, int], Path, str]] = []

    while queue:
        cand, depth = queue.popleft()
        if depth > current_depth:
            if matches:
                break
            current_depth = depth

        engine = _detect_engine_at_root(cand)
        if engine != "unknown":
            matches.append((_score_candidate(cand, engine), cand, engine))
            continue

        if depth >= max_depth:
            continue

        for child in _iter_children(cand):
            if not child.is_dir():
                continue
            name_lower = child.name.lower()
            if (
                name_lower in _SKIP_WRAPPER_DIRS
                or name_lower in _INTERNAL_ENGINE_DIRS
                or name_lower.endswith("_data")
                or name_lower.startswith(".")
            ):
                continue
            queue.append((child, depth + 1))

    if matches:
        matches.sort(key=lambda item: item[0], reverse=True)
        _, best_root, best_engine = matches[0]
        return best_root, best_engine

    return base_dir, "unknown"


def _find_main_executable(root: Path) -> Path | None:
    exes = [
        child
        for child in _iter_children(root)
        if child.is_file() and child.suffix.lower() == ".exe"
    ]
    if not exes:
        return None
    primary = [
        exe
        for exe in exes
        if not exe.stem.lower().startswith(_HELPER_EXE_PREFIXES)
    ]
    return primary[0] if primary else exes[0]


def _read_pe_architecture(binary_path: Path) -> str:
    try:
        with binary_path.open("rb") as handle:
            dos_header = handle.read(64)
            if len(dos_header) < 64 or dos_header[:2] != b"MZ":
                return "unknown"
            pe_offset = int.from_bytes(dos_header[0x3C:0x40], "little")
            handle.seek(pe_offset)
            pe_sig = handle.read(6)
            if len(pe_sig) < 6 or pe_sig[:4] != b"PE\x00\x00":
                return "unknown"
            machine = int.from_bytes(pe_sig[4:6], "little")
            if machine == 0x8664:
                return "x86_64"
            if machine == 0x014C:
                return "x86"
            return "unknown"
    except OSError:
        return "unknown"


def _detect_architecture(root: Path, main_exe: Path | None) -> str:
    if main_exe is not None:
        arch = _read_pe_architecture(main_exe)
        if arch != "unknown":
            return arch
    for dll_name in ("gameassembly.dll", "unityplayer.dll"):
        dll = _find_child_ci(root, dll_name)
        if dll is not None:
            arch = _read_pe_architecture(dll)
            if arch != "unknown":
                return arch
    return "unknown"


def _infer_title(root: Path, engine: str, main_exe: Path | None) -> str:
    if engine == "rpgmaker-mv-mz":
        for rel in (("www", "data", "System.json"), ("data", "System.json")):
            sys_json = root.joinpath(*rel)
            if sys_json.is_file():
                try:
                    data = json.loads(sys_json.read_text(encoding="utf-8-sig"))
                    game_title = str(data.get("gameTitle", "")).strip()
                    if game_title:
                        return game_title
                except (OSError, ValueError):
                    pass

    if engine in {"unity-mono", "unity-il2cpp"}:
        for data_dir in _find_unity_data_dirs(root):
            app_info = _find_child_ci(data_dir, "app.info")
            if app_info is not None and app_info.is_file():
                try:
                    lines = [
                        line.strip()
                        for line in app_info.read_text(encoding="utf-8", errors="replace").splitlines()
                        if line.strip()
                    ]
                    if len(lines) >= 2:
                        return lines[1]
                    if lines:
                        return lines[0]
                except OSError:
                    pass

    if engine == "electron-nwjs":
        for pkg in (root / "resources" / "app" / "package.json", root / "package.json"):
            if pkg.is_file():
                try:
                    data = json.loads(pkg.read_text(encoding="utf-8-sig"))
                    build = data.get("build") if isinstance(data.get("build"), dict) else {}
                    title = (
                        data.get("productName")
                        or build.get("productName")
                        or data.get("name")
                        or ""
                    )
                    title = str(title).strip()
                    if title:
                        return title
                except (OSError, ValueError):
                    pass

    if engine == "godot":
        proj = _find_child_ci(root, "project.godot")
        if proj is not None and proj.is_file():
            try:
                content = proj.read_text(encoding="utf-8", errors="replace")
                match = re.search(r'^\s*config/name\s*=\s*"([^"]+)"', content, re.MULTILINE)
                if match:
                    return match.group(1).strip()
            except OSError:
                pass

    if main_exe is not None and main_exe.stem.strip():
        return main_exe.stem.strip()

    return root.name


def _collect_candidates(root: Path, max_walk_depth: int = 8) -> tuple[list[str], list[str]]:
    scripts: list[str] = []
    fonts: list[str] = []
    root_parts = len(root.parts)

    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        depth = len(current.parts) - root_parts
        dirnames[:] = sorted(
            d for d in dirnames
            if d.lower() not in {".git", "__pycache__", "node_modules"}
        )
        if depth >= max_walk_depth:
            dirnames[:] = []

        for fname in sorted(filenames):
            fpath = current / fname
            rel_posix = fpath.relative_to(root).as_posix()
            lower_name = fname.lower()
            suffix = fpath.suffix.lower()
            rel_lower = rel_posix.lower()

            is_script = (
                suffix in _SCRIPT_EXTENSIONS
                or lower_name in _SCRIPT_FILENAMES
                or (lower_name.startswith("map") and suffix == ".json")
                or rel_lower == "resources/app/package.json"
                or (
                    suffix == ".dll"
                    and "/managed/" in f"/{rel_lower}"
                    and "scripts" in lower_name
                    and not lower_name.endswith(".bak")
                )
            )
            if is_script:
                scripts.append(rel_posix)

            parent_lower = current.name.lower()
            is_font = (
                suffix in _FONT_EXTENSIONS
                or (suffix == ".assets" and ("font" in lower_name or "font" in parent_lower))
                or (suffix == ".pak" and "font" in parent_lower)
            )
            if is_font:
                fonts.append(rel_posix)

    return sorted(set(scripts)), sorted(set(fonts))


def _build_warnings(
    engine: str,
    architecture: str,
    script_candidates: list[str],
    font_candidates: list[str],
) -> list[str]:
    warnings: list[str] = []
    lower_scripts = [s.lower() for s in script_candidates]

    if engine == "unity-il2cpp":
        warnings.append(
            "Unity IL2CPP native binary detected (GameAssembly.dll / global-metadata.dat); "
            "Mono.Cecil IL patching is unavailable — use asset/bundle replacement, BepInEx IL2CPP, or native hooks."
        )
    elif engine == "unity-mono":
        warnings.append(
            "Unity Mono runtime detected; inspect StreamingAssets/aa/*.bundle or resources.assets for text storage "
            "and verify whether TextMeshPro uses Dynamic or Static font atlases."
        )
    elif engine == "renpy":
        has_rpa = any(s.endswith(".rpa") for s in lower_scripts)
        has_rpyc = any(s.endswith(".rpyc") for s in lower_scripts)
        has_rpy = any(s.endswith(".rpy") for s in lower_scripts)
        if has_rpa or (has_rpyc and not has_rpy):
            warnings.append(
                "Compiled Ren'Py archives/scripts (.rpa/.rpyc) detected; unpack/decompile or generate tl/<lang>/ scripts."
            )
        else:
            warnings.append(
                "Ren'Py engine detected; prefer native tl/<lang>/ translation blocks while preserving [var] and {tag} syntax."
            )
    elif engine == "rpgmaker-mv-mz":
        warnings.append(
            "RPG Maker MV/MZ JSON data detected; preserve escape codes (\\N[n], \\V[n], \\C[n], \\I[n]) during translation."
        )
    elif engine == "rpgmaker-classic":
        warnings.append(
            "Encrypted RPG Maker RGSS archive (Game.rgss*) detected; unpack archive before extracting Scripts/Map data."
        )
    elif engine == "kirikiri-kag":
        warnings.append(
            "KiriKiri/KAG (.xp3) archive detected; extraction requires XP3 tooling and .ks scripts may use Shift-JIS (CP932) encoding."
        )
    elif engine == "artemis":
        warnings.append(
            "Artemis (.pfs) archive detected; extract .pfs pack and inspect script encoding/tag delimiters."
        )
    elif engine == "tyranobuilder":
        warnings.append(
            "TyranoBuilder scenario (.ks) files detected; verify UTF-8 vs Shift-JIS encoding and preserve [tag] macros."
        )
    elif engine == "electron-nwjs":
        if any(s.endswith(".asar") for s in lower_scripts):
            warnings.append(
                "ASAR archive (resources/app.asar) detected; unpack/repack with asar tooling and check Electron integrity fuses."
            )
        else:
            warnings.append(
                "Electron/NW.js app detected; inspect app scripts/JSON bundles and verify integrity checks before repacking."
            )
    elif engine == "godot":
        warnings.append(
            "Godot .pck archive detected; unpack/reimport localization resources (.translation / .csv) cleanly."
        )
    elif engine == "lucasystem":
        warnings.append(
            "LucaSystem / PROTOTYPE engine detected (files/SCRIPT.PAK); requires 2-byte aligned bytecode "
            "parsing with jump-offset relocation (0x0f/0x11/0x13/0x15/0x16) and ASCII-safe bitmap font compatibility."
        )
    elif engine == "unreal":
        has_utoc = any(s.endswith(".utoc") for s in lower_scripts)
        if has_utoc:
            warnings.append(
                "Unreal Engine IoStore (.utoc/.ucas) + .pak detected; inspect encryption/Oodle flags with 'probe' "
                "and deploy non-destructive *_P.utoc/*_P.ucas/*_P.pak patch mounts."
            )
        else:
            warnings.append(
                "Unreal Engine (.pak) detected; prefer non-destructive *_P.pak .locres patch mounts under Content/Paks/."
            )
    else:
        warnings.append(
            "Engine could not be identified automatically; inspect directory contents and archives manually."
        )

    if architecture == "x86":
        warnings.append("32-bit (x86) executable detected; ensure compatible 32-bit hooks/loaders if binary patching.")

    if not font_candidates and engine != "unknown":
        warnings.append("No standalone font files (.ttf/.otf/.woff2/font*.assets) found; fonts may be packed inside engine archives.")

    return warnings


def detect_engine(game_dir: str) -> dict[str, Any]:
    """Inspect a game directory (read-only) and return engine, architecture, and candidate metadata."""
    raw_path = Path(game_dir)
    if not raw_path.exists():
        raise FileNotFoundError(f"Game directory does not exist: {game_dir}")
    if not raw_path.is_dir():
        raise NotADirectoryError(f"Game path is not a directory: {game_dir}")

    base_dir = raw_path.resolve()
    resolved_root, engine = _resolve_game_root(base_dir, max_depth=3)
    main_exe = _find_main_executable(resolved_root)
    architecture = _detect_architecture(resolved_root, main_exe)
    title = _infer_title(resolved_root, engine, main_exe)
    tag_profile = _TAG_PROFILE_MAP.get(engine, "generic")
    script_candidates, font_candidates = _collect_candidates(resolved_root)
    warnings = _build_warnings(engine, architecture, script_candidates, font_candidates)

    return {
        "game_dir": str(resolved_root),
        "title": title,
        "engine": engine,
        "architecture": architecture,
        "tag_profile": tag_profile,
        "script_candidates": script_candidates,
        "font_candidates": font_candidates,
        "warnings": warnings,
    }


def _render_template(template_name: str, values: dict[str, str]) -> str:
    tpl_path = TEMPLATES_DIR / template_name
    content = tpl_path.read_text(encoding="utf-8")
    for key, val in values.items():
        content = content.replace(f"{{{{{key}}}}}", val)
    return content


def _json_escape(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)[1:-1]


def _format_markdown_list(items: list[str], code_wrap: bool = True) -> str:
    if not items:
        return "- _(none detected)_"
    if code_wrap:
        return "\n".join(f"- `{item}`" for item in items)
    return "\n".join(f"- {item}" for item in items)


def scaffold_game(
    game_dir: str,
    slug: str,
    games_root: str | Path = DEFAULT_GAMES_ROOT,
    overwrite: bool = False,
    store_local_game_dir: bool = True,
    include_game_dir_in_config: bool = False,
    target_locale: str = "id",
) -> Path:
    """Detect engine metadata and scaffold a new localization project under games/<slug>/."""
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        raise ValueError(
            f"Invalid slug '{slug}': must match ^[a-z0-9][a-z0-9_-]*$"
        )

    games_root_path = Path(games_root).resolve()
    project_dir = games_root_path / slug
    game_json_path = project_dir / "game.json"
    if game_json_path.exists() and not overwrite:
        raise FileExistsError(
            f"Project '{slug}' already exists at {game_json_path} (pass overwrite=True to replace)"
        )

    info = detect_engine(game_dir)

    for rel_dir in ("data/shards", "state", "patch", "build", "tests"):
        (project_dir / rel_dir).mkdir(parents=True, exist_ok=True)

    config_game_dir = info["game_dir"] if include_game_dir_in_config else ""
    doc_game_dir = (
        info["game_dir"]
        if include_game_dir_in_config
        else f"<LOCAL_GAME_DIR> (folder: {Path(info['game_dir']).name}; configure via game.local.json or --game-dir)"
    )

    safe_locale = re.sub(r"[^a-z0-9_-]+", "", (target_locale or "id").strip().lower()) or "id"
    json_values = {
        "slug": _json_escape(slug),
        "title": _json_escape(info["title"]),
        "engine": _json_escape(info["engine"]),
        "architecture": _json_escape(info["architecture"]),
        "game_dir": _json_escape(config_game_dir),
        "target_locale": _json_escape(safe_locale),
        "tag_profile": _json_escape(info["tag_profile"]),
    }
    game_json_content = _render_template("game.json.tpl", json_values)
    # Validate rendered JSON before writing
    json.loads(game_json_content)
    game_json_path.write_text(game_json_content, encoding="utf-8")

    if store_local_game_dir:
        local_json_path = project_dir / "game.local.json"
        local_json_path.write_text(
            json.dumps({"game_dir": info["game_dir"]}, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    md_values = {
        "slug": slug,
        "title": info["title"],
        "engine": info["engine"],
        "architecture": info["architecture"],
        "game_dir": doc_game_dir,
        "tag_profile": info["tag_profile"],
        "script_candidates_md": _format_markdown_list(info["script_candidates"], code_wrap=True),
        "font_candidates_md": _format_markdown_list(info["font_candidates"], code_wrap=True),
        "warnings_md": _format_markdown_list(info["warnings"], code_wrap=False),
    }
    (project_dir / "research.md").write_text(
        _render_template("research.md.tpl", md_values),
        encoding="utf-8",
    )

    glossary_path = project_dir / "data" / "glossary.json"
    if not glossary_path.exists() or overwrite:
        glossary_content = _render_template("glossary_vn.json.tpl", json_values)
        json.loads(glossary_content)
        glossary_path.write_text(glossary_content, encoding="utf-8")

    return project_dir
