import hashlib
import json
import pickle
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


def _build_rpa3_archive(out_path: Path, files: dict[str, bytes], key: int = 0xDEADBEEF) -> None:
    """Create a valid RPA-3.0 archive in memory/disk for testing."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    header_placeholder = b"RPA-3.0 " + b"0" * 16 + b" " + b"0" * 8 + b"\n"
    payload = bytearray(header_placeholder)
    index: dict[str, list[tuple[int, int, bytes]]] = {}

    for rel_name, content in files.items():
        offset = len(payload)
        payload.extend(content)
        index[rel_name] = [(offset ^ key, len(content) ^ key, b"")]

    index_offset = len(payload)
    compressed_index = zlib.compress(pickle.dumps(index, protocol=4))
    payload.extend(compressed_index)

    real_header = f"RPA-3.0 {index_offset:016x} {key:08x}\n".encode("ascii")
    assert len(real_header) == len(header_placeholder)
    payload[: len(real_header)] = real_header
    out_path.write_bytes(bytes(payload))


def _build_rpa2_archive(out_path: Path, files: dict[str, bytes]) -> None:
    """Create a valid RPA-2.0 archive for testing."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    header_placeholder = b"RPA-2.0 " + b"0" * 16 + b"\n"
    payload = bytearray(header_placeholder)
    index: dict[str, list[tuple[int, int]]] = {}

    for rel_name, content in files.items():
        offset = len(payload)
        payload.extend(content)
        index[rel_name] = [(offset, len(content))]

    index_offset = len(payload)
    payload.extend(zlib.compress(pickle.dumps(index, protocol=4)))
    real_header = f"RPA-2.0 {index_offset:016x}\n".encode("ascii")
    assert len(real_header) == len(header_placeholder)
    payload[: len(real_header)] = real_header
    out_path.write_bytes(bytes(payload))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


class TestEngineRegistry(unittest.TestCase):
    def test_registry_resolves_all_supported_and_scaffold_engines(self):
        from engines.registry import get_adapter, list_supported_engines

        expected_engines = (
            "unity-mono",
            "renpy",
            "rpgmaker-mv-mz",
            "rpgmaker-classic",
            "lucasystem",
            "unity-il2cpp",
            "kirikiri-kag",
            "artemis",
            "tyranobuilder",
            "electron-nwjs",
            "godot",
        )
        supported = list_supported_engines()
        for engine_name in expected_engines:
            self.assertIn(engine_name, supported)
            adapter = get_adapter(engine_name)
            self.assertTrue(hasattr(adapter, "probe"))
            self.assertTrue(hasattr(adapter, "extract"))
            self.assertTrue(hasattr(adapter, "build"))

        with self.assertRaises(ValueError):
            get_adapter("nonexistent-engine-xyz")


class TestRenpyAdapter(unittest.TestCase):
    def _create_renpy_fixture(self, root: Path) -> tuple[Path, Path]:
        game_dir = root / "SampleRenpyGame"
        project_dir = root / "projects" / "sample-renpy"
        (game_dir / "renpy").mkdir(parents=True)
        (game_dir / "game").mkdir(parents=True)
        (project_dir / "data" / "shards").mkdir(parents=True)
        (project_dir / "state").mkdir(parents=True)
        (project_dir / "build").mkdir(parents=True)

        (project_dir / "game.json").write_text(
            json.dumps(
                {
                    "slug": "sample-renpy",
                    "title": "Sample RenPy",
                    "engine": "renpy",
                    "game_dir": str(game_dir),
                    "target_locale": "id",
                    "tag_profile": "renpy",
                    "source_schema": "canonical_tsv",
                    "files": {
                        "master": "data/localization_master.json",
                        "template": "data/id_template.tsv",
                        "translation": "data/id.tsv",
                        "glossary": "data/glossary.json",
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # Loose .rpy files
        (game_dir / "game" / "gui.rpy").write_text(
            'screen main_menu():\n    textbutton _("Start Game")\n    textbutton _("Preferences")\n',
            encoding="utf-8",
        )
        (game_dir / "game" / "prologue.rpy").write_text(
            'define e = Character("Eileen")\n\n'
            "label start:\n"
            '    e "Welcome, [player_name]!"\n'
            '    e happy "Hello there" (cb_name="e")\n'
            '    e "Goodbye" with ImageDissolve("mask.png", 1.0)\n'
            '    "You step into the {b}quiet{/b} laboratory."\n'
            "    menu:\n"
            '        "Examine the cauldron":\n'
            '            e "It smells like herbs."\n'
            '        "Leave immediately":\n'
            "            return\n",
            encoding="utf-8",
        )

        # Synthetic RPA-3.0 archive containing an extra script
        _build_rpa3_archive(
            game_dir / "game" / "chapter1.rpa",
            {
                "chapter1.rpy": (
                    'label chapter1:\n'
                    '    e "The archive script loads cleanly."\n'
                ).encode("utf-8"),
            },
        )
        # Also a loose RPA-2.0 archive
        _build_rpa2_archive(
            game_dir / "game" / "bonus.rpa",
            {
                "bonus.rpy": (
                    'label bonus:\n'
                    '    "Bonus scene unlocked."\n'
                ).encode("utf-8"),
            },
        )
        return game_dir, project_dir

    def test_rpa_reader_blocks_path_traversal(self):
        from engines.renpy.adapter import read_rpa_index, iter_rpa_files

        with tempfile.TemporaryDirectory() as tmp:
            rpa_path = Path(tmp) / "evil.rpa"
            _build_rpa3_archive(
                rpa_path,
                {
                    "../outside.rpy": b'"evil"',
                    "/abs/root.rpy": b'"abs"',
                    "safe.rpy": b'"ok"',
                },
            )
            index = read_rpa_index(rpa_path)
            self.assertIn("safe.rpy", index)
            extracted = dict(iter_rpa_files(rpa_path))
            self.assertIn("safe.rpy", extracted)
            self.assertNotIn("../outside.rpy", extracted)
            self.assertNotIn("/abs/root.rpy", extracted)

    def test_rpa_reader_rejects_pickle_code_execution(self):
        import os
        from engines.renpy.adapter import read_rpa_index

        class _EvilPayload:
            def __reduce__(self):
                return (os.system, ("echo SHOULD_NOT_RUN",))

        with tempfile.TemporaryDirectory() as tmp:
            rpa_path = Path(tmp) / "malicious.rpa"
            key = 0x12345678
            header_len = len(f"RPA-3.0 {0:016x} {key:08x}\n")
            compressed = zlib.compress(pickle.dumps({"x.rpy": _EvilPayload()}, protocol=4))
            header = f"RPA-3.0 {header_len:016x} {key:08x}\n".encode("ascii")
            rpa_path.write_bytes(header + compressed)

            with self.assertRaises(pickle.UnpicklingError):
                read_rpa_index(rpa_path)

    def test_probe_extract_and_partial_safe_build(self):
        from core.schema import read_master_tsv, write_master_tsv
        from engines.renpy.adapter import RenpyAdapter

        adapter = RenpyAdapter()
        with tempfile.TemporaryDirectory() as tmp:
            game_dir, project_dir = self._create_renpy_fixture(Path(tmp))

            probe_info = adapter.probe(game_dir)
            self.assertEqual(probe_info["engine"], "renpy")
            self.assertGreaterEqual(probe_info["rpa_count"], 2)
            self.assertGreaterEqual(probe_info["rpy_count"], 2)

            entries = adapter.extract(game_dir, project_dir)
            self.assertGreaterEqual(len(entries), 6)
            master_tsv = project_dir / "data" / "master_en.tsv"
            self.assertTrue(master_tsv.is_file())

            rows = read_master_tsv(master_tsv)
            sources = [r["source"] for r in rows]
            self.assertIn("Welcome, [player_name]!", sources)
            self.assertIn("Hello there", sources)
            self.assertIn("Goodbye", sources)
            self.assertNotIn("e", sources)
            self.assertNotIn("mask.png", sources)
            self.assertIn("The archive script loads cleanly.", sources)
            self.assertIn("Bonus scene unlocked.", sources)
            self.assertIn("Examine the cauldron", sources)
            self.assertIn("Start Game", sources)
            for row in rows:
                self.assertTrue(row["key"].startswith("renpy:"))

            # Translate ~50% of rows, leaving the rest empty
            for idx, row in enumerate(rows):
                if idx % 2 == 0:
                    row["target"] = (
                        row["source"]
                        .replace("Welcome, [player_name]!", "Selamat datang, [player_name]!")
                        .replace("Hello there", "Halo di sana")
                        .replace("Goodbye", "Selamat tinggal")
                        .replace("Start Game", "Mulai Permainan")
                        .replace("Examine the cauldron", "Periksa kuali")
                        .replace("You step into the {b}quiet{/b} laboratory.", "Kau melangkah ke laboratorium yang {b}tenang{/b}.")
                        .replace("The archive script loads cleanly.", "Skrip arsip dimuat dengan bersih.")
                        .replace("Bonus scene unlocked.", "Adegan bonus terbuka.")
                        .replace("It smells like herbs.", "Baunya seperti herbal.")
                        .replace("Leave immediately", "Segera pergi")
                        .replace("Preferences", "Preferensi")
                    )
                    if row["target"] == row["source"]:
                        row["target"] = f"Terjemahan: {row['source']}"
                else:
                    row["target"] = ""

            id_tsv = project_dir / "data" / "id.tsv"
            write_master_tsv(id_tsv, rows, schema="canonical")

            # Full build (partial=False) must reject incomplete TSV
            with self.assertRaises(ValueError):
                adapter.build(game_dir, project_dir, partial=False)

            # Partial build (partial=True) must omit empty entries and emit screens_lang_id.rpy
            mappings = adapter.build(game_dir, project_dir, partial=True)
            self.assertTrue(mappings)
            target_rels = {dst for _, dst in mappings}
            self.assertIn("game/tl/indonesian/screens_lang_id.rpy", target_rels)

            lang_screen = project_dir / "build" / "game" / "tl" / "indonesian" / "screens_lang_id.rpy"
            self.assertTrue(lang_screen.is_file())
            lang_screen_text = lang_screen.read_text(encoding="utf-8")
            self.assertIn('config.default_language = "indonesian"', lang_screen_text)
            self.assertNotIn("_preference_language", lang_screen_text)

            # Collect all generated tl/*.rpy text (excluding screens_lang_id.rpy)
            tl_texts = []
            for local_rel, game_rel in mappings:
                built_file = project_dir / local_rel
                self.assertTrue(built_file.is_file(), f"Missing built file: {built_file}")
                self.assertTrue(game_rel.startswith("game/tl/indonesian/"))
                if built_file.name != "screens_lang_id.rpy":
                    tl_texts.append(built_file.read_text(encoding="utf-8"))
            combined_tl = "\n".join(tl_texts)

            self.assertIn("translate indonesian", combined_tl)
            self.assertNotIn('new ""', combined_tl)
            for row in rows:
                if row["target"].strip():
                    self.assertIn(row["target"], combined_tl)
                else:
                    self.assertNotIn(f'old "{row["source"]}"', combined_tl)

    def test_renpy_respects_custom_target_locale(self):
        from engines.renpy.adapter import RenpyAdapter

        adapter = RenpyAdapter()
        with tempfile.TemporaryDirectory() as tmp:
            game_dir, project_dir = self._create_renpy_fixture(Path(tmp))
            cfg = json.loads((project_dir / "game.json").read_text(encoding="utf-8"))
            cfg["target_locale"] = "es"
            cfg["files"]["translation"] = "data/es.tsv"
            (project_dir / "game.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            (project_dir / "data" / "es.tsv").write_text(
                "key\tcontext\tsource\ttarget\nr1\tgame/script.rpy\tStart Game\tIniciar juego\n",
                encoding="utf-8",
            )

            mappings = adapter.build(game_dir, project_dir, partial=True)
            target_rels = {dst for _, dst in mappings}
            self.assertIn("game/tl/spanish/screens_lang_es.rpy", target_rels)
            tl_text = (project_dir / "build" / "game" / "tl" / "spanish" / "script.rpy").read_text(encoding="utf-8")
            self.assertIn("translate spanish strings:", tl_text)
            self.assertIn('new "Iniciar juego"', tl_text)
            helper_text = (project_dir / "build" / "game" / "tl" / "spanish" / "screens_lang_es.rpy").read_text(
                encoding="utf-8"
            )
            self.assertIn('config.default_language = "spanish"', helper_text)
            self.assertIn('Language("spanish")', helper_text)

    def test_cli_extract_and_build_partial(self):
        from core.schema import read_master_tsv, write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            game_dir, project_dir = self._create_renpy_fixture(Path(tmp))
            res_ext = subprocess.run(
                [sys.executable, "-B", str(WORKSPACE_ROOT / "loc.py"), "extract", str(project_dir), "--split", "--max-words", "100"],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_ext.returncode, 0, msg=res_ext.stderr + res_ext.stdout)
            self.assertTrue((project_dir / "data" / "master_en.tsv").is_file())
            self.assertTrue((project_dir / "state" / "progress.json").is_file())

            rows = read_master_tsv(project_dir / "data" / "master_en.tsv")
            rows[0]["target"] = f"Terjemahan: {rows[0]['source']}"
            write_master_tsv(project_dir / "data" / "id.tsv", rows, schema="canonical")

            res_build = subprocess.run(
                [sys.executable, "-B", str(WORKSPACE_ROOT / "loc.py"), "build", str(project_dir), "--partial"],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_build.returncode, 0, msg=res_build.stderr + res_build.stdout)
            self.assertTrue((project_dir / "build" / "game" / "tl" / "indonesian" / "screens_lang_id.rpy").is_file())


class TestRpgMakerAdapter(unittest.TestCase):
    def _create_rpgmaker_fixture(self, root: Path, variant: str) -> tuple[Path, Path]:
        game_dir = root / f"SampleRPG_{variant}"
        project_dir = root / "projects" / f"sample-rpg-{variant}"
        data_rel = Path("www/data") if variant == "mv" else Path("data")
        data_dir = game_dir / data_rel
        data_dir.mkdir(parents=True)
        (project_dir / "data").mkdir(parents=True)
        (project_dir / "build").mkdir(parents=True)

        (data_dir / "System.json").write_text(
            json.dumps(
                {
                    "gameTitle": "Alchemist Trial",
                    "terms": {
                        "basic": ["Level", "Lv", "HP"],
                        "commands": ["Fight", "Escape", None, "Save"],
                        "params": ["Max HP"],
                        "messages": {"alwaysDash": "Always Dash"},
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        (data_dir / "Actors.json").write_text(
            json.dumps(
                [
                    None,
                    {"id": 1, "name": "Alden", "nickname": "Herbalist", "profile": "Young apprentice."},
                ],
                indent=2,
            ),
            encoding="utf-8",
        )
        (data_dir / "Items.json").write_text(
            json.dumps(
                [
                    None,
                    {"id": 1, "name": "Healing Draught", "description": "Restores 50 HP."},
                ],
                indent=2,
            ),
            encoding="utf-8",
        )
        (data_dir / "Map001.json").write_text(
            json.dumps(
                {
                    "displayName": "Town Square",
                    "events": [
                        None,
                        {
                            "id": 1,
                            "pages": [
                                {
                                    "list": [
                                        {"code": 101, "indent": 0, "parameters": ["Actor1", 0, 0, 2, "Alden"]},
                                        {"code": 401, "indent": 0, "parameters": ["Welcome, \\N[1]!"]},
                                        {"code": 401, "indent": 0, "parameters": ["Need a potion?"]},
                                        {"code": 102, "indent": 0, "parameters": [["Yes, please", "No thanks"], 1, 0, 2, 0]},
                                        {"code": 405, "indent": 0, "parameters": ["Chapter One"]},
                                        {"code": 0, "indent": 0, "parameters": []},
                                    ]
                                }
                            ],
                        },
                    ],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        (data_dir / "CommonEvents.json").write_text(
            json.dumps(
                [
                    None,
                    {
                        "id": 1,
                        "name": "TutorialEvent",
                        "list": [
                            {"code": 401, "indent": 0, "parameters": ["Press Z to inspect."]},
                            {"code": 0, "indent": 0, "parameters": []},
                        ],
                    },
                ],
                indent=2,
            ),
            encoding="utf-8",
        )

        (project_dir / "game.json").write_text(
            json.dumps(
                {
                    "slug": f"sample-rpg-{variant}",
                    "title": "Alchemist Trial",
                    "engine": "rpgmaker-mv-mz",
                    "game_dir": str(game_dir),
                    "target_locale": "id",
                    "tag_profile": "rpgmaker",
                    "source_schema": "canonical_tsv",
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return game_dir, project_dir

    def test_mv_and_mz_probe_extract_and_partial_build(self):
        from core.schema import read_master_tsv, write_master_tsv
        from engines.rpgmaker.adapter import RpgMakerAdapter

        adapter = RpgMakerAdapter()
        for variant, expected_prefix in (("mv", "www/data"), ("mz", "data")):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                game_dir, project_dir = self._create_rpgmaker_fixture(Path(tmp), variant)
                probe_info = adapter.probe(game_dir)
                self.assertEqual(probe_info["variant"], variant)
                self.assertEqual(probe_info["data_rel_prefix"], expected_prefix)

                entries = adapter.extract(game_dir, project_dir)
                self.assertGreaterEqual(len(entries), 10)
                rows = read_master_tsv(project_dir / "data" / "master_en.tsv")
                sources = {r["source"] for r in rows}
                self.assertIn("Alchemist Trial", sources)
                self.assertIn("Healing Draught", sources)
                self.assertIn("Welcome, \\N[1]!\nNeed a potion?", sources)
                self.assertIn("Yes, please", sources)
                self.assertIn("Press Z to inspect.", sources)

                # Translate selected entries (including 2-line 401 dialogue and 102 choice), leave others blank
                for row in rows:
                    if row["source"] == "Welcome, \\N[1]!\nNeed a potion?":
                        row["target"] = "Selamat datang, \\N[1]!\nButuh ramuan?"
                    elif row["source"] == "Yes, please":
                        row["target"] = "Ya, silakan"
                    elif row["source"] == "Healing Draught":
                        row["target"] = "Ramuan Penyembuh"
                    elif row["source"] == "Fight":
                        row["target"] = "Serang"
                    else:
                        row["target"] = ""

                write_master_tsv(project_dir / "data" / "id.tsv", rows, schema="canonical")

                with self.assertRaises(ValueError):
                    adapter.build(game_dir, project_dir, partial=False)

                mappings = adapter.build(game_dir, project_dir, partial=True)
                self.assertTrue(mappings)
                mapped_targets = {dst for _, dst in mappings}
                self.assertIn(f"{expected_prefix}/System.json", mapped_targets)
                self.assertIn(f"{expected_prefix}/Map001.json", mapped_targets)

                built_map = json.loads((project_dir / "build" / expected_prefix / "Map001.json").read_text(encoding="utf-8"))
                cmd_list = built_map["events"][1]["pages"][0]["list"]
                self.assertEqual(cmd_list[1]["parameters"][0], "Selamat datang, \\N[1]!")
                self.assertEqual(cmd_list[2]["parameters"][0], "Butuh ramuan?")
                self.assertEqual(cmd_list[3]["parameters"][0], ["Ya, silakan", "No thanks"])
                self.assertEqual(cmd_list[4]["parameters"][0], "Chapter One")

                built_sys = json.loads((project_dir / "build" / expected_prefix / "System.json").read_text(encoding="utf-8"))
                self.assertEqual(built_sys["terms"]["commands"][0], "Serang")
                self.assertEqual(built_sys["terms"]["commands"][1], "Escape")
                self.assertEqual(built_sys["gameTitle"], "Alchemist Trial")

                # Verify original source JSON was never mutated
                orig_map = json.loads((game_dir / expected_prefix / "Map001.json").read_text(encoding="utf-8"))
                self.assertEqual(orig_map["events"][1]["pages"][0]["list"][1]["parameters"][0], "Welcome, \\N[1]!")


class TestScaffoldAdaptersAndUnityMono(unittest.TestCase):
    def test_scaffold_adapters_probe_and_not_implemented(self):
        from engines.registry import get_adapter

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # unity-il2cpp
            il2cpp_dir = tmp_path / "il2cpp_game"
            (il2cpp_dir / "Game_Data" / "il2cpp_data" / "Metadata").mkdir(parents=True)
            (il2cpp_dir / "GameAssembly.dll").write_bytes(b"MZ")
            (il2cpp_dir / "Game_Data" / "il2cpp_data" / "Metadata" / "global-metadata.dat").write_bytes(b"META")
            a_il2cpp = get_adapter("unity-il2cpp")
            p_il2cpp = a_il2cpp.probe(il2cpp_dir)
            self.assertEqual(p_il2cpp["engine"], "unity-il2cpp")
            self.assertTrue(p_il2cpp["has_game_assembly"])
            self.assertTrue(p_il2cpp["has_global_metadata"])
            with self.assertRaises(NotImplementedError):
                a_il2cpp.extract(il2cpp_dir, tmp_path / "proj_il2cpp")
            with self.assertRaises(NotImplementedError):
                a_il2cpp.build(il2cpp_dir, tmp_path / "proj_il2cpp")

            # kirikiri-kag / artemis / tyranobuilder
            kr_dir = tmp_path / "kr_game"
            kr_dir.mkdir()
            (kr_dir / "data.xp3").write_bytes(b"XP3")
            a_kr = get_adapter("kirikiri-kag")
            p_kr = a_kr.probe(kr_dir)
            self.assertIn("data.xp3", " ".join(p_kr["archives"]))
            with self.assertRaises(NotImplementedError):
                a_kr.extract(kr_dir, tmp_path / "proj_kr")

            # electron-nwjs
            el_dir = tmp_path / "el_game"
            (el_dir / "resources").mkdir(parents=True)
            (el_dir / "resources" / "app.asar").write_bytes(b"ASAR")
            a_el = get_adapter("electron-nwjs")
            p_el = a_el.probe(el_dir)
            self.assertTrue(p_el["has_asar"])
            with self.assertRaises(NotImplementedError):
                a_el.build(el_dir, tmp_path / "proj_el")

            # godot
            gd_dir = tmp_path / "gd_game"
            gd_dir.mkdir()
            (gd_dir / "MyGame.pck").write_bytes(b"GDPC")
            (gd_dir / "project.godot").write_text('[application]\nconfig/name="MyGodot"\n', encoding="utf-8")
            a_gd = get_adapter("godot")
            p_gd = a_gd.probe(gd_dir)
            self.assertEqual(p_gd["engine"], "godot")
            self.assertTrue(p_gd["has_pck"])
            with self.assertRaises(NotImplementedError):
                a_gd.extract(gd_dir, tmp_path / "proj_gd")

            # rpgmaker-classic
            rm_dir = tmp_path / "rm_classic"
            (rm_dir / "Data").mkdir(parents=True)
            (rm_dir / "Game.rgss3a").write_bytes(b"RGSSAD\x00\x03")
            a_rm = get_adapter("rpgmaker-classic")
            p_rm = a_rm.probe(rm_dir)
            self.assertEqual(p_rm["engine"], "rpgmaker-classic")
            self.assertTrue(p_rm["archives"])
            with self.assertRaises(NotImplementedError):
                a_rm.build(rm_dir, tmp_path / "proj_rm")

    def test_unity_mono_config_driven_build_preserves_dll_hash(self):
        from engines.unity_mono.adapter import UnityMonoAdapter

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "SampleUnityGame"
            (game_dir / "SampleUnity_Data" / "Managed").mkdir(parents=True)
            (game_dir / "SampleUnity_Data" / "StreamingAssets" / "Localization").mkdir(parents=True)

            proj_dir = tmp_path / "projects" / "sample-unity"
            (proj_dir / "data").mkdir(parents=True)
            (proj_dir / "build").mkdir(parents=True)

            dll_path = proj_dir / "build" / "CustomScripts.dll"
            dll_path.write_bytes(b"FAKE-MANAGED-IL-ASSEMBLY-BINARY")
            before_hash = _sha256(dll_path)

            tsv_path = proj_dir / "data" / "id.tsv"
            tsv_path.write_text(
                "key\tcontext\tsource\ttarget\nui_ok\tUI\tOK\tOke\n",
                encoding="utf-8",
            )

            (proj_dir / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "sample-unity",
                        "title": "Sample Unity",
                        "engine": "unity-mono",
                        "tag_profile": "unity_tmp",
                        "target_locale": "id",
                        "files": {"translation": "data/id.tsv"},
                        "unity_mono": {
                            "data_dir_name": "SampleUnity_Data",
                            "managed_patches": [
                                {
                                    "source": "build/CustomScripts.dll",
                                    "target": "Managed/CustomScripts.dll",
                                }
                            ],
                            "stage_tsv_as": "build/id.tsv",
                            "localization_target": "StreamingAssets/Localization/id.tsv",
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            adapter = UnityMonoAdapter()
            probe_info = adapter.probe(game_dir)
            self.assertEqual(probe_info["engine"], "unity-mono")

            mappings = adapter.build(game_dir, proj_dir, partial=False)
            after_hash = _sha256(dll_path)
            self.assertEqual(before_hash, after_hash)
            self.assertEqual(
                mappings,
                [
                    ("build/CustomScripts.dll", "SampleUnity_Data/Managed/CustomScripts.dll"),
                    ("build/id.tsv", "SampleUnity_Data/StreamingAssets/Localization/id.tsv"),
                ],
            )
            self.assertTrue((proj_dir / "build" / "id.tsv").is_file())

    def test_unity_mono_extract_loose_streaming_assets_json_and_tsv(self):
        from core.schema import read_master_tsv
        from engines.unity_mono.adapter import UnityMonoAdapter

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "LooseUnity"
            loc_dir = game_dir / "LooseUnity_Data" / "StreamingAssets" / "Localization"
            loc_dir.mkdir(parents=True)
            (loc_dir / "ui.json").write_text(
                json.dumps({"btn_start": "Start Game", "btn_quit": "Quit"}),
                encoding="utf-8",
            )
            proj_dir = tmp_path / "proj"
            (proj_dir / "data").mkdir(parents=True)

            adapter = UnityMonoAdapter()
            entries = adapter.extract(game_dir, proj_dir)
            self.assertEqual(len(entries), 2)
            rows = read_master_tsv(proj_dir / "data" / "master_en.tsv")
            self.assertEqual([r["source"] for r in rows], ["Start Game", "Quit"])

            # Empty StreamingAssets without existing project TSV must raise NotImplementedError
            empty_game = tmp_path / "BinaryUnity"
            (empty_game / "BinaryUnity_Data" / "Managed").mkdir(parents=True)
            empty_proj = tmp_path / "empty_proj"
            (empty_proj / "data").mkdir(parents=True)
            with self.assertRaises(NotImplementedError):
                adapter.extract(empty_game, empty_proj)


class TestPluginsAndExtendedAdapters(unittest.TestCase):
    def test_registry_supports_custom_registration_and_entrypoints(self):
        from engines.base import EngineAdapter
        from engines.registry import (
            ADAPTER_REGISTRY,
            get_adapter,
            load_entrypoint_adapters,
            register_adapter,
        )

        class _DummyAdapter(EngineAdapter):
            name = "dummy-ext"

            def probe(self, game_dir: Path) -> dict:
                return {"engine": self.name, "game_dir": str(game_dir)}

            def extract(self, game_dir: Path, project_dir: Path) -> list:
                return []

            def build(self, game_dir: Path, project_dir: Path, partial: bool = False) -> list:
                return []

        try:
            register_adapter("dummy-ext", _DummyAdapter())
            self.assertEqual(get_adapter("dummy-ext").name, "dummy-ext")
            # load_entrypoint_adapters must return a list cleanly even when no 3rd-party plugin is installed
            loaded = load_entrypoint_adapters()
            self.assertIsInstance(loaded, list)
        finally:
            ADAPTER_REGISTRY.pop("dummy-ext", None)

    def test_godot_loose_csv_and_po_extract_and_partial_build(self):
        from core.schema import read_master_tsv, write_master_tsv
        from engines.godot.adapter import GodotAdapter

        adapter = GodotAdapter()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "GodotGame"
            (game_dir / "localization").mkdir(parents=True)
            (game_dir / "project.godot").write_text('[application]\nconfig/name="Godot Demo"\n', encoding="utf-8")
            (game_dir / "localization" / "ui.csv").write_text(
                "keys,en,ja\n"
                "UI_START,Start Game,ゲーム開始\n"
                "UI_QUIT,Quit,終了\n",
                encoding="utf-8",
            )
            (game_dir / "localization" / "dialog.po").write_text(
                'msgid "Hello, {player}!"\nmsgstr ""\n',
                encoding="utf-8",
            )

            proj_dir = tmp_path / "proj"
            (proj_dir / "data").mkdir(parents=True)
            (proj_dir / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "godot-demo",
                        "engine": "godot",
                        "target_locale": "id",
                        "tag_profile": "generic",
                    }
                ),
                encoding="utf-8",
            )

            entries = adapter.extract(game_dir, proj_dir)
            self.assertEqual(len(entries), 3)
            rows = read_master_tsv(proj_dir / "data" / "master_en.tsv")
            self.assertEqual(rows[0]["source"], "Start Game")
            self.assertEqual(rows[2]["source"], "Hello, {player}!")

            # Partial build: translate 1 CSV row + PO row, leave UI_QUIT empty
            rows[0]["target"] = "Mulai Gim"
            rows[2]["target"] = "Halo, {player}!"
            write_master_tsv(proj_dir / "data" / "id.tsv", rows, schema="canonical")

            with self.assertRaises(ValueError):
                adapter.build(game_dir, proj_dir, partial=False)

            mappings = adapter.build(game_dir, proj_dir, partial=True)
            dsts = {dst for _, dst in mappings}
            self.assertIn("localization/ui.csv", dsts)
            self.assertIn("localization/dialog.po", dsts)

            built_csv = (proj_dir / "build" / "localization" / "ui.csv").read_text(encoding="utf-8")
            self.assertIn("keys,en,ja,id", built_csv)
            self.assertIn("UI_START,Start Game,ゲーム開始,Mulai Gim", built_csv)
            # Partial fallback: untranslated UI_QUIT falls back to source English cleanly
            self.assertIn("UI_QUIT,Quit,終了,Quit", built_csv)

            built_po = (proj_dir / "build" / "localization" / "dialog.po").read_text(encoding="utf-8")
            self.assertIn('msgstr "Halo, {player}!"', built_po)

    def test_kirikiri_loose_ks_extract_and_partial_build(self):
        from core.schema import read_master_tsv, write_master_tsv
        from engines.vn_classic.adapter import VnClassicAdapter

        adapter = VnClassicAdapter("kirikiri-kag")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "KiriGame"
            (game_dir / "data" / "scenario").mkdir(parents=True)
            (game_dir / "data" / "scenario" / "scene1.ks").write_text(
                "*start|Prologue\n"
                "@bg storage=bg01\n"
                "; translator comment\n"
                "[cm]\n"
                "Welcome to the shrine.[l][r]\n"
                "Please follow me.[p]\n",
                encoding="utf-8",
            )

            proj_dir = tmp_path / "proj"
            (proj_dir / "data").mkdir(parents=True)
            (proj_dir / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "kiri-demo",
                        "engine": "kirikiri-kag",
                        "target_locale": "id",
                        "tag_profile": "kirikiri",
                    }
                ),
                encoding="utf-8",
            )

            entries = adapter.extract(game_dir, proj_dir)
            self.assertEqual(len(entries), 2)
            rows = read_master_tsv(proj_dir / "data" / "master_en.tsv")
            self.assertEqual(rows[0]["source"], "Welcome to the shrine.[l][r]")
            self.assertEqual(rows[1]["source"], "Please follow me.[p]")

            rows[0]["target"] = "Selamat datang di kuil.[l][r]"
            write_master_tsv(proj_dir / "data" / "id.tsv", rows, schema="canonical")

            mappings = adapter.build(game_dir, proj_dir, partial=True)
            self.assertEqual(mappings, [("build/data/scenario/scene1.ks", "data/scenario/scene1.ks")])
            rebuilt = (proj_dir / "build" / "data" / "scenario" / "scene1.ks").read_text(encoding="utf-8")
            self.assertIn("*start|Prologue", rebuilt)
            self.assertIn("@bg storage=bg01", rebuilt)
            self.assertIn("Selamat datang di kuil.[l][r]", rebuilt)
            self.assertIn("Please follow me.[p]", rebuilt)


if __name__ == "__main__":
    unittest.main()
