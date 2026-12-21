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

- **Automated Engine Detection & Scaffolding (`scan`)**: Identifies 12 engines (`renpy`, `rpgmaker-mv-mz`, `rpgmaker-classic`, `lucasystem`, `unreal`, `unity-mono`, `unity-il2cpp`, `kirikiri-kag`, `artemis`, `tyranobuilder`, `electron-nwjs`, `godot`), PE binary architectures (`x86` / `x86_64`), script archives, fonts, and QA tag profiles.
- **Portable, Zero-Leak Project Layout (`core/config.py`)**: Keeps local machine paths out of version-controlled metadata. `game.json` and `state/progress.json` store portable relative data while machine-specific install locations live in gitignored `game.local.json`, environment variables, or CLI flags.
- **Resumable Tiered Sharding (*Sistem Cicil*)**: Splits large TSV datasets along context boundaries into prioritized shards (`P1_foundation` → `P2_story_main` → `P3_story_extra`), preserves finished translations across re-splits, and updates `state/progress.json` plus a human-readable `PROGRESS.md` dashboard.
- **Multi-Engine Tag, Glossary & Font QA**: Verifies engine placeholders (`{0}`, `%s`, `[b]`, `\N[1]`, `$d`), curly-quote balance, speaker locks (`qa.protected_speakers`), glossary/do-not-translate consistency (`core/glossary.py`), line-width bounds (`--max-line-chars`), and TTF/OTF/TTC glyph coverage (`--check-fonts` / `--strict-fonts`).
- **Translation Memory & Version Synchronization**: Exports/applies reusable JSON Translation Memory (`tm-export`, `tm-apply`) across titles and safely migrates existing translations onto updated game patches (`sync-master`) without keeping stale strings.
- **Standard CAT Interchange**: Bidirectional conversion with **Gettext `.po`** (`export-po` / `import-po`) and **XLIFF 1.2** (`export-xliff` / `import-xliff`) using pure Python standard library XML/text parsers for compatibility with Poedit, Weblate, Crowdin, and OmegaT.
- **Transactional Rollback Deployment**: Builds partial-safe runtime patches, records SHA-256 checksums in `state/deploy_manifest.json`, creates idempotent `.bak` backups before overwriting targets, rolls back atomically on mid-batch errors, verifies on-disk integrity (`verify`), and uninstalls cleanly (`uninstall`).

---

## Architecture Pipeline

```mermaid
flowchart TD
    G["Target Game Directory"] -->|"loc.py scan"| D["Engine Detector & Scaffolder"]
    D --> C["Portable game.json + gitignored game.local.json"]
    D -->|"loc.py extract --split"| E["Engine Adapter Registry (12 Engines + Plugins)"]
    E --> M["data/master_en.tsv"]
    M --> S["data/shards/ (P1 -> P2 -> P3)"]
    M <-->|"export-po / export-xliff"| CAT["CAT Tools (Poedit / Weblate / Crowdin)"]
    M <-->|"tm-export / tm-apply / sync-master"| TM["Translation Memory & Patch Sync"]
    S -->|"loc.py checkpoint / merge"| QA["Tag QA + Glossary + Font Glyph Audit"]
    QA -->|"loc.py build [--partial] [--strict-fonts]"| B["build/ Staged Runtime Patch Artifacts"]
    B -->|"loc.py deploy / verify / uninstall"| DEP["Local Game Files + .bak + SHA-256 Manifest"]
    QA -->|"loc.py patch-export"| PKG["Portable .mjkpatch (ZIP + Base SHA-256)"]
    PKG -->|"CLI patch-install / Mojikit Patch Installer GUI"| FRIEND["Another PC's Game + .bak + .mojikit/ Manifest"]
```

---

## Supported Engines

| Engine ID | Tier | Extraction & Build Capabilities |
| :--- | :--- | :--- |
| `renpy` | **Full** | Pure-Python RPA-2.0/3.0 archive reader (traversal & pickle-safe), `.rpy` AST/string extraction, partial-safe `game/tl/<language>/` + language toggle screen generation |
| `rpgmaker-mv-mz` | **Full** | Auto-detects `www/data/` (MV) vs `data/` (MZ), extracts event commands (`101`, `102`, `401`, `405`) & database JSONs, partial-safe JSON coordinate rebuild |
| `lucasystem` | **Full** | xxHash64 / 4-byte-aligned `.pak` pack & unpack, `SCRIPT.PAK` `0x24` bytecode string relocation with jump-target verification, CZ1 (8/32bpp) image codec, bounds-checked PE `.exe` string patching |
| `unreal` | **Full (`.locres` + IoStore)** | Pure-Python `.pak` (v8–v12) & `.locres` (v0–v3) codec, UE5 IoStore `.utoc`/`.ucas` (v3–v8, CHD Minimal Perfect Hash + `FIoContainerHeader` v5), Zen multi-language DataAsset patcher (`overwrite` or non-destructive `append` language + `pak_ini_patches`), uncompressed `*_P` patch mounts |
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

# Install editable package with all optional dependencies (fontTools + Pillow + pyooz)
pip install -e ".[all]"

# Or run directly via Python without installing
python -B loc.py --help
```

Optional extras:
- `pip install -e ".[fonts]"` — adds `fontTools` for `--check-fonts` / `--strict-fonts`.
- `pip install -e ".[images]"` — adds `Pillow` for LucaSystem CZ1 image asset extraction & re-encoding.
- `pip install -e ".[unreal]"` — adds open-source `pyooz` (`ooz`) for decompressing Oodle-compressed UE4/UE5 `.pak`/`.ucas` archives during extraction (patch recipients installing `.mjkpatch` never need Oodle).
- `pip install -e ".[packager]"` — adds `PyInstaller` to build a standalone `MojikitInstaller.exe`.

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

### 6. Share Portable `.mjkpatch` Packages & Install via GUI

Package your finished localization into a single portable `.mjkpatch` (ZIP) file that another user with the same game can safely install on their own machine:

```bash
# Export portable patch (default 'rebuild' mode ships translation data + base SHA-256 hashes only)
python -B loc.py patch-export my-game --patch-version 1.0.0 --author "YourName"

# Or export pre-built overlay files (e.g. Ren'Py tl/, Unreal *_P patch mounts, or private Unity Mono managed DLLs)
python -B loc.py patch-export my-game --mode overlay --partial

# Inspect, install, list, verify, or cleanly uninstall on another PC via CLI
python -B loc.py patch-inspect my-game-id-1.0.0.mjkpatch
python -B loc.py patch-install my-game-id-1.0.0.mjkpatch --game-dir "/path/to/TargetGame"
python -B loc.py patch-list "/path/to/TargetGame"
python -B loc.py patch-verify "/path/to/TargetGame" my-game-id
python -B loc.py patch-uninstall "/path/to/TargetGame" my-game-id
```

#### Simple Desktop GUI Installer (Zero Dependencies)

For non-CLI users, launch the built-in Tkinter GUI installer (select `.mjkpatch` + game folder → verify SHA-256 compatibility → **Install / Verify / Uninstall**):

<p align="center">
  <img src="assets/gui_installer.png" alt="Mojikit Patch Installer GUI" width="640" />
</p>

```bash
python -B -m gui.installer
# Or, after `pip install -e .`:
mojikit-installer my-game-id-1.0.0.mjkpatch
```

Optionally build one reusable standalone Windows executable (`MojikitInstaller.exe`) that works for any `.mjkpatch`:

```bash
pip install -e ".[packager]"
python scripts/build_installer_exe.py
```

> **Note:** Unsigned Windows `.exe` files may trigger a Microsoft Defender SmartScreen prompt on other PCs. Sharing small `.mjkpatch` archives alongside a single reusable `MojikitInstaller.exe` keeps downloads compact and avoids repackaging an executable per game.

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
| `patch-export <slug>` | Export portable `.mjkpatch` ZIP archive | `--out`, `--mode rebuild\|overlay`, `--patch-version`, `--partial`, `--author`, `--notes` |
| `patch-inspect <file>` | Validate & display `.mjkpatch` manifest | — |
| `patch-install <file>` | Install `.mjkpatch` with base hash & `.bak` guard | `--game-dir`, `--force` |
| `patch-list <game_dir>` | List Mojikit patches installed in `<game_dir>` | — |
| `patch-verify <dir> <id>` | Verify SHA-256 of installed `.mjkpatch` & `.bak` | — |
| `patch-uninstall <dir> <id>` | Restore `.bak` & uninstall `.mjkpatch` cleanly | — |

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

For `unreal` (UE4/UE5 IoStore) projects adding a standalone target language without overwriting English:

```json
{
  "unreal": {
    "mode": "iostore",
    "source_locale": "en",
    "multilang_strategy": "append",
    "iostore_text_globs": ["**/Text/DA_LocalizeTextData_*.uasset"],
    "extra_rows_by_asset": {
      "DA_LocalizeTextData_UI.uasset": { "BTN_LANG_ID": "Bahasa Indonesia" }
    },
    "pak_ini_patches": [
      {
        "ini_path": "MyGame/Config/DefaultGame.ini",
        "section": "[/Script/MyGame.UserSettings]",
        "append_lines": ["+SupportedLanguages=(CultureName=\"id\",...)"]
      }
    ]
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
| `unreal` | Unreal Engine 4 & 5 | `{0}`, `{Name}`, `{Count}\|plural(...)`, `<Style>`, `</>`, `%s`/`%d`/`%i`/`%f`, `\n` |
| `unity_tmp` *(alias: `unity_potion_craft`)* | Unity TextMeshPro / Mono | `{0}`, `<color>`, `[b]` / `[i]` balance, `\n` |
| `kirikiri` | KiriKiri/KAG & TyranoBuilder | `[l]`, `[r]`, `[p]`, `@command`, `%var`, `\n` |
| `generic` | Fallback / Godot / Web | `{var}`, `<tag>`, `[tag]`, `%s`/`%d`/`%i`/`%f`, `\n` |

Each project's `data/glossary.json` supports canonical terminology enforcement (`world_terms`, `ui_terms`, `characters`) plus exact non-translatable brand/token checks (`do_not_translate`):

```json
{
  "world_terms": { "Philosopher's Stone": "Batu Filsuf" },
  "ui_terms": { "New Game": "Permainan Baru" },
  "do_not_translate": ["MyStudioBrand", "Steamworks"]
}
```

---

## Repository Structure

```text
Mojikit/
├── assets/                   # Project icon (icon.png) & GUI screenshot (gui_installer.png)
├── core/
│   ├── config.py             # Dynamic root & game_dir path resolution
│   ├── detector.py           # 12-engine signature detector & scaffolder
│   ├── schema.py             # Canonical TSV reader/writer & project paths
│   ├── io_utils.py           # Atomic JSON/text writes & encoding detection
│   ├── planner.py            # Tier classifier (P1/P2/P3) & token estimator
│   ├── batcher.py            # Resumable shard split, checkpoint & merge
│   ├── qa.py                 # Multi-engine tag & speaker QA validator
│   ├── glossary.py           # Glossary & do-not-translate checker
│   ├── font_audit.py         # TTF/OTF/TTC glyph coverage auditor
│   ├── tm.py                 # Translation Memory export/apply & master sync
│   ├── interchange.py        # Gettext .po & XLIFF 1.2 converters
│   ├── patcher.py            # Portable .mjkpatch export, inspect, install & uninstall
│   └── deployer.py           # Transactional .bak deploy, verify & uninstall
├── engines/
│   ├── registry.py           # Adapter registry & game_loc.adapters entry points
│   ├── renpy/                # Pure-Python RPA-2.0/3.0 + tl/<lang> builder
│   ├── rpgmaker/             # RPG Maker MV/MZ extract/build & Classic probe
│   ├── lucasystem/           # PAK/CZ1/0x24 bytecode/PE EXE binary toolchain
│   ├── unreal/               # UE4/UE5 .pak, .locres, IoStore .utoc/.ucas & Zen patcher
│   ├── unity_mono/           # Config-driven Managed + StreamingAssets adapter
│   ├── godot/                # Loose CSV/PO extract/build + .pck probe
│   ├── vn_classic/           # Loose .ks extract/build + KiriKiri/Artemis probe
│   ├── unity_il2cpp/         # Scaffold probe for IL2CPP + Addressables
│   └── web_electron/         # Scaffold probe for Electron/NW.js (.asar)
├── gui/
│   └── installer.py          # Headless controller & zero-dependency Tkinter patch GUI
├── scripts/
│   └── build_installer_exe.py # Optional PyInstaller helper for MojikitInstaller.exe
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

All core and engine unit tests run against isolated in-memory or temporary fixtures with zero dependency on external game installations. Optional live-game verification tests remain skipped unless `LOC_TEST_UNITY_MONO_DIR`, `LOC_TEST_LUCASYSTEM_DIR`, or `LOC_TEST_UNREAL_DIR` are explicitly exported.

---

## License & Legal Notice

Licensed under the [MIT License](LICENSE).

This repository contains **framework code only** — zero game binaries, copyrighted assets, or proprietary translation dumps are included. Use this software strictly with lawfully owned copies of games for personal research, accessibility, or authorized localization.
