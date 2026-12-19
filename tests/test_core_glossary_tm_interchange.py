import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


def _build_minimal_ttf(path: Path, codepoints: list[int]) -> Path:
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    glyph_names = [".notdef"] + [f"uni{cp:04X}" for cp in codepoints]
    cmap = {cp: f"uni{cp:04X}" for cp in codepoints}

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(glyph_names)
    fb.setupCharacterMap(cmap)

    glyf: dict[str, object] = {}
    metrics: dict[str, tuple[int, int]] = {}
    for gname in glyph_names:
        pen = TTGlyphPen(None)
        pen.moveTo((50, 0))
        pen.lineTo((50, 700))
        pen.lineTo((450, 700))
        pen.lineTo((450, 0))
        pen.closePath()
        glyf[gname] = pen.glyph()
        metrics[gname] = (500, 50)

    fb.setupGlyf(glyf)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "TestFont", "styleName": "Regular"})
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    fb.setupPost()
    fb.setupHead(unitsPerEm=1000)

    path.parent.mkdir(parents=True, exist_ok=True)
    fb.font.save(str(path))
    return path


class TestGlossaryQAAndBuildGuards(unittest.TestCase):
    def test_glossary_rules_check_consistency_and_do_not_translate(self):
        from core.glossary import check_glossary_consistency, load_glossary_rules

        with tempfile.TemporaryDirectory() as tmp:
            gpath = Path(tmp) / "glossary.json"
            gpath.write_text(
                json.dumps(
                    {
                        "world_terms": {
                            "_example_term": "Ignore Me",
                            "Philosopher's Stone": "Batu Filsuf",
                            "Mana Core": "Inti Mana",
                        },
                        "ui_terms": {
                            "New Game": "Permainan Baru",
                        },
                        "do_not_translate": ["MyStudioBrand"],
                    }
                ),
                encoding="utf-8",
            )
            rules = load_glossary_rules(gpath)
            self.assertNotIn("_example_term", rules["term_map"])
            self.assertEqual(rules["term_map"]["Philosopher's Stone"], "Batu Filsuf")
            self.assertIn("MyStudioBrand", rules["do_not_translate"])

            # Clean translation matches glossary and DNT
            errs, warns = check_glossary_consistency(
                "k1",
                "Find the Philosopher's Stone in MyStudioBrand.",
                "Temukan Batu Filsuf di MyStudioBrand.",
                rules,
                strict=False,
            )
            self.assertEqual(errs, [])
            self.assertEqual(warns, [])

            # Missing canonical term warns in non-strict mode, errors in strict mode
            errs, warns = check_glossary_consistency(
                "k2",
                "Use Mana Core to start New Game.",
                "Gunakan Kristal Sihir untuk mulai game.",
                rules,
                strict=False,
            )
            self.assertEqual(errs, [])
            self.assertTrue(any("Inti Mana" in w for w in warns))

            errs_strict, _ = check_glossary_consistency(
                "k2",
                "Use Mana Core to start New Game.",
                "Gunakan Kristal Sihir untuk mulai game.",
                rules,
                strict=True,
            )
            self.assertTrue(any("Inti Mana" in e for e in errs_strict))

            # Dropped do_not_translate token
            errs_dnt, warns_dnt = check_glossary_consistency(
                "k3",
                "Welcome to MyStudioBrand!",
                "Selamat datang di Toko Ramuan!",
                rules,
                strict=True,
            )
            self.assertTrue(any("MyStudioBrand" in e for e in errs_dnt))
            self.assertEqual(warns_dnt, [])

    def test_validate_tsv_file_runs_glossary_and_line_width(self):
        from core.glossary import load_glossary_rules
        from core.qa import validate_tsv_file

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            gpath = tmp_path / "glossary.json"
            gpath.write_text(
                json.dumps({"world_terms": {"Alchemy": "Alkimia"}}),
                encoding="utf-8",
            )
            tsv_path = tmp_path / "id.tsv"
            tsv_path.write_text(
                "key\tcontext\tsource\ttarget\n"
                "k1\tUI\tLearn Alchemy now\tPelajari Sihir sekarang sangat panjang sekali ya\n",
                encoding="utf-8",
            )
            rules = load_glossary_rules(gpath)
            rep = validate_tsv_file(
                tsv_path,
                profile="generic",
                max_line_chars=20,
                glossary_rules=rules,
                strict_glossary=False,
            )
            self.assertEqual(rep["error_count"], 0)
            self.assertTrue(any("Alkimia" in w for w in rep["warnings"]))
            self.assertTrue(any("max_line_chars=20" in w for w in rep["warnings"]))

            rep_strict = validate_tsv_file(
                tsv_path,
                profile="generic",
                glossary_rules=rules,
                strict_glossary=True,
            )
            self.assertGreater(rep_strict["error_count"], 0)

    def test_loc_build_strict_fonts_and_line_width_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "SampleMV"
            (game_dir / "www" / "data").mkdir(parents=True)
            (game_dir / "www" / "fonts").mkdir(parents=True)
            (game_dir / "www" / "data" / "System.json").write_text(
                json.dumps({"gameTitle": "SampleMV"}), encoding="utf-8"
            )

            ascii_cps = [ord(" ")] + list(range(ord("A"), ord("Z") + 1)) + list(range(ord("a"), ord("z") + 1))
            font_path = _build_minimal_ttf(game_dir / "www" / "fonts" / "mplus-1m-regular.ttf", ascii_cps)

            proj_dir = tmp_path / "games" / "sample-mv"
            (proj_dir / "data").mkdir(parents=True)
            (proj_dir / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "sample-mv",
                        "title": "SampleMV",
                        "engine": "rpgmaker-mv-mz",
                        "tag_profile": "rpgmaker",
                        "target_locale": "id",
                        "files": {"translation": "data/id.tsv"},
                        "qa": {
                            "max_line_chars": 40,
                            "fonts": [str(font_path)],
                        },
                    }
                ),
                encoding="utf-8",
            )
            (proj_dir / "data" / "id.tsv").write_text(
                "key\tcontext\tsource\ttarget\n"
                "System.json#gameTitle\tSystem.json\tSampleMV\tCafé MV\n",
                encoding="utf-8",
            )

            # Build with --strict-fonts fails cleanly when font misses 'é'
            r_fail = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "--games-root",
                    str(tmp_path / "games"),
                    "build",
                    "sample-mv",
                    "--game-dir",
                    str(game_dir),
                    "--strict-fonts",
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(r_fail.returncode, 0)
            self.assertIn("Missing glyphs", r_fail.stderr + r_fail.stdout)

            # Replace target with covered ASCII text -> build --strict-fonts passes
            (proj_dir / "data" / "id.tsv").write_text(
                "key\tcontext\tsource\ttarget\n"
                "System.json#gameTitle\tSystem.json\tSampleMV\tKafe MV\n",
                encoding="utf-8",
            )
            r_ok = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "--games-root",
                    str(tmp_path / "games"),
                    "build",
                    "sample-mv",
                    "--game-dir",
                    str(game_dir),
                    "--strict-fonts",
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_ok.returncode, 0, msg=r_ok.stderr + r_ok.stdout)
            self.assertIn("Font audit", r_ok.stdout)


class TestTranslationMemoryAndSync(unittest.TestCase):
    def test_export_and_apply_tm_exact_and_normalized_cli(self):
        from core.schema import read_master_tsv, write_master_tsv
        from core.tm import apply_tm_to_tsv, export_tm_from_tsv

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            games_root = tmp_path / "games"

            proj_a = games_root / "game-a"
            (proj_a / "data").mkdir(parents=True)
            (proj_a / "game.json").write_text(
                json.dumps({"slug": "game-a", "engine": "renpy", "target_locale": "id", "tag_profile": "renpy"}),
                encoding="utf-8",
            )
            write_master_tsv(
                proj_a / "data" / "id.tsv",
                [
                    {"key": "a1", "context": "GUI", "source": "Start Game", "target": "Mulai Permainan"},
                    {"key": "a2", "context": "GUI", "source": "Load   Saved\nGame", "target": "Muat Gim Tersimpan"},
                    {"key": "a3", "context": "GUI", "source": "Untranslated line", "target": ""},
                ],
                schema="canonical",
            )

            tm_path = tmp_path / "shared_tm.json"
            res_exp = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "--games-root",
                    str(games_root),
                    "tm-export",
                    "game-a",
                    "--out",
                    str(tm_path),
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_exp.returncode, 0, msg=res_exp.stderr + res_exp.stdout)
            tm_data = json.loads(tm_path.read_text(encoding="utf-8"))
            self.assertEqual(len(tm_data["entries"]), 2)

            # New game B uses exact + normalized TM matching, preserving existing target
            proj_b = games_root / "game-b"
            (proj_b / "data").mkdir(parents=True)
            (proj_b / "game.json").write_text(
                json.dumps({"slug": "game-b", "engine": "renpy", "target_locale": "id", "tag_profile": "renpy"}),
                encoding="utf-8",
            )
            write_master_tsv(
                proj_b / "data" / "master_en.tsv",
                [
                    {"key": "b1", "context": "Menu", "source": "Start Game", "target": ""},
                    {"key": "b2", "context": "Menu", "source": "load saved game", "target": ""},
                    {"key": "b3", "context": "Menu", "source": "Start Game", "target": "Tetap Pakai Ini"},
                ],
                schema="canonical",
            )

            res_app = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "--games-root",
                    str(games_root),
                    "tm-apply",
                    "game-b",
                    "--tm",
                    str(tm_path),
                    "--normalized",
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_app.returncode, 0, msg=res_app.stderr + res_app.stdout)
            out_rows = read_master_tsv(proj_b / "data" / "id.tsv")
            self.assertEqual(out_rows[0]["target"], "Mulai Permainan")
            self.assertEqual(out_rows[1]["target"], "Muat Gim Tersimpan")
            self.assertEqual(out_rows[2]["target"], "Tetap Pakai Ini")

    def test_sync_master_update_and_status_cli(self):
        from core.schema import read_master_tsv, write_master_tsv
        from core.tm import sync_master_update

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            games_root = tmp_path / "games"
            proj = games_root / "patch-game"
            (proj / "data").mkdir(parents=True)
            (proj / "game.json").write_text(
                json.dumps({"slug": "patch-game", "engine": "rpgmaker-mv-mz", "target_locale": "id", "tag_profile": "rpgmaker"}),
                encoding="utf-8",
            )
            write_master_tsv(
                proj / "data" / "id.tsv",
                [
                    {"key": "k1", "context": "UI", "source": "Start", "target": "Mulai"},
                    {"key": "k2", "context": "Story", "source": "Old dialog line.", "target": "Dialog lama."},
                    {"key": "k_old", "context": "Story", "source": "Removed scene", "target": "Adegan dihapus"},
                ],
                schema="canonical",
            )
            new_master = tmp_path / "master_v2.tsv"
            write_master_tsv(
                new_master,
                [
                    {"key": "k1", "context": "UI", "source": "Start", "target": ""},
                    {"key": "k2", "context": "Story", "source": "Rewritten dialog line!", "target": ""},
                    {"key": "k3", "context": "Story", "source": "Brand new quest.", "target": ""},
                ],
                schema="canonical",
            )

            res_sync = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "--games-root",
                    str(games_root),
                    "sync-master",
                    "patch-game",
                    "--new-master",
                    str(new_master),
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_sync.returncode, 0, msg=res_sync.stderr + res_sync.stdout)
            synced = read_master_tsv(proj / "data" / "id.tsv")
            self.assertEqual([r["key"] for r in synced], ["k1", "k2", "k3"])
            self.assertEqual(synced[0]["target"], "Mulai")
            self.assertEqual(synced[1]["target"], "")  # cleared because source text changed
            self.assertEqual(synced[2]["target"], "")

            res_stat = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "--games-root",
                    str(games_root),
                    "status",
                    "patch-game",
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_stat.returncode, 0, msg=res_stat.stderr + res_stat.stdout)
            self.assertIn("patch-game", res_stat.stdout)
            self.assertIn("1/3", res_stat.stdout)


class TestInterchangePoAndXliff(unittest.TestCase):
    def test_po_roundtrip_multiline_quotes_and_cli(self):
        from core.schema import read_master_tsv, write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            games_root = tmp_path / "games"
            proj = games_root / "po-demo"
            (proj / "data").mkdir(parents=True)
            (proj / "game.json").write_text(
                json.dumps({"slug": "po-demo", "engine": "renpy", "target_locale": "id", "tag_profile": "renpy"}),
                encoding="utf-8",
            )
            write_master_tsv(
                proj / "data" / "master_en.tsv",
                [
                    {"key": "k1", "context": "Menu", "source": 'Say "Hello"\nLine 2', "target": ""},
                    {"key": "k2", "context": "Story", "source": "Welcome!", "target": ""},
                ],
                schema="canonical",
            )

            po_path = tmp_path / "messages.po"
            r_exp = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "--games-root",
                    str(games_root),
                    "export-po",
                    "po-demo",
                    "--out",
                    str(po_path),
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_exp.returncode, 0, msg=r_exp.stderr + r_exp.stdout)
            po_text = po_path.read_text(encoding="utf-8")
            self.assertIn('msgctxt "k1"', po_text)
            self.assertIn(r'\"Hello\"', po_text)

            # Fill translations in PO
            po_text = po_text.replace(
                'msgctxt "k1"\nmsgid ""\n"Say \\"Hello\\"\\n"\n"Line 2"\nmsgstr ""',
                'msgctxt "k1"\nmsgid ""\n"Say \\"Hello\\"\\n"\n"Line 2"\nmsgstr ""\n"Katakan \\"Halo\\"\\n"\n"Baris 2"',
            ).replace(
                'msgctxt "k2"\nmsgid "Welcome!"\nmsgstr ""',
                'msgctxt "k2"\nmsgid "Welcome!"\nmsgstr "Selamat datang!"',
            )
            po_path.write_text(po_text, encoding="utf-8")

            r_imp = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "--games-root",
                    str(games_root),
                    "import-po",
                    "po-demo",
                    "--in",
                    str(po_path),
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_imp.returncode, 0, msg=r_imp.stderr + r_imp.stdout)
            rows = read_master_tsv(proj / "data" / "id.tsv")
            self.assertEqual(rows[0]["target"], 'Katakan "Halo"\nBaris 2')
            self.assertEqual(rows[1]["target"], "Selamat datang!")

    def test_xliff_roundtrip_xml_and_cli(self):
        import xml.etree.ElementTree as ET
        from core.schema import read_master_tsv, write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            games_root = tmp_path / "games"
            proj = games_root / "xlf-demo"
            (proj / "data").mkdir(parents=True)
            (proj / "game.json").write_text(
                json.dumps({"slug": "xlf-demo", "engine": "unity-mono", "target_locale": "id", "tag_profile": "unity_tmp"}),
                encoding="utf-8",
            )
            write_master_tsv(
                proj / "data" / "master_en.tsv",
                [
                    {"key": "ui_1", "context": "HUD", "source": "HP & MP <Max>", "target": ""},
                    {"key": "ui_2", "context": "HUD", "source": "Confirm", "target": ""},
                ],
                schema="canonical",
            )

            xlf_path = tmp_path / "export.xliff"
            r_exp = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "--games-root",
                    str(games_root),
                    "export-xliff",
                    "xlf-demo",
                    "--out",
                    str(xlf_path),
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_exp.returncode, 0, msg=r_exp.stderr + r_exp.stdout)
            tree = ET.parse(xlf_path)
            root = tree.getroot()
            for tu in root.iter():
                if tu.tag.endswith("trans-unit"):
                    if tu.attrib.get("resname") == "ui_1":
                        for ch in tu:
                            if ch.tag.endswith("target"):
                                ch.text = "HP & MP <Penuh>"
                    elif tu.attrib.get("resname") == "ui_2":
                        for ch in tu:
                            if ch.tag.endswith("target"):
                                ch.text = "Konfirmasi"
            tree.write(xlf_path, encoding="utf-8", xml_declaration=True)

            r_imp = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(WORKSPACE_ROOT / "loc.py"),
                    "--games-root",
                    str(games_root),
                    "import-xliff",
                    "xlf-demo",
                    "--in",
                    str(xlf_path),
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_imp.returncode, 0, msg=r_imp.stderr + r_imp.stdout)
            rows = read_master_tsv(proj / "data" / "id.tsv")
            self.assertEqual(rows[0]["target"], "HP & MP <Penuh>")
            self.assertEqual(rows[1]["target"], "Konfirmasi")


if __name__ == "__main__":
    unittest.main()
