import hashlib
import json
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def _make_rpgmaker_mv_fixture(root: Path, *, title: str = "Sample MV", translated: str = "Contoh MV") -> tuple[Path, Path]:
    game_dir = root / "SampleMVGame"
    (game_dir / "www" / "data").mkdir(parents=True)
    (game_dir / "www" / "js").mkdir(parents=True)
    (game_dir / "www" / "js" / "rpg_core.js").write_text("// mv\n", encoding="utf-8")
    (game_dir / "www" / "data" / "System.json").write_text(
        json.dumps({"gameTitle": title, "terms": {"basic": ["HP", "MP"]}}, indent=2),
        encoding="utf-8",
    )

    proj_dir = root / "games" / "sample-mv"
    (proj_dir / "data").mkdir(parents=True)
    (proj_dir / "game.json").write_text(
        json.dumps(
            {
                "slug": "sample-mv",
                "title": title,
                "engine": "rpgmaker-mv-mz",
                "target_locale": "id",
                "tag_profile": "rpgmaker",
                "game_dir": str(game_dir),
                "files": {
                    "master": "data/master_en.tsv",
                    "translation": "data/id.tsv",
                    "glossary": "data/glossary.json",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (proj_dir / "game.local.json").write_text(
        json.dumps({"game_dir": str(game_dir)}, indent=2),
        encoding="utf-8",
    )
    (proj_dir / "data" / "glossary.json").write_text(
        json.dumps({"world_terms": {"Sample": "Contoh"}}, indent=2),
        encoding="utf-8",
    )
    (proj_dir / "data" / "id.tsv").write_text(
        f"key\tcontext\tsource\ttarget\n"
        f"System.json#gameTitle\tSystem.json\t{title}\t{translated}\n",
        encoding="utf-8",
    )
    return game_dir, proj_dir


def _make_renpy_fixture(root: Path) -> tuple[Path, Path]:
    game_dir = root / "SampleRenpyGame"
    (game_dir / "renpy").mkdir(parents=True)
    (game_dir / "game").mkdir(parents=True)
    (game_dir / "game" / "script.rpy").write_text(
        'label start:\n    "Hello world!"\n',
        encoding="utf-8",
    )

    proj_dir = root / "games" / "sample-renpy"
    (proj_dir / "data").mkdir(parents=True)
    (proj_dir / "game.json").write_text(
        json.dumps(
            {
                "slug": "sample-renpy",
                "title": "Sample RenPy",
                "engine": "renpy",
                "target_locale": "id",
                "tag_profile": "renpy",
                "files": {"translation": "data/id.tsv"},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (proj_dir / "game.local.json").write_text(
        json.dumps({"game_dir": str(game_dir)}, indent=2),
        encoding="utf-8",
    )
    (proj_dir / "data" / "id.tsv").write_text(
        "key\tcontext\tsource\ttarget\n"
        "renpy:game/script.rpy:2\tgame/script.rpy\tHello world!\tHalo dunia!\n",
        encoding="utf-8",
    )
    return game_dir, proj_dir


def _make_minimal_lucasystem_pak(entries: dict[str, bytes]) -> bytes:
    from engines.lucasystem.pak import pack_pak

    return pack_pak(entries)


def _make_say_cmd(lineno: int, jp: str, en: str, zh: str) -> bytes:
    jp_b = jp.encode("utf-16-le") + b"\x00\x00"
    en_b = en.encode("utf-16-le") + b"\x00\x00"
    zh_b = zh.encode("utf-16-le") + b"\x00\x00"
    neg_en = len(en)
    body = struct.pack("<H", lineno) + b"\x00\x00" + jp_b + struct.pack("<H", neg_en) + en_b + zh_b
    clen = 3 + len(body)
    raw = struct.pack("<HB", clen, 0x24) + body
    if clen % 2 == 1:
        raw += b"\x00"
    return raw


class TestCorePatcherFormatAndExport(unittest.TestCase):
    def test_create_and_inspect_rebuild_patch_strips_game_dir_and_local_config(self):
        from core.patcher import PATCH_FORMAT_VERSION, create_patch_package, inspect_patch_package

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir, proj_dir = _make_rpgmaker_mv_fixture(tmp_path)
            out_patch = tmp_path / "sample-mv-id-1.0.0.mjkpatch"

            manifest = create_patch_package(
                "sample-mv",
                out_patch,
                mode="rebuild",
                games_root=tmp_path / "games",
                patch_version="1.0.0",
                author="Tester",
                notes="Initial Indonesian patch",
            )
            self.assertTrue(out_patch.is_file())
            self.assertEqual(manifest["format_version"], PATCH_FORMAT_VERSION)
            self.assertEqual(manifest["mode"], "rebuild")
            self.assertEqual(manifest["slug"], "sample-mv")
            self.assertEqual(manifest["package_key"], "sample-mv-id")
            self.assertEqual(manifest["patch_id"], "sample-mv-id-1.0.0")
            self.assertEqual(manifest["engine"], "rpgmaker-mv-mz")
            self.assertEqual(manifest["target_locale"], "id")
            self.assertIn("www/data/System.json", manifest["base_fingerprints"])
            self.assertEqual(
                manifest["base_fingerprints"]["www/data/System.json"],
                _sha256_bytes((game_dir / "www" / "data" / "System.json").read_bytes()),
            )

            inspected = inspect_patch_package(out_patch)
            self.assertEqual(inspected["patch_id"], "sample-mv-id-1.0.0")
            self.assertEqual(inspected["mode"], "rebuild")

            with zipfile.ZipFile(out_patch, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("manifest.json", names)
                self.assertIn("project/game.json", names)
                self.assertIn("project/data/id.tsv", names)
                self.assertIn("project/data/glossary.json", names)
                self.assertNotIn("project/game.local.json", names)

                manifest_raw = zf.read("manifest.json").decode("utf-8")
                game_json_raw = zf.read("project/game.json").decode("utf-8")
                self.assertNotIn(str(game_dir), manifest_raw)
                self.assertNotIn(str(game_dir.resolve()), manifest_raw)
                self.assertNotIn(str(game_dir), game_json_raw)
                self.assertNotIn(str(game_dir.resolve()), game_json_raw)
                self.assertEqual(json.loads(game_json_raw).get("game_dir", ""), "")

    def test_create_and_inspect_overlay_patch_records_payload_hashes(self):
        from core.patcher import create_patch_package, inspect_patch_package

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir, _proj_dir = _make_renpy_fixture(tmp_path)
            out_patch = tmp_path / "renpy-overlay.mjkpatch"

            manifest = create_patch_package(
                "sample-renpy",
                out_patch,
                mode="overlay",
                games_root=tmp_path / "games",
                partial=True,
                patch_version="0.5.0",
            )
            self.assertEqual(manifest["mode"], "overlay")
            payload_targets = {f["target_rel"] for f in manifest["files"] if f.get("target_rel")}
            self.assertIn("game/tl/indonesian/script.rpy", payload_targets)
            self.assertIn("game/tl/indonesian/screens_lang_id.rpy", payload_targets)

            inspected = inspect_patch_package(out_patch)
            self.assertEqual(inspected["patch_version"], "0.5.0")
            with zipfile.ZipFile(out_patch, "r") as zf:
                for entry in manifest["files"]:
                    raw = zf.read(entry["archive_path"])
                    self.assertEqual(_sha256_bytes(raw), entry["sha256"])

    def test_create_rebuild_patch_includes_optional_lucasystem_metadata_only(self):
        from core.patcher import create_patch_package

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "LucaGame"
            (game_dir / "files").mkdir(parents=True)
            script_pak = _make_minimal_lucasystem_pak(
                {"10_intro": _make_say_cmd(10, "こんにちは", "@Alice@❝Hello!❞", "你好")}
            )
            (game_dir / "files" / "SCRIPT.PAK").write_bytes(script_pak)
            (game_dir / "Game.exe").write_bytes(b"MZ" + b"\x00" * 62)

            proj_dir = tmp_path / "games" / "luca-demo"
            (proj_dir / "data" / "ui_sprites" / "PARTS.PAK").mkdir(parents=True)
            (proj_dir / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "luca-demo",
                        "title": "Luca Demo",
                        "engine": "lucasystem",
                        "target_locale": "id",
                        "tag_profile": "lucasystem",
                        "files": {"translation": "data/id.tsv"},
                    }
                ),
                encoding="utf-8",
            )
            (proj_dir / "game.local.json").write_text(
                json.dumps({"game_dir": str(game_dir)}),
                encoding="utf-8",
            )
            (proj_dir / "data" / "id.tsv").write_text(
                "key\tcontext\tsource\ttarget\n"
                "10_intro:10:0\t10_intro\t@Alice@❝Hello!❞\t@Alice@❝Halo!❞\n",
                encoding="utf-8",
            )
            (proj_dir / "data" / "exe_strings.json").write_text(
                json.dumps({"exe_name": "Game.exe", "enabled": False, "entries": []}),
                encoding="utf-8",
            )
            (proj_dir / "data" / "ui_sprites" / "PARTS.PAK" / "btn.png").write_bytes(b"\x89PNG\r\n\x1a\nFAKE")

            out_patch = tmp_path / "luca.mjkpatch"
            manifest = create_patch_package(
                "luca-demo",
                out_patch,
                mode="rebuild",
                games_root=tmp_path / "games",
                include_base_hashes=True,
            )
            self.assertIn("files/SCRIPT.PAK", manifest["base_fingerprints"])
            with zipfile.ZipFile(out_patch, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("project/data/exe_strings.json", names)
                self.assertIn("project/data/ui_sprites/PARTS.PAK/btn.png", names)
                self.assertFalse(any(n.lower().endswith(".pak") or n.lower().endswith(".exe") for n in names))

    def test_create_rebuild_rejects_unity_mono_managed_patches(self):
        from core.patcher import create_patch_package

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "UnityGame"
            (game_dir / "UnityGame_Data" / "Managed").mkdir(parents=True)
            proj_dir = tmp_path / "games" / "u-demo"
            (proj_dir / "data").mkdir(parents=True)
            (proj_dir / "build").mkdir(parents=True)
            (proj_dir / "build" / "Mod.dll").write_bytes(b"FAKE-DLL")
            (proj_dir / "data" / "id.tsv").write_text(
                "key\tcontext\tsource\ttarget\nk1\tUI\tOK\tOke\n",
                encoding="utf-8",
            )
            (proj_dir / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "u-demo",
                        "title": "Unity Demo",
                        "engine": "unity-mono",
                        "target_locale": "id",
                        "tag_profile": "unity_tmp",
                        "unity_mono": {
                            "managed_patches": [
                                {"source": "build/Mod.dll", "target": "Managed/Mod.dll"}
                            ]
                        },
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError) as ctx:
                create_patch_package(
                    "u-demo",
                    tmp_path / "u.mjkpatch",
                    mode="rebuild",
                    game_dir=game_dir,
                    games_root=tmp_path / "games",
                )
            self.assertIn("overlay", str(ctx.exception).lower())

    def test_inspect_and_extract_rejects_zip_slip_symlink_oversize_and_corrupt_sha(self):
        from core.patcher import _safe_extract_patch, inspect_patch_package

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            extract_dir = tmp_path / "extracted"

            # 1. Missing manifest.json
            z_no_man = tmp_path / "no_manifest.mjkpatch"
            with zipfile.ZipFile(z_no_man, "w") as zf:
                zf.writestr("project/data/id.tsv", "key\tcontext\tsource\ttarget\n")
            with self.assertRaises(ValueError):
                inspect_patch_package(z_no_man)

            # 2. Unsupported format_version
            z_bad_ver = tmp_path / "bad_ver.mjkpatch"
            with zipfile.ZipFile(z_bad_ver, "w") as zf:
                zf.writestr("manifest.json", json.dumps({"format_version": 99}))
            with self.assertRaises(ValueError):
                inspect_patch_package(z_bad_ver)

            # 3. Zip-slip patterns
            for idx, bad_name in enumerate(("../evil.txt", "/abs/evil.txt", "C:/evil.txt", "payload\\..\\evil.txt")):
                zp = tmp_path / f"slip_{idx}.mjkpatch"
                with zipfile.ZipFile(zp, "w") as zf:
                    zf.writestr("manifest.json", json.dumps({"format_version": 1, "patch_id": "ok-id", "package_key": "ok-id", "engine": "renpy", "mode": "overlay", "files": []}))
                    zf.writestr(bad_name, "boom")
                with self.assertRaises(ValueError, msg=f"Failed to reject {bad_name!r}"):
                    _safe_extract_patch(zp, extract_dir / f"slip_{idx}")
                self.assertFalse((tmp_path / "evil.txt").exists())

            # 4. Symlink entry
            z_sym = tmp_path / "symlink.mjkpatch"
            with zipfile.ZipFile(z_sym, "w") as zf:
                zf.writestr("manifest.json", json.dumps({"format_version": 1, "patch_id": "ok-id", "package_key": "ok-id", "engine": "renpy", "mode": "overlay", "files": []}))
                info = zipfile.ZipInfo("payload/link.txt")
                info.external_attr = (0o120777 << 16)
                zf.writestr(info, "/etc/passwd")
            with self.assertRaises(ValueError):
                _safe_extract_patch(z_sym, extract_dir / "sym")

            # 5. Zip-bomb / oversize entry
            z_big = tmp_path / "big.mjkpatch"
            payload = b"A" * 500
            with zipfile.ZipFile(z_big, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "format_version": 1,
                            "patch_id": "ok-id",
                            "package_key": "ok-id",
                            "engine": "renpy",
                            "mode": "overlay",
                            "files": [
                                {
                                    "archive_path": "payload/a.txt",
                                    "target_rel": "a.txt",
                                    "sha256": _sha256_bytes(payload),
                                    "size": len(payload),
                                }
                            ],
                        }
                    ),
                )
                zf.writestr("payload/a.txt", payload)
            with self.assertRaises(ValueError):
                _safe_extract_patch(z_big, extract_dir / "big", max_total_bytes=64)

            # 6. Corrupted payload SHA-256
            z_corrupt = tmp_path / "corrupt.mjkpatch"
            with zipfile.ZipFile(z_corrupt, "w") as zf:
                zf.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "format_version": 1,
                            "patch_id": "ok-id",
                            "package_key": "ok-id",
                            "engine": "renpy",
                            "mode": "overlay",
                            "files": [
                                {
                                    "archive_path": "payload/a.txt",
                                    "target_rel": "a.txt",
                                    "sha256": "0" * 64,
                                    "size": 5,
                                }
                            ],
                        }
                    ),
                )
                zf.writestr("payload/a.txt", b"hello")
            with self.assertRaises(ValueError):
                inspect_patch_package(z_corrupt)


class TestCorePatcherInstallVerifyUninstall(unittest.TestCase):
    def test_install_verify_uninstall_rebuild_mode_rpgmaker_on_clean_second_pc(self):
        import shutil
        from core.patcher import (
            create_patch_package,
            install_patch_package,
            list_installed_patches,
            uninstall_installed_patch,
            verify_installed_patch,
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir_a, _proj_dir = _make_rpgmaker_mv_fixture(tmp_path)
            # Clean friend machine copy with NO games/ workspace
            game_dir_b = tmp_path / "FriendPC" / "SampleMVGame"
            shutil.copytree(game_dir_a, game_dir_b)
            orig_sys_bytes = (game_dir_b / "www" / "data" / "System.json").read_bytes()

            out_patch = tmp_path / "sample-mv-id-1.0.0.mjkpatch"
            create_patch_package(
                "sample-mv",
                out_patch,
                mode="rebuild",
                games_root=tmp_path / "games",
                patch_version="1.0.0",
            )

            res = install_patch_package(out_patch, game_dir_b)
            self.assertEqual(res["package_key"], "sample-mv-id")
            self.assertEqual(res["patch_id"], "sample-mv-id-1.0.0")

            patched_sys = json.loads((game_dir_b / "www" / "data" / "System.json").read_text(encoding="utf-8"))
            self.assertEqual(patched_sys["gameTitle"], "Contoh MV")
            bak_path = game_dir_b / "www" / "data" / "System.json.bak"
            self.assertTrue(bak_path.is_file())
            self.assertEqual(bak_path.read_bytes(), orig_sys_bytes)

            manifest_path = game_dir_b / ".mojikit" / "sample-mv-id.manifest.json"
            self.assertTrue(manifest_path.is_file())

            installed = list_installed_patches(game_dir_b)
            self.assertEqual(len(installed), 1)
            self.assertEqual(installed[0]["package_key"], "sample-mv-id")
            self.assertEqual(installed[0]["patch_version"], "1.0.0")

            ok, details = verify_installed_patch(game_dir_b, "sample-mv-id")
            self.assertTrue(ok, msg=str(details))
            ok_by_pid, _ = verify_installed_patch(game_dir_b, "sample-mv-id-1.0.0")
            self.assertTrue(ok_by_pid)

            actions = uninstall_installed_patch(game_dir_b, "sample-mv-id")
            self.assertTrue(actions)
            self.assertEqual((game_dir_b / "www" / "data" / "System.json").read_bytes(), orig_sys_bytes)
            self.assertFalse(bak_path.exists())
            self.assertFalse((game_dir_b / ".mojikit").exists())

    def test_install_verify_uninstall_overlay_mode_renpy(self):
        import shutil
        from core.patcher import (
            create_patch_package,
            install_patch_package,
            uninstall_installed_patch,
            verify_installed_patch,
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir_a, _ = _make_renpy_fixture(tmp_path)
            game_dir_b = tmp_path / "FriendPC" / "SampleRenpyGame"
            shutil.copytree(game_dir_a, game_dir_b)

            out_patch = tmp_path / "renpy-id-1.0.0.mjkpatch"
            create_patch_package(
                "sample-renpy",
                out_patch,
                mode="overlay",
                games_root=tmp_path / "games",
                partial=True,
                patch_version="1.0.0",
            )

            res = install_patch_package(out_patch, game_dir_b)
            self.assertEqual(res["mode"], "overlay")
            tl_script = game_dir_b / "game" / "tl" / "indonesian" / "script.rpy"
            self.assertTrue(tl_script.is_file())
            self.assertIn("Halo dunia!", tl_script.read_text(encoding="utf-8"))

            ok, details = verify_installed_patch(game_dir_b, "sample-renpy-id")
            self.assertTrue(ok, msg=str(details))

            uninstall_installed_patch(game_dir_b, "sample-renpy-id")
            self.assertFalse(tl_script.exists())
            self.assertFalse((game_dir_b / "game" / "tl" / "indonesian").exists())
            self.assertFalse((game_dir_b / ".mojikit").exists())

    def test_install_rejects_version_mismatch_unless_forced(self):
        import shutil
        from core.patcher import (
            check_base_fingerprints,
            create_patch_package,
            inspect_patch_package,
            install_patch_package,
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir_a, _ = _make_rpgmaker_mv_fixture(tmp_path)
            game_dir_b = tmp_path / "FriendPC" / "SampleMVGame"
            shutil.copytree(game_dir_a, game_dir_b)

            out_patch = tmp_path / "mv.mjkpatch"
            create_patch_package("sample-mv", out_patch, mode="rebuild", games_root=tmp_path / "games")

            # Simulate game update on friend's PC
            sys_b = game_dir_b / "www" / "data" / "System.json"
            sys_b.write_text(
                json.dumps({"gameTitle": "Sample MV v2", "terms": {"basic": ["HP", "MP"]}}, indent=2),
                encoding="utf-8",
            )
            mutated_bytes = sys_b.read_bytes()

            man = inspect_patch_package(out_patch)
            matched, checks = check_base_fingerprints(game_dir_b, man["base_fingerprints"])
            self.assertFalse(matched)
            self.assertEqual(checks[0]["status"], "mismatch")

            with self.assertRaises(ValueError) as ctx:
                install_patch_package(out_patch, game_dir_b, force=False)
            self.assertIn("mismatch", str(ctx.exception).lower())
            self.assertEqual(sys_b.read_bytes(), mutated_bytes)
            self.assertFalse((game_dir_b / ".mojikit").exists())

            # Explicit force=True succeeds
            res = install_patch_package(out_patch, game_dir_b, force=True)
            self.assertTrue(res["forced"])
            patched_sys = json.loads(sys_b.read_text(encoding="utf-8"))
            self.assertEqual(patched_sys["gameTitle"], "Contoh MV")

    def test_reinstall_upgrade_v1_to_v1_1_checks_bak_and_preserves_original_backup(self):
        import shutil
        from core.patcher import (
            create_patch_package,
            install_patch_package,
            verify_installed_patch,
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir_a, proj_dir = _make_rpgmaker_mv_fixture(tmp_path, translated="Contoh MV v1")
            game_dir_b = tmp_path / "FriendPC" / "SampleMVGame"
            shutil.copytree(game_dir_a, game_dir_b)
            orig_sha = _sha256_bytes((game_dir_b / "www" / "data" / "System.json").read_bytes())

            p1 = tmp_path / "mv-1.0.0.mjkpatch"
            create_patch_package("sample-mv", p1, mode="rebuild", games_root=tmp_path / "games", patch_version="1.0.0")
            install_patch_package(p1, game_dir_b, force=False)

            bak_file = game_dir_b / "www" / "data" / "System.json.bak"
            self.assertEqual(_sha256_bytes(bak_file.read_bytes()), orig_sha)

            # Update translation for v1.1.0 and install over v1.0.0 WITHOUT force=True
            (proj_dir / "data" / "id.tsv").write_text(
                "key\tcontext\tsource\ttarget\n"
                "System.json#gameTitle\tSystem.json\tSample MV\tContoh MV v1.1\n",
                encoding="utf-8",
            )
            p2 = tmp_path / "mv-1.1.0.mjkpatch"
            create_patch_package("sample-mv", p2, mode="rebuild", games_root=tmp_path / "games", patch_version="1.1.0")

            res2 = install_patch_package(p2, game_dir_b, force=False)
            self.assertEqual(res2["patch_version"], "1.1.0")
            self.assertEqual(_sha256_bytes(bak_file.read_bytes()), orig_sha)
            sys_data = json.loads((game_dir_b / "www" / "data" / "System.json").read_text(encoding="utf-8"))
            self.assertEqual(sys_data["gameTitle"], "Contoh MV v1.1")
            ok, details = verify_installed_patch(game_dir_b, "sample-mv-id")
            self.assertTrue(ok, msg=str(details))

    def test_verify_detects_tamper_after_temp_build_dir_deleted(self):
        import shutil
        from core.patcher import create_patch_package, install_patch_package, verify_installed_patch

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir_a, _ = _make_rpgmaker_mv_fixture(tmp_path)
            game_dir_b = tmp_path / "FriendPC" / "SampleMVGame"
            shutil.copytree(game_dir_a, game_dir_b)

            out_patch = tmp_path / "mv.mjkpatch"
            create_patch_package("sample-mv", out_patch, mode="rebuild", games_root=tmp_path / "games")
            install_patch_package(out_patch, game_dir_b)

            # Tamper deployed file
            (game_dir_b / "www" / "data" / "System.json").write_text('{"gameTitle": "Hacked"}', encoding="utf-8")
            ok, details = verify_installed_patch(game_dir_b, "sample-mv-id")
            self.assertFalse(ok)
            self.assertTrue(any("mismatch" in line.lower() for line in details))

    def test_cli_patch_export_inspect_install_verify_list_uninstall_roundtrip(self):
        import shutil
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir_a, _ = _make_rpgmaker_mv_fixture(tmp_path)
            game_dir_b = tmp_path / "FriendPC" / "SampleMVGame"
            shutil.copytree(game_dir_a, game_dir_b)
            orig_bytes = (game_dir_b / "www" / "data" / "System.json").read_bytes()
            patch_file = tmp_path / "out" / "sample-mv-id.mjkpatch"

            def _run(*cli_args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [sys.executable, "-B", str(WORKSPACE_ROOT / "loc.py"), *cli_args],
                    cwd=str(WORKSPACE_ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )

            r_exp = _run(
                "--games-root",
                str(tmp_path / "games"),
                "patch-export",
                "sample-mv",
                "--out",
                str(patch_file),
                "--patch-version",
                "1.2.0",
                "--author",
                "Tester",
            )
            self.assertEqual(r_exp.returncode, 0, msg=r_exp.stderr + r_exp.stdout)
            self.assertTrue(patch_file.is_file())

            r_insp = _run("patch-inspect", str(patch_file))
            self.assertEqual(r_insp.returncode, 0, msg=r_insp.stderr + r_insp.stdout)
            self.assertIn("sample-mv-id-1.2.0", r_insp.stdout)

            r_inst = _run("patch-install", str(patch_file), "--game-dir", str(game_dir_b))
            self.assertEqual(r_inst.returncode, 0, msg=r_inst.stderr + r_inst.stdout)

            r_list = _run("patch-list", str(game_dir_b))
            self.assertEqual(r_list.returncode, 0, msg=r_list.stderr + r_list.stdout)
            self.assertIn("sample-mv-id", r_list.stdout)
            self.assertIn("1.2.0", r_list.stdout)

            r_ver = _run("patch-verify", str(game_dir_b), "sample-mv-id")
            self.assertEqual(r_ver.returncode, 0, msg=r_ver.stderr + r_ver.stdout)
            self.assertIn("VERIFY OK", r_ver.stdout)

            r_un = _run("patch-uninstall", str(game_dir_b), "sample-mv-id")
            self.assertEqual(r_un.returncode, 0, msg=r_un.stderr + r_un.stdout)
            self.assertEqual((game_dir_b / "www" / "data" / "System.json").read_bytes(), orig_bytes)

            # Error path: missing patch exits 1 cleanly without traceback
            r_err = _run("patch-inspect", str(tmp_path / "nonexistent.mjkpatch"))
            self.assertEqual(r_err.returncode, 1)
            self.assertIn("Error:", r_err.stderr)
            self.assertNotIn("Traceback", r_err.stderr)


if __name__ == "__main__":
    unittest.main()
