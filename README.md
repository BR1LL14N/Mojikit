<p align="center">
  <img src="assets/icon.png" alt="Mojikit Icon" width="150" />
</p>

<h1 align="center">Mojikit</h1>

<p align="center">
  <strong>Universal, engine-agnostic CLI framework for game reverse engineering, resumable sharded translation, tag-safe QA validation, font glyph auditing, and rollback-safe patch deployment.</strong>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-black.svg" alt="License: MIT" /></a>
  <a href="https://github.com/BR1LL14N/Mojikit/actions/workflows/ci.yml"><img src="https://github.com/BR1LL14N/Mojikit/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB.svg" alt="Python 3.10+" />
</p>

<p align="center">
  <a href="#supported-engines">Engines</a> •
  <a href="#installation">Installation</a> •
  <a href="#end-to-end-workflow">Workflow</a> •
  <a href="#cli-reference">CLI Reference</a> •
  <a href="#configuration--portability">Portability</a> •
  <a href="#repository-structure">Structure</a> •
  <a href="#extending-with-plugins">Plugins</a> •
  <a href="README.id.md">Bahasa Indonesia</a>
</p>

---

## Overview

Localizing commercial or indie games across diverse engines typically forces translators and reverse engineers to reinvent ad-hoc scripts for string extraction, formatting validation, binary repacking, and backup safety. **Mojikit** standardizes that entire lifecycle behind a single CLI (`mojikit` / `loc` / `loc.py`) and a clean adapter interface.

### Core Capabilities

- **Automated Engine Detection & Scaffolding (`scan`)**: Identifies 11 engines (`renpy`, `rpgmaker-mv-mz`, `rpgmaker-classic`, `lucasystem`, `unity-mono`, `unity-il2cpp`, `kirikiri-kag`, `artemis`, `tyranobuilder`, `electron-nwjs`, `godot`), PE binary architectures (`x86` / `x86_64`), script archives, fonts, and QA tag profiles.
- **Portable, Zero-Leak Project Layout (`core/config.py`)**: Keeps local machine paths out of version-controlled metadata. `game.json` and `state/progress.json` store portable relative data while machine-specific install locations live in gitignored `game.local.json`, environment variables, or CLI flags.
- **Resumable Tiered Sharding (*Sistem Cicil*)**: Splits large TSV datasets along context boundaries into prioritized shards (`P1_foundation` → `P2_story_main` → `P3_story_extra`), preserves finished translations across re-splits, and updates `state/progress.json` plus a human-readable `PROGRESS.md` dashboard.
- **Multi-Engine Tag, Glossary & Font QA**: Verifies engine placeholders (`{0}`, `%s`, `[b]`, `\N[1]`, `$d`), curly-quote balance, speaker locks (`qa.protected_speakers`), glossary/do-not-translate consistency (`core/glossary.py`), line-width bounds (`--max-line-chars`), and TTF/OTF/TTC glyph coverage (`--check-fonts` / `--strict-fonts`).
- **Translation Memory & Version Synchronization**: Exports/applies reusable JSON Translation Memory (`tm-export`, `tm-apply`) across titles and safely migrates existing translations onto updated game patches (`sync-master`) without keeping stale strings.
- **Standard CAT Interchange**: Bidirectional conversion with **Gettext `.po`** (`export-po` / `import-po`) and **XLIFF 1.2** (`export-xliff` / `import-xliff`) using pure Python standard library XML/text parsers for compatibility with Poedit, Weblate, Crowdin, and OmegaT.
- **Transactional Rollback Deployment**: Builds partial-safe runtime patches, records SHA-256 checksums in `state/deploy_manifest.json`, creates idempotent `.bak` backups before overwriting targets, rolls back atomically on mid-batch errors, verifies on-disk integrity (`verify`), and uninstalls cleanly (`uninstall`).

---

## Architecture Pipeline

```text
  [Target Game Directory]
            │
            ▼  loc.py scan
  [Engine Detector & Scaffolder] ──► Portable game.json + gitignored game.local.json
            │
            ▼  loc.py extract --split
  [Engine Adapter Registry] ───────► data/master_en.tsv ──► data/shards/ (P1 → P2 → P3)
            │                                                       │
            │    (CAT tools: export-po / export-xliff) ◄────────────┤
            │    (TM reuse:  tm-export / tm-apply / sync-master) ◄──┤
            ▼                                                       ▼
  [QA + Glossary + Font Audit] ◄── loc.py checkpoint / merge / validate
            │
            ▼  loc.py build [--partial] [--strict-fonts] [--strict-glossary]
  [build/ Staged Patch Artifacts]
            │
            ▼  loc.py deploy / verify / uninstall
  [Target Game Files + .bak + SHA-256 Deploy Manifest]
```

---

## Supported Engines

| Engine ID | Tier | Extraction & Build Capabilities |
| :--- | :--- | :--- |
| `renpy` | **Full** | Pure-Python RPA-2.0/3.0 archive reader (traversal & pickle-safe), `.rpy` AST/string extraction, partial-safe `game/tl/<language>/` + language toggle screen generation |
| `rpgmaker-mv-mz` | **Full** | Auto-detects `www/data/` (MV) vs `data/` (MZ), extracts event commands (`101`, `102`, `401`, `405`) & database JSONs, partial-safe JSON coordinate rebuild |
| `lucasystem` | **Full** | xxHash64 / 4-byte-aligned `.pak` pack & unpack, `SCRIPT.PAK` `0x24` bytecode string relocation with jump-target verification, CZ1 (8/32bpp) image codec, bounds-checked PE `.exe` string patching |
| `unity-mono` | **Full (Config / StreamingAssets)** | Loose JSON/TSV extraction and config-driven `game.json["unity_mono"]` Managed DLL + `StreamingAssets/Localization/` staging |
| `godot` | **Full (Loose) / Probe (`.pck`)** | Extracts & partial-builds unpacked localization CSV and Gettext `.po`/`.pot` catalogs; probes `.pck` archives and `project.godot` |
| `kirikiri-kag` / `tyranobuilder` | **Full (Loose `.ks`) / Probe (`.xp3`)** | Extracts & partial-builds loose `.ks` scripts (UTF-8/UTF-16/CP932 auto-detect while preserving labels, `@commands`, tags, and `[iscript]` blocks); probes `.xp3` archives |
| `rpgmaker-classic` | **Scaffold (`probe`)** | Detects `.rgss3a`/`.rgss2a`/`.rgssad` archives and `.rxdata`/`.rvdata`/`.rvdata2` data files |
| `artemis` | **Scaffold (`probe`)** | Detects `.pfs` archives and `.ast` script candidates |
| `unity-il2cpp` | **Scaffold (`probe`)** | Detects `GameAssembly.dll`, `global-metadata.dat`, and Addressables `catalog.json` |
| `electron-nwjs` | **Scaffold (`probe`)** | Detects `resources/app.asar` and `package.json` metadata |

---

## Installation

Python **3.10+** is required. Most core CLI features (`scan`, `estimate`, `next`, `checkpoint`, `validate`, `merge`, `tm-*`, `export-po`/`xliff`, `renpy`, `rpgmaker-mv-mz`, `deploy`) run purely on the Python standard library; optional extras unlock TTF/OTF glyph auditing and CZ1 sprite image encoding.

```bash
# Clone the repository
git clone https://github.com/BR1LL14N/Mojikit.git
cd Mojikit

# Install editable package with all optional dependencies (fontTools + Pillow)
pip install -e ".[all]"

# Or run directly via Python without installing
python -B loc.py --help
```

Optional extras:
- `pip install -e ".[fonts]"` — adds `fontTools` for `--check-fonts` / `--strict-fonts`.
- `pip install -e ".[images]"` — adds `Pillow` for LucaSystem CZ1 image asset extraction & re-encoding.

---

## End-to-End Workflow

### 1. Scan & Initialize a Portable Project

```bash
python -B loc.py scan "/path/to/TargetGame" --slug my-game --locale id
```

This creates `games/my-game/` containing:
- `game.json` — portable configuration (`"game_dir": ""` by default).
- `game.local.json` — gitignored file holding your machine-local `"game_dir"`.
- `data/glossary.json` and `research.md`.

To store projects outside the repository tree altogether, use `--games-root` or export `LOC_GAMES_ROOT`:

```bash
# macOS / Linux
export LOC_GAMES_ROOT="/path/to/my-localization-projects"

# Windows PowerShell
$env:LOC_GAMES_ROOT = "C:\LocalizationProjects"

python -B loc.py scan "/path/to/TargetGame" --slug my-game
```

> **Tip:** Once installed with `pip install -e .`, you can replace `python -B loc.py` with `mojikit` (or `loc`) in any command below.

### 2. Extract Strings & Split Into Resumable Shards

```bash
python -B loc.py extract my-game --split --max-words 4500
python -B loc.py status my-game
python -B loc.py next my-game --count 3
```

Translate `entries[i]["target"]` inside shard JSON files under `data/shards/`, then run QA checkpoints and merge:

```bash
python -B loc.py checkpoint my-game
python -B loc.py merge my-game --partial   # Safe partial test build
python -B loc.py merge my-game             # Final 100% QA-checked merge
```

### 3. Reuse Translations & Handle Game Updates

```bash
# Export finished translations as portable JSON Translation Memory
python -B loc.py tm-export finished-game --out shared_tm.json

# Pre-fill matching lines in a new project or sequel
python -B loc.py tm-apply my-game --tm shared_tm.json --normalized

# Carry unchanged translations forward onto an updated game patch
python -B loc.py sync-master my-game --new-master updated_master.tsv
```

### 4. Collaborate via `.po` or XLIFF 1.2

```bash
python -B loc.py export-po my-game --out my-game.po
python -B loc.py import-po my-game --in my-game.po

python -B loc.py export-xliff my-game --out my-game.xliff
python -B loc.py import-xliff my-game --in my-game.xliff
```

### 5. Validate, Build, Deploy & Verify

```bash
python -B loc.py validate my-game --strict-glossary --max-line-chars 55
python -B loc.py build my-game --partial --check-fonts --strict-fonts
python -B loc.py deploy my-game --partial
python -B loc.py verify my-game
python -B loc.py uninstall my-game
```

---

## CLI Reference

Global options available before any subcommand: `--version`, `--games-root PATH` (fallback: `LOC_GAMES_ROOT`).

| Command | Purpose | Key Options |
| :--- | :--- | :--- |
| `scan <game_dir>` | Detect engine & scaffold project | `--slug`, `--locale`, `--overwrite`, `--save-game-dir-in-config` |
| `probe <slug\|dir>` | Inspect engine layout via adapter | `--game-dir` |
| `status <slug>` | Show TSV, shard, glossary & deploy health | — |
| `extract <slug>` | Extract strings to `data/master_en.tsv` | `--game-dir`, `--split`, `--max-words` |
| `estimate <slug>` | Calculate token/word budget & split shards | `--max-words`, `--split` |
| `next <slug>` | Show next pending shards (`P1 → P2 → P3`) | `--count` |
| `checkpoint <slug>` | Run shard QA & refresh progress dashboard | `[chunk_id_or_path]` |
| `validate <slug>` | Validate TSV schema, tags, glossary & width | `--tsv`, `--partial`, `--strict-glossary`, `--max-line-chars` |
| `merge <slug>` | Merge shard JSONs back to target TSV | `--partial`, `--out` |
| `tm-export <slug>` | Export translated pairs to TM JSON | `--tsv`, `--out` |
| `tm-apply <slug>` | Pre-fill untranslated entries from TM JSON | `--tm`, `--normalized`, `--overwrite`, `--dry-run` |
| `sync-master <slug>` | Sync translations onto updated master TSV | `--new-master` |
| `export-po` / `import-po` | Convert TSV ↔ Gettext `.po` catalog | `--out` / `--in`, `--tsv` |
| `export-xliff` / `import-xliff` | Convert TSV ↔ XLIFF 1.2 XML | `--out` / `--in`, `--tsv` |
| `build <slug>` | Build staged patch files into `build/` | `--game-dir`, `--partial`, `--check-fonts`, `--strict-fonts`, `--strict-glossary`, `--max-line-chars` |
| `deploy <slug>` | Create `.bak` & deploy atomically to game | `--game-dir`, `--partial`, QA/font flags |
| `verify <slug>` | Verify SHA-256 checksums of deployed files | `--game-dir` |
| `uninstall <slug>` | Restore `.bak` backups & remove patch files | `--game-dir` |

---

## Configuration & Portability

### Dynamic Path Precedence

When any command needs the target installation directory (`game_dir`), `core.config.resolve_game_dir()` evaluates sources in strict order:

1. CLI `--game-dir` flag
2. Per-project environment variable `LOC_GAME_DIR_<UPPER_SLUG>` (e.g., `LOC_GAME_DIR_MY_GAME`)
3. Generic environment variable `LOC_GAME_DIR`
4. Local gitignored override `games/<slug>/game.local.json`
5. Portable `games/<slug>/game.json` (`"game_dir"` field)
6. Fallback recorded inside `state/deploy_manifest.json`

### Per-Project `game.json` Extensions

All game-specific behaviors are isolated inside each project's `game.json` rather than hardcoded in core modules:

```json
{
  "slug": "my-game",
  "engine": "renpy",
  "target_locale": "id",
  "renpy_language": "indonesian",
  "tag_profile": "renpy",
  "qa": {
    "protected_speakers": ["Alice", "Bob"],
    "max_line_chars": 58,
    "strict_glossary": false,
    "check_fonts": true,
    "strict_fonts": false,
    "fonts": ["game/fonts/NotoSans-Regular.ttf"]
  },
  "planner": {
    "tier_keywords": {
      "P2_story_main": ["main_route", "chapter_"]
    }
  }
}
```

For `unity-mono` projects using custom patched Managed assemblies alongside `StreamingAssets` TSV files:

```json
{
  "unity_mono": {
    "data_dir_name": "MyGame_Data",
    "managed_patches": [
      { "source": "build/CustomPatch.dll", "target": "Managed/CustomPatch.dll" }
    ],
    "stage_tsv_as": "build/id.tsv",
    "localization_target": "StreamingAssets/Localization/id.tsv"
  }
}
```

### Glossary Rules & Built-in QA Profiles

Built-in `tag_profile` presets validated by `core/qa.py`:

| Profile | Engines / Use Case | Protected Tokens Checked |
| :--- | :--- | :--- |
| `renpy` | Ren'Py scripts | `[var]`, `{tag}`, `%(fmt)s`, escaped `{{` / `[[`, `\n` |
| `rpgmaker` | RPG Maker MV / MZ / Classic | `\N[n]`, `\V[n]`, `\C[n]`, `\I[n]`, `\P[n]`, control escapes |
| `lucasystem` | LucaSystem / PROTOTYPE | `[tag]`, `<tag>`, `{tag}`, `#num`, `$d`, `@Speaker@`, `❝❞` |
| `unity_tmp` / `unity_potion_craft` | Unity TextMeshPro / Mono | `{0}`, `<color>`, `[b]` / `[i]` balance, `\n` |
| `kirikiri` | KiriKiri/KAG & TyranoBuilder | `[l]`, `[r]`, `[p]`, `@command`, `%var`, `\n` |
| `generic` | Fallback / Godot / Web | `{var}`, `<tag>`, `[tag]`, `%s`/`%d`/`%i`/`%f`, `\n` |

Each project's `data/glossary.json` supports canonical terminology enforcement (`world_terms`, `ui_terms`, `characters`) plus exact non-translatable brand/token checks (`do_not_translate`):

```json
{
  "world_terms": { "Philosopher's Stone": "Batu Filsuf" },
  "ui_terms": { "New Game": "Permainan Baru" },
  "do_not_translate": ["PotionCraft", "Steamworks"]
}
```

---

## Repository Structure

```text
Mojikit/
├── assets/                   # Project icon (icon.png)
├── core/
│   ├── config.py             # Dynamic root & game_dir path resolution
│   ├── detector.py           # 11-engine signature detector & scaffolder
│   ├── schema.py             # Canonical TSV reader/writer & project paths
│   ├── io_utils.py           # Atomic JSON/text writes & encoding detection
│   ├── planner.py            # Tier classifier (P1/P2/P3) & token estimator
│   ├── batcher.py            # Resumable shard split, checkpoint & merge
│   ├── qa.py                 # Multi-engine tag & speaker QA validator
│   ├── glossary.py           # Glossary & do-not-translate checker
│   ├── font_audit.py         # TTF/OTF/TTC glyph coverage auditor
│   ├── tm.py                 # Translation Memory export/apply & master sync
│   ├── interchange.py        # Gettext .po & XLIFF 1.2 converters
│   └── deployer.py           # Transactional .bak deploy, verify & uninstall
├── engines/
│   ├── registry.py           # Adapter registry & game_loc.adapters entry points
│   ├── renpy/                # Pure-Python RPA-2.0/3.0 + tl/<lang> builder
│   ├── rpgmaker/             # RPG Maker MV/MZ extract/build & Classic probe
│   ├── lucasystem/           # PAK/CZ1/0x24 bytecode/PE EXE binary toolchain
│   ├── unity_mono/           # Config-driven Managed + StreamingAssets adapter
│   ├── godot/                # Loose CSV/PO extract/build + .pck probe
│   ├── vn_classic/           # Loose .ks extract/build + KiriKiri/Artemis probe
│   ├── unity_il2cpp/         # Scaffold probe for IL2CPP + Addressables
│   └── web_electron/         # Scaffold probe for Electron/NW.js (.asar)
├── templates/                # Portable project scaffolding templates
├── tests/                    # Self-contained unit & CLI integration suite
├── loc.py                    # Universal CLI entrypoint
└── pyproject.toml            # Packaging, optional extras & plugin entry points
```

---

## Extending with Plugins

Third-party packages can contribute new `EngineAdapter` implementations without modifying this repository by exposing a Python entry point in the `game_loc.adapters` group:

```toml
[project.entry-points."game_loc.adapters"]
my-custom-engine = "my_plugin_pkg.adapter:MyEngineAdapter"
```

At runtime, `engines.registry` automatically discovers and registers installed entry-point adapters alongside built-in engines, or you can register adapters dynamically in Python via `engines.registry.register_adapter()`. See [CONTRIBUTING.md](CONTRIBUTING.md) for the complete adapter contract.

---

## Running Tests

```bash
python -B -m unittest discover -s tests -v
```

All core and engine unit tests run against isolated in-memory or temporary fixtures with zero dependency on external game installations. Optional live-game verification tests remain skipped unless `LOC_TEST_POTION_CRAFT_DIR` or `LOC_TEST_LUCASYSTEM_DIR` are explicitly exported.

---

## License & Legal Notice

Licensed under the [MIT License](LICENSE).

This repository contains **framework code only** — zero game binaries, copyrighted assets, or proprietary translation dumps are included. Use this software strictly with lawfully owned copies of games for personal research, accessibility, or authorized localization.
