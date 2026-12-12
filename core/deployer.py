"""Safe, idempotent deployment, SHA-256 verification, and clean uninstall for game targets."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.io_utils import atomic_write_json

_CHUNK_SIZE = 65536


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: str | Path) -> str:
    """Compute uppercase SHA-256 hex digest of a file by streaming chunks."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found for SHA-256: {file_path}")
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().upper()


def _normalize_rel_path(game_root: Path, rel_path: str) -> tuple[str, Path]:
    """Normalize a game-relative path and block directory traversal outside game_root."""
    if not rel_path or "\x00" in rel_path:
        raise ValueError(f"Invalid game-relative target path: {rel_path!r}")
    normalized = rel_path.replace("\\", "/").strip()
    if normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise ValueError(f"Game-relative target path must be relative: {rel_path!r}")
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"Path traversal is not allowed in target path: {rel_path!r}")

    rel_posix = "/".join(parts)
    target = (game_root / rel_posix).resolve()
    if target == game_root or not target.is_relative_to(game_root):
        raise ValueError(f"Resolved target path escapes game_dir: {rel_path!r}")

    backup = target.with_name(target.name + ".bak").resolve()
    if not backup.is_relative_to(game_root):
        raise ValueError(f"Resolved backup path escapes game_dir: {rel_path!r}")

    return rel_posix, target


def _stream_copy_bytes(src: Path, dst_handle: Any) -> None:
    with src.open("rb") as rf:
        while True:
            chunk = rf.read(_CHUNK_SIZE)
            if not chunk:
                break
            dst_handle.write(chunk)
    dst_handle.flush()
    os.fsync(dst_handle.fileno())


def _atomic_copy_file(src: Path, dst: Path) -> None:
    """Copy src to dst via a sibling temporary file + os.replace."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(dst.parent),
            prefix=f".{dst.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            _stream_copy_bytes(src, handle)
        os.replace(tmp_path, dst)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _direct_restore_file(src: Path, dst: Path) -> None:
    """Restore dst from src via direct chunk streaming (independent of os.replace)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("wb") as wf:
        _stream_copy_bytes(src, wf)


def _ensure_parent_dirs(target_parent: Path, game_root: Path, created_dirs: list[Path]) -> None:
    missing: list[Path] = []
    cur = target_parent
    while cur != game_root and cur.is_relative_to(game_root):
        if cur.exists():
            break
        missing.append(cur)
        cur = cur.parent
    for directory in reversed(missing):
        directory.mkdir(exist_ok=True)
        if directory not in created_dirs:
            created_dirs.append(directory)


def _remove_empty_dirs_safely(dirs: list[Path], game_root: Path) -> list[str]:
    removed: list[str] = []
    # Deduplicate and walk deepest paths first
    unique_dirs = sorted(set(dirs), key=lambda p: len(p.parts), reverse=True)
    for d in unique_dirs:
        cur = d
        while cur != game_root and cur.is_relative_to(game_root):
            if not cur.is_dir():
                break
            try:
                if any(cur.iterdir()):
                    break
                cur.rmdir()
                removed.append(f"Removed empty directory {cur.relative_to(game_root).as_posix()}")
            except OSError:
                break
            cur = cur.parent
    return removed


def deploy_files(
    game_dir: str | Path,
    file_mappings: list[tuple[str | Path, str]],
    state_manifest_path: str | Path,
) -> dict[str, Any]:
    """Atomically deploy built localization artifacts with idempotent .bak backups and rollback."""
    game_root = Path(game_dir).resolve()
    if not game_root.is_dir():
        raise NotADirectoryError(f"Game directory not found: {game_root}")

    manifest_path = Path(state_manifest_path).resolve()

    # Validate all inputs before mutating game_dir
    prepared: list[tuple[Path, str, Path]] = []
    seen_targets: set[str] = set()
    for local_built_path, game_rel_target in file_mappings:
        local_src = Path(local_built_path).resolve()
        if not local_src.is_file():
            raise FileNotFoundError(f"Built artifact not found: {local_src}")
        rel_posix, target_path = _normalize_rel_path(game_root, game_rel_target)
        if rel_posix in seen_targets:
            raise ValueError(f"Duplicate deployment target path: {rel_posix}")
        seen_targets.add(rel_posix)
        prepared.append((local_src, rel_posix, target_path))

    prev_entries: dict[str, dict[str, Any]] = {}
    if manifest_path.is_file():
        prev_data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        for entry in prev_data.get("files", []):
            if isinstance(entry, dict) and isinstance(entry.get("rel_path"), str):
                prev_entries[entry["rel_path"]] = entry

    rollback_stack: list[dict[str, Any]] = []
    created_dirs: list[Path] = []
    temp_snapshots: list[Path] = []
    manifest_files: list[dict[str, Any]] = []

    try:
        for local_src, rel_posix, target_path in prepared:
            backup_path = target_path.with_name(target_path.name + ".bak")
            backup_rel = f"{rel_posix}.bak"
            prev_entry = prev_entries.get(rel_posix)

            backup_exists = backup_path.is_file()
            target_existed_before_batch = target_path.is_file()

            if backup_exists:
                existed_before = True
                create_backup = False
                backup_sha256: str | None = sha256_file(backup_path)
            elif target_existed_before_batch:
                if (
                    prev_entry is not None
                    and prev_entry.get("existed_before") is False
                    and sha256_file(target_path) == prev_entry.get("deployed_sha256")
                ):
                    existed_before = False
                    create_backup = False
                    backup_sha256 = None
                else:
                    existed_before = True
                    create_backup = True
                    backup_sha256 = None
            else:
                existed_before = False
                create_backup = False
                backup_sha256 = None

            snapshot_path: Path | None = None
            if target_existed_before_batch and not create_backup:
                with tempfile.NamedTemporaryFile(mode="wb", prefix="loc_snap_", suffix=".tmp", delete=False) as sh:
                    snapshot_path = Path(sh.name)
                    _stream_copy_bytes(target_path, sh)
                temp_snapshots.append(snapshot_path)

            _ensure_parent_dirs(target_path.parent, game_root, created_dirs)

            rb_record: dict[str, Any] = {
                "target_path": target_path,
                "backup_path": backup_path,
                "backup_created": False,
                "target_existed_before_batch": target_existed_before_batch,
                "snapshot_path": snapshot_path,
            }
            rollback_stack.append(rb_record)

            if create_backup:
                _atomic_copy_file(target_path, backup_path)
                rb_record["backup_created"] = True
                backup_sha256 = sha256_file(backup_path)

            _atomic_copy_file(local_src, target_path)
            deployed_sha256 = sha256_file(target_path)

            manifest_files.append(
                {
                    "rel_path": rel_posix,
                    "local_path": str(local_src),
                    "existed_before": existed_before,
                    "backup_rel": backup_rel if existed_before else None,
                    "backup_sha256": backup_sha256 if existed_before else None,
                    "deployed_sha256": deployed_sha256,
                }
            )
    except Exception:
        for rb in reversed(rollback_stack):
            t_path: Path = rb["target_path"]
            b_path: Path = rb["backup_path"]
            s_path: Path | None = rb["snapshot_path"]
            try:
                if rb["backup_created"] and b_path.is_file():
                    _direct_restore_file(b_path, t_path)
                    b_path.unlink()
                elif s_path is not None and s_path.is_file():
                    _direct_restore_file(s_path, t_path)
                elif not rb["target_existed_before_batch"] and t_path.is_file():
                    t_path.unlink()
            except OSError:
                pass
        _remove_empty_dirs_safely(created_dirs, game_root)
        raise
    finally:
        for snap in temp_snapshots:
            if snap.exists():
                try:
                    snap.unlink()
                except OSError:
                    pass

    manifest = {
        "game_dir": str(game_root),
        "deployed_at_utc": _utc_now_iso(),
        "files": manifest_files,
    }
    atomic_write_json(manifest_path, manifest)
    return manifest


def verify_deploy(
    game_dir: str | Path,
    file_mappings: list[tuple[str | Path, str]],
    state_manifest_path: str | Path,
) -> tuple[bool, list[str]]:
    """Verify deployed targets, .bak backups, and local build artifacts against manifest SHA-256."""
    game_root = Path(game_dir).resolve()
    if not game_root.is_dir():
        return False, [f"Game directory not found: {game_root}"]

    manifest_path = Path(state_manifest_path).resolve()
    if not manifest_path.is_file():
        return False, [f"Deploy manifest not found: {manifest_path}"]

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return False, [f"Failed to read deploy manifest {manifest_path}: {exc}"]

    raw_files = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(raw_files, list):
        return False, [f"Invalid deploy manifest format in {manifest_path}"]

    manifest_by_rel: dict[str, dict[str, Any]] = {
        entry["rel_path"]: entry
        for entry in raw_files
        if isinstance(entry, dict) and isinstance(entry.get("rel_path"), str)
    }

    checks: list[tuple[str | Path | None, str]] = list(file_mappings)
    mapped_rels: set[str] = set()
    issues: list[str] = []
    details: list[str] = []

    for local_built_path, rel_path in checks:
        try:
            rel_posix, target_path = _normalize_rel_path(game_root, rel_path)
        except ValueError as exc:
            issues.append(str(exc))
            continue
        mapped_rels.add(rel_posix)

        entry = manifest_by_rel.get(rel_posix)
        if entry is None:
            issues.append(f"Missing manifest entry for {rel_posix}")
            continue

        if not target_path.is_file():
            issues.append(f"Missing deployed target file: {rel_posix}")
            continue

        live_sha = sha256_file(target_path)
        expected_sha = entry.get("deployed_sha256")
        if live_sha != expected_sha:
            issues.append(
                f"SHA-256 mismatch for {rel_posix}: live={live_sha}, manifest={expected_sha}"
            )
            continue

        if local_built_path is not None and str(local_built_path).strip():
            local_p = Path(local_built_path)
            if local_p.is_file():
                built_sha = sha256_file(local_p)
                if live_sha != built_sha:
                    issues.append(
                        f"SHA-256 mismatch vs built artifact for {rel_posix}: live={live_sha}, built={built_sha}"
                    )
                    continue

        if entry.get("existed_before"):
            backup_rel = entry.get("backup_rel") or f"{rel_posix}.bak"
            try:
                _, backup_path = _normalize_rel_path(game_root, backup_rel)
            except ValueError as exc:
                issues.append(str(exc))
                continue
            if not backup_path.is_file():
                issues.append(f"Missing backup file for overwritten target: {backup_rel}")
                continue
            bak_sha = sha256_file(backup_path)
            expected_bak_sha = entry.get("backup_sha256")
            if bak_sha != expected_bak_sha:
                issues.append(
                    f"Backup SHA-256 mismatch for {backup_rel}: live={bak_sha}, manifest={expected_bak_sha}"
                )
                continue
            details.append(f"OK {rel_posix} (sha256={live_sha}, backup={bak_sha})")
        else:
            details.append(f"OK {rel_posix} (sha256={live_sha}, added_file)")

    for rel_posix, entry in manifest_by_rel.items():
        if rel_posix in mapped_rels:
            continue
        try:
            _, target_path = _normalize_rel_path(game_root, rel_posix)
        except ValueError as exc:
            issues.append(str(exc))
            continue
        if not target_path.is_file():
            issues.append(f"Missing manifest-tracked target file: {rel_posix}")
            continue
        live_sha = sha256_file(target_path)
        if live_sha != entry.get("deployed_sha256"):
            issues.append(
                f"SHA-256 mismatch for {rel_posix}: live={live_sha}, manifest={entry.get('deployed_sha256')}"
            )
            continue
        details.append(f"OK {rel_posix} (sha256={live_sha})")

    if issues:
        return False, issues + details
    return True, details


def uninstall_deploy(
    game_dir: str | Path,
    state_manifest_path: str | Path,
) -> list[str]:
    """Restore .bak backups, delete newly added files, clean empty dirs, and remove manifest."""
    game_root = Path(game_dir).resolve()
    if not game_root.is_dir():
        raise NotADirectoryError(f"Game directory not found: {game_root}")

    manifest_path = Path(state_manifest_path).resolve()
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Deploy manifest not found: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    raw_files = manifest.get("files")
    if not isinstance(raw_files, list):
        raise ValueError(f"Invalid deploy manifest format in {manifest_path}")

    # Pre-validate all backups before modifying game_dir
    plan: list[tuple[str, Path, bool, Path | None, str | None]] = []
    for entry in raw_files:
        if not isinstance(entry, dict) or not isinstance(entry.get("rel_path"), str):
            continue
        rel_posix, target_path = _normalize_rel_path(game_root, entry["rel_path"])
        existed_before = bool(entry.get("existed_before"))
        backup_path: Path | None = None
        backup_sha = entry.get("backup_sha256")
        if existed_before:
            backup_rel = entry.get("backup_rel") or f"{rel_posix}.bak"
            _, backup_path = _normalize_rel_path(game_root, backup_rel)
            if not backup_path.is_file():
                raise FileNotFoundError(
                    f"Cannot safely restore {rel_posix}; backup missing: {backup_path}"
                )
            if backup_sha and sha256_file(backup_path) != backup_sha:
                raise ValueError(
                    f"Backup SHA-256 mismatch for {backup_rel}; refusing to restore corrupted backup."
                )
        plan.append((rel_posix, target_path, existed_before, backup_path, backup_sha))

    actions: list[str] = []
    candidate_dirs: list[Path] = []

    for rel_posix, target_path, existed_before, backup_path, backup_sha in plan:
        if existed_before and backup_path is not None:
            _atomic_copy_file(backup_path, target_path)
            if backup_sha and sha256_file(target_path) != backup_sha:
                raise ValueError(f"Restored file SHA-256 mismatch for {rel_posix}")
            backup_path.unlink()
            actions.append(f"Restored {rel_posix} from {backup_path.name} and removed backup")
        else:
            if target_path.is_file():
                target_path.unlink()
                actions.append(f"Deleted added file {rel_posix}")
            candidate_dirs.append(target_path.parent)

    actions.extend(_remove_empty_dirs_safely(candidate_dirs, game_root))
    manifest_path.unlink()
    actions.append(f"Removed manifest {manifest_path.name}")
    return actions
