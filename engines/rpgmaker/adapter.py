"""RPG Maker MV/MZ engine adapter with auto-detected www/data vs data and partial-safe JSON build."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from core.io_utils import atomic_write_json
from core.qa import validate_tsv_file
from core.schema import read_master_tsv, write_master_tsv
from engines.base import EngineAdapter, resolve_source_tsv, resolve_tag_profile

_DB_FIELDS: dict[str, tuple[str, ...]] = {
    "Actors.json": ("name", "nickname", "profile"),
    "Classes.json": ("name",),
    "Skills.json": ("name", "description", "message1", "message2"),
    "Items.json": ("name", "description"),
    "Weapons.json": ("name", "description"),
    "Armors.json": ("name", "description"),
    "Enemies.json": ("name",),
    "States.json": ("name", "message1", "message2", "message3", "message4"),
}
_MAP_RE = re.compile(r"^Map\d+\.json$", re.IGNORECASE)
_BLOCK_KEY_RE = re.compile(r"^(.+)\.(\d+)\.block\.(\d+)\.(401|405)$")


def _detect_data_layout(game_dir: Path) -> tuple[Path, str, str]:
    """Detect RPG Maker MV (www/data) vs MZ (data) layout."""
    root = Path(game_dir).resolve()
    mv_dir = root / "www" / "data"
    if mv_dir.is_dir():
        return mv_dir, "www/data", "mv"
    mz_dir = root / "data"
    if mz_dir.is_dir():
        return mz_dir, "data", "mz"
    raise FileNotFoundError(f"RPG Maker data directory not found under {root} (expected www/data or data)")


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _extract_event_commands(
    fname: str,
    list_path: str,
    cmd_list: list[Any],
    context: str,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if not isinstance(cmd_list, list):
        return entries

    n = len(cmd_list)
    idx = 0
    current_speaker = ""

    while idx < n:
        cmd = cmd_list[idx]
        if not isinstance(cmd, dict):
            idx += 1
            continue

        code = cmd.get("code")
        params = cmd.get("parameters") or []

        if code == 101:
            current_speaker = ""
            if len(params) >= 5 and isinstance(params[4], str) and params[4].strip():
                current_speaker = params[4]
                entries.append(
                    {
                        "key": f"{fname}#{list_path}.{idx}.parameters.4",
                        "context": context,
                        "source": params[4],
                        "target": "",
                    }
                )
            idx += 1
            continue

        if code in (401, 405):
            start_idx = idx
            lines: list[str] = []
            while idx < n and isinstance(cmd_list[idx], dict) and cmd_list[idx].get("code") == code:
                c_params = cmd_list[idx].get("parameters") or []
                line_val = str(c_params[0]) if c_params and c_params[0] is not None else ""
                lines.append(line_val)
                idx += 1
            end_idx = idx - 1
            joined = "\n".join(lines)
            if joined.strip():
                rec: dict[str, Any] = {
                    "key": f"{fname}#{list_path}.{start_idx}.block.{end_idx}.{code}",
                    "context": context,
                    "source": joined,
                    "target": "",
                }
                if code == 401 and current_speaker:
                    rec["speaker"] = current_speaker
                entries.append(rec)
            current_speaker = ""
            continue

        if code == 102 and params and isinstance(params[0], list):
            for c_idx, choice in enumerate(params[0]):
                if isinstance(choice, str) and choice.strip():
                    entries.append(
                        {
                            "key": f"{fname}#{list_path}.{idx}.parameters.0.{c_idx}",
                            "context": context,
                            "source": choice,
                            "target": "",
                        }
                    )
            current_speaker = ""
            idx += 1
            continue

        if code != 0:
            current_speaker = ""
        idx += 1

    return entries


def _navigate_parent(root_obj: Any, tokens: list[str]) -> tuple[Any, str | int]:
    cur = root_obj
    for tok in tokens[:-1]:
        if isinstance(cur, list):
            cur = cur[int(tok)]
        elif isinstance(cur, dict):
            cur = cur[tok]
        else:
            raise KeyError(f"Cannot traverse token {tok!r} on {type(cur).__name__}")
    last = tokens[-1]
    return cur, (int(last) if isinstance(cur, list) else last)


def _apply_coordinate(root_obj: Any, coord: str, target_text: str) -> None:
    m_block = _BLOCK_KEY_RE.match(coord)
    if m_block:
        list_path, start_s, end_s, _code_s = m_block.groups()
        start_idx = int(start_s)
        end_idx = int(end_s)
        parent, leaf = _navigate_parent(root_obj, list_path.split("."))
        cmd_list = parent[leaf]
        count = end_idx - start_idx + 1
        lines = target_text.replace("\r\n", "\n").split("\n")
        if len(lines) == count:
            for offset, line in enumerate(lines):
                cmd_list[start_idx + offset]["parameters"][0] = line
        elif len(lines) < count:
            for offset in range(count):
                cmd_list[start_idx + offset]["parameters"][0] = lines[offset] if offset < len(lines) else ""
        else:
            for offset in range(count - 1):
                cmd_list[start_idx + offset]["parameters"][0] = lines[offset]
            cmd_list[end_idx]["parameters"][0] = "\n".join(lines[count - 1 :])
        return

    parent, leaf = _navigate_parent(root_obj, coord.split("."))
    parent[leaf] = target_text


class RpgMakerAdapter(EngineAdapter):
    """Adapter for RPG Maker MV (www/data) and MZ (data)."""

    name = "rpgmaker-mv-mz"

    def probe(self, game_dir: Path) -> dict[str, Any]:
        root = Path(game_dir).resolve()
        data_dir, data_rel, variant = _detect_data_layout(root)

        system_title = ""
        sys_path = data_dir / "System.json"
        if sys_path.is_file():
            try:
                sys_data = _load_json(sys_path)
                system_title = str(sys_data.get("gameTitle") or "").strip()
            except (OSError, ValueError):
                pass

        db_names = [*_DB_FIELDS.keys(), "Troops.json", "CommonEvents.json"]
        database_files = [name for name in db_names if (data_dir / name).is_file()]
        map_files = sorted(p.name for p in data_dir.iterdir() if p.is_file() and _MAP_RE.match(p.name))

        fonts_root = (root / "www" / "fonts") if variant == "mv" else (root / "fonts")
        fonts = (
            sorted(p.relative_to(root).as_posix() for p in fonts_root.iterdir() if p.is_file())
            if fonts_root.is_dir()
            else []
        )

        return {
            "engine": self.name,
            "variant": variant,
            "data_dir": str(data_dir),
            "data_rel_prefix": data_rel,
            "system_title": system_title,
            "database_files": database_files,
            "map_files": map_files,
            "fonts": fonts,
            "notes": [
                f"Detected RPG Maker {variant.upper()} JSON directory at {data_rel}/.",
                "Preserve RPG Maker escape sequences (\\N[n], \\V[n], \\C[n], \\I[n]) and line counts.",
            ],
        }

    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, Any]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()
        data_dir, _, _ = _detect_data_layout(root)

        entries: list[dict[str, Any]] = []

        # 1. System.json
        sys_path = data_dir / "System.json"
        if sys_path.is_file():
            sys_data = _load_json(sys_path)
            if isinstance(sys_data, dict):
                title = sys_data.get("gameTitle")
                if isinstance(title, str) and title.strip():
                    entries.append(
                        {
                            "key": "System.json#gameTitle",
                            "context": "System.json/title",
                            "source": title,
                            "target": "",
                        }
                    )
                for list_field in ("armorTypes", "elements", "equipTypes", "skillTypes", "weaponTypes"):
                    arr = sys_data.get(list_field)
                    if isinstance(arr, list):
                        for idx, val in enumerate(arr):
                            if isinstance(val, str) and val.strip():
                                entries.append(
                                    {
                                        "key": f"System.json#{list_field}.{idx}",
                                        "context": "System.json/system",
                                        "source": val,
                                        "target": "",
                                    }
                                )
                terms = sys_data.get("terms")
                if isinstance(terms, dict):
                    for term_group in ("basic", "commands", "params"):
                        arr = terms.get(term_group)
                        if isinstance(arr, list):
                            for idx, val in enumerate(arr):
                                if isinstance(val, str) and val.strip():
                                    entries.append(
                                        {
                                            "key": f"System.json#terms.{term_group}.{idx}",
                                            "context": "System.json/terms",
                                            "source": val,
                                            "target": "",
                                        }
                                    )
                    msgs = terms.get("messages")
                    if isinstance(msgs, dict):
                        for msg_key in sorted(msgs.keys()):
                            val = msgs[msg_key]
                            if isinstance(val, str) and val.strip():
                                entries.append(
                                    {
                                        "key": f"System.json#terms.messages.{msg_key}",
                                        "context": "System.json/terms",
                                        "source": val,
                                        "target": "",
                                    }
                                )

        # 2. Database JSON arrays
        for fname, fields in _DB_FIELDS.items():
            fpath = data_dir / fname
            if not fpath.is_file():
                continue
            arr = _load_json(fpath)
            if not isinstance(arr, list):
                continue
            for idx, item in enumerate(arr):
                if not isinstance(item, dict):
                    continue
                for field in fields:
                    val = item.get(field)
                    if isinstance(val, str) and val.strip():
                        entries.append(
                            {
                                "key": f"{fname}#{idx}.{field}",
                                "context": fname,
                                "source": val,
                                "target": "",
                            }
                        )

        # 3. Troops.json battle event pages
        troops_path = data_dir / "Troops.json"
        if troops_path.is_file():
            troops = _load_json(troops_path)
            if isinstance(troops, list):
                for t_idx, troop in enumerate(troops):
                    if not isinstance(troop, dict):
                        continue
                    for p_idx, page in enumerate(troop.get("pages") or []):
                        if isinstance(page, dict):
                            entries.extend(
                                _extract_event_commands(
                                    "Troops.json",
                                    f"{t_idx}.pages.{p_idx}.list",
                                    page.get("list") or [],
                                    context="Troops.json",
                                )
                            )

        # 4. CommonEvents.json
        ce_path = data_dir / "CommonEvents.json"
        if ce_path.is_file():
            ces = _load_json(ce_path)
            if isinstance(ces, list):
                for ce_idx, ce in enumerate(ces):
                    if isinstance(ce, dict):
                        entries.extend(
                            _extract_event_commands(
                                "CommonEvents.json",
                                f"{ce_idx}.list",
                                ce.get("list") or [],
                                context="CommonEvents.json",
                            )
                        )

        # 5. Map*.json
        for map_path in sorted(data_dir.iterdir(), key=lambda p: p.name.lower()):
            if not (map_path.is_file() and _MAP_RE.match(map_path.name)):
                continue
            fname = map_path.name
            map_data = _load_json(map_path)
            if not isinstance(map_data, dict):
                continue
            disp = map_data.get("displayName")
            if isinstance(disp, str) and disp.strip():
                entries.append(
                    {
                        "key": f"{fname}#displayName",
                        "context": fname,
                        "source": disp,
                        "target": "",
                    }
                )
            events = map_data.get("events")
            if isinstance(events, list):
                for ev_idx, ev in enumerate(events):
                    if not isinstance(ev, dict):
                        continue
                    for p_idx, page in enumerate(ev.get("pages") or []):
                        if isinstance(page, dict):
                            entries.extend(
                                _extract_event_commands(
                                    fname,
                                    f"events.{ev_idx}.pages.{p_idx}.list",
                                    page.get("list") or [],
                                    context=fname,
                                )
                            )

        master_out = proj / "data" / "master_en.tsv"
        existing_targets: dict[tuple[str, str], str] = {}
        if master_out.is_file():
            for row in read_master_tsv(master_out):
                if str(row.get("target") or "").strip():
                    existing_targets[(row["key"], row["context"])] = row["target"]
        for rec in entries:
            prev = existing_targets.get((rec["key"], rec["context"]))
            if prev:
                rec["target"] = prev

        write_master_tsv(master_out, entries, schema="canonical")
        return entries

    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()
        data_dir, data_rel, _ = _detect_data_layout(root)

        tsv_path = resolve_source_tsv(proj)
        profile = resolve_tag_profile(proj, default="rpgmaker")

        report = validate_tsv_file(tsv_path, profile=profile, allow_empty=partial)
        if report["error_count"] > 0:
            preview = "; ".join(report["errors"][:5])
            raise ValueError(
                f"RPG Maker TSV QA failed for {tsv_path} ({report['error_count']} errors): {preview}"
            )

        rows = read_master_tsv(tsv_path)

        build_data_dir = proj / "build" / data_rel
        build_data_dir.mkdir(parents=True, exist_ok=True)

        # Clone all source JSONs safely without mutating game_dir
        cloned_files: list[str] = []
        for src_json in sorted(data_dir.glob("*.json"), key=lambda p: p.name.lower()):
            dst_json = build_data_dir / src_json.name
            shutil.copy2(src_json, dst_json)
            cloned_files.append(src_json.name)

        # Group non-empty translations by filename (untranslated entries stay original source text)
        updates_by_file: dict[str, list[tuple[str, str]]] = {}
        for row in rows:
            target_text = str(row.get("target") or "")
            if not target_text.strip():
                continue
            key = str(row["key"])
            if "#" not in key:
                continue
            fname, coord = key.split("#", 1)
            updates_by_file.setdefault(fname, []).append((coord, target_text))

        for fname, coord_updates in updates_by_file.items():
            target_json = build_data_dir / fname
            if not target_json.is_file():
                continue
            data_obj = _load_json(target_json)
            for coord, target_text in coord_updates:
                _apply_coordinate(data_obj, coord, target_text)
            atomic_write_json(target_json, data_obj, indent=2)

        return [
            (f"build/{data_rel}/{fname}", f"{data_rel}/{fname}")
            for fname in cloned_files
        ]


class RpgMakerClassicAdapter(EngineAdapter):
    """Scaffold adapter for RPG Maker XP/VX/VX Ace (.rgss3a/.rxdata/.rvdata/.rvdata2)."""

    name = "rpgmaker-classic"

    def probe(self, game_dir: Path) -> dict[str, Any]:
        root = Path(game_dir).resolve()
        archives: list[str] = []
        data_files: list[str] = []
        if root.is_dir():
            for ext in ("*.rgss3a", "*.rgss2a", "*.rgssad"):
                archives.extend(p.relative_to(root).as_posix() for p in root.rglob(ext))
            for ext in ("*.rvdata2", "*.rvdata", "*.rxdata"):
                data_files.extend(p.relative_to(root).as_posix() for p in root.rglob(ext))
        return {
            "engine": self.name,
            "game_dir": str(root),
            "archives": sorted(archives),
            "data_files": sorted(data_files),
            "rea_guidance": ["inspect_artifact", "extract_artifact"],
            "notes": [
                "RPG Maker XP/VX/VX Ace uses RGSS archives and Ruby Marshal binary data files.",
                "Unpack RGSS archives and decode Ruby Marshal tables before extracting strings.",
            ],
        }

    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, Any]]:
        raise NotImplementedError(
            "Extraction for 'rpgmaker-classic' requires unpacking RGSS archives "
            "(.rgss3a/.rgss2a/.rgssad) and parsing Ruby Marshal (.rvdata2/.rxdata) files."
        )

    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        raise NotImplementedError(
            "Build for 'rpgmaker-classic' requires serializing Ruby Marshal (.rvdata2/.rxdata) "
            "or generating a Data/ patch directory."
        )
