"""Dynamic workspace/game path resolution and portable config loading."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GAMES_ROOT = WORKSPACE_ROOT / "games"

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_path_str(raw: str) -> str:
    """Expand ${VAR}, $VAR, %VAR% (Windows), and ~ user home references."""
    def _repl(match: re.Match[str]) -> str:
        return os.environ.get(match.group(1), "")

    expanded = _ENV_VAR_RE.sub(_repl, raw.strip())
    expanded = os.path.expandvars(expanded)
    return os.path.expanduser(expanded)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def resolve_games_root(cli_root: str | Path | None = None) -> Path:
    """Resolve the projects root directory (CLI flag -> LOC_GAMES_ROOT -> workspace games/)."""
    if cli_root is not None and str(cli_root).strip():
        return Path(_expand_path_str(str(cli_root))).resolve()
    env_root = os.environ.get("LOC_GAMES_ROOT", "").strip()
    if env_root:
        return Path(_expand_path_str(env_root)).resolve()
    return DEFAULT_GAMES_ROOT.resolve()


def load_project_config(project_dir: str | Path) -> dict[str, Any]:
    """Load game.json merged with optional untracked game.local.json override."""
    proj = Path(project_dir).resolve()
    cfg: dict[str, Any] = {}

    game_json = proj / "game.json"
    if game_json.is_file():
        loaded = json.loads(game_json.read_text(encoding="utf-8-sig"))
        if isinstance(loaded, dict):
            cfg = loaded

    local_json = proj / "game.local.json"
    if local_json.is_file():
        local_loaded = json.loads(local_json.read_text(encoding="utf-8-sig"))
        if isinstance(local_loaded, dict):
            cfg = _deep_merge(cfg, local_loaded)

    return cfg


def resolve_project_file(
    project_dir: str | Path,
    rel_or_abs: str | Path,
    *,
    allow_outside: bool = False,
) -> Path:
    """Resolve a path configured inside a project directory while guarding traversal."""
    proj = Path(project_dir).resolve()
    raw = str(rel_or_abs).strip()
    if not raw or "\x00" in raw:
        raise ValueError(f"Invalid project file path: {rel_or_abs!r}")

    normalized = _expand_path_str(raw).replace("\\", "/")
    cand = Path(normalized)
    resolved = cand.resolve() if cand.is_absolute() else (proj / cand).resolve()

    if not allow_outside and not resolved.is_relative_to(proj):
        raise ValueError(f"Configured file path escapes project directory: {rel_or_abs!r}")
    return resolved


def resolve_game_dir(
    slug: str,
    project_dir: str | Path,
    project_cfg: dict[str, Any],
    cli_override: str | None = None,
    manifest: dict[str, Any] | None = None,
) -> Path:
    """Resolve the target game directory via CLI -> env -> game.local.json/game.json -> manifest."""
    proj = Path(project_dir).resolve()
    slug_env = re.sub(r"[^A-Z0-9]+", "_", (slug or "").upper()).strip("_")

    candidates: list[str] = []
    if cli_override and cli_override.strip():
        candidates.append(cli_override.strip())
    if slug_env:
        env_slug_val = os.environ.get(f"LOC_GAME_DIR_{slug_env}", "").strip()
        if env_slug_val:
            candidates.append(env_slug_val)
    env_generic = os.environ.get("LOC_GAME_DIR", "").strip()
    if env_generic:
        candidates.append(env_generic)
    cfg_val = str(project_cfg.get("game_dir") or "").strip()
    if cfg_val:
        candidates.append(cfg_val)
    if manifest:
        man_val = str(manifest.get("game_dir") or "").strip()
        if man_val:
            candidates.append(man_val)

    for raw in candidates:
        expanded = _expand_path_str(raw)
        if not expanded or re.search(r"%\w+%", expanded):
            continue
        cand_path = Path(expanded)
        if not cand_path.is_absolute():
            cand_path = proj / cand_path
        return cand_path.resolve()

    env_hint = f"LOC_GAME_DIR_{slug_env}" if slug_env else "LOC_GAME_DIR"
    raise ValueError(
        f"Target game_dir is not configured for {slug!r}. "
        f"Provide --game-dir, set {env_hint} / LOC_GAME_DIR, or configure 'game_dir' in "
        f"{proj / 'game.local.json'} (or game.json)."
    )


def to_portable_path(target: str | Path, base_dir: str | Path) -> str:
    """Return a POSIX path relative to base_dir when inside it, else POSIX path."""
    base = Path(base_dir).resolve()
    tgt = Path(target).resolve()
    if tgt == base:
        return "."
    if tgt.is_relative_to(base):
        return tgt.relative_to(base).as_posix()
    return tgt.as_posix()
