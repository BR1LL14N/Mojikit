import os
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


def _build_minimal_ttf(path: Path, codepoints: list[int]) -> Path:
    """Create a minimal valid TTF font containing glyphs only for the given codepoints."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    glyph_names = [".notdef"]
    cmap: dict[int, str] = {}
    for cp in sorted(set(codepoints)):
        gname = f"uni{cp:04X}"
        glyph_names.append(gname)
        cmap[cp] = gname

    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(glyph_names)
    fb.setupCharacterMap(cmap)

    empty_pen = TTGlyphPen(None)
    empty_glyph = empty_pen.glyph()
    glyf = {gname: empty_glyph for gname in glyph_names}
    fb.setupGlyf(glyf)
    fb.setupHorizontalMetrics({gname: (500, 0) for gname in glyph_names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "TinyTest", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.setupHead(unitsPerEm=1000)

    path.parent.mkdir(parents=True, exist_ok=True)
    fb.save(str(path))
    return path


class TestCoreIoUtilsAndSchema(unittest.TestCase):
    def test_escape_unescape_tsv_roundtrip(self):
        from core.io_utils import escape_tsv_field, unescape_tsv_field

        samples = [
            "plain text",
            "line1\nline2\r\nline3",
            "col1\tcol2\\slash",
            "combo\\n\t\r\n\\",
            "",
        ]
        for text in samples:
            escaped = escape_tsv_field(text)
            self.assertNotIn("\n", escaped)
            self.assertNotIn("\r", escaped)
            self.assertNotIn("\t", escaped)
            self.assertEqual(unescape_tsv_field(escaped), text)

    def test_read_text_smart_encodings(self):
        from core.io_utils import read_text_smart

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            bom_file = tmp_path / "bom.txt"
            bom_file.write_bytes(b"\xef\xbb\xbfHalo Dunia\n")
            text_bom, enc_bom = read_text_smart(bom_file)
            self.assertEqual(text_bom, "Halo Dunia\n")
            self.assertEqual(enc_bom, "utf-8-sig")

            utf8_file = tmp_path / "utf8.txt"
            utf8_file.write_bytes("Ramuan Ajaib — Rp100\n".encode("utf-8"))
            text_u8, enc_u8 = read_text_smart(utf8_file)
            self.assertEqual(text_u8, "Ramuan Ajaib — Rp100\n")
            self.assertEqual(enc_u8, "utf-8")

            sjis_file = tmp_path / "sjis.ks"
            jp_text = "[r]こんにちは世界\n"
            sjis_file.write_bytes(jp_text.encode("cp932"))
            text_sjis, enc_sjis = read_text_smart(sjis_file)
            self.assertEqual(text_sjis, jp_text)
            self.assertEqual(enc_sjis, "cp932")

    def test_atomic_write_text_and_json(self):
        from core.io_utils import atomic_write_json, atomic_write_text

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            txt_path = tmp_path / "nested" / "out.txt"
            atomic_write_text(txt_path, "satu\ndua\n")
            self.assertEqual(txt_path.read_text(encoding="utf-8"), "satu\ndua\n")

            json_path = tmp_path / "nested" / "data.json"
            atomic_write_json(json_path, {"halo": "dunia", "angka": [1, 2]})
            self.assertIn('"halo": "dunia"', json_path.read_text(encoding="utf-8"))

    def test_schema_header_aliases_ruling_4(self):
        from core.schema import detect_tsv_schema, read_master_tsv, write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            legacy_tsv = tmp_path / "legacy_id.tsv"
            legacy_tsv.write_text(
                "key\tcategory\ten\tid\n"
                "ui_play\tGUI\tPlay Game\tMainkan\n"
                "dlg_1\tDialogues\tHello\\nFriend\tHalo\\nTeman\n",
                encoding="utf-8",
            )
            self.assertEqual(detect_tsv_schema(legacy_tsv), "potion-craft")
            rows_legacy = read_master_tsv(legacy_tsv)
            self.assertEqual(len(rows_legacy), 2)
            self.assertEqual(rows_legacy[0], {
                "key": "ui_play",
                "context": "GUI",
                "source": "Play Game",
                "target": "Mainkan",
            })
            self.assertEqual(rows_legacy[1]["source"], "Hello\nFriend")
            self.assertEqual(rows_legacy[1]["target"], "Halo\nTeman")

            canon_tsv = tmp_path / "master_en.tsv"
            write_master_tsv(canon_tsv, rows_legacy, schema="canonical")
            self.assertEqual(detect_tsv_schema(canon_tsv), "canonical")
            self.assertTrue(canon_tsv.read_text(encoding="utf-8").startswith("key\tcontext\tsource\ttarget\n"))
            rows_canon = read_master_tsv(canon_tsv)
            self.assertEqual(rows_canon, rows_legacy)

            rewritten_legacy = tmp_path / "rewritten_legacy.tsv"
            write_master_tsv(rewritten_legacy, rows_canon, schema="potion-craft")
            self.assertEqual(detect_tsv_schema(rewritten_legacy), "potion-craft")
            self.assertTrue(
                rewritten_legacy.read_text(encoding="utf-8").startswith("key\tcategory\ten\tid\n")
            )


class TestCoreQA(unittest.TestCase):
    def test_unity_potion_craft_and_tmp_profiles(self):
        from core.qa import validate_entry

        self.assertEqual(
            validate_entry(
                "k1",
                "Use [b][0][/b] with <sprite=1> {item} and <u>care</u>\nNow",
                "Gunakan [b][0][/b] dengan <sprite=1> {item} dan <u>hati-hati</u>\nSekarang",
                profile="unity_potion_craft",
            ),
            [],
        )
        errs = validate_entry(
            "k2",
            "Press [gamepad_A] to buy [0]",
            "Tekan untuk membeli [1]",
            profile="unity_potion_craft",
        )
        self.assertTrue(errs)

        unclosed = validate_entry(
            "k3",
            "Hello {name}",
            "Halo {name",
            profile="unity_tmp",
        )
        self.assertTrue(unclosed)

        unbalanced = validate_entry(
            "k4",
            "[i]Text[/i]",
            "[/i]Teks[i]",
            profile="unity_potion_craft",
        )
        self.assertTrue(unbalanced)

    def test_renpy_rpgmaker_kirikiri_generic_profiles(self):
        from core.qa import validate_entry

        # Ren'Py
        self.assertEqual(
            validate_entry(
                "r1",
                "{b}%(player)s{/b} met [hero]\nNext",
                "{b}%(player)s{/b} bertemu [hero]\nLanjut",
                profile="renpy",
            ),
            [],
        )
        self.assertTrue(
            validate_entry("r2", "%(player)s arrived", "tiba", profile="renpy")
        )
        self.assertTrue(
            validate_entry("r3", "Hi [name]", "Hai [name", profile="renpy")
        )

        # RPG Maker
        self.assertEqual(
            validate_entry(
                "m1",
                r"\C[2]\N[1]\C[0] gained \V[5] gold!\|",
                r"\C[2]\N[1]\C[0] mendapat \V[5] emas!\|",
                profile="rpgmaker",
            ),
            [],
        )
        self.assertTrue(
            validate_entry(
                "m2",
                r"\V[1] items",
                r"\V[2] barang",
                profile="rpgmaker",
            )
        )
        self.assertTrue(
            validate_entry(
                "m3",
                r"Hello \N[1]",
                r"Halo \N[1",
                profile="rpgmaker",
            )
        )

        # KiriKiri
        self.assertEqual(
            validate_entry(
                "kiri1",
                "[ruby text='kanji']Word[r]Next",
                "[ruby text='kanji']Kata[r]Lanjut",
                profile="kirikiri",
            ),
            [],
        )
        self.assertTrue(
            validate_entry("kiri2", "Line1[l][r]", "Baris1", profile="kirikiri")
        )

        # Generic + raw tab + empty check
        self.assertTrue(validate_entry("g1", "Hello %s", "", profile="generic", allow_empty=False))
        self.assertEqual(validate_entry("g1", "Hello %s", "", profile="generic", allow_empty=True), [])
        self.assertTrue(validate_entry("g2", "Hello", "Ha\tlo", profile="generic"))

    def test_lucasystem_main_character_speaker_mismatch(self):
        from core.qa import validate_entry

        protected = frozenset({"Alice", "Bob", "Carol"})

        # Without protected_speakers, generic lucasystem check does not enforce character lock
        self.assertEqual(
            validate_entry(
                "l0",
                "@Hairi@❝Hello.❞",
                "@Umi@❝Halo.❞",
                profile="lucasystem",
            ),
            [],
        )

        # Protected character speaker must match when configured
        errs = validate_entry(
            "l1",
            "@Alice@❝Hello.❞",
            "@Bob@❝Halo.❞",
            profile="lucasystem",
            protected_speakers=protected,
        )
        self.assertTrue(errs, "Expected speaker mismatch error")
        self.assertTrue(any("Main character speaker mismatch" in e for e in errs))

        errs = validate_entry(
            "l2",
            "@Carol@❝Heeey.❞",
            "@Alice@❝Halo.❞",
            profile="lucasystem",
            protected_speakers=protected,
        )
        self.assertTrue(errs)
        self.assertTrue(any("Main character speaker mismatch" in e for e in errs))

        # Matching speaker passes
        self.assertEqual(
            validate_entry(
                "l3",
                "@Alice@❝Hello.❞",
                "@Alice@❝Halo.❞",
                profile="lucasystem",
                protected_speakers=protected,
            ),
            [],
        )

        # Combined speakers (&) with same protected characters passes
        self.assertEqual(
            validate_entry(
                "l4",
                "@Alice & Carol@❝Hi.❞",
                "@Carol & Alice@❝Halo.❞",
                profile="lucasystem",
                protected_speakers=protected,
            ),
            [],
        )

        # Generic speaker localization is allowed (no protected character involved)
        self.assertEqual(
            validate_entry(
                "l5",
                "@Old Dog@❝Woof woof.❞",
                "@Anjing Tua@❝Guk guk.❞",
                profile="lucasystem",
                protected_speakers=protected,
            ),
            [],
        )

        # Generic speaker with only @ count mismatch still caught
        errs = validate_entry(
            "l6",
            "@Old Dog@❝Woof woof.❞",
            "Anjing Tua berkata ❝Guk guk.❞",
            profile="lucasystem",
            protected_speakers=protected,
        )
        self.assertTrue(errs)

        # Missing speaker header on target when source has one
        errs = validate_entry(
            "l7",
            "@Alice@❝Hello.❞",
            "Halo.",
            profile="lucasystem",
            protected_speakers=protected,
        )
        self.assertTrue(errs)
        self.assertTrue(any("Missing or empty @Speaker@" in e for e in errs))

        # Empty @@ header in source (e.g. RB99 console voice-check debug lines) must preserve @@
        self.assertEqual(
            validate_entry(
                "l8",
                "@@メッセージ",
                "@@メッセージ",
                profile="lucasystem",
            ),
            [],
        )
        errs = validate_entry(
            "l9",
            "@@メッセージ",
            "@Hairi@メッセージ",
            profile="lucasystem",
        )
        self.assertTrue(errs)
        self.assertTrue(any("Missing empty @@ speaker header" in e for e in errs))

    def test_lucasystem_quote_balance_and_narration_guard(self):
        from core.qa import validate_entry

        # Quote balance: matching curly quotes pass
        self.assertEqual(
            validate_entry(
                "q1",
                "@Hairi@❝Hello.❞",
                "@Hairi@❝Halo.❞",
                profile="lucasystem",
            ),
            [],
        )
        # Extra closing quote in target is rejected
        errs = validate_entry(
            "q2",
            "@Hairi@❝Hello.❞",
            "@Hairi@❝Halo.❞❞",
            profile="lucasystem",
        )
        self.assertTrue(errs)
        self.assertTrue(any("Curly quote imbalance" in e for e in errs))
        # Missing closing quote in target is rejected
        errs = validate_entry(
            "q3",
            "@Hairi@❝Hello.❞",
            "@Hairi@❝Halo.",
            profile="lucasystem",
        )
        self.assertTrue(errs)
        self.assertTrue(any("Curly quote imbalance" in e for e in errs))

        # Narration (no speaker, no opening quote) must not become dialogue
        errs = validate_entry(
            "n1",
            "I look at the four clues on the page.",
            "@Hairi@❝Okay.❞",
            profile="lucasystem",
        )
        self.assertTrue(errs)
        self.assertTrue(any("Narration became dialogue" in e for e in errs))
        # Narration opening with ❝ stays as quotation, allowed
        self.assertEqual(
            validate_entry(
                "n2",
                "❝The treads that the sea gods safeguard.❞",
                "❝Langkah-langkah yang dijaga oleh para dewa laut.❞",
                profile="lucasystem",
            ),
            [],
        )
        # Narration containing inline quotes (e.g. English article before ❝...❞) may start with ❝ in target
        self.assertEqual(
            validate_entry(
                "n2b",
                "The ❝doll❞ that Kyoko-san gave me has fallen over.",
                "❝Boneka❞ yang diberikan Kyoko-san padaku terjatuh.",
                profile="lucasystem",
            ),
            [],
        )
        # Plain narration translated to plain narration passes
        self.assertEqual(
            validate_entry(
                "n3",
                "She starts walking cheerfully.",
                "Dia mulai berjalan dengan riang.",
                profile="lucasystem",
            ),
            [],
        )

    def test_vn_line_width_warning(self):
        from core.qa import check_vn_line_width

        self.assertEqual(check_vn_line_width("k1", "Pendek\nJuga pendek", max_line_chars=0), [])
        self.assertEqual(check_vn_line_width("k1", "1234567890\n12345", max_line_chars=10), [])
        warns = check_vn_line_width("k1", "12345\n12345678901", max_line_chars=10)
        self.assertEqual(len(warns), 1)
        self.assertIn("k1", warns[0])

    def test_validate_legacy_four_column_tsv_file(self):
        from core.qa import validate_tsv_file

        with tempfile.TemporaryDirectory() as tmp:
            tsv_path = Path(tmp) / "id.tsv"
            tsv_path.write_text(
                "\n".join(
                    [
                        "key\tcategory\ten\tid",
                        "k1\tUI\tHello {0}\tHalo {0}",
                        "k2\tStory\t[b]Bold[/b] text\t[b]Teks[/b] tebal",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            res = validate_tsv_file(tsv_path, profile="unity_potion_craft", allow_empty=False)
            self.assertEqual(res["total"], 2)
            self.assertEqual(res["translated"], 2)
            self.assertEqual(res["empty"], 0)
            self.assertEqual(res["error_count"], 0, msg=f"Unexpected errors: {res['errors']}")


class TestCoreFontAudit(unittest.TestCase):
    def test_synthetic_ttf_missing_glyph_detection(self):
        from core.font_audit import audit_ttf_coverage

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Include ASCII letters + space, intentionally omit 'é' (U+00E9) and '—' (U+2014)
            ascii_cps = [ord(" ")] + list(range(ord("A"), ord("Z") + 1)) + list(range(ord("a"), ord("z") + 1))
            ttf_path = _build_minimal_ttf(tmp_path / "tiny_ascii.ttf", ascii_cps)

            ok_res = audit_ttf_coverage([str(ttf_path)], ["Halo Dunia\nBaru"])
            self.assertEqual(ok_res["fonts_checked"], 1)
            self.assertTrue(ok_res["covered_all"])
            self.assertEqual(ok_res["missing_by_font"][str(ttf_path)], [])

            miss_res = audit_ttf_coverage([str(ttf_path)], ["Café — Halo"])
            self.assertFalse(miss_res["covered_all"])
            missing = miss_res["missing_by_font"][str(ttf_path)]
            self.assertIn("é", missing)
            self.assertIn("—", missing)

    def test_system_font_audit_if_present(self):
        from core.font_audit import audit_ttf_coverage

        candidates = [
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
            Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf",
        ]
        font_path = next((p for p in candidates if p.is_file()), None)
        if font_path is None:
            self.skipTest("No standard system TTF font found for optional audit smoke test")

        res = audit_ttf_coverage(
            [str(font_path)],
            ["Ramuan Penyembuhan — Batu Filsuf! 0123456789 é"],
        )
        self.assertEqual(res["fonts_checked"], 1)
        self.assertTrue(res["covered_all"], msg=f"Missing in {font_path}: {res['missing_by_font']}")


if __name__ == "__main__":
    unittest.main()
