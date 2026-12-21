<p align="center">
  <img src="assets/icon.png" alt="Mojikit Icon" width="128" />
</p>

# Mojikit (Panduan Bahasa Indonesia)

> Framework CLI universal (`mojikit` / `loc.py`) berbasis Python untuk riset reverse engineering game, alur terjemahan bertahap (*Sistem Cicil*), validasi QA berbasis tag engine, audit glyph font, dan deployment patch yang aman (*rollback-safe*).

[Read English documentation (README.md)](README.md)

## Fitur Utama

- **Deteksi Engine & Scaffolding Otomatis (`loc.py scan`)**: Mengenali 12 engine game (`renpy`, `rpgmaker-mv-mz`, `rpgmaker-classic`, `lucasystem`, `unreal`, `unity-mono`, `unity-il2cpp`, `kirikiri-kag`, `artemis`, `tyranobuilder`, `electron-nwjs`, `godot`), arsitektur biner (`x86` / `x86_64`), kandidat arsip skrip, dan font.
- **Konfigurasi Path Dinamis & Portabel (`core/config.py`)**: Path game lokal Anda tidak masuk ke `game.json` secara default, melainkan disimpan di `game.local.json` (yang di-ignore Git) atau di-override lewat `--games-root`, `--game-dir`, `LOC_GAMES_ROOT`, dan `LOC_GAME_DIR_<SLUG>`.
- **Sistem Cicil (Resumable Sharding)**: Memecah TSV besar tanpa memotong batas konteks (`P1_foundation` -> `P2_story_main` -> `P3_story_extra`), menjaga hasil shard lama saat split ulang, dan mencatat progres di `state/progress.json` + `PROGRESS.md` dengan path relatif portabel.
- **QA Tag Multi-Engine, Glosarium & Audit Font**: Memeriksa keutuhan tag (`{0}`, `%s`, `[b]`, `\N[1]`, `$d`), keseimbangan tanda kutip VN, kunci nama karakter (`qa.protected_speakers`), konsistensi istilah glosarium (`core/glossary.py`), batas lebar baris (`--max-line-chars`), serta kelengkapan glyph TTF sebelum `build` (`--check-fonts`, `--strict-fonts`).
- **Translation Memory (TM), Sinkronisasi Update & Format CAT**: Ekspor/terapkan TM JSON lintas game (`tm-export`, `tm-apply`), sinkronkan terjemahan lama saat game mendapat update (`sync-master`), serta ekspor/impor Gettext `.po` & XLIFF 1.2 (`export-po`/`import-po`, `export-xliff`/`import-xliff`).
- **Ekosistem Plugin (`game_loc.adapters`)**: Adapter engine tambahan bisa didaftarkan dari paket Python eksternal via entry points tanpa mengubah kode inti repo.
- **Paket Patch Portabel (`.mjkpatch`) & GUI Installer**: Ekspor hasil terjemahan menjadi satu file `.mjkpatch` (ZIP) yang aman dibagikan ke PC lain (cek kecocokan SHA-256 versi game, backup `.bak` idempoten, uninstall bersih) lewat CLI maupun GUI Tkinter ringan (`mojikit-installer` / opsional `MojikitInstaller.exe`).
- **Deployment Transaksional + Rollback**: Membuat backup `.bak` dan manifest SHA-256 (`state/deploy_manifest.json`) sehingga dapat diverifikasi (`verify`) dan dilepas bersih (`uninstall`).

## Engine yang Didukung

| ID Engine | Status | Kemampuan |
| :--- | :--- | :--- |
| `renpy` | Penuh | Pembaca RPA-2.0/3.0 murni Python, ekstraksi `.rpy`, build partial-safe ke `tl/<bahasa>/` + toggle bahasa |
| `rpgmaker-mv-mz` | Penuh | Auto-deteksi `www/data/` (MV) vs `data/` (MZ), ekstraksi event `101`/`401`/`102`/`405` & database JSON, build partial-safe |
| `lucasystem` | Penuh | Pack/unpack `PAK` (xxHash64 & 4-byte aligned), relokasi bytecode `0x24` + verifikasi jump offset, codec gambar CZ1, patch EXE berbasis batas ukuran |
| `unreal` | Penuh (`.locres` + IoStore) | Pembaca/penulis `.pak` (v8–v12) & `.locres` (v0–v3) murni Python, IoStore `.utoc`/`.ucas` (v3–v8, CHD Minimal Perfect Hash + `FIoContainerHeader` v5), patcher aset Zen multi-bahasa (`overwrite` atau `append` bahasa mandiri + `pak_ini_patches`), patch non-destruktif `*_P` *uncompressed* (ekstraksi Oodle via `pip install -e ".[unreal]"` / `MOJIKIT_OODLE_DLL` opsional) |
| `unity-mono` | Penuh (Config / StreamingAssets) | Ekstraksi JSON/TSV lepas & staging patch Managed DLL + `StreamingAssets/Localization/` berbasis konfigurasi `game.json["unity_mono"]` |
| `godot` | Penuh (CSV/PO Lepas) / Probe (`.pck`) | Ekstraksi & build katalog CSV / Gettext `.po`/`.pot`; probe arsip `.pck` |
| `kirikiri-kag` / `tyranobuilder` | Penuh (`.ks` Lepas) / Probe (`.xp3`) | Ekstraksi & build skrip `.ks` lepas (UTF-8/CP932); probe arsip `.xp3` |
| `rpgmaker-classic`, `unity-il2cpp`, `artemis`, `electron-nwjs` | Scaffold (`probe`) | Memetakan arsip, metadata, dan panduan reverse engineering REA |

## Instalasi & Menjalankan

```bash
# Paket lengkap dengan seluruh fitur opsional (fontTools + Pillow + pyooz)
pip install -e ".[all]"
python -B loc.py --help
```

Ekstra opsional terpisah: `.[fonts]` (`fontTools`), `.[images]` (`Pillow`), `.[unreal]` (`pyooz` untuk dekompresi Oodle UE4/UE5 saat ekstraksi — penerima `.mjkpatch` tidak butuh Oodle), dan `.[packager]` (`PyInstaller`).

## Alur Kerja Cepat

```bash
# 1. Scan game (menghasilkan game.json portabel + game.local.json lokal)
python -B loc.py scan "C:\Games\MyGame" --slug my-game --locale id

# 2. Ekstrak & pecah shard (Sistem Cicil)
python -B loc.py extract my-game --split --max-words 4500
python -B loc.py next my-game --count 3

# 3. Checkpoint QA & merge TSV
python -B loc.py checkpoint my-game
python -B loc.py merge my-game --partial
python -B loc.py status my-game

# 4. Translation Memory, Update Patch & Ekspor PO/XLIFF
python -B loc.py tm-export old-game --out shared_tm.json
python -B loc.py tm-apply my-game --tm shared_tm.json --normalized
python -B loc.py sync-master my-game --new-master master_v2.tsv
python -B loc.py export-po my-game --out my-game.po
python -B loc.py export-xliff my-game --out my-game.xliff

# 5. Build (dengan audit font & glosarium), deploy, verifikasi, dan uninstall
python -B loc.py build my-game --partial --check-fonts --strict-glossary
python -B loc.py deploy my-game
python -B loc.py verify my-game
python -B loc.py uninstall my-game

# 6. Ekspor patch portabel (.mjkpatch) & pasang lewat CLI atau GUI Installer
python -B loc.py patch-export my-game --patch-version 1.0.0
python -B loc.py patch-export my-game --mode overlay --patch-version 1.0.0  # Untuk Ren'Py tl/ atau Unreal *_P
python -B loc.py patch-install my-game-id-1.0.0.mjkpatch --game-dir "C:\Games\MyGame"
python -B -m gui.installer
```

<p align="center">
  <img src="assets/gui_installer.png" alt="Tampilan Mojikit Patch Installer GUI" width="640" />
</p>

*(Opsional)* Buat satu file `MojikitInstaller.exe` reusable untuk Windows:

```bash
pip install -e ".[packager]"
python scripts/build_installer_exe.py
```

## Menjalankan Test Suite

```bash
python -B -m unittest discover -s tests -v
```
