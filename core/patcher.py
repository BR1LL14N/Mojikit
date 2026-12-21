"""Portable .mjkpatch (ZIP) localization package export, inspection, and safe deployment."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import load_project_config, resolve_game_dir
from core.deployer import deploy_files, sha256_file, uninstall_deploy, verify_deploy
from core.io_utils import atomic_write_json
from core.schema import find_project_paths, read_master_tsv
from engines.base import resolve_source_tsv, resolve_target_locale
from engines.registry import get_adapter

PATCH_FORMAT_VERSION = 1
MOJIKIT_STATE_DIR = ".mojikit"
DEFAULT_MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
DEFAULT_MAX_ENTRY_BYTES = 1 * 1024 * 1024 * 1024  # 1 GiB
_STREAM_CHUNK = 65536
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def _sanitize_token(raw: str, fallback: str = "patch") -> str:
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", (raw or "").strip().lower()).strip(".-_")
    if not cleaned or not _ID_RE.fullmatch(cleaned):
        return fallback
    return cleaned


def _validate_patch_id(patch_id: str) -> str:
    if not isinstance(patch_id, str) or not _ID_RE.fullmatch(patch_id) or ".." in patch_id:
        raise ValueError(
            f"Invalid patch identifier {patch_id!r}: must match ^[a-z0-9][a-z0-9._-]*$ without '..'"
        )
    return patch_id


def _validate_archive_member_path(name: str) -> str:
    """Validate a ZIP member path against traversal, absolute paths, drive letters, and backslashes."""
    if not name or "\x00" in name:
        raise ValueError(f"Invalid archive member path: {name!r}")
    if "\\" in name:
        raise ValueError(f"Backslash path separator is not allowed in archive member: {name!r}")
    if name.startswith("/") or (len(name) >= 2 and name[1] == ":"):
        raise ValueError(f"Absolute path is not allowed in archive member: {name!r}")
    parts = [p for p in name.split("/") if p != ""]
    if not parts or any(p in (".", "..") for p in parts):
        raise ValueError(f"Path traversal is not allowed in archive member: {name!r}")
    return "/".join(parts)


def _pristine_file_path(game_root: Path, rel_posix: str) -> Path | None:
    """Return pristine .bak if present, else live file, or None if neither exists."""
    target = (game_root / rel_posix).resolve()
    if not target.is_relative_to(game_root):
        return None
    bak = target.with_name(target.name + ".bak")
    if bak.is_file():
        return bak
    if target.is_file():
        return target
    return None


def _collect_mojikit_added_files(project_dir: Path, game_root: Path) -> set[str]:
    """Return normalized rel_paths that Mojikit itself previously added (existed_before == False)."""
    added: set[str] = set()
    manifest_paths: list[Path] = [project_dir / "state" / "deploy_manifest.json"]
    state_dir = game_root / MOJIKIT_STATE_DIR
    if state_dir.is_dir():
        manifest_paths.extend(sorted(state_dir.glob("*.manifest.json")))

    for mpath in manifest_paths:
        if not mpath.is_file():
            continue
        try:
            data = json.loads(mpath.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(files, list):
            continue
        for entry in files:
            if not isinstance(entry, dict):
                continue
            rel = str(entry.get("rel_path") or "").replace("\\", "/").lstrip("/")
            if rel and entry.get("existed_before") is False:
                added.add(rel.lower())
    return added


def _collect_rebuild_base_fingerprints(
    engine: str,
    game_root: Path,
    project_dir: Path,
    tsv_path: Path | None = None,
) -> dict[str, str]:
    """Collect expected SHA-256 digests of pristine base files modified during rebuild."""
    fingerprints: dict[str, str] = {}
    if not game_root.is_dir():
        return fingerprints

    def _record(rel_posix: str) -> None:
        norm = rel_posix.replace("\\", "/").lstrip("/")
        src = _pristine_file_path(game_root, norm)
        if src is not None:
            fingerprints[norm] = sha256_file(src)

    eng = engine.strip().lower()
    if eng == "rpgmaker-mv-mz":
        prefix = "www/data" if (game_root / "www" / "data").is_dir() else "data"
        _record(f"{prefix}/System.json")
        if tsv_path is not None and tsv_path.is_file():
            try:
                for row in read_master_tsv(tsv_path):
                    key = str(row.get("key") or "")
                    if "#" in key:
                        fname = key.split("#", 1)[0].strip()
                        if fname.lower().endswith(".json"):
                            _record(f"{prefix}/{fname}")
            except ValueError:
                pass
    elif eng == "lucasystem":
        files_dir = next(
            (c for c in game_root.iterdir() if c.is_dir() and c.name.lower() == "files"),
            None,
        )
        if files_dir is not None:
            script_pak = next(
                (c for c in files_dir.iterdir() if c.is_file() and c.name.lower() == "script.pak"),
                None,
            )
            if script_pak is not None:
                _record(script_pak.relative_to(game_root).as_posix())
        exe_json = project_dir / "data" / "exe_strings.json"
        if exe_json.is_file():
            try:
                em = json.loads(exe_json.read_text(encoding="utf-8-sig"))
                if em.get("enabled", True) and em.get("exe_name"):
                    _record(str(em["exe_name"]).strip())
            except (OSError, ValueError):
                pass
        ui_root = project_dir / "data" / "ui_sprites"
        if ui_root.is_dir() and files_dir is not None:
            img_dir = next(
                (c for c in files_dir.iterdir() if c.is_dir() and c.name.lower() == "image"),
                None,
            )
            if img_dir is not None:
                for pak_dir in sorted(ui_root.iterdir(), key=lambda p: p.name.lower()):
                    if pak_dir.is_dir() and any(pak_dir.glob("*.png")):
                        pak_file = next(
                            (c for c in img_dir.iterdir() if c.is_file() and c.name.lower() == pak_dir.name.lower()),
                            None,
                        )
                        if pak_file is not None:
                            _record(pak_file.relative_to(game_root).as_posix())
    elif eng in ("godot", "kirikiri-kag", "tyranobuilder"):
        if tsv_path is not None and tsv_path.is_file():
            try:
                contexts = {
                    str(row.get("context") or "").replace("\\", "/").strip()
                    for row in read_master_tsv(tsv_path)
                    if str(row.get("context") or "").strip()
                }
                for ctx in sorted(contexts):
                    _record(ctx)
            except ValueError:
                pass
    elif eng == "unreal":
        for child in sorted(game_root.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_dir() or child.name.lower() == "engine":
                continue
            paks_dir = child / "Content" / "Paks"
            if paks_dir.is_dir():
                for arc in sorted(paks_dir.iterdir(), key=lambda p: p.name.lower()):
                    if not arc.is_file():
                        continue
                    low = arc.name.lower()
                    if low.endswith(("_p.pak", "_p.utoc", "_p.ucas")) or low.startswith("global."):
                        continue
                    if low.endswith((".utoc", ".pak")):
                        _record(arc.relative_to(game_root).as_posix())
                break
    return fingerprints


def _validate_manifest_schema(manifest: Any) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        raise ValueError("Invalid manifest.json: root must be a JSON object")
    fmt_ver = manifest.get("format_version")
    if fmt_ver != PATCH_FORMAT_VERSION:
        raise ValueError(
            f"Unsupported .mjkpatch format_version {fmt_ver!r} (expected {PATCH_FORMAT_VERSION})"
        )
    patch_id = _validate_patch_id(str(manifest.get("patch_id") or ""))
    package_key = _validate_patch_id(str(manifest.get("package_key") or patch_id))
    mode = str(manifest.get("mode") or "").strip().lower()
    if mode not in ("rebuild", "overlay"):
        raise ValueError(f"Unsupported .mjkpatch mode {mode!r} (expected 'rebuild' or 'overlay')")
    engine = str(manifest.get("engine") or "").strip().lower()
    if not engine:
        raise ValueError("Missing 'engine' field in manifest.json")
    files = manifest.get("files")
    if not isinstance(files, list):
        raise ValueError("Invalid manifest.json: 'files' must be a list")

    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError("Invalid manifest.json: each item in 'files' must be an object")
        _validate_archive_member_path(str(entry.get("archive_path") or ""))
        tgt_rel = entry.get("target_rel")
        if tgt_rel is not None:
            _validate_archive_member_path(str(tgt_rel))
        sha = str(entry.get("sha256") or "")
        if not re.fullmatch(r"[0-9A-Fa-f]{64}", sha):
            raise ValueError(f"Invalid SHA-256 in manifest entry {entry.get('archive_path')!r}")

    base_fps = manifest.get("base_fingerprints", {})
    if not isinstance(base_fps, dict):
        raise ValueError("Invalid manifest.json: 'base_fingerprints' must be an object")
    for rel, sha in base_fps.items():
        _validate_archive_member_path(str(rel))
        if not re.fullmatch(r"[0-9A-Fa-f]{64}", str(sha)):
            raise ValueError(f"Invalid SHA-256 in base_fingerprints for {rel!r}")

    return manifest


def _inspect_zip_security(
    zf: zipfile.ZipFile,
    *,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES,
) -> dict[str, zipfile.ZipInfo]:
    """Validate every ZIP entry for path traversal, symlinks, and declared uncompressed size."""
    members: dict[str, zipfile.ZipInfo] = {}
    declared_total = 0
    for info in zf.infolist():
        if info.is_dir():
            if info.filename.rstrip("/"):
                _validate_archive_member_path(info.filename.rstrip("/"))
            continue
        unix_mode = info.external_attr >> 16
        if stat.S_ISLNK(unix_mode):
            raise ValueError(f"Symlink entry is not allowed in .mjkpatch: {info.filename!r}")
        norm = _validate_archive_member_path(info.filename)
        if norm in members:
            raise ValueError(f"Duplicate archive member path: {norm!r}")
        if info.file_size > max_entry_bytes:
            raise ValueError(
                f"Archive entry {norm!r} exceeds maximum allowed size ({info.file_size} > {max_entry_bytes} bytes)"
            )
        declared_total += info.file_size
        if declared_total > max_total_bytes:
            raise ValueError(
                f"Archive uncompressed size exceeds limit ({declared_total} > {max_total_bytes} bytes)"
            )
        members[norm] = info
    return members


def _safe_extract_patch(
    patch_path: str | Path,
    dest_dir: Path,
    *,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES,
) -> dict[str, Any]:
    """Safely extract a .mjkpatch ZIP into dest_dir while enforcing path, size, and SHA-256 guards."""
    archive = Path(patch_path).resolve()
    if not archive.is_file():
        raise FileNotFoundError(f"Patch package not found: {archive}")
    dest_root = Path(dest_dir).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    try:
        zf_ctx = zipfile.ZipFile(archive, "r")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid .mjkpatch ZIP archive: {archive}") from exc

    with zf_ctx as zf:
        members = _inspect_zip_security(
            zf,
            max_total_bytes=max_total_bytes,
            max_entry_bytes=max_entry_bytes,
        )
        if "manifest.json" not in members:
            raise ValueError(f"Missing manifest.json in .mjkpatch archive: {archive}")

        raw_manifest = zf.read(members["manifest.json"])
        try:
            manifest = json.loads(raw_manifest.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f"Malformed manifest.json in {archive}: {exc}") from exc
        manifest = _validate_manifest_schema(manifest)

        # Verify all manifest-declared files exist in archive
        expected_by_path: dict[str, str] = {}
        for entry in manifest["files"]:
            arch_rel = _validate_archive_member_path(entry["archive_path"])
            if arch_rel not in members:
                raise ValueError(f"Manifest references missing archive entry: {arch_rel!r}")
            expected_by_path[arch_rel] = str(entry["sha256"]).upper()

        total_written = 0
        for norm_path, info in members.items():
            out_file = (dest_root / norm_path).resolve()
            if not out_file.is_relative_to(dest_root):
                raise ValueError(f"Extracted entry escapes destination directory: {norm_path!r}")
            out_file.parent.mkdir(parents=True, exist_ok=True)

            digest = hashlib.sha256()
            entry_written = 0
            with zf.open(info, "r") as src_stream, out_file.open("wb") as dst_stream:
                while True:
                    chunk = src_stream.read(_STREAM_CHUNK)
                    if not chunk:
                        break
                    entry_written += len(chunk)
                    total_written += len(chunk)
                    if entry_written > max_entry_bytes:
                        raise ValueError(
                            f"Streamed entry {norm_path!r} exceeds size limit ({max_entry_bytes} bytes)"
                        )
                    if total_written > max_total_bytes:
                        raise ValueError(
                            f"Streamed archive exceeds total uncompressed limit ({max_total_bytes} bytes)"
                        )
                    digest.update(chunk)
                    dst_stream.write(chunk)

            if norm_path in expected_by_path:
                actual_sha = digest.hexdigest().upper()
                if actual_sha != expected_by_path[norm_path]:
                    raise ValueError(
                        f"Payload SHA-256 mismatch for {norm_path!r}: "
                        f"expected {expected_by_path[norm_path]}, got {actual_sha}"
                    )

    return manifest


def inspect_patch_package(
    patch_path: str | Path,
    *,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES,
) -> dict[str, Any]:
    """Validate a .mjkpatch archive (security + SHA-256 integrity) and return its manifest."""
    archive = Path(patch_path).resolve()
    if not archive.is_file():
        raise FileNotFoundError(f"Patch package not found: {archive}")

    try:
        zf_ctx = zipfile.ZipFile(archive, "r")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid .mjkpatch ZIP archive: {archive}") from exc

    with zf_ctx as zf:
        members = _inspect_zip_security(
            zf,
            max_total_bytes=max_total_bytes,
            max_entry_bytes=max_entry_bytes,
        )
        if "manifest.json" not in members:
            raise ValueError(f"Missing manifest.json in .mjkpatch archive: {archive}")

        try:
            manifest = json.loads(zf.read(members["manifest.json"]).decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f"Malformed manifest.json in {archive}: {exc}") from exc
        manifest = _validate_manifest_schema(manifest)

        total_streamed = 0
        for entry in manifest["files"]:
            arch_rel = _validate_archive_member_path(entry["archive_path"])
            if arch_rel not in members:
                raise ValueError(f"Manifest references missing archive entry: {arch_rel!r}")
            info = members[arch_rel]
            digest = hashlib.sha256()
            entry_bytes = 0
            with zf.open(info, "r") as stream:
                while True:
                    chunk = stream.read(_STREAM_CHUNK)
                    if not chunk:
                        break
                    entry_bytes += len(chunk)
                    total_streamed += len(chunk)
                    if entry_bytes > max_entry_bytes or total_streamed > max_total_bytes:
                        raise ValueError("Archive uncompressed size exceeds safety limit")
                    digest.update(chunk)
            actual_sha = digest.hexdigest().upper()
            expected_sha = str(entry["sha256"]).upper()
            if actual_sha != expected_sha:
                raise ValueError(
                    f"Payload SHA-256 mismatch for {arch_rel!r}: expected {expected_sha}, got {actual_sha}"
                )

    return manifest


def create_patch_package(
    slug_or_dir: str | Path,
    out_path: str | Path,
    *,
    mode: str = "rebuild",
    game_dir: str | Path | None = None,
    games_root: str | Path | None = None,
    partial: bool = False,
    patch_version: str = "1.0.0",
    author: str = "",
    notes: str = "",
    include_base_hashes: bool = True,
) -> dict[str, Any]:
    """Export a localized Mojikit project into a portable .mjkpatch ZIP package."""
    norm_mode = (mode or "rebuild").strip().lower()
    if norm_mode not in ("rebuild", "overlay"):
        raise ValueError(f"Unsupported export mode {mode!r}; choose 'rebuild' or 'overlay'")

    paths = find_project_paths(slug_or_dir, games_root=games_root)
    project_dir: Path = paths["game_dir"]
    cfg = load_project_config(project_dir)

    slug = _sanitize_token(str(cfg.get("slug") or project_dir.name), fallback="game")
    engine = str(cfg.get("engine") or "").strip().lower()
    if not engine:
        raise ValueError(f"Missing 'engine' field in {paths['game_json']}")
    title = str(cfg.get("title") or slug).strip()
    locale = resolve_target_locale(project_dir, default="id")
    tag_profile = str(cfg.get("tag_profile") or "generic").strip()
    ver_token = _sanitize_token(patch_version, fallback="1.0.0")
    package_key = _validate_patch_id(f"{slug}-{_sanitize_token(locale, fallback='id')}")
    patch_id = _validate_patch_id(f"{package_key}-{ver_token}")

    resolved_game_dir: Path | None = None
    try:
        resolved_game_dir = resolve_game_dir(
            slug=slug,
            project_dir=project_dir,
            project_cfg=cfg,
            cli_override=str(game_dir) if game_dir is not None else None,
        )
    except ValueError:
        resolved_game_dir = None

    archive_items: list[tuple[str, bytes, str | None]] = []
    base_fingerprints: dict[str, str] = {}
    warnings: list[str] = []

    if norm_mode == "rebuild":
        um_cfg = cfg.get("unity_mono") if isinstance(cfg.get("unity_mono"), dict) else {}
        if engine == "unity-mono" and um_cfg.get("managed_patches"):
            raise ValueError(
                "Unity Mono projects with pre-built 'managed_patches' DLLs cannot use mode='rebuild'; "
                "re-run with mode='overlay' to package the built artifacts."
            )

        tsv_path = resolve_source_tsv(project_dir)
        tsv_rel = tsv_path.relative_to(project_dir).as_posix()

        # Portable game.json with game_dir stripped
        portable_cfg = dict(cfg)
        portable_cfg["game_dir"] = ""
        files_cfg = dict(portable_cfg.get("files") or {}) if isinstance(portable_cfg.get("files"), dict) else {}
        files_cfg["translation"] = tsv_rel
        portable_cfg["files"] = files_cfg
        portable_game_json = (json.dumps(portable_cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        archive_items.append(("project/game.json", portable_game_json, None))
        archive_items.append((f"project/{tsv_rel}", tsv_path.read_bytes(), None))

        # Optional glossary.json
        glossary_path: Path = paths["glossary_json"]
        if glossary_path.is_file() and glossary_path.is_relative_to(project_dir):
            g_rel = glossary_path.relative_to(project_dir).as_posix()
            archive_items.append((f"project/{g_rel}", glossary_path.read_bytes(), None))

        # Optional LucaSystem metadata (offsets JSON + custom translated UI sprite PNGs only)
        exe_json = project_dir / "data" / "exe_strings.json"
        if exe_json.is_file():
            archive_items.append(("project/data/exe_strings.json", exe_json.read_bytes(), None))

        ui_sprites = project_dir / "data" / "ui_sprites"
        if ui_sprites.is_dir():
            for png in sorted(ui_sprites.rglob("*.png")):
                if png.is_file():
                    rel_png = png.relative_to(project_dir).as_posix()
                    archive_items.append((f"project/{rel_png}", png.read_bytes(), None))

        if include_base_hashes and resolved_game_dir is not None and resolved_game_dir.is_dir():
            base_fingerprints = _collect_rebuild_base_fingerprints(
                engine, resolved_game_dir, project_dir, tsv_path
            )
        elif include_base_hashes:
            warnings.append("game_dir unavailable during export; base_fingerprints not recorded.")
    else:
        if resolved_game_dir is None or not resolved_game_dir.is_dir():
            raise ValueError(
                f"Overlay export requires an accessible game_dir for {slug!r} (pass --game-dir)."
            )
        adapter = get_adapter(engine)
        mappings = adapter.build(resolved_game_dir, project_dir, partial=partial)
        added_by_mojikit = _collect_mojikit_added_files(project_dir, resolved_game_dir)
        overwrites_existing = False
        for local_rel, game_rel in mappings:
            built_file = (project_dir / local_rel).resolve()
            if not built_file.is_file():
                raise FileNotFoundError(f"Built artifact missing during overlay export: {built_file}")
            norm_game_rel = _validate_archive_member_path(game_rel.replace("\\", "/"))
            archive_items.append((f"payload/{norm_game_rel}", built_file.read_bytes(), norm_game_rel))
            if include_base_hashes:
                is_unreal_patch_mount = (
                    engine == "unreal"
                    and norm_game_rel.lower().endswith(("_p.pak", "_p.utoc", "_p.ucas"))
                )
                if norm_game_rel.lower() not in added_by_mojikit and not is_unreal_patch_mount:
                    pristine = _pristine_file_path(resolved_game_dir, norm_game_rel)
                    if pristine is not None:
                        base_fingerprints[norm_game_rel] = sha256_file(pristine)
                        overwrites_existing = True
        if include_base_hashes and engine == "unreal":
            base_fingerprints.update(
                _collect_rebuild_base_fingerprints(engine, resolved_game_dir, project_dir, None)
            )
        if overwrites_existing:
            warnings.append(
                "Overlay patch includes files that overwrite existing game files; "
                "only distribute publicly if those files do not contain copyrighted original game assets."
            )

    manifest_files: list[dict[str, Any]] = []
    seen_arch: set[str] = set()
    for arch_path, raw_bytes, target_rel in archive_items:
        norm_arch = _validate_archive_member_path(arch_path)
        if norm_arch in seen_arch:
            continue
        seen_arch.add(norm_arch)
        manifest_files.append(
            {
                "archive_path": norm_arch,
                "target_rel": target_rel,
                "sha256": _sha256_bytes(raw_bytes),
                "size": len(raw_bytes),
            }
        )

    manifest: dict[str, Any] = {
        "format_version": PATCH_FORMAT_VERSION,
        "patch_id": patch_id,
        "package_key": package_key,
        "slug": slug,
        "title": title,
        "engine": engine,
        "target_locale": locale,
        "tag_profile": tag_profile,
        "patch_version": ver_token,
        "mode": norm_mode,
        "partial": bool(partial),
        "author": str(author or "").strip(),
        "notes": str(notes or "").strip(),
        "created_at_utc": _utc_now_iso(),
        "base_fingerprints": base_fingerprints,
        "files": manifest_files,
        "warnings": warnings,
    }
    _validate_manifest_schema(manifest)

    out_file = Path(out_path).resolve()
    out_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(out_file.parent),
            prefix=f".{out_file.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_handle:
            tmp_path = Path(tmp_handle.name)
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "manifest.json",
                (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
            )
            written_arch: set[str] = set()
            for arch_path, raw_bytes, _target_rel in archive_items:
                norm_arch = _validate_archive_member_path(arch_path)
                if norm_arch in written_arch:
                    continue
                written_arch.add(norm_arch)
                zf.writestr(norm_arch, raw_bytes)
        os.replace(tmp_path, out_file)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return manifest


def check_base_fingerprints(
    game_dir: str | Path,
    base_fingerprints: dict[str, str],
) -> tuple[bool, list[dict[str, str]]]:
    """Verify expected original game file SHA-256 hashes (preferring pristine .bak on reinstall)."""
    game_root = Path(game_dir).resolve()
    if not game_root.is_dir():
        raise NotADirectoryError(f"Game directory not found: {game_root}")

    results: list[dict[str, str]] = []
    all_ok = True
    for rel_raw, expected_raw in sorted(base_fingerprints.items()):
        rel_posix = _validate_archive_member_path(str(rel_raw).replace("\\", "/"))
        expected_sha = str(expected_raw).upper()
        target = (game_root / rel_posix).resolve()
        if not target.is_relative_to(game_root):
            raise ValueError(f"Fingerprint path escapes game_dir: {rel_raw!r}")

        bak = target.with_name(target.name + ".bak")
        if bak.is_file():
            checked_source = "backup"
            actual_sha = sha256_file(bak)
        elif target.is_file():
            checked_source = "live"
            actual_sha = sha256_file(target)
        else:
            checked_source = "none"
            actual_sha = ""

        if checked_source == "none":
            status = "missing"
            all_ok = False
        elif actual_sha == expected_sha:
            status = "ok"
        else:
            status = "mismatch"
            all_ok = False

        results.append(
            {
                "rel_path": rel_posix,
                "status": status,
                "expected_sha256": expected_sha,
                "actual_sha256": actual_sha,
                "checked_source": checked_source,
            }
        )

    return all_ok, results


def _resolve_installed_manifest_path(game_root: Path, patch_id_or_key: str) -> Path:
    token = _validate_patch_id(patch_id_or_key)
    state_dir = game_root / MOJIKIT_STATE_DIR
    direct = state_dir / f"{token}.manifest.json"
    if direct.is_file():
        return direct.resolve()
    if state_dir.is_dir():
        for cand in sorted(state_dir.glob("*.manifest.json")):
            try:
                data = json.loads(cand.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and (
                data.get("package_key") == token or data.get("patch_id") == token
            ):
                return cand.resolve()
    raise FileNotFoundError(
        f"Installed patch manifest for {patch_id_or_key!r} not found under {state_dir}"
    )


def list_installed_patches(game_dir: str | Path) -> list[dict[str, Any]]:
    """Return metadata summaries of all Mojikit patches currently installed in game_dir."""
    game_root = Path(game_dir).resolve()
    if not game_root.is_dir():
        raise NotADirectoryError(f"Game directory not found: {game_root}")

    state_dir = game_root / MOJIKIT_STATE_DIR
    if not state_dir.is_dir():
        return []

    installed: list[dict[str, Any]] = []
    for manifest_file in sorted(state_dir.glob("*.manifest.json")):
        try:
            data = json.loads(manifest_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        files = data.get("files") if isinstance(data.get("files"), list) else []
        installed.append(
            {
                "package_key": str(data.get("package_key") or manifest_file.name.removesuffix(".manifest.json")),
                "patch_id": str(data.get("patch_id") or ""),
                "slug": str(data.get("slug") or ""),
                "title": str(data.get("title") or ""),
                "engine": str(data.get("engine") or ""),
                "target_locale": str(data.get("target_locale") or ""),
                "patch_version": str(data.get("patch_version") or ""),
                "mode": str(data.get("mode") or ""),
                "deployed_at_utc": str(data.get("deployed_at_utc") or ""),
                "file_count": len(files),
                "manifest_path": str(manifest_file.resolve()),
            }
        )
    return installed


def install_patch_package(
    patch_path: str | Path,
    game_dir: str | Path,
    *,
    force: bool = False,
) -> dict[str, Any]:
    """Install a .mjkpatch package transactionally into game_dir with .bak backup and rollback."""
    game_root = Path(game_dir).resolve()
    if not game_root.is_dir():
        raise NotADirectoryError(f"Game directory not found: {game_root}")

    with tempfile.TemporaryDirectory(prefix="mojikit_patch_") as tmp:
        extracted_root = Path(tmp)
        manifest = _safe_extract_patch(patch_path, extracted_root)

        base_fps = manifest.get("base_fingerprints") or {}
        fp_ok, fp_checks = check_base_fingerprints(game_root, base_fps)
        if not fp_ok and not force:
            bad = [c for c in fp_checks if c["status"] != "ok"]
            summary = "; ".join(
                f"{c['rel_path']} ({c['status']}: expected={c['expected_sha256'][:12]}..., "
                f"actual={(c['actual_sha256'][:12] + '...') if c['actual_sha256'] else 'missing'})"
                for c in bad[:5]
            )
            raise ValueError(
                f"Base game version fingerprint mismatch ({len(bad)} file(s)): {summary}. "
                "Verify your game version matches the patch, or re-run with --force."
            )

        mode = manifest["mode"]
        engine = manifest["engine"]
        package_key = _validate_patch_id(str(manifest.get("package_key") or manifest["patch_id"]))
        file_mappings: list[tuple[str | Path, str]] = []

        if mode == "rebuild":
            proj_dir = extracted_root / "project"
            if not (proj_dir / "game.json").is_file():
                raise ValueError("Rebuild .mjkpatch is missing project/game.json")
            adapter = get_adapter(engine)
            raw_mappings = adapter.build(
                game_root,
                proj_dir,
                partial=bool(manifest.get("partial", False)),
            )
            file_mappings = [(proj_dir / local_rel, game_rel) for local_rel, game_rel in raw_mappings]
        else:
            for entry in manifest["files"]:
                tgt_rel = entry.get("target_rel")
                if not tgt_rel:
                    continue
                src_file = (extracted_root / entry["archive_path"]).resolve()
                file_mappings.append((src_file, str(tgt_rel)))

        if not file_mappings:
            raise ValueError("Patch package produced zero deployable files.")

        manifest_path = game_root / MOJIKIT_STATE_DIR / f"{package_key}.manifest.json"
        deploy_manifest = deploy_files(game_root, file_mappings, manifest_path)

        # Strip transient temp local_path references and enrich manifest with patch metadata
        for fentry in deploy_manifest.get("files", []):
            if isinstance(fentry, dict):
                fentry["local_path"] = ""

        deploy_manifest.update(
            {
                "format_version": PATCH_FORMAT_VERSION,
                "package_key": package_key,
                "patch_id": manifest["patch_id"],
                "slug": manifest.get("slug", ""),
                "title": manifest.get("title", ""),
                "engine": engine,
                "target_locale": manifest.get("target_locale", ""),
                "patch_version": manifest.get("patch_version", ""),
                "mode": mode,
                "forced": bool(force and not fp_ok),
            }
        )
        atomic_write_json(manifest_path, deploy_manifest)

    return {
        "package_key": package_key,
        "patch_id": manifest["patch_id"],
        "title": manifest.get("title", ""),
        "engine": engine,
        "target_locale": manifest.get("target_locale", ""),
        "patch_version": manifest.get("patch_version", ""),
        "mode": mode,
        "forced": bool(force and not fp_ok),
        "file_count": len(deploy_manifest.get("files", [])),
        "manifest_path": str(manifest_path.resolve()),
        "fingerprint_checks": fp_checks,
    }


def verify_installed_patch(game_dir: str | Path, patch_id: str) -> tuple[bool, list[str]]:
    """Verify live deployed files and .bak backups for an installed Mojikit patch."""
    game_root = Path(game_dir).resolve()
    if not game_root.is_dir():
        return False, [f"Game directory not found: {game_root}"]

    try:
        manifest_path = _resolve_installed_manifest_path(game_root, patch_id)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError, OSError) as exc:
        return False, [str(exc)]

    raw_files = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(raw_files, list):
        return False, [f"Invalid patch manifest format: {manifest_path}"]

    file_mappings: list[tuple[str | Path, str]] = [
        ("", entry["rel_path"])
        for entry in raw_files
        if isinstance(entry, dict) and isinstance(entry.get("rel_path"), str)
    ]
    return verify_deploy(game_root, file_mappings, manifest_path)


def uninstall_installed_patch(game_dir: str | Path, patch_id: str) -> list[str]:
    """Restore original .bak backups, delete added files, and clean up .mojikit metadata."""
    game_root = Path(game_dir).resolve()
    if not game_root.is_dir():
        raise NotADirectoryError(f"Game directory not found: {game_root}")

    manifest_path = _resolve_installed_manifest_path(game_root, patch_id)
    actions = uninstall_deploy(game_root, manifest_path)

    state_dir = game_root / MOJIKIT_STATE_DIR
    if state_dir.is_dir():
        try:
            if not any(state_dir.iterdir()):
                state_dir.rmdir()
                actions.append(f"Removed empty directory {MOJIKIT_STATE_DIR}")
        except OSError:
            pass

    return actions
