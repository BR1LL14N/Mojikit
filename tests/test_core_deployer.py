import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


class TestCoreDeployer(unittest.TestCase):
    def test_deploy_creates_bak_for_existing_and_tracks_new_files(self):
        from core.deployer import deploy_files, sha256_file

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "Game"
            build_dir = root / "build"
            manifest_path = root / "state" / "deploy_manifest.json"

            (game_dir / "data").mkdir(parents=True)
            v1_sys_bytes = b'{"gameTitle":"Original Title"}'
            (game_dir / "data" / "System.json").write_bytes(v1_sys_bytes)

            build_dir.mkdir(parents=True)
            v2_sys_bytes = b'{"gameTitle":"Judul Indonesia"}'
            new_rpy_bytes = b'translate indonesian strings:\n    old "Hi"\n    new "Hai"\n'
            local_sys = build_dir / "System.json"
            local_rpy = build_dir / "script.rpy"
            local_sys.write_bytes(v2_sys_bytes)
            local_rpy.write_bytes(new_rpy_bytes)

            mappings = [
                (local_sys, "data/System.json"),
                (local_rpy, "game/tl/indonesian/script.rpy"),
            ]
            manifest = deploy_files(game_dir, mappings, manifest_path)

            self.assertTrue(manifest_path.is_file())
            self.assertEqual(sha256_file(game_dir / "data" / "System.json"), _sha256_bytes(v2_sys_bytes))
            self.assertEqual(sha256_file(game_dir / "data" / "System.json.bak"), _sha256_bytes(v1_sys_bytes))
            self.assertEqual(sha256_file(game_dir / "game" / "tl" / "indonesian" / "script.rpy"), _sha256_bytes(new_rpy_bytes))
            self.assertFalse((game_dir / "game" / "tl" / "indonesian" / "script.rpy.bak").exists())

            by_rel = {f["rel_path"]: f for f in manifest["files"]}
            self.assertTrue(by_rel["data/System.json"]["existed_before"])
            self.assertEqual(by_rel["data/System.json"]["backup_rel"], "data/System.json.bak")
            self.assertEqual(by_rel["data/System.json"]["backup_sha256"], _sha256_bytes(v1_sys_bytes))
            self.assertEqual(by_rel["data/System.json"]["deployed_sha256"], _sha256_bytes(v2_sys_bytes))

            self.assertFalse(by_rel["game/tl/indonesian/script.rpy"]["existed_before"])
            self.assertIsNone(by_rel["game/tl/indonesian/script.rpy"]["backup_rel"])
            self.assertIsNone(by_rel["game/tl/indonesian/script.rpy"]["backup_sha256"])
            self.assertEqual(by_rel["game/tl/indonesian/script.rpy"]["deployed_sha256"], _sha256_bytes(new_rpy_bytes))

    def test_idempotent_redeploy_preserves_original_bak_and_new_flag(self):
        from core.deployer import deploy_files, sha256_file

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "Game"
            build_dir = root / "build"
            manifest_path = root / "state" / "deploy_manifest.json"
            (game_dir / "data").mkdir(parents=True)
            build_dir.mkdir(parents=True)

            v1_bytes = b'{"title":"V1 Original"}'
            v2_bytes = b'{"title":"V2 Mod"}'
            v3_bytes = b'{"title":"V3 Mod"}'
            rpy_v1 = b"# rpy v1\n"
            rpy_v2 = b"# rpy v2\n"

            (game_dir / "data" / "System.json").write_bytes(v1_bytes)
            local_sys = build_dir / "System.json"
            local_rpy = build_dir / "script.rpy"
            local_sys.write_bytes(v2_bytes)
            local_rpy.write_bytes(rpy_v1)

            mappings = [
                (local_sys, "data/System.json"),
                (local_rpy, "game/tl/indonesian/script.rpy"),
            ]
            deploy_files(game_dir, mappings, manifest_path)

            # Re-deploy v3 over v2
            local_sys.write_bytes(v3_bytes)
            local_rpy.write_bytes(rpy_v2)
            manifest2 = deploy_files(game_dir, mappings, manifest_path)

            # Original v1 .bak must remain untouched!
            self.assertEqual(sha256_file(game_dir / "data" / "System.json.bak"), _sha256_bytes(v1_bytes))
            self.assertEqual(sha256_file(game_dir / "data" / "System.json"), _sha256_bytes(v3_bytes))
            self.assertFalse((game_dir / "game" / "tl" / "indonesian" / "script.rpy.bak").exists())

            by_rel = {f["rel_path"]: f for f in manifest2["files"]}
            self.assertEqual(by_rel["data/System.json"]["backup_sha256"], _sha256_bytes(v1_bytes))
            self.assertEqual(by_rel["data/System.json"]["deployed_sha256"], _sha256_bytes(v3_bytes))
            self.assertFalse(by_rel["game/tl/indonesian/script.rpy"]["existed_before"])

    def test_mid_batch_failure_triggers_full_rollback(self):
        from core.deployer import deploy_files

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "Game"
            build_dir = root / "build"
            manifest_path = root / "state" / "deploy_manifest.json"
            (game_dir / "data").mkdir(parents=True)
            build_dir.mkdir(parents=True)

            v1_sys = b'{"title":"Original V1"}'
            (game_dir / "data" / "System.json").write_bytes(v1_sys)

            local_sys = build_dir / "System.json"
            local_new = build_dir / "extra.rpy"
            local_sys.write_bytes(b'{"title":"Modified V2"}')
            local_new.write_bytes(b"# brand new file\n")

            mappings = [
                (local_sys, "data/System.json"),
                (local_new, "game/tl/indonesian/extra.rpy"),
            ]

            real_replace = os.replace
            replace_calls = 0

            def failing_replace(src, dst):
                nonlocal replace_calls
                replace_calls += 1
                # Call 1: backup System.json -> System.json.bak
                # Call 2: replace System.json with V2
                # Call 3: replace target #2 (extra.rpy) -> simulate disk/permission error
                if replace_calls == 3:
                    raise OSError("Simulated write error on file #2")
                return real_replace(src, dst)

            with mock.patch("core.deployer.os.replace", side_effect=failing_replace):
                with self.assertRaises(OSError):
                    deploy_files(game_dir, mappings, manifest_path)

            # File #1 must be restored to original V1 and its .bak removed
            self.assertEqual((game_dir / "data" / "System.json").read_bytes(), v1_sys)
            self.assertFalse((game_dir / "data" / "System.json.bak").exists())
            # Newly created target #2 and newly created dirs must be cleaned up
            self.assertFalse((game_dir / "game" / "tl" / "indonesian" / "extra.rpy").exists())
            self.assertFalse((game_dir / "game").exists())
            self.assertFalse(manifest_path.exists())

    def test_validation_guards_path_traversal_and_missing_source(self):
        from core.deployer import deploy_files

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "Game"
            build_dir = root / "build"
            manifest_path = root / "state" / "deploy_manifest.json"
            game_dir.mkdir()
            build_dir.mkdir()
            src = build_dir / "a.txt"
            src.write_text("ok", encoding="utf-8")

            with self.assertRaises(ValueError):
                deploy_files(game_dir, [(src, "../escape.txt")], manifest_path)

            with self.assertRaises(FileNotFoundError):
                deploy_files(game_dir, [(build_dir / "missing.txt", "data/missing.txt")], manifest_path)

    def test_verify_detects_tamper_and_uninstall_restores_cleanly(self):
        from core.deployer import deploy_files, uninstall_deploy, verify_deploy

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "Game"
            build_dir = root / "build"
            manifest_path = root / "state" / "deploy_manifest.json"
            (game_dir / "data").mkdir(parents=True)
            build_dir.mkdir(parents=True)

            orig_sys = b'{"title":"Untouched"}'
            (game_dir / "data" / "System.json").write_bytes(orig_sys)

            local_sys = build_dir / "System.json"
            local_new = build_dir / "id.tsv"
            local_sys.write_bytes(b'{"title":"Terjemahan"}')
            local_new.write_bytes(b"key\tcontext\tsource\ttarget\n")

            mappings = [
                (local_sys, "data/System.json"),
                (local_new, "Localization/id.tsv"),
            ]
            deploy_files(game_dir, mappings, manifest_path)

            ok, details = verify_deploy(game_dir, mappings, manifest_path)
            self.assertTrue(ok, msg="\n".join(details))

            # Tamper deployed file
            (game_dir / "data" / "System.json").write_bytes(b'{"title":"TAMPERED"}')
            ok_tamper, issues = verify_deploy(game_dir, mappings, manifest_path)
            self.assertFalse(ok_tamper)
            self.assertTrue(any("System.json" in item for item in issues))

            # Uninstall must still restore from intact .bak, delete new file & empty dir, and remove manifest
            actions = uninstall_deploy(game_dir, manifest_path)
            self.assertTrue(actions)
            self.assertEqual((game_dir / "data" / "System.json").read_bytes(), orig_sys)
            self.assertFalse((game_dir / "data" / "System.json.bak").exists())
            self.assertFalse((game_dir / "Localization" / "id.tsv").exists())
            self.assertFalse((game_dir / "Localization").exists())
            self.assertTrue((game_dir / "data").is_dir())
            self.assertFalse(manifest_path.exists())

    def test_cli_deploy_verify_uninstall_end_to_end_rpgmaker_and_renpy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1) RPG Maker MZ fixture (overwrites existing JSONs)
            mz_game = root / "MzGame"
            mz_proj = root / "proj_mz"
            (mz_game / "data").mkdir(parents=True)
            (mz_proj / "data").mkdir(parents=True)

            orig_sys = {"gameTitle": "Alchemist Trial", "terms": {"commands": ["Fight", "Escape"]}}
            orig_map = {
                "displayName": "Town",
                "events": [
                    None,
                    {
                        "id": 1,
                        "name": "NPC",
                        "pages": [
                            {
                                "list": [
                                    {"code": 401, "indent": 0, "parameters": ["Welcome!"]},
                                    {"code": 0, "indent": 0, "parameters": []},
                                ]
                            }
                        ],
                    },
                ],
            }
            (mz_game / "data" / "System.json").write_text(json.dumps(orig_sys), encoding="utf-8")
            (mz_game / "data" / "Map001.json").write_text(json.dumps(orig_map), encoding="utf-8")
            (mz_proj / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "mz-demo",
                        "title": "Alchemist Trial",
                        "engine": "rpgmaker-mv-mz",
                        "game_dir": str(mz_game),
                        "target_locale": "id",
                        "tag_profile": "rpgmaker",
                        "source_schema": "canonical_tsv",
                        "files": {
                            "master_tsv": "data/master_en.tsv",
                            "translation": "data/id.tsv",
                            "glossary": "data/glossary.json",
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            def _run(*cli_args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [sys.executable, "-B", str(WORKSPACE_ROOT / "loc.py"), *cli_args],
                    cwd=str(WORKSPACE_ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )

            self.assertEqual(_run("extract", str(mz_proj)).returncode, 0)
            master_lines = (mz_proj / "data" / "master_en.tsv").read_text(encoding="utf-8").splitlines()
            translated_lines = [master_lines[0]]
            for line in master_lines[1:]:
                if "Fight" in line:
                    translated_lines.append(line[:-1] + "\tSerang" if line.endswith("\t") else line + "Serang")
                elif "Welcome!" in line:
                    translated_lines.append(line + "Selamat datang!")
                else:
                    translated_lines.append(line)
            (mz_proj / "data" / "id.tsv").write_text("\n".join(translated_lines) + "\n", encoding="utf-8")

            r_dep = _run("deploy", str(mz_proj), "--partial")
            self.assertEqual(r_dep.returncode, 0, msg=r_dep.stderr + r_dep.stdout)
            self.assertTrue((mz_game / "data" / "System.json.bak").is_file())
            self.assertTrue((mz_proj / "state" / "deploy_manifest.json").is_file())
            deployed_sys = json.loads((mz_game / "data" / "System.json").read_text(encoding="utf-8"))
            self.assertEqual(deployed_sys["terms"]["commands"][0], "Serang")

            r_ver = _run("verify", str(mz_proj))
            self.assertEqual(r_ver.returncode, 0, msg=r_ver.stderr + r_ver.stdout)

            # Tamper and verify failure
            (mz_game / "data" / "System.json").write_text("{}", encoding="utf-8")
            r_bad = _run("verify", str(mz_proj))
            self.assertNotEqual(r_bad.returncode, 0)

            r_uni = _run("uninstall", str(mz_proj))
            self.assertEqual(r_uni.returncode, 0, msg=r_uni.stderr + r_uni.stdout)
            restored_sys = json.loads((mz_game / "data" / "System.json").read_text(encoding="utf-8"))
            self.assertEqual(restored_sys, orig_sys)
            self.assertFalse((mz_game / "data" / "System.json.bak").exists())
            self.assertFalse((mz_proj / "state" / "deploy_manifest.json").exists())

            # 2) Ren'Py fixture (adds brand-new game/tl/indonesian/*.rpy files)
            rp_game = root / "RenpyGame"
            rp_proj = root / "proj_renpy"
            (rp_game / "renpy").mkdir(parents=True)
            (rp_game / "game").mkdir(parents=True)
            (rp_proj / "data").mkdir(parents=True)
            (rp_game / "game" / "script.rpy").write_text(
                'label start:\n    "Hello world."\n',
                encoding="utf-8",
            )
            (rp_proj / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "rp-demo",
                        "title": "Renpy Demo",
                        "engine": "renpy",
                        "game_dir": str(rp_game),
                        "target_locale": "id",
                        "tag_profile": "renpy",
                        "source_schema": "canonical_tsv",
                        "files": {
                            "master_tsv": "data/master_en.tsv",
                            "translation": "data/id.tsv",
                            "glossary": "data/glossary.json",
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            self.assertEqual(_run("extract", str(rp_proj)).returncode, 0)
            rp_master = (rp_proj / "data" / "master_en.tsv").read_text(encoding="utf-8").splitlines()
            rp_id = [rp_master[0], rp_master[1] + "Halo dunia."]
            (rp_proj / "data" / "id.tsv").write_text("\n".join(rp_id) + "\n", encoding="utf-8")

            self.assertEqual(_run("deploy", str(rp_proj)).returncode, 0)
            self.assertTrue((rp_game / "game" / "tl" / "indonesian" / "script.rpy").is_file())
            self.assertTrue((rp_game / "game" / "tl" / "indonesian" / "screens_lang_id.rpy").is_file())
            self.assertEqual(_run("verify", str(rp_proj)).returncode, 0)

            self.assertEqual(_run("uninstall", str(rp_proj)).returncode, 0)
            self.assertFalse((rp_game / "game" / "tl").exists())
            self.assertTrue((rp_game / "game" / "script.rpy").is_file())


if __name__ == "__main__":
    unittest.main()
