#!/usr/bin/env python3
"""Universal CLI entrypoint for the Mojikit localization framework."""

from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from core import __version__
from core.batcher import checkpoint_chunk, get_next_chunks, merge_chunks, plan_and_split
from core.config import resolve_game_dir, resolve_games_root
from core.deployer import deploy_files, uninstall_deploy, verify_deploy
from core.detector import DEFAULT_GAMES_ROOT, detect_engine, scaffold_game
from core.font_audit import audit_ttf_coverage, resolve_project_fonts
from core.glossary import load_glossary_rules
from core.interchange import (
    export_po_from_tsv,
    export_xliff_from_tsv,
    import_po_to_tsv,
    import_xliff_to_tsv,
)
from core.patcher import (
    create_patch_package,
    inspect_patch_package,
    install_patch_package,
    list_installed_patches,
    uninstall_installed_patch,
    verify_installed_patch,
)
from core.planner import TIERS, estimate_workload, load_tier_keywords
from core.qa import load_protected_speakers, validate_tsv_file
from core.schema import detect_tsv_schema, find_project_paths, read_master_tsv, write_master_tsv
from core.tm import apply_tm_to_tsv, export_tm_from_tsv, sync_master_update
from engines.registry import get_adapter


def build_parser() -> argparse.ArgumentParser:
    """Build the root CLI argument parser with scan, pipeline, and cicilan subcommands."""
    parser = argparse.ArgumentParser(
        prog="loc.py",
        description="Universal CLI for game localization research, extraction, validation, and deployment.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--games-root",
        dest="global_games_root",
        default=None,
        help="Override projects root directory (also configurable via LOC_GAMES_ROOT).",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    scan_parser = subparsers.add_parser(
        "scan",
        help="Scan a game directory, detect its engine, and scaffold games/<slug>/.",
        description="Scan a game directory, detect its engine/architecture, and scaffold a new localization project.",
    )
    scan_parser.add_argument("game_dir", help="Path to the target game directory or release folder.")
    scan_parser.add_argument("--slug", required=True, help="Project slug under games/<slug>/ (e.g. my-game).")
    scan_parser.add_argument(
        "--games-root",
        "--out-root",
        dest="games_root",
        default=None,
        help="Parent directory where <slug>/ project folders are created (default: LOC_GAMES_ROOT or games/).",
    )
    scan_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow overwriting an existing game.json in games/<slug>/.",
    )
    scan_parser.add_argument(
        "--save-game-dir-in-config",
        action="store_true",
        help="Write game_dir directly into game.json instead of only game.local.json.",
    )
    scan_parser.add_argument(
        "--locale",
        default="id",
        help="Target localization locale code for scaffolded game.json (default: id).",
    )

    est_parser = subparsers.add_parser(
        "estimate",
        help="Estimate translation workload and optionally split into tiered shards.",
        description="Estimate keys, words, output tokens, and optionally split master TSV into resumable shards.",
    )
    est_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    est_parser.add_argument(
        "--max-words",
        type=int,
        default=6000,
        help="Target maximum source words per shard (default: 6000).",
    )
    est_parser.add_argument(
        "--split",
        action="store_true",
        help="Write/refresh tiered shard JSONs and progress dashboard (preserves existing translations).",
    )

    next_parser = subparsers.add_parser(
        "next",
        help="Show the next pending or in-progress shard(s) ordered P1 -> P2 -> P3.",
        description="List the next unfinished shard(s) from state/progress.json.",
    )
    next_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    next_parser.add_argument("--count", type=int, default=1, help="Number of chunks to show (default: 1).")

    cp_parser = subparsers.add_parser(
        "checkpoint",
        help="Run QA on translated shard(s) and update state/progress.json + PROGRESS.md.",
        description="Validate one shard or all modified non-qa_passed shards and update progress tracking.",
    )
    cp_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    cp_parser.add_argument(
        "chunk_id_or_path",
        nargs="?",
        help="Optional chunk ID or path to shard JSON (defaults to all edited non-qa_passed shards).",
    )

    val_parser = subparsers.add_parser(
        "validate",
        help="Validate translated TSV against schema and engine tag rules.",
        description="Validate a project's translation TSV using its configured tag profile.",
    )
    val_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    val_parser.add_argument("--tsv", help="Override path to TSV file (defaults to project's translation TSV).")
    val_parser.add_argument(
        "--partial",
        action="store_true",
        help="Allow untranslated/empty target cells (partial validation).",
    )
    val_parser.add_argument(
        "--strict-glossary",
        action="store_true",
        help="Treat glossary term/do-not-translate mismatches as fatal QA errors.",
    )
    val_parser.add_argument(
        "--max-line-chars",
        type=int,
        default=None,
        help="Warn if any line in target exceeds this character width (overrides game.json qa.max_line_chars).",
    )

    merge_parser = subparsers.add_parser(
        "merge",
        help="Merge shard JSON translations back into target TSV.",
        description="Merge translated shards back onto master TSV order with QA validation.",
    )
    merge_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    merge_parser.add_argument(
        "--partial",
        action="store_true",
        help="Allow unfinished shards to emit empty targets during partial merge.",
    )
    merge_parser.add_argument("--out", help="Override output TSV path (defaults to project's translation TSV).")

    extract_parser = subparsers.add_parser(
        "extract",
        help="Extract master strings and translation template for a game.",
        description="Extract canonical strings from a game's scripts/JSON into data/master_en.tsv and optionally split shards.",
    )
    extract_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    extract_parser.add_argument(
        "--game-dir",
        help="Override target game directory (defaults to game_dir in game.json).",
    )
    extract_parser.add_argument(
        "--split",
        action="store_true",
        help="Immediately split extracted master TSV into tiered shards via core.batcher.",
    )
    extract_parser.add_argument(
        "--max-words",
        type=int,
        default=6000,
        help="Target maximum source words per shard when --split is set (default: 6000).",
    )

    build_parser = subparsers.add_parser(
        "build",
        help="Build runtime localization patch artifacts inside games/<slug>/build/.",
        description="Validate translation TSV and compile/stage runtime patch artifacts in build/.",
    )
    build_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    build_parser.add_argument(
        "--game-dir",
        help="Override target game directory (defaults to game_dir in game.json).",
    )
    build_parser.add_argument(
        "--partial",
        action="store_true",
        help="Partial-safe build: allow empty targets and fall back to original source text.",
    )
    build_parser.add_argument(
        "--check-fonts",
        action="store_true",
        help="Run font glyph coverage audit on translated texts during build.",
    )
    build_parser.add_argument(
        "--strict-fonts",
        action="store_true",
        help="Fail build if any configured/detected font is missing glyphs needed by translations.",
    )
    build_parser.add_argument(
        "--strict-glossary",
        action="store_true",
        help="Fail build if glossary term rules are violated.",
    )
    build_parser.add_argument(
        "--max-line-chars",
        type=int,
        default=None,
        help="Check target line width against this character limit.",
    )

    deploy_parser = subparsers.add_parser(
        "deploy",
        help="Build and safely deploy localization artifacts to the target game directory.",
        description="Build runtime artifacts, create idempotent .bak backups, deploy atomically, and verify SHA-256.",
    )
    deploy_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    deploy_parser.add_argument(
        "--game-dir",
        help="Override target game directory (defaults to game_dir in game.json).",
    )
    deploy_parser.add_argument(
        "--partial",
        action="store_true",
        help="Partial-safe deploy: allow empty targets and fall back to original source text.",
    )
    deploy_parser.add_argument(
        "--check-fonts",
        action="store_true",
        help="Run font glyph coverage audit before deploying.",
    )
    deploy_parser.add_argument(
        "--strict-fonts",
        action="store_true",
        help="Abort deploy if any configured/detected font lacks required glyphs.",
    )
    deploy_parser.add_argument(
        "--strict-glossary",
        action="store_true",
        help="Abort deploy if glossary consistency rules fail.",
    )
    deploy_parser.add_argument(
        "--max-line-chars",
        type=int,
        default=None,
        help="Warn if any line in target exceeds this character limit.",
    )

    verify_parser = subparsers.add_parser(
        "verify",
        help="Verify deployed localization artifacts and .bak backups against state/deploy_manifest.json.",
        description="Verify SHA-256 hashes of deployed target files, backups, and built artifacts.",
    )
    verify_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    verify_parser.add_argument(
        "--game-dir",
        help="Override target game directory (defaults to game_dir in game.json or manifest).",
    )

    uninstall_parser = subparsers.add_parser(
        "uninstall",
        help="Restore original .bak backups and remove deployed localization files.",
        description="Safely uninstall deployed localization using state/deploy_manifest.json.",
    )
    uninstall_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    uninstall_parser.add_argument(
        "--game-dir",
        help="Override target game directory (defaults to game_dir in game.json or manifest).",
    )

    probe_parser = subparsers.add_parser(
        "probe",
        help="Inspect a game slug or directory via its engine adapter.",
        description="Run read-only engine inspection using EngineAdapter.probe().",
    )
    probe_parser.add_argument("target", help="Project slug under games/<slug>/ or raw game directory path.")
    probe_parser.add_argument(
        "--game-dir",
        help="Override target game directory when probing a project slug.",
    )

    tm_exp_parser = subparsers.add_parser(
        "tm-export",
        help="Export translated pairs from a project into a portable Translation Memory JSON.",
        description="Build a reusable JSON Translation Memory from existing translations.",
    )
    tm_exp_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    tm_exp_parser.add_argument("--tsv", help="Override source TSV path (defaults to translation TSV).")
    tm_exp_parser.add_argument(
        "--out",
        help="Output TM JSON path (defaults to games/<slug>/state/tm.json).",
    )

    tm_app_parser = subparsers.add_parser(
        "tm-apply",
        help="Apply a Translation Memory JSON onto untranslated entries of a project.",
        description="Pre-fill matching source strings from TM JSON into the target TSV.",
    )
    tm_app_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    tm_app_parser.add_argument("--tm", required=True, help="Path to TM JSON exported by tm-export.")
    tm_app_parser.add_argument("--normalized", action="store_true", help="Allow whitespace/case-normalized matches.")
    tm_app_parser.add_argument("--overwrite", action="store_true", help="Overwrite existing non-empty targets.")
    tm_app_parser.add_argument("--dry-run", action="store_true", help="Report TM match counts without writing.")

    sync_parser = subparsers.add_parser(
        "sync-master",
        help="Carry forward translations onto an updated master TSV after a game patch.",
        description="Preserve unchanged entries and flag modified source strings cleanly.",
    )
    sync_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    sync_parser.add_argument("--new-master", required=True, help="Path to the new master TSV from updated game.")

    status_parser = subparsers.add_parser(
        "status",
        help="Show single-screen translation, shard, glossary, and deploy health summary.",
        description="Inspect project configuration, TSV coverage, shard progress, and deploy status.",
    )
    status_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")

    exp_po_parser = subparsers.add_parser(
        "export-po",
        help="Export project strings to a Gettext .po catalog.",
    )
    exp_po_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    exp_po_parser.add_argument("--tsv", help="Override source TSV (defaults to target TSV, falling back to master).")
    exp_po_parser.add_argument("--out", help="Output .po file path.")

    imp_po_parser = subparsers.add_parser(
        "import-po",
        help="Import translated strings from a Gettext .po catalog into target TSV.",
    )
    imp_po_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    imp_po_parser.add_argument("--in", dest="input_file", required=True, help="Input .po file path.")
    imp_po_parser.add_argument("--out", help="Override output TSV path (defaults to target TSV).")

    exp_xlf_parser = subparsers.add_parser(
        "export-xliff",
        help="Export project strings to an XLIFF 1.2 XML file.",
    )
    exp_xlf_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    exp_xlf_parser.add_argument("--tsv", help="Override source TSV (defaults to target TSV, falling back to master).")
    exp_xlf_parser.add_argument("--out", help="Output .xliff file path.")

    imp_xlf_parser = subparsers.add_parser(
        "import-xliff",
        help="Import translated strings from an XLIFF 1.2 file into target TSV.",
    )
    imp_xlf_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    imp_xlf_parser.add_argument("--in", dest="input_file", required=True, help="Input .xliff file path.")
    imp_xlf_parser.add_argument("--out", help="Override output TSV path (defaults to target TSV).")

    pe_parser = subparsers.add_parser(
        "patch-export",
        help="Export a localized project into a portable .mjkpatch ZIP package.",
        description="Package translation data (rebuild mode) or built overlays into a portable .mjkpatch file.",
    )
    pe_parser.add_argument("slug", help="Project slug under games/<slug>/ (or project directory).")
    pe_parser.add_argument("--out", help="Output .mjkpatch path (defaults to games/<slug>/dist/<slug>-<locale>-<ver>.mjkpatch).")
    pe_parser.add_argument(
        "--mode",
        choices=("rebuild", "overlay"),
        default="rebuild",
        help="Package mode: 'rebuild' (legal/portable translation data, default) or 'overlay' (pre-built files).",
    )
    pe_parser.add_argument("--game-dir", help="Override target game directory for base SHA-256 hashes or overlay build.")
    pe_parser.add_argument("--partial", action="store_true", help="Mark package as partial-safe (allow empty targets).")
    pe_parser.add_argument("--patch-version", default="1.0.0", help="Semantic patch version string (default: 1.0.0).")
    pe_parser.add_argument("--author", default="", help="Optional translator/author credit recorded in manifest.")
    pe_parser.add_argument("--notes", default="", help="Optional release notes recorded in manifest.")
    pe_parser.add_argument(
        "--no-base-hashes",
        action="store_true",
        help="Skip recording original base file SHA-256 fingerprints in manifest.",
    )

    pi_parser = subparsers.add_parser(
        "patch-inspect",
        help="Validate and display metadata from a .mjkpatch archive.",
    )
    pi_parser.add_argument("patch_file", help="Path to the .mjkpatch (or .zip) archive.")

    pinst_parser = subparsers.add_parser(
        "patch-install",
        help="Install a .mjkpatch archive transactionally into a target game directory.",
    )
    pinst_parser.add_argument("patch_file", help="Path to the .mjkpatch archive.")
    pinst_parser.add_argument("--game-dir", required=True, help="Target game installation directory.")
    pinst_parser.add_argument(
        "--force",
        action="store_true",
        help="Proceed even if base game file SHA-256 fingerprints do not match.",
    )

    pver_parser = subparsers.add_parser(
        "patch-verify",
        help="Verify SHA-256 integrity of an installed .mjkpatch in a game directory.",
    )
    pver_parser.add_argument("game_dir", help="Target game installation directory.")
    pver_parser.add_argument("patch_id", help="Installed patch package_key or patch_id (see patch-list).")

    pun_parser = subparsers.add_parser(
        "patch-uninstall",
        help="Restore original .bak backups and uninstall a .mjkpatch from a game directory.",
    )
    pun_parser.add_argument("game_dir", help="Target game installation directory.")
    pun_parser.add_argument("patch_id", help="Installed patch package_key or patch_id (see patch-list).")

    plist_parser = subparsers.add_parser(
        "patch-list",
        help="List all Mojikit patches currently installed in a game directory.",
    )
    plist_parser.add_argument("game_dir", help="Target game installation directory.")

    return parser


def _get_games_root_arg(args: argparse.Namespace) -> Path:
    explicit = getattr(args, "games_root", None) or getattr(args, "global_games_root", None)
    return resolve_games_root(explicit)


def _cmd_scan(args: argparse.Namespace) -> int:
    try:
        games_root = _get_games_root_arg(args)
        info = detect_engine(args.game_dir)
        project_dir = scaffold_game(
            args.game_dir,
            args.slug,
            games_root=games_root,
            overwrite=args.overwrite,
            include_game_dir_in_config=getattr(args, "save_game_dir_in_config", False),
            target_locale=getattr(args, "locale", "id"),
        )
    except (FileNotFoundError, NotADirectoryError, FileExistsError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Scaffolded project '{args.slug}' -> {project_dir}")
    print(f"  Title       : {info['title']}")
    print(f"  Engine      : {info['engine']} ({info['architecture']})")
    print(f"  Tag Profile : {info['tag_profile']}")
    print(f"  Game Dir    : {info['game_dir']}")
    print(f"  Candidates  : {len(info['script_candidates'])} scripts/archives, {len(info['font_candidates'])} fonts")
    for warning in info["warnings"]:
        print(f"  Warning     : {warning}")
    return 0


def _cmd_estimate(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        master_tsv = paths["master_tsv"]
        if not master_tsv.is_file():
            if paths["target_tsv"].is_file():
                master_tsv = paths["target_tsv"]
            else:
                raise FileNotFoundError(f"Master TSV not found: {master_tsv}")

        tier_kw = load_tier_keywords(paths["config"])
        plan = estimate_workload(master_tsv, max_words=args.max_words, tier_keywords=tier_kw)

        print(f"Workload estimate for '{args.slug}' ({master_tsv.name}):")
        print(f"  Total Keys             : {plan['total_keys']}")
        print(f"  Already Translated     : {plan['already_translated']}")
        print(f"  Remaining Keys         : {plan['remaining_keys']}")
        print(f"  Total Source Words     : {plan['total_source_words']}")
        print(f"  Remaining Source Words : {plan['remaining_source_words']}")
        print(f"  Est. Output Tokens     : {plan['estimated_output_tokens']}")
        print(f"  Recommended Chunks     : {plan['recommended_chunks']} (max_words={args.max_words})")

        for tier in TIERS:
            tier_chunks = [c for c in plan["chunks"] if c["tier"] == tier]
            tier_keys = sum(c["entry_count"] for c in tier_chunks)
            tier_words = sum(c["word_count"] for c in tier_chunks)
            print(f"    - {tier:15s}: {len(tier_chunks)} chunks, {tier_keys} keys, {tier_words} words")

        if args.split:
            progress = plan_and_split(
                master_tsv,
                paths["shards_dir"],
                paths["progress_json"],
                paths["progress_md"],
                max_words=args.max_words,
                preserve_existing=True,
                glossary_path=paths["glossary_json"],
                tier_keywords=tier_kw,
            )
            print(f"Split complete -> {paths['shards_dir']} ({len(progress['chunks'])} shards)")
            print(f"Progress files -> {paths['progress_json']} & {paths['progress_md']}")
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


def _cmd_next(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        prog_path = paths["progress_json"]
        if not prog_path.is_file():
            raise FileNotFoundError(
                f"Progress file not found: {prog_path}. Run 'loc.py estimate {args.slug} --split' first."
            )
        chunks = get_next_chunks(prog_path, count=args.count)
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not chunks:
        print(f"All shards for '{args.slug}' are qa_passed!")
        return 0

    for ch in chunks:
        print(
            f"[{ch['tier']}] {ch['chunk_id']} ({ch['status']}) — "
            f"{ch.get('translated_count', 0)}/{ch['entry_count']} keys, "
            f"{ch['word_count']} words, ~{ch['est_tokens']} tok"
        )
        print(f"  Path         : {ch['path']}")
        print(f"  Contexts     : {', '.join(ch.get('contexts', []))}")
        print(f"  Glossary Hits: {len(ch.get('glossary_hits', {}))}")
    return 0


def _resolve_chunk_paths(paths: dict, chunk_id_or_path: str | None) -> list[Path]:
    shards_dir: Path = paths["shards_dir"]
    if chunk_id_or_path:
        cand = Path(chunk_id_or_path)
        if cand.is_file():
            return [cand.resolve()]
        for rel in (shards_dir / chunk_id_or_path, shards_dir / f"{chunk_id_or_path}.json"):
            if rel.is_file():
                return [rel.resolve()]
        if paths["progress_json"].is_file():
            prog = json.loads(paths["progress_json"].read_text(encoding="utf-8-sig"))
            for ch in prog.get("chunks", []):
                if ch.get("chunk_id") == chunk_id_or_path or ch.get("filename") == chunk_id_or_path:
                    cand_ch = Path(ch["path"])
                    return [(cand_ch if cand_ch.is_absolute() else paths["game_dir"] / cand_ch).resolve()]
        raise FileNotFoundError(f"Shard not found: {chunk_id_or_path}")

    if not shards_dir.is_dir():
        raise FileNotFoundError(f"Shards directory not found: {shards_dir}")

    selected: list[Path] = []
    for shard_file in sorted(shards_dir.glob("*.json")):
        try:
            data = json.loads(shard_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if data.get("status") == "qa_passed":
            continue
        entries = data.get("entries", [])
        if any(str(e.get("target") or e.get("id") or "").strip() for e in entries):
            selected.append(shard_file.resolve())
    return selected


def _cmd_checkpoint(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        chunk_paths = _resolve_chunk_paths(paths, args.chunk_id_or_path)

        if not chunk_paths:
            print(f"No non-qa_passed shards with translated entries found for '{args.slug}'.")
            return 0

        protected = load_protected_speakers(paths["config"], paths["glossary_json"])
        any_failed = False
        for cpath in chunk_paths:
            res = checkpoint_chunk(
                cpath,
                paths["progress_json"],
                paths["progress_md"],
                qa_profile=paths["tag_profile"],
                protected_speakers=protected,
            )
            print(
                f"{res['chunk_id']}: {res['status']} "
                f"({res['translated_count']}/{res['entry_count']} translated, "
                f"{res['error_count']} errors)"
            )
            for err in res["errors"][:20]:
                print(f"  - {err}")
            if res["status"] == "qa_failed":
                any_failed = True
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 1 if any_failed else 0


def _cmd_validate(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        tsv_path = Path(args.tsv).resolve() if args.tsv else paths["target_tsv"]
        if not tsv_path.is_file():
            raise FileNotFoundError(f"TSV file not found: {tsv_path}")
        protected = load_protected_speakers(paths["config"], paths["glossary_json"])
        qa_cfg = paths["config"].get("qa") if isinstance(paths["config"].get("qa"), dict) else {}
        max_chars = (
            args.max_line_chars
            if getattr(args, "max_line_chars", None) is not None
            else int(qa_cfg.get("max_line_chars") or 0)
        )
        strict_glossary = bool(
            getattr(args, "strict_glossary", False) or qa_cfg.get("strict_glossary", False)
        )
        glossary_rules = load_glossary_rules(paths["glossary_json"])
        report = validate_tsv_file(
            tsv_path,
            profile=paths["tag_profile"],
            allow_empty=args.partial,
            max_line_chars=max_chars,
            protected_speakers=protected,
            glossary_rules=glossary_rules,
            strict_glossary=strict_glossary,
        )
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Validation summary ({tsv_path.name}, profile={paths['tag_profile']}): "
        f"{report['translated']}/{report['total']} translated, "
        f"{report['empty']} empty, "
        f"{report['error_count']} fatal errors, "
        f"{len(report['warnings'])} warnings."
    )
    for err in report["errors"][:30]:
        print(f"  - {err}")
    if report["error_count"] > 30:
        print(f"  ... and {report['error_count'] - 30} more fatal errors")
    for warn in report["warnings"][:15]:
        print(f"  ! WARN: {warn}")
    if len(report["warnings"]) > 15:
        print(f"  ... and {len(report['warnings']) - 15} more warnings")

    return 0 if report["error_count"] == 0 else 1


def _cmd_merge(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        out_path = Path(args.out).resolve() if args.out else paths["target_tsv"]
        protected = load_protected_speakers(paths["config"], paths["glossary_json"])
        res = merge_chunks(
            paths["master_tsv"],
            paths["shards_dir"],
            out_path,
            partial=args.partial,
            qa_profile=paths["tag_profile"],
            protected_speakers=protected,
        )
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Merged -> {res['out_tsv']} (schema={res['schema']}): "
        f"{res['translated']}/{res['total']} translated, "
        f"{res['empty']} empty, {res['error_count']} fatal errors"
    )
    return 0


def _resolve_engine_context(
    slug: str,
    game_dir_override: str | None,
    games_root: str | Path | None = None,
) -> tuple[dict, str, Path]:
    paths = find_project_paths(slug, games_root=games_root)
    cfg = paths["config"]
    engine = str(cfg.get("engine") or "")
    if not engine:
        raise ValueError(f"Missing 'engine' field in {paths['game_json']}")
    resolved_game_dir = resolve_game_dir(
        slug=str(cfg.get("slug") or slug),
        project_dir=paths["game_dir"],
        project_cfg=cfg,
        cli_override=game_dir_override,
    )
    return paths, engine, resolved_game_dir


def _resolve_manifest_context(
    slug: str,
    game_dir_override: str | None,
    games_root: str | Path | None = None,
) -> tuple[Path, dict, Path]:
    paths = find_project_paths(slug, games_root=games_root)
    manifest_path = paths["game_dir"] / "state" / "deploy_manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Deploy manifest not found: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    resolved_game_dir = resolve_game_dir(
        slug=str(paths["config"].get("slug") or slug),
        project_dir=paths["game_dir"],
        project_cfg=paths["config"],
        cli_override=game_dir_override,
        manifest=manifest,
    )
    return manifest_path, manifest, resolved_game_dir


def _cmd_extract(args: argparse.Namespace) -> int:
    try:
        games_root = _get_games_root_arg(args)
        paths, engine, target_game_dir = _resolve_engine_context(args.slug, args.game_dir, games_root)
        adapter = get_adapter(engine)
        entries = adapter.extract(target_game_dir, paths["game_dir"])
    except (
        FileNotFoundError,
        NotADirectoryError,
        json.JSONDecodeError,
        ValueError,
        NotImplementedError,
        RuntimeError,
        OSError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Extracted {len(entries)} entries for '{args.slug}' (engine={engine}) -> {paths['game_dir'] / 'data'}")

    if args.split:
        try:
            refreshed = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
            master_tsv = refreshed["master_tsv"]
            if not master_tsv.is_file() and refreshed["target_tsv"].is_file():
                master_tsv = refreshed["target_tsv"]
            progress = plan_and_split(
                master_tsv,
                refreshed["shards_dir"],
                refreshed["progress_json"],
                refreshed["progress_md"],
                max_words=args.max_words,
                preserve_existing=True,
                glossary_path=refreshed["glossary_json"],
                tier_keywords=load_tier_keywords(refreshed["config"]),
            )
        except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
            print(f"Error during --split: {exc}", file=sys.stderr)
            return 1
        print(f"Split complete -> {refreshed['shards_dir']} ({len(progress['chunks'])} shards)")
        print(f"Progress files -> {refreshed['progress_json']} & {refreshed['progress_md']}")

    return 0


def _run_build_qa_guards(args: argparse.Namespace, paths: dict, target_game_dir: Path) -> None:
    qa_cfg = paths["config"].get("qa") if isinstance(paths["config"].get("qa"), dict) else {}
    tsv_path = paths["target_tsv"] if paths["target_tsv"].is_file() else paths["master_tsv"]
    max_chars = (
        args.max_line_chars
        if getattr(args, "max_line_chars", None) is not None
        else int(qa_cfg.get("max_line_chars") or 0)
    )
    strict_glossary = bool(getattr(args, "strict_glossary", False) or qa_cfg.get("strict_glossary", False))
    check_fonts = bool(getattr(args, "check_fonts", False) or qa_cfg.get("check_fonts", False))
    strict_fonts = bool(getattr(args, "strict_fonts", False) or qa_cfg.get("strict_fonts", False))

    if tsv_path.is_file() and (max_chars > 0 or strict_glossary):
        glossary_rules = load_glossary_rules(paths["glossary_json"])
        protected = load_protected_speakers(paths["config"], paths["glossary_json"])
        rep = validate_tsv_file(
            tsv_path,
            profile=paths["tag_profile"],
            allow_empty=getattr(args, "partial", False),
            max_line_chars=max_chars,
            protected_speakers=protected,
            glossary_rules=glossary_rules,
            strict_glossary=strict_glossary,
        )
        if rep["error_count"] > 0:
            raise ValueError("; ".join(rep["errors"][:5]))
        for warn in rep["warnings"][:10]:
            print(f"  Warning     : {warn}")

    if (check_fonts or strict_fonts) and tsv_path.is_file():
        fonts = resolve_project_fonts(paths["game_dir"], target_game_dir, paths["config"])
        if not fonts:
            msg = "No TTF/OTF/TTC fonts configured or discovered for font coverage audit."
            if strict_fonts:
                raise FileNotFoundError(msg)
            print(f"  Warning     : {msg}")
            return
        rows = read_master_tsv(tsv_path)
        texts = [str(r.get("target") or "") for r in rows if str(r.get("target") or "").strip()]
        audit = audit_ttf_coverage([str(f) for f in fonts], texts)
        print(
            f"Font audit: {audit['fonts_checked']} font(s), "
            f"{audit['total_unique_chars']} unique chars, "
            f"covered_all={audit['covered_all']}"
        )
        if not audit["covered_all"]:
            details = [
                f"{Path(fp).name}: {len(chars)} missing ({''.join(chars[:10])})"
                for fp, chars in audit["missing_by_font"].items()
                if chars
            ]
            msg = f"Missing glyphs in font audit: {'; '.join(details)}"
            if strict_fonts:
                raise ValueError(msg)
            print(f"  Warning     : {msg}")


def _cmd_build(args: argparse.Namespace) -> int:
    try:
        paths, engine, target_game_dir = _resolve_engine_context(
            args.slug, args.game_dir, _get_games_root_arg(args)
        )
        _run_build_qa_guards(args, paths, target_game_dir)
        adapter = get_adapter(engine)
        mappings = adapter.build(target_game_dir, paths["game_dir"], partial=args.partial)
    except (
        FileNotFoundError,
        NotADirectoryError,
        json.JSONDecodeError,
        ValueError,
        NotImplementedError,
        RuntimeError,
        OSError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    mode = "partial" if args.partial else "full"
    print(f"Built {len(mappings)} runtime artifact(s) for '{args.slug}' (engine={engine}, mode={mode}):")
    for local_rel, game_rel in mappings:
        print(f"  {local_rel} -> {game_rel}")
    return 0


def _cmd_deploy(args: argparse.Namespace) -> int:
    try:
        paths, engine, target_game_dir = _resolve_engine_context(
            args.slug, args.game_dir, _get_games_root_arg(args)
        )
        _run_build_qa_guards(args, paths, target_game_dir)
        adapter = get_adapter(engine)
        raw_mappings = adapter.build(target_game_dir, paths["game_dir"], partial=args.partial)
        file_mappings: list[tuple[str | Path, str]] = [
            (paths["game_dir"] / local_rel, game_rel)
            for local_rel, game_rel in raw_mappings
        ]
        manifest_path = paths["game_dir"] / "state" / "deploy_manifest.json"
        manifest = deploy_files(target_game_dir, file_mappings, manifest_path)
        ok, details = verify_deploy(target_game_dir, file_mappings, manifest_path)
    except (
        FileNotFoundError,
        NotADirectoryError,
        json.JSONDecodeError,
        ValueError,
        NotImplementedError,
        RuntimeError,
        OSError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    mode = "partial" if args.partial else "full"
    print(f"Deployed {len(manifest['files'])} file(s) for '{args.slug}' (mode={mode}) -> {target_game_dir}")
    print(f"  Manifest: {manifest_path}")
    for line in details:
        print(f"  {line}")
    if not ok:
        print("Error: Post-deploy verification failed.", file=sys.stderr)
        return 1
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        manifest_path, manifest, target_game_dir = _resolve_manifest_context(
            args.slug, args.game_dir, _get_games_root_arg(args)
        )
        file_mappings: list[tuple[str | Path, str]] = [
            (entry.get("local_path") or "", entry["rel_path"])
            for entry in manifest.get("files", [])
            if isinstance(entry, dict) and isinstance(entry.get("rel_path"), str)
        ]
        ok, details = verify_deploy(target_game_dir, file_mappings, manifest_path)
    except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    status_label = "VERIFY OK" if ok else "VERIFY FAILED"
    print(f"{status_label} ({args.slug}):")
    for line in details:
        print(f"  {line}")
    return 0 if ok else 1


def _cmd_uninstall(args: argparse.Namespace) -> int:
    try:
        manifest_path, _manifest, target_game_dir = _resolve_manifest_context(
            args.slug, args.game_dir, _get_games_root_arg(args)
        )
        actions = uninstall_deploy(target_game_dir, manifest_path)
    except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"UNINSTALL OK ({args.slug}) -> {target_game_dir}:")
    for act in actions:
        print(f"  {act}")
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    try:
        target_path = Path(args.target)
        if target_path.is_dir() and not (target_path / "game.json").is_file():
            detected = detect_engine(target_path)
            engine = str(detected["engine"])
            game_dir = Path(detected["game_dir"]).resolve()
            label = str(game_dir)
        else:
            _paths, engine, game_dir = _resolve_engine_context(
                args.target, args.game_dir, _get_games_root_arg(args)
            )
            label = f"{args.target} ({engine})"
        adapter = get_adapter(engine)
        probe_result = adapter.probe(game_dir)
    except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Probe [{label}] -> {game_dir}")
    print(json.dumps(probe_result, indent=2, ensure_ascii=False))
    return 0


def _cmd_tm_export(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        tsv_path = Path(args.tsv).resolve() if args.tsv else paths["target_tsv"]
        if not tsv_path.is_file():
            raise FileNotFoundError(f"TSV file not found: {tsv_path}")
        out_path = Path(args.out).resolve() if args.out else (paths["game_dir"] / "state" / "tm.json")
        cfg = paths["config"]
        res = export_tm_from_tsv(
            tsv_path,
            out_path,
            engine=str(cfg.get("engine") or ""),
            target_locale=str(cfg.get("target_locale") or "id"),
        )
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Exported {res['exported']}/{res['total_rows']} unique TM entries -> {res['out_json']}")
    return 0


def _cmd_tm_apply(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        src_tsv = paths["master_tsv"] if paths["master_tsv"].is_file() else paths["target_tsv"]
        if not src_tsv.is_file():
            raise FileNotFoundError(f"Master or target TSV not found for {args.slug}")
        res = apply_tm_to_tsv(
            src_tsv,
            args.tm,
            paths["target_tsv"],
            normalized=args.normalized,
            overwrite=args.overwrite,
            dry_run=args.dry_run,
        )
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"TM apply ({'dry-run' if res['dry_run'] else 'written'} -> {res['out_tsv']}): "
        f"exact={res['exact_hits']}, normalized={res['normalized_hits']}, "
        f"preserved={res['preserved']}, total={res['total']}"
    )
    return 0


def _cmd_sync_master(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        new_master_path = Path(args.new_master).resolve()
        if not new_master_path.is_file():
            raise FileNotFoundError(f"New master TSV not found: {new_master_path}")
        existing_tgt = paths["target_tsv"] if paths["target_tsv"].is_file() else paths["master_tsv"]
        res = sync_master_update(new_master_path, existing_tgt, paths["target_tsv"])
        if new_master_path != paths["master_tsv"].resolve():
            new_rows = read_master_tsv(new_master_path)
            write_master_tsv(paths["master_tsv"], new_rows, schema=detect_tsv_schema(new_master_path))
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Synced master -> {res['out_tsv']}: total={res['total']}, "
        f"preserved={res['preserved']}, modified={res['modified']}, "
        f"added={res['added']}, removed={res['removed']}"
    )
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    cfg = paths["config"]
    tsv_path = paths["target_tsv"] if paths["target_tsv"].is_file() else paths["master_tsv"]
    total = 0
    translated = 0
    if tsv_path.is_file():
        rows = read_master_tsv(tsv_path)
        total = len(rows)
        translated = sum(1 for r in rows if str(r.get("target") or "").strip())

    pct = (translated / total * 100.0) if total else 0.0
    shards_passed = 0
    shards_total = 0
    if paths["progress_json"].is_file():
        try:
            prog = json.loads(paths["progress_json"].read_text(encoding="utf-8-sig"))
            chunks = prog.get("chunks", [])
            shards_total = len(chunks)
            shards_passed = sum(1 for c in chunks if c.get("status") == "qa_passed")
        except (OSError, ValueError):
            pass

    glossary_rules = load_glossary_rules(paths["glossary_json"])
    deployed = (paths["game_dir"] / "state" / "deploy_manifest.json").is_file()
    print(f"Status [{args.slug}]")
    print(f"  Engine      : {cfg.get('engine', 'unknown')} | Locale: {cfg.get('target_locale', 'id')} | QA: {paths['tag_profile']}")
    print(f"  Translation : {translated}/{total} ({pct:.1f}%) [{tsv_path.name}]")
    print(f"  Shards      : {shards_passed}/{shards_total} qa_passed")
    print(f"  Glossary    : {len(glossary_rules['term_map'])} terms, {len(glossary_rules['do_not_translate'])} DNT tokens")
    print(f"  Deployed    : {'yes' if deployed else 'no'}")
    return 0


def _resolve_interchange_base_tsv(paths: dict, tsv_override: str | None = None) -> Path:
    if tsv_override:
        cand = Path(tsv_override).resolve()
        if not cand.is_file():
            raise FileNotFoundError(f"TSV file not found: {cand}")
        return cand
    for cand in (paths["target_tsv"], paths["master_tsv"]):
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"Neither target TSV nor master TSV found for project: {paths['game_dir']}")


def _cmd_export_po(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        src_tsv = _resolve_interchange_base_tsv(paths, args.tsv)
        locale = str(paths["config"].get("target_locale") or "id")
        out_path = Path(args.out).resolve() if args.out else (paths["game_dir"] / "data" / f"{locale}.po")
        res = export_po_from_tsv(src_tsv, out_path, target_locale=locale)
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Exported {res['count']} entries -> {res['out_po']}")
    return 0


def _cmd_import_po(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        base_tsv = _resolve_interchange_base_tsv(paths)
        out_tsv = Path(args.out).resolve() if args.out else paths["target_tsv"]
        res = import_po_to_tsv(args.input_file, base_tsv, out_tsv)
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError, SyntaxError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Imported PO ({res['updated']}/{res['total']} updated) -> {res['out_tsv']}")
    return 0


def _cmd_export_xliff(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        src_tsv = _resolve_interchange_base_tsv(paths, args.tsv)
        locale = str(paths["config"].get("target_locale") or "id")
        out_path = Path(args.out).resolve() if args.out else (paths["game_dir"] / "data" / f"{locale}.xliff")
        res = export_xliff_from_tsv(src_tsv, out_path, target_locale=locale)
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Exported {res['count']} entries -> {res['out_xliff']}")
    return 0


def _cmd_import_xliff(args: argparse.Namespace) -> int:
    try:
        paths = find_project_paths(args.slug, games_root=_get_games_root_arg(args))
        base_tsv = _resolve_interchange_base_tsv(paths)
        out_tsv = Path(args.out).resolve() if args.out else paths["target_tsv"]
        res = import_xliff_to_tsv(args.input_file, base_tsv, out_tsv)
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError, ET.ParseError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Imported XLIFF ({res['updated']}/{res['total']} updated) -> {res['out_tsv']}")
    return 0


def _cmd_patch_export(args: argparse.Namespace) -> int:
    try:
        games_root = _get_games_root_arg(args)
        paths = find_project_paths(args.slug, games_root=games_root)
        cfg = paths["config"]
        slug = str(cfg.get("slug") or paths["game_dir"].name)
        locale = str(cfg.get("target_locale") or "id").strip().lower() or "id"
        if args.out:
            out_path = Path(args.out).resolve()
        else:
            out_path = (paths["game_dir"] / "dist" / f"{slug}-{locale}-{args.patch_version}.mjkpatch").resolve()
        manifest = create_patch_package(
            args.slug,
            out_path,
            mode=args.mode,
            game_dir=args.game_dir,
            games_root=games_root,
            partial=args.partial,
            patch_version=args.patch_version,
            author=args.author,
            notes=args.notes,
            include_base_hashes=not args.no_base_hashes,
        )
    except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError, ValueError, RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Exported .mjkpatch -> {out_path} "
        f"(id={manifest['patch_id']}, mode={manifest['mode']}, "
        f"files={len(manifest['files'])}, base_hashes={len(manifest['base_fingerprints'])})"
    )
    for warn in manifest.get("warnings", []):
        print(f"  Warning: {warn}")
    return 0


def _cmd_patch_inspect(args: argparse.Namespace) -> int:
    try:
        manifest = inspect_patch_package(args.patch_file)
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    return 0


def _cmd_patch_install(args: argparse.Namespace) -> int:
    try:
        res = install_patch_package(args.patch_file, args.game_dir, force=args.force)
    except (
        FileNotFoundError,
        NotADirectoryError,
        json.JSONDecodeError,
        ValueError,
        NotImplementedError,
        RuntimeError,
        OSError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Installed patch {res['patch_id']} ({res['package_key']}, mode={res['mode']}) -> {Path(args.game_dir).resolve()}"
    )
    print(f"  Files deployed : {res['file_count']}")
    print(f"  Manifest       : {res['manifest_path']}")
    if res["forced"]:
        print("  Warning        : Installed with --force despite base version mismatch.")
    return 0


def _cmd_patch_verify(args: argparse.Namespace) -> int:
    ok, details = verify_installed_patch(args.game_dir, args.patch_id)
    label = "VERIFY OK" if ok else "VERIFY FAILED"
    print(f"{label} ({args.patch_id}):")
    for line in details:
        print(f"  {line}")
    return 0 if ok else 1


def _cmd_patch_uninstall(args: argparse.Namespace) -> int:
    try:
        actions = uninstall_installed_patch(args.game_dir, args.patch_id)
    except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"UNINSTALL OK ({args.patch_id}) -> {Path(args.game_dir).resolve()}:")
    for act in actions:
        print(f"  {act}")
    return 0


def _cmd_patch_list(args: argparse.Namespace) -> int:
    try:
        patches = list_installed_patches(args.game_dir)
    except (NotADirectoryError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not patches:
        print(f"No Mojikit patches installed in {Path(args.game_dir).resolve()}")
        return 0

    for p in patches:
        print(
            f"- {p['package_key']} (id={p['patch_id']}, v{p['patch_version']}, "
            f"engine={p['engine']}, locale={p['target_locale']}, mode={p['mode']}, files={p['file_count']})"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0

    handlers = {
        "scan": _cmd_scan,
        "probe": _cmd_probe,
        "extract": _cmd_extract,
        "build": _cmd_build,
        "deploy": _cmd_deploy,
        "verify": _cmd_verify,
        "uninstall": _cmd_uninstall,
        "estimate": _cmd_estimate,
        "next": _cmd_next,
        "checkpoint": _cmd_checkpoint,
        "validate": _cmd_validate,
        "merge": _cmd_merge,
        "tm-export": _cmd_tm_export,
        "tm-apply": _cmd_tm_apply,
        "sync-master": _cmd_sync_master,
        "status": _cmd_status,
        "export-po": _cmd_export_po,
        "import-po": _cmd_import_po,
        "export-xliff": _cmd_export_xliff,
        "import-xliff": _cmd_import_xliff,
        "patch-export": _cmd_patch_export,
        "patch-inspect": _cmd_patch_inspect,
        "patch-install": _cmd_patch_install,
        "patch-verify": _cmd_patch_verify,
        "patch-uninstall": _cmd_patch_uninstall,
        "patch-list": _cmd_patch_list,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
