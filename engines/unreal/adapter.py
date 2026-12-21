"""Unreal Engine 4/5 adapter supporting .locres (*_P.pak) and IoStore Zen text assets (*_P.utoc/.ucas)."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Any

from core.config import load_project_config
from core.glossary import load_glossary_rules
from core.qa import load_protected_speakers, validate_tsv_file
from core.schema import read_master_tsv, write_master_tsv
from engines.base import (
    EngineAdapter,
    resolve_source_tsv,
    resolve_tag_profile,
    resolve_target_locale,
)
from engines.unreal.codecs import detect_oodle_backend
from engines.unreal.locres import parse_locres, patch_locres_bytes
from engines.unreal.pak import PakInfo, inspect_pak, read_pak_entry, write_uncompressed_pak
from engines.unreal.utoc import (
    UtocInfo,
    inspect_utoc,
    read_utoc_chunk,
    write_uncompressed_iostore_patch,
)
from engines.unreal.zen_asset import (
    append_language_to_zen_multilang_table,
    extract_zen_fstring_table,
    parse_zen_multilang_table,
    patch_zen_asset_by_keys,
)

_PATCH_NAME_RE = re.compile(r"_p$", re.IGNORECASE)
_DEFAULT_IOSTORE_TEXT_PATTERNS = (
    "*DA_LocalizeTextData_*.uasset",
    "*LocalizeText*.uasset",
    "*StringTable*.uasset",
    "*/Text/*.uasset",
    "*/Localization/*.uasset",
)


def _find_paks_dir(game_dir: Path) -> Path | None:
    if not game_dir.is_dir():
        return None
    for child in sorted(game_dir.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir() or child.name.lower() == "engine":
            continue
        for sub in child.iterdir():
            if sub.is_dir() and sub.name.lower() == "content":
                for sub2 in sub.iterdir():
                    if sub2.is_dir() and sub2.name.lower() == "paks":
                        return sub2
    # Fallback recursive search
    for paks in sorted(game_dir.rglob("Paks")):
        if paks.is_dir() and "engine" not in [p.lower() for p in paks.relative_to(game_dir).parts]:
            return paks
    return None


def _is_patch_archive(path: Path) -> bool:
    return bool(_PATCH_NAME_RE.search(path.stem))


def _is_game_locres(rel_path: str) -> bool:
    low = rel_path.replace("\\", "/").lstrip("/").lower()
    return low.endswith(".locres") and not low.startswith("engine/")


def _matches_any_glob(rel_path: str, patterns: list[str] | tuple[str, ...]) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("/")
    norm_low = norm.lower()
    for pat in patterns:
        p_norm = pat.replace("\\", "/").lstrip("/").lower()
        if p_norm.startswith("**/"):
            p_norm = "*" + p_norm[2:]
        if fnmatch.fnmatch(norm_low, p_norm) or fnmatch.fnmatch(Path(norm_low).name, p_norm):
            return True
    return False


def _read_existing_targets(project_dir: Path, locale: str) -> dict[tuple[str, str], str]:
    targets: dict[tuple[str, str], str] = {}
    for cand in (
        project_dir / "data" / f"{locale}.tsv",
        project_dir / "data" / "id.tsv",
        project_dir / "data" / "target.tsv",
    ):
        if cand.is_file():
            for row in read_master_tsv(cand):
                tgt = str(row.get("target") or "")
                if tgt.strip():
                    targets[(row["key"], row.get("context", ""))] = tgt
            break
    return targets


def _patch_ini_text(orig_text: str, section: str, append_lines: list[str]) -> str:
    """Insert append_lines idempotently at the end of the given INI section (or create it)."""
    newline = "\r\n" if "\r\n" in orig_text else "\n"
    has_bom = orig_text.startswith("\ufeff")
    body = orig_text[1:] if has_bom else orig_text
    lines = body.splitlines()
    existing_stripped = {line.strip() for line in lines}
    to_add = [line.strip() for line in append_lines if str(line).strip() and str(line).strip() not in existing_stripped]
    if not to_add:
        return orig_text

    sec_norm = section.strip().lower()
    sec_start: int | None = None
    for idx, line in enumerate(lines):
        if line.strip().lower() == sec_norm:
            sec_start = idx
            break

    if sec_start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(section.strip())
        lines.extend(to_add)
    else:
        insert_at = sec_start + 1
        while insert_at < len(lines) and not lines[insert_at].strip().startswith("["):
            insert_at += 1
        # Insert before trailing blank lines of the section
        while insert_at > sec_start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines[insert_at:insert_at] = to_add

    rendered = newline.join(lines) + newline
    return ("\ufeff" + rendered) if has_bom else rendered


def _load_unreal_cfg(project_dir: Path) -> dict[str, Any]:
    cfg = load_project_config(project_dir)
    ue_cfg = cfg.get("unreal")
    return dict(ue_cfg) if isinstance(ue_cfg, dict) else {}


def _read_pe_rsrc_bytes(exe_path: Path, max_bytes: int = 2 * 1024 * 1024) -> bytes:
    """Read the .rsrc section of a Windows PE binary (where VS_VERSION_INFO resides)."""
    with exe_path.open("rb") as handle:
        dos = handle.read(64)
        if len(dos) < 64 or dos[:2] != b"MZ":
            return b""
        pe_off = int.from_bytes(dos[0x3C:0x40], "little")
        handle.seek(pe_off)
        pe_hdr = handle.read(24)
        if len(pe_hdr) < 24 or pe_hdr[:4] != b"PE\x00\x00":
            return b""
        num_sections = int.from_bytes(pe_hdr[6:8], "little")
        opt_hdr_size = int.from_bytes(pe_hdr[20:22], "little")
        handle.seek(pe_off + 24 + opt_hdr_size)
        for _ in range(num_sections):
            sec = handle.read(40)
            if len(sec) < 40:
                break
            sec_name = sec[0:8].split(b"\x00", 1)[0]
            if sec_name == b".rsrc":
                raw_size = int.from_bytes(sec[16:20], "little")
                raw_ptr = int.from_bytes(sec[20:24], "little")
                handle.seek(raw_ptr)
                return handle.read(min(raw_size, max_bytes))
    return b""


def _detect_ue_version_hint(game_dir: Path) -> str | None:
    """Scan shipping EXE PE .rsrc version info for ++UE4+/++UE5+ build identifier."""
    pat_ascii = re.compile(rb"\+\+UE[45]\+Release-[0-9.]+(?:-[A-Za-z0-9_]+)?")
    pat_utf16 = re.compile(
        rb"\+\x00\+\x00U\x00E\x00[45]\x00\+\x00R\x00e\x00l\x00e\x00a\x00s\x00e\x00-\x00(?:[0-9A-Za-z._-]\x00)+"
    )
    for exe in sorted(game_dir.rglob("*Shipping*.exe")):
        try:
            rsrc = _read_pe_rsrc_bytes(exe)
            if not rsrc:
                continue
            m16 = pat_utf16.search(rsrc)
            if m16:
                return m16.group(0).decode("utf-16-le", errors="ignore")
            m = pat_ascii.search(rsrc)
            if m:
                return m.group(0).decode("ascii", errors="ignore")
        except OSError:
            continue
    return None


class UnrealAdapter(EngineAdapter):
    """Adapter for Unreal Engine 4 & 5 (.locres + *_P.pak and IoStore *_P.utoc/.ucas)."""

    name = "unreal"

    def _scan_archives(
        self,
        game_dir: Path,
        oodle_dll_path: str | Path | None = None,
    ) -> tuple[Path | None, list[PakInfo], list[UtocInfo], list[str]]:
        paks_dir = _find_paks_dir(game_dir)
        pak_infos: list[PakInfo] = []
        utoc_infos: list[UtocInfo] = []
        notes: list[str] = []

        if paks_dir is None:
            notes.append("No Content/Paks directory found under game_dir.")
            return None, pak_infos, utoc_infos, notes

        for pak_path in sorted(paks_dir.glob("*.pak"), key=lambda p: p.name.lower()):
            if _is_patch_archive(pak_path):
                continue
            try:
                pak_infos.append(inspect_pak(pak_path))
            except (OSError, ValueError) as exc:
                notes.append(f"Failed to inspect {pak_path.name}: {exc}")

        for utoc_path in sorted(paks_dir.glob("*.utoc"), key=lambda p: p.name.lower()):
            if _is_patch_archive(utoc_path) or utoc_path.stem.lower() == "global":
                continue
            try:
                utoc_infos.append(inspect_utoc(utoc_path))
            except (OSError, ValueError) as exc:
                notes.append(f"Failed to inspect {utoc_path.name}: {exc}")

        return paks_dir, pak_infos, utoc_infos, notes

    def probe(self, game_dir: Path) -> dict[str, Any]:
        root = Path(game_dir).resolve()
        paks_dir, pak_infos, utoc_infos, notes = self._scan_archives(root)
        oodle = detect_oodle_backend()

        locres_candidates: list[str] = []
        engine_locres_count = 0
        text_asset_candidates: list[str] = []
        encrypted = False
        signed = False
        oodle_required = False

        # Loose .locres under Content/Localization
        if root.is_dir():
            for loose in sorted(root.rglob("*.locres")):
                rel = loose.relative_to(root).as_posix()
                if _is_game_locres(rel):
                    locres_candidates.append(rel)

        paks_summary: list[dict[str, Any]] = []
        for pi in pak_infos:
            if pi.encrypted_index:
                encrypted = True
                notes.append(f"PAK {pi.path.name} has an AES-encrypted index (GUID={pi.encryption_guid}).")
            if any(m.lower() == "oodle" for m in pi.compression_methods):
                oodle_required = True
            for rel_path in sorted(pi.entries.keys()):
                if _is_game_locres(rel_path):
                    locres_candidates.append(rel_path)
                elif rel_path.lower().endswith(".locres"):
                    engine_locres_count += 1
            paks_summary.append(
                {
                    "name": pi.path.name,
                    "version": pi.version,
                    "encrypted": pi.encrypted_index,
                    "compression_methods": pi.compression_methods,
                    "entry_count": pi.entry_count,
                }
            )

        utocs_summary: list[dict[str, Any]] = []
        for ui in utoc_infos:
            if ui.encrypted:
                encrypted = True
                notes.append(f"IoStore {ui.utoc_path.name} is AES-encrypted.")
            if ui.signed:
                signed = True
                notes.append(f"IoStore {ui.utoc_path.name} is signed; verify signature bypass before deploying mods.")
            if any(m.lower() == "oodle" for m in ui.compression_methods):
                oodle_required = True
            for rel_path in sorted(ui.entries.keys()):
                if rel_path.lower().startswith("engine/"):
                    continue
                if rel_path.lower().endswith(".uasset") and _matches_any_glob(
                    rel_path, _DEFAULT_IOSTORE_TEXT_PATTERNS
                ):
                    text_asset_candidates.append(rel_path)
            utocs_summary.append(
                {
                    "name": ui.utoc_path.name,
                    "version": ui.version,
                    "encrypted": ui.encrypted,
                    "signed": ui.signed,
                    "compression_methods": ui.compression_methods,
                    "entry_count": len(ui.entries),
                }
            )

        locres_candidates = sorted(set(locres_candidates))
        text_asset_candidates = sorted(set(text_asset_candidates))

        if locres_candidates and text_asset_candidates:
            mode = "mixed"
        elif locres_candidates:
            mode = "locres"
        elif text_asset_candidates or utoc_infos:
            mode = "iostore"
        else:
            mode = "locres"

        if oodle_required and not oodle["available"]:
            notes.append(
                "Oodle compression detected. Configure MOJIKIT_OODLE_DLL (oo2core_*_win64.dll) or "
                "game.local.json (unreal.oodle_dll_path) to extract compressed entries. "
                "Building and installing *_P patches does not require Oodle."
            )

        return {
            "engine": self.name,
            "game_dir": str(root),
            "paks_dir": paks_dir.relative_to(root).as_posix() if paks_dir is not None else None,
            "engine_version": _detect_ue_version_hint(root),
            "mode": mode,
            "encrypted": encrypted,
            "signed": signed,
            "oodle_required": oodle_required,
            "oodle_available": bool(oodle["available"]),
            "oodle_backend": oodle["kind"],
            "paks": paks_summary,
            "utocs": utocs_summary,
            "locres_candidates": locres_candidates,
            "engine_locres_count": engine_locres_count,
            "text_asset_candidates": text_asset_candidates,
            "notes": notes,
        }

    def _resolve_mode(
        self,
        ue_cfg: dict[str, Any],
        pak_infos: list[PakInfo],
        utoc_infos: list[UtocInfo],
        root: Path,
    ) -> str:
        explicit = str(ue_cfg.get("mode") or "auto").strip().lower()
        if explicit in ("locres", "iostore"):
            return explicit
        # Auto: prefer game .locres if found, otherwise IoStore text assets
        for pi in pak_infos:
            if any(_is_game_locres(k) for k in pi.entries):
                return "locres"
        if any(_is_game_locres(p.relative_to(root).as_posix()) for p in root.rglob("*.locres")):
            return "locres"
        if utoc_infos:
            return "iostore"
        return "locres"

    def _select_locres_targets(
        self,
        root: Path,
        pak_infos: list[PakInfo],
        ue_cfg: dict[str, Any],
    ) -> list[tuple[str, PakInfo | None]]:
        configured = ue_cfg.get("locres_targets")
        source_locale = str(ue_cfg.get("source_locale") or "en").strip().lower()

        found: list[tuple[str, PakInfo | None]] = []
        seen: set[str] = set()

        for loose in sorted(root.rglob("*.locres")):
            rel = loose.relative_to(root).as_posix()
            if _is_game_locres(rel) and rel.lower() not in seen:
                seen.add(rel.lower())
                found.append((rel, None))

        for pi in pak_infos:
            if pi.encrypted_index:
                raise ValueError(
                    f"Encrypted Unreal archive detected ({pi.path.name}); AES decryption is not configured."
                )
            for rel in sorted(pi.entries.keys()):
                if _is_game_locres(rel) and rel.lower() not in seen:
                    seen.add(rel.lower())
                    found.append((rel, pi))

        if isinstance(configured, list) and configured:
            wanted = {str(x).replace("\\", "/").lstrip("/").lower() for x in configured}
            selected = [item for item in found if item[0].lower() in wanted]
            if selected:
                return selected

        # Filter to source_locale directory if multiple locales exist (e.g. /en/Game.locres)
        locale_matched = [
            item
            for item in found
            if f"/{source_locale}/" in f"/{item[0].lower()}"
        ]
        return locale_matched if locale_matched else found

    def _select_iostore_targets(
        self,
        utoc_infos: list[UtocInfo],
        ue_cfg: dict[str, Any],
    ) -> list[tuple[str, UtocInfo]]:
        globs = ue_cfg.get("iostore_text_globs")
        patterns = (
            [str(g) for g in globs if str(g).strip()]
            if isinstance(globs, list) and globs
            else list(_DEFAULT_IOSTORE_TEXT_PATTERNS)
        )
        selected: list[tuple[str, UtocInfo]] = []
        seen: set[str] = set()
        for ui in utoc_infos:
            if ui.encrypted:
                raise ValueError(
                    f"Encrypted Unreal archive detected ({ui.utoc_path.name}); AES decryption is not configured."
                )
            for rel in sorted(ui.entries.keys()):
                if rel.lower().startswith("engine/") or not rel.lower().endswith(".uasset"):
                    continue
                if _matches_any_glob(rel, patterns) and rel.lower() not in seen:
                    seen.add(rel.lower())
                    selected.append((rel, ui))
        return selected

    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, Any]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()
        ue_cfg = _load_unreal_cfg(proj)
        oodle_dll = ue_cfg.get("oodle_dll_path")
        locale = resolve_target_locale(proj, default="id")
        existing = _read_existing_targets(proj, locale)

        _paks_dir, pak_infos, utoc_infos, _notes = self._scan_archives(root, oodle_dll)
        mode = self._resolve_mode(ue_cfg, pak_infos, utoc_infos, root)

        entries: list[dict[str, Any]] = []
        if mode == "locres":
            targets = self._select_locres_targets(root, pak_infos, ue_cfg)
            if not targets:
                raise FileNotFoundError(
                    f"No game .locres files found in {root} (set unreal.mode='iostore' for UE5 DataAsset games)."
                )
            for rel_path, pi in targets:
                raw = (
                    (root / rel_path).read_bytes()
                    if pi is None
                    else read_pak_entry(pi.path, rel_path, pak_info=pi, oodle_dll_path=oodle_dll)
                )
                locres = parse_locres(raw)
                for item in locres.entries:
                    key = item.full_key
                    entries.append(
                        {
                            "key": key,
                            "context": rel_path,
                            "source": item.text,
                            "target": existing.get((key, rel_path), ""),
                        }
                    )
        else:
            targets = self._select_iostore_targets(utoc_infos, ue_cfg)
            if not targets:
                raise FileNotFoundError(
                    f"No IoStore text .uasset files matched in {root} "
                    "(configure unreal.iostore_text_globs in game.json)."
                )
            src_locale = str(ue_cfg.get("source_locale") or "en").strip() or "en"
            src_col = int(ue_cfg.get("source_column_index", 0) or 0)
            lang_cols = ue_cfg.get("language_columns")
            entry_stride = ue_cfg.get("entry_stride")
            for rel_path, ui in targets:
                raw = read_utoc_chunk(ui, rel_path, oodle_dll_path=oodle_dll)
                rows = extract_zen_fstring_table(
                    raw,
                    rel_path,
                    source_locale=src_locale,
                    source_column_index=src_col,
                    language_columns=list(lang_cols) if isinstance(lang_cols, list) else None,
                    entry_stride=int(entry_stride) if entry_stride is not None else None,
                )
                for r in rows:
                    entries.append(
                        {
                            "key": r.key,
                            "context": r.context,
                            "source": r.source,
                            "target": existing.get((r.key, r.context), ""),
                        }
                    )

        data_dir = proj / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        write_master_tsv(data_dir / "master_en.tsv", entries)
        locale_tsv = data_dir / f"{locale}.tsv"
        if not locale_tsv.is_file():
            write_master_tsv(locale_tsv, entries)
        return entries

    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()
        cfg = load_project_config(proj)
        ue_cfg = cfg.get("unreal") if isinstance(cfg.get("unreal"), dict) else {}
        oodle_dll = ue_cfg.get("oodle_dll_path")

        tsv_path = resolve_source_tsv(proj)
        profile = resolve_tag_profile(proj, default="unreal")
        glossary_path = proj / "data" / "glossary.json"
        protected = load_protected_speakers(cfg, glossary_path if glossary_path.is_file() else None)
        glossary_rules = load_glossary_rules(glossary_path) if glossary_path.is_file() else None
        report = validate_tsv_file(
            tsv_path,
            profile=profile,
            allow_empty=partial,
            protected_speakers=protected,
            glossary_rules=glossary_rules,
        )
        if report["error_count"] > 0:
            sample = "; ".join(str(e) for e in report["errors"][:5])
            raise ValueError(
                f"QA validation failed with {report['error_count']} error(s) in {tsv_path.name}: {sample}"
            )

        rows = read_master_tsv(tsv_path)
        by_context: dict[str, dict[str, str]] = {}
        for row in rows:
            ctx = str(row.get("context") or "").replace("\\", "/").lstrip("/")
            key = str(row.get("key") or "")
            tgt = str(row.get("target") or "")
            if ctx and key:
                by_context.setdefault(ctx, {})[key] = tgt

        paks_dir, pak_infos, utoc_infos, _notes = self._scan_archives(root, oodle_dll)
        if paks_dir is None:
            raise FileNotFoundError(f"Could not locate Content/Paks directory in {root}")
        paks_rel = paks_dir.relative_to(root).as_posix()

        mode = self._resolve_mode(ue_cfg, pak_infos, utoc_infos, root)
        mount_point = str(ue_cfg.get("pak_mount_point") or "../../../")

        custom_name = str(ue_cfg.get("patch_pak_name") or "").strip()
        if custom_name:
            patch_stem = Path(custom_name).stem
        elif pak_infos:
            patch_stem = f"{pak_infos[0].path.stem}_999_P"
        elif utoc_infos:
            patch_stem = f"{utoc_infos[0].utoc_path.stem}_999_P"
        else:
            patch_stem = "MojikitPatch_999_P"
        if not _PATCH_NAME_RE.search(patch_stem):
            patch_stem = f"{patch_stem}_P"

        build_dir = proj / "build"
        build_dir.mkdir(parents=True, exist_ok=True)

        if mode == "locres":
            pak_lookup: dict[str, PakInfo] = {}
            for pi in pak_infos:
                for rel in pi.entries:
                    pak_lookup[rel.lower()] = pi

            patched_files: dict[str, bytes] = {}
            for ctx, trans_map in by_context.items():
                if not ctx.lower().endswith(".locres"):
                    continue
                loose_file = root / ctx
                if loose_file.is_file():
                    orig_bytes = loose_file.read_bytes()
                else:
                    pi = pak_lookup.get(ctx.lower())
                    if pi is None:
                        raise FileNotFoundError(f"Source .locres {ctx!r} not found in loose files or base .pak")
                    orig_bytes = read_pak_entry(pi.path, ctx, pak_info=pi, oodle_dll_path=oodle_dll)
                new_bytes, _patched = patch_locres_bytes(orig_bytes, trans_map, partial=partial)
                patched_files[ctx] = new_bytes

            if not patched_files:
                raise ValueError("No .locres contexts found in TSV to build *_P.pak.")

            out_pak = build_dir / f"{patch_stem}.pak"
            write_uncompressed_pak(out_pak, patched_files, mount_point=mount_point, version=11)
            return [(out_pak.relative_to(proj).as_posix(), f"{paks_rel}/{out_pak.name}")]

        # IoStore mode: patch matched .uasset chunks and emit *_P.utoc + *_P.ucas + companion *_P.pak
        utoc_lookup: dict[str, tuple[UtocInfo, str]] = {}
        for ui in utoc_infos:
            for rel in ui.entries:
                utoc_lookup[rel.lower()] = (ui, rel)

        chunks_to_pack: list[tuple[str, bytes, bytes]] = []
        src_version = utoc_infos[0].version if utoc_infos else 8
        src_mount = utoc_infos[0].mount_point or mount_point if utoc_infos else mount_point

        strategy = str(ue_cfg.get("multilang_strategy") or "overwrite").strip().lower()
        target_locale = resolve_target_locale(proj, default="id")
        src_locale = str(ue_cfg.get("source_locale") or "en").strip() or "en"
        target_lang_col = str(ue_cfg.get("target_language_column") or src_locale).strip() or src_locale
        src_col = int(ue_cfg.get("source_column_index", 0) or 0)
        extra_rows_cfg = ue_cfg.get("extra_rows_by_asset")
        extra_rows_map: dict[str, list[tuple[str, str]]] = {}
        if isinstance(extra_rows_cfg, dict):
            for asset_key, mapping in extra_rows_cfg.items():
                if isinstance(mapping, dict):
                    extra_rows_map[str(asset_key).strip().lower()] = [
                        (str(k), str(v)) for k, v in mapping.items()
                    ]

        for ctx, trans_map in sorted(by_context.items()):
            found = utoc_lookup.get(ctx.lower())
            if found is None:
                continue
            ui, canonical_rel = found
            orig_bytes = read_utoc_chunk(ui, canonical_rel, oodle_dll_path=oodle_dll)
            asset_extra = (
                extra_rows_map.get(canonical_rel.lower())
                or extra_rows_map.get(Path(canonical_rel).name.lower())
                or []
            )
            if strategy == "append" and parse_zen_multilang_table(orig_bytes) is not None:
                new_bytes, _patched = append_language_to_zen_multilang_table(
                    orig_bytes,
                    target_locale=target_locale,
                    translations=trans_map,
                    source_locale=src_locale,
                    partial=partial,
                    extra_rows=asset_extra,
                )
            else:
                new_bytes, _patched = patch_zen_asset_by_keys(
                    orig_bytes,
                    canonical_rel,
                    trans_map,
                    partial=partial,
                    source_locale=target_lang_col,
                    source_column_index=src_col,
                )
            chunk_id = ui.entries[canonical_rel].chunk_id
            chunks_to_pack.append((canonical_rel, chunk_id, new_bytes))

        if not chunks_to_pack:
            raise ValueError("No IoStore .uasset contexts found in TSV matching base .utoc entries.")

        out_utoc = build_dir / f"{patch_stem}.utoc"
        out_ucas = build_dir / f"{patch_stem}.ucas"
        out_pak = build_dir / f"{patch_stem}.pak"

        write_uncompressed_iostore_patch(
            out_utoc,
            out_ucas,
            chunks_to_pack,
            mount_point=src_mount,
            version=src_version,
        )
        # Companion *_P.pak ensures UE5 mounts the matching *_P.utoc/*_P.ucas triplet reliably
        # and also carries any configured INI overrides (e.g., DefaultGame.ini SupportedLanguages).
        marker = f"mojikit_iostore_patch={patch_stem}\nchunks={len(chunks_to_pack)}\n".encode("utf-8")
        companion_files: dict[str, bytes] = {"MojikitPatchMeta.txt": marker}

        ini_patches = ue_cfg.get("pak_ini_patches")
        if isinstance(ini_patches, list) and ini_patches:
            pak_lookup_ini: dict[str, PakInfo] = {}
            for pi in pak_infos:
                for rel in pi.entries:
                    pak_lookup_ini[rel.lower()] = pi
            patched_ini_texts: dict[str, str] = {}
            for patch_spec in ini_patches:
                if not isinstance(patch_spec, dict):
                    continue
                ini_rel = str(patch_spec.get("ini_path") or "").replace("\\", "/").lstrip("/")
                sec_name = str(patch_spec.get("section") or "").strip()
                add_lines = patch_spec.get("append_lines")
                if not ini_rel or not sec_name or not isinstance(add_lines, list):
                    continue
                if ini_rel not in patched_ini_texts:
                    loose_ini = root / ini_rel
                    if loose_ini.is_file():
                        raw_ini = loose_ini.read_bytes()
                    else:
                        pi_ini = pak_lookup_ini.get(ini_rel.lower())
                        if pi_ini is None:
                            raise FileNotFoundError(
                                f"Configured pak_ini_patches target {ini_rel!r} not found in loose files or base .pak"
                            )
                        raw_ini = read_pak_entry(
                            pi_ini.path,
                            ini_rel,
                            pak_info=pi_ini,
                            oodle_dll_path=oodle_dll,
                        )
                    patched_ini_texts[ini_rel] = raw_ini.decode("utf-8", errors="replace")
                patched_ini_texts[ini_rel] = _patch_ini_text(
                    patched_ini_texts[ini_rel],
                    sec_name,
                    [str(x) for x in add_lines],
                )
            for ini_rel, final_text in patched_ini_texts.items():
                companion_files[ini_rel] = final_text.encode("utf-8")

        write_uncompressed_pak(
            out_pak,
            companion_files,
            mount_point=src_mount,
            version=11,
        )

        return [
            (out_pak.relative_to(proj).as_posix(), f"{paks_rel}/{out_pak.name}"),
            (out_utoc.relative_to(proj).as_posix(), f"{paks_rel}/{out_utoc.name}"),
            (out_ucas.relative_to(proj).as_posix(), f"{paks_rel}/{out_ucas.name}"),
        ]
