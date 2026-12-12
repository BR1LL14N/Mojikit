"""LucaSystem / PROTOTYPE EngineAdapter with partial-safe SCRIPT.PAK rebuilds."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.io_utils import atomic_write_text
from core.qa import validate_tsv_file
from core.schema import read_master_tsv, write_master_tsv
from engines.base import EngineAdapter, resolve_source_tsv, resolve_tag_profile
from engines.lucasystem.bytecode import extract_pak_strings, rebuild_and_relocate_pak_scripts
from engines.lucasystem.exe_patcher import load_exe_strings_manifest, patch_exe_bytes
from engines.lucasystem.image_pak import decode_cz1, encode_cz1, pack_image_pak, unpack_image_pak
from engines.lucasystem.pak import pack_pak, unpack_pak


def _find_child_ci(directory: Path, target_lower: str) -> Path | None:
    if not directory.is_dir():
        return None
    for child in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
        if child.name.lower() == target_lower:
            return child
    return None


def _resolve_files_dir(game_dir: Path) -> Path:
    files_dir = _find_child_ci(game_dir, "files")
    if files_dir is None or not files_dir.is_dir():
        raise FileNotFoundError(f"LucaSystem 'files/' directory not found in {game_dir}")
    return files_dir


def _resolve_script_pak_paths(game_dir: Path) -> tuple[Path, Path]:
    """Return (source_pak_to_read, live_pak_rel_target); prefer pristine .bak when deployed."""
    files_dir = _resolve_files_dir(game_dir)
    live_pak = _find_child_ci(files_dir, "script.pak")
    if live_pak is None or not live_pak.is_file():
        raise FileNotFoundError(f"SCRIPT.PAK not found in {files_dir}")
    bak_pak = _find_child_ci(files_dir, "script.pak.bak")
    source_pak = bak_pak if (bak_pak is not None and bak_pak.is_file()) else live_pak
    return source_pak, live_pak


def _resolve_exe_paths(game_dir: Path, exe_name: str) -> tuple[Path, Path]:
    """Return (source_exe_to_read, live_exe_path); prefer pristine .bak when deployed."""
    live_exe = _find_child_ci(game_dir, exe_name.lower())
    if live_exe is None or not live_exe.is_file():
        raise FileNotFoundError(f"Executable {exe_name!r} not found in {game_dir}")
    bak_exe = _find_child_ci(game_dir, f"{exe_name.lower()}.bak")
    source_exe = bak_exe if (bak_exe is not None and bak_exe.is_file()) else live_exe
    return source_exe, live_exe


def _resolve_image_pak_paths(game_dir: Path, pak_name: str) -> tuple[Path, Path]:
    """Return (source_image_pak, live_image_pak) under files/image/; prefer pristine .bak."""
    files_dir = _resolve_files_dir(game_dir)
    image_dir = _find_child_ci(files_dir, "image")
    if image_dir is None or not image_dir.is_dir():
        raise FileNotFoundError(f"LucaSystem 'files/image/' directory not found in {game_dir}")
    live_pak = _find_child_ci(image_dir, pak_name.lower())
    if live_pak is None or not live_pak.is_file():
        raise FileNotFoundError(f"Image PAK {pak_name!r} not found in {image_dir}")
    bak_pak = _find_child_ci(image_dir, f"{pak_name.lower()}.bak")
    source_pak = bak_pak if (bak_pak is not None and bak_pak.is_file()) else live_pak
    return source_pak, live_pak


class LucaSystemAdapter(EngineAdapter):
    """Adapter for LucaSystem / PROTOTYPE visual novels (e.g. Summer Pockets RB)."""

    name = "lucasystem"

    def probe(self, game_dir: Path) -> dict[str, Any]:
        files_dir = _resolve_files_dir(game_dir)
        source_pak, live_pak = _resolve_script_pak_paths(game_dir)
        param_pak = _find_child_ci(files_dir, "param.pak")

        parsed = unpack_pak(source_pak)
        font_paks = sorted(
            p.relative_to(game_dir).as_posix()
            for p in files_dir.rglob("*.PAK")
            if "font" in p.parent.name.lower()
        )
        return {
            "engine": self.name,
            "game_dir": str(game_dir),
            "script_pak": live_pak.relative_to(game_dir).as_posix(),
            "param_pak": param_pak.relative_to(game_dir).as_posix() if param_pak else None,
            "script_count": len(parsed.entries),
            "font_paks": font_paks,
            "notes": [
                "SCRIPT.PAK verified via XXH64 hash table.",
                "Translating the English UTF-8/UTF-16LE slots preserves native Settings language switching (JP/ID/ZH).",
            ],
        }

    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, str]]:
        source_pak, _live_pak = _resolve_script_pak_paths(game_dir)

        parsed = unpack_pak(source_pak)
        records = extract_pak_strings(parsed)

        data_dir = project_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        write_master_tsv(data_dir / "master_en.tsv", records, schema="canonical")
        write_master_tsv(data_dir / "id_template.tsv", records, schema="canonical")
        return records

    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        source_pak, live_pak = _resolve_script_pak_paths(game_dir)

        tsv_path = resolve_source_tsv(project_dir)
        profile = resolve_tag_profile(project_dir, "lucasystem")
        qa = validate_tsv_file(tsv_path, profile=profile, allow_empty=partial)
        if qa["error_count"] > 0:
            preview = "; ".join(qa["errors"][:5])
            raise ValueError(
                f"QA validation failed for {tsv_path} ({qa['error_count']} error(s)): {preview}"
            )
        if not partial and qa["empty"] > 0:
            raise ValueError(
                f"Cannot run full build: {qa['empty']} untranslated entries remain (use --partial)."
            )

        rows = read_master_tsv(tsv_path)
        translations = {
            row["key"]: row["target"]
            for row in rows
            if row["target"].strip()
        }

        parsed = unpack_pak(source_pak)
        rebuilt_entries, audit = rebuild_and_relocate_pak_scripts(parsed, translations)
        pak_bytes = pack_pak(rebuilt_entries, header=parsed.header)

        rel_pak = live_pak.relative_to(game_dir).as_posix()
        built_path = project_dir / "build" / rel_pak
        built_path.parent.mkdir(parents=True, exist_ok=True)
        built_path.write_bytes(pak_bytes)

        # Write small build audit summary alongside built artifact (not in game mappings)
        audit_lines = [
            f"scripts={audit['scripts_processed']}, replaced={audit['strings_replaced']}, "
            f"jumps_verified={audit['jumps_verified']}, jumps_failed={audit['jumps_failed']}"
        ]
        mappings: list[tuple[str, str]] = [(f"build/{rel_pak}", rel_pak)]

        exe_manifest_path = project_dir / "data" / "exe_strings.json"
        if exe_manifest_path.is_file():
            manifest = load_exe_strings_manifest(exe_manifest_path)
            if manifest.get("enabled", True):
                exe_name = str(manifest.get("exe_name") or "").strip()
                if not exe_name:
                    raise ValueError(f"Missing 'exe_name' in {exe_manifest_path}")
                source_exe, live_exe = _resolve_exe_paths(game_dir, exe_name)
                patched_exe_bytes, exe_audit = patch_exe_bytes(
                    source_exe.read_bytes(), manifest["entries"]
                )
                rel_exe = live_exe.relative_to(game_dir).as_posix()
                built_exe_path = project_dir / "build" / rel_exe
                built_exe_path.parent.mkdir(parents=True, exist_ok=True)
                built_exe_path.write_bytes(patched_exe_bytes)
                audit_lines.append(
                    f"exe={rel_exe}, exe_total={exe_audit['entries_total']}, "
                    f"exe_patched={exe_audit['entries_patched']}, exe_size={exe_audit['file_size']}"
                )
                mappings.append((f"build/{rel_exe}", rel_exe))

        ui_sprites_root = project_dir / "data" / "ui_sprites"
        if ui_sprites_root.is_dir():
            from PIL import Image

            for pak_dir in sorted(ui_sprites_root.iterdir(), key=lambda p: p.name.lower()):
                if not pak_dir.is_dir():
                    continue
                png_files = sorted(pak_dir.glob("*.png"), key=lambda p: p.name.lower())
                if not png_files:
                    continue
                src_img_pak, live_img_pak = _resolve_image_pak_paths(game_dir, pak_dir.name)
                parsed_img = unpack_image_pak(src_img_pak)
                by_name = {e.name: e.data for e in parsed_img.entries}
                replacements: dict[str, bytes] = {}
                for png_path in png_files:
                    sprite_name = png_path.stem
                    if sprite_name not in by_name:
                        raise KeyError(
                            f"UI sprite {sprite_name!r} not found inside {pak_dir.name}"
                        )
                    _orig_img, meta = decode_cz1(by_name[sprite_name])
                    with Image.open(png_path) as loc_img:
                        replacements[sprite_name] = encode_cz1(loc_img, meta)
                rebuilt_img_bytes = pack_image_pak(parsed_img, replacements=replacements)
                rel_img_pak = live_img_pak.relative_to(game_dir).as_posix()
                built_img_path = project_dir / "build" / rel_img_pak
                built_img_path.parent.mkdir(parents=True, exist_ok=True)
                built_img_path.write_bytes(rebuilt_img_bytes)
                audit_lines.append(
                    f"image_pak={rel_img_pak}, sprites_replaced={len(replacements)}, "
                    f"size={len(rebuilt_img_bytes)}"
                )
                mappings.append((f"build/{rel_img_pak}", rel_img_pak))

        atomic_write_text(
            project_dir / "build" / "lucasystem_audit.txt",
            "\n".join(audit_lines) + "\n",
        )

        return mappings
