import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

_ENV_UNITY_DIR = os.environ.get("LOC_TEST_POTION_CRAFT_DIR", "").strip()
_LIVE_UNITY_RELEASE_DIR = Path(_ENV_UNITY_DIR) if _ENV_UNITY_DIR else None


def _write_minimal_pe(path: Path, machine: int) -> None:
    """Write a minimal valid PE header with the given COFF machine type."""
    pe_offset = 0x80
    buf = bytearray(pe_offset + 6)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, pe_offset)
    buf[pe_offset : pe_offset + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, pe_offset + 4, machine)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(buf))


def _touch(path: Path, content: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


class TestCoreDetector(unittest.TestCase):
    def test_detect_renpy(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "MyRenPyVN"
            _write_minimal_pe(root / "MyRenPyVN.exe", 0x8664)
            (root / "renpy").mkdir(parents=True)
            _touch(root / "game" / "script.rpy", 'label start:\n    "Hello"\n')
            _touch(root / "game" / "script.rpyc")
            _touch(root / "game" / "archive.rpa")
            _touch(root / "game" / "fonts" / "SourceHanSans.ttf")

            info = detect_engine(str(root))
            self.assertEqual(info["engine"], "renpy")
            self.assertEqual(info["architecture"], "x86_64")
            self.assertEqual(info["tag_profile"], "renpy")
            self.assertEqual(info["title"], "MyRenPyVN")
            self.assertEqual(Path(info["game_dir"]), root.resolve())
            self.assertIn("game/script.rpy", info["script_candidates"])
            self.assertIn("game/script.rpyc", info["script_candidates"])
            self.assertIn("game/archive.rpa", info["script_candidates"])
            self.assertIn("game/fonts/SourceHanSans.ttf", info["font_candidates"])
            self.assertTrue(info["warnings"])

    def test_detect_rpgmaker_mv_mz(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "rpg_release"
            _write_minimal_pe(root / "Game.exe", 0x014C)
            _touch(root / "package.nw")
            _touch(
                root / "www" / "data" / "System.json",
                json.dumps({"gameTitle": "Chronicle of Alchemists"}),
            )
            _touch(root / "www" / "data" / "Map001.json", "{}")
            _touch(root / "www" / "fonts" / "mplus-1m-regular.woff2")

            info = detect_engine(str(root))
            self.assertEqual(info["engine"], "rpgmaker-mv-mz")
            self.assertEqual(info["architecture"], "x86")
            self.assertEqual(info["tag_profile"], "rpgmaker")
            self.assertEqual(info["title"], "Chronicle of Alchemists")
            self.assertIn("www/data/System.json", info["script_candidates"])
            self.assertIn("www/data/Map001.json", info["script_candidates"])
            self.assertIn("www/fonts/mplus-1m-regular.woff2", info["font_candidates"])

    def test_detect_rpgmaker_classic(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ClassicRPG"
            _write_minimal_pe(root / "Game.exe", 0x014C)
            _touch(root / "Game.rgss3a")

            info = detect_engine(str(root))
            self.assertEqual(info["engine"], "rpgmaker-classic")
            self.assertEqual(info["architecture"], "x86")
            self.assertEqual(info["tag_profile"], "rpgmaker")
            self.assertIn("Game.rgss3a", info["script_candidates"])

    def test_detect_unity_il2cpp_wins_over_managed(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Il2CppGame"
            _write_minimal_pe(root / "Il2CppGame.exe", 0x8664)
            _touch(root / "UnityPlayer.dll")
            _touch(root / "GameAssembly.dll")
            _touch(root / "Il2CppGame_Data" / "il2cpp_data" / "Metadata" / "global-metadata.dat")
            _touch(root / "Il2CppGame_Data" / "Managed" / "Assembly-CSharp.dll")
            _touch(root / "Il2CppGame_Data" / "StreamingAssets" / "aa" / "catalog.json")
            _touch(root / "Il2CppGame_Data" / "StreamingAssets" / "aa" / "loc.bundle")
            _touch(root / "Il2CppGame_Data" / "resources_font.assets")

            info = detect_engine(str(root))
            self.assertEqual(info["engine"], "unity-il2cpp")
            self.assertEqual(info["architecture"], "x86_64")
            self.assertEqual(info["tag_profile"], "unity_tmp")
            self.assertIn(
                "Il2CppGame_Data/il2cpp_data/Metadata/global-metadata.dat",
                info["script_candidates"],
            )
            self.assertIn(
                "Il2CppGame_Data/StreamingAssets/aa/catalog.json",
                info["script_candidates"],
            )
            self.assertIn("Il2CppGame_Data/resources_font.assets", info["font_candidates"])
            self.assertTrue(any("il2cpp" in w.lower() for w in info["warnings"]))

    def test_detect_unity_mono(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "MonoSample"
            _write_minimal_pe(root / "MonoSample.exe", 0x8664)
            _touch(root / "UnityPlayer.dll")
            _touch(root / "MonoSample_Data" / "Managed" / "Assembly-CSharp.dll")
            _touch(root / "MonoSample_Data" / "app.info", "Studio Name\nSample Mono Title")

            info = detect_engine(str(root))
            self.assertEqual(info["engine"], "unity-mono")
            self.assertEqual(info["title"], "Sample Mono Title")
            self.assertEqual(info["tag_profile"], "unity_tmp")

    def test_detect_kirikiri_kag_and_artemis(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            kiri = Path(tmp) / "KiriGame"
            _write_minimal_pe(kiri / "KiriGame.exe", 0x014C)
            _touch(kiri / "data.xp3")
            _touch(kiri / "patch.xp3")

            kiri_info = detect_engine(str(kiri))
            self.assertEqual(kiri_info["engine"], "kirikiri-kag")
            self.assertEqual(kiri_info["tag_profile"], "kirikiri")
            self.assertIn("data.xp3", kiri_info["script_candidates"])
            self.assertTrue(any("xp3" in w.lower() or "shift-jis" in w.lower() for w in kiri_info["warnings"]))

            art = Path(tmp) / "ArtemisGame"
            _write_minimal_pe(art / "ArtemisGame.exe", 0x014C)
            _touch(art / "root.pfs")
            art_info = detect_engine(str(art))
            self.assertEqual(art_info["engine"], "artemis")
            self.assertIn("root.pfs", art_info["script_candidates"])

    def test_detect_electron_nwjs(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ElectronVN"
            _write_minimal_pe(root / "ElectronVN.exe", 0x8664)
            _touch(root / "resources" / "app.asar")
            _touch(
                root / "resources" / "app" / "package.json",
                json.dumps({"name": "electron-vn", "productName": "Electron Visual Novel"}),
            )

            info = detect_engine(str(root))
            self.assertEqual(info["engine"], "electron-nwjs")
            self.assertEqual(info["title"], "Electron Visual Novel")
            self.assertEqual(info["tag_profile"], "generic")
            self.assertIn("resources/app.asar", info["script_candidates"])
            self.assertTrue(any("asar" in w.lower() for w in info["warnings"]))

    def test_detect_tyranobuilder(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "TyranoVN"
            _write_minimal_pe(root / "TyranoVN.exe", 0x8664)
            _touch(root / "tyrano" / "lang.js")
            _touch(root / "data" / "scenario" / "scene1.ks")
            _touch(root / "data" / "others" / "font.otf")

            info = detect_engine(str(root))
            self.assertEqual(info["engine"], "tyranobuilder")
            self.assertIn("data/scenario/scene1.ks", info["script_candidates"])
            self.assertIn("data/others/font.otf", info["font_candidates"])

    def test_detect_godot(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "GodotSample"
            _write_minimal_pe(root / "GodotSample.exe", 0x8664)
            _touch(root / "GodotSample.pck")
            _touch(root / "project.godot", '[application]\nconfig/name="Godot Quest"\n')

            info = detect_engine(str(root))
            self.assertEqual(info["engine"], "godot")
            self.assertEqual(info["title"], "Godot Quest")
            self.assertEqual(info["tag_profile"], "generic")
            self.assertIn("GodotSample.pck", info["script_candidates"])

    def test_detect_unknown_and_nested_wrapper_depth3(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            empty_dir = Path(tmp) / "EmptyFolder"
            empty_dir.mkdir()
            unknown_info = detect_engine(str(empty_dir))
            self.assertEqual(unknown_info["engine"], "unknown")
            self.assertEqual(unknown_info["architecture"], "unknown")
            self.assertEqual(unknown_info["tag_profile"], "generic")

            wrapper = Path(tmp) / "ReleaseArchive"
            nested = wrapper / "Lvl1" / "Lvl2" / "GameRoot"
            _write_minimal_pe(nested / "NestedGame.exe", 0x8664)
            _touch(nested / "GameAssembly.dll")
            _touch(nested / "NestedGame_Data" / "il2cpp_data" / "Metadata" / "global-metadata.dat")

            nested_info = detect_engine(str(wrapper))
            self.assertEqual(nested_info["engine"], "unity-il2cpp")
            self.assertEqual(Path(nested_info["game_dir"]), nested.resolve())

    @unittest.skipUnless(
        _LIVE_UNITY_RELEASE_DIR is not None and _LIVE_UNITY_RELEASE_DIR.exists(),
        "Set LOC_TEST_POTION_CRAFT_DIR to run optional live Unity Mono release test",
    )
    def test_detect_optional_live_unity_release_readonly(self):
        from core.detector import detect_engine

        assert _LIVE_UNITY_RELEASE_DIR is not None
        info = detect_engine(str(_LIVE_UNITY_RELEASE_DIR))
        self.assertEqual(info["engine"], "unity-mono")
        self.assertEqual(info["tag_profile"], "unity_tmp")
        self.assertTrue(Path(info["game_dir"]).is_dir())

    def test_scaffold_game_and_overwrite_guard(self):
        from core.detector import scaffold_game

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "SampleGame"
            _write_minimal_pe(game_dir / "SampleGame.exe", 0x8664)
            (game_dir / "renpy").mkdir(parents=True)
            _touch(game_dir / "game" / "script.rpy")
            _touch(game_dir / "game" / "NotoSans.ttf")

            games_root = tmp_path / "games"
            project_dir = scaffold_game(str(game_dir), "sample-vn", games_root=str(games_root))

            self.assertEqual(project_dir, (games_root / "sample-vn").resolve())
            for rel_dir in ("data/shards", "state", "patch", "build", "tests"):
                self.assertTrue((project_dir / rel_dir).is_dir(), msg=f"Missing {rel_dir}")

            game_json_raw = (project_dir / "game.json").read_text(encoding="utf-8")
            game_json = json.loads(game_json_raw)
            self.assertEqual(game_json["slug"], "sample-vn")
            self.assertEqual(game_json["engine"], "renpy")
            self.assertEqual(game_json["tag_profile"], "renpy")
            self.assertEqual(game_json.get("game_dir", ""), "")
            self.assertNotIn(str(game_dir), game_json_raw)
            self.assertNotIn(str(game_dir.resolve()), game_json_raw)

            local_json_path = project_dir / "game.local.json"
            self.assertTrue(local_json_path.is_file(), msg="Expected portable game.local.json override")
            local_json = json.loads(local_json_path.read_text(encoding="utf-8"))
            self.assertEqual(Path(local_json["game_dir"]), game_dir.resolve())

            research_md = (project_dir / "research.md").read_text(encoding="utf-8")
            self.assertNotIn(str(game_dir), research_md)
            self.assertNotIn(str(game_dir.resolve()), research_md)
            self.assertIn("renpy", research_md)
            self.assertIn("x86_64", research_md)
            self.assertIn("game/script.rpy", research_md)
            self.assertIn("game/NotoSans.ttf", research_md)

            glossary_path = project_dir / game_json["files"]["glossary"]
            self.assertTrue(glossary_path.is_file(), msg=f"Missing {glossary_path}")
            glossary = json.loads(glossary_path.read_text(encoding="utf-8"))
            self.assertIn("characters", glossary)
            self.assertIn("world_terms", glossary)

            with self.assertRaises(FileExistsError):
                scaffold_game(str(game_dir), "sample-vn", games_root=str(games_root))

            with self.assertRaises(ValueError):
                scaffold_game(str(game_dir), "../bad-slug", games_root=str(games_root))

            project_dir_2 = scaffold_game(
                str(game_dir),
                "sample-vn",
                games_root=str(games_root),
                overwrite=True,
                include_game_dir_in_config=True,
            )
            self.assertEqual(project_dir_2, project_dir)
            game_json_2 = json.loads((project_dir_2 / "game.json").read_text(encoding="utf-8"))
            self.assertEqual(Path(game_json_2["game_dir"]), game_dir.resolve())

    def test_loc_scan_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "TyranoDemo"
            _write_minimal_pe(game_dir / "TyranoDemo.exe", 0x8664)
            _touch(game_dir / "tyrano" / "lang.js")
            _touch(game_dir / "data" / "scenario" / "title.ks")
            games_root = tmp_path / "games"

            res = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "scan",
                    str(game_dir),
                    "--slug",
                    "tyrano-demo",
                    "--games-root",
                    str(games_root),
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr + res.stdout)
            self.assertIn("tyranobuilder", res.stdout.lower())
            self.assertIn("tyrano-demo", res.stdout)
            self.assertTrue((games_root / "tyrano-demo" / "game.json").is_file())
            self.assertTrue((games_root / "tyrano-demo" / "research.md").is_file())
            self.assertTrue((games_root / "tyrano-demo" / "data" / "glossary.json").is_file())

            res_dup = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "scan",
                    str(game_dir),
                    "--slug",
                    "tyrano-demo",
                    "--games-root",
                    str(games_root),
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res_dup.returncode, 0)

            res_es = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "scan",
                    str(game_dir),
                    "--slug",
                    "tyrano-es",
                    "--games-root",
                    str(games_root),
                    "--locale",
                    "es",
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_es.returncode, 0, msg=res_es.stderr + res_es.stdout)
            es_cfg = json.loads((games_root / "tyrano-es" / "game.json").read_text(encoding="utf-8"))
            self.assertEqual(es_cfg["target_locale"], "es")
            self.assertEqual(es_cfg["files"]["translation"], "data/es.tsv")
            self.assertEqual(es_cfg["files"]["template"], "data/es_template.tsv")


if __name__ == "__main__":
    unittest.main()
