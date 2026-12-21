"""Unit tests for UE5 Zen Package text extraction and binary-safe FString patching."""

from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


def _fstr(s: str) -> bytes:
    if not s:
        return struct.pack("<i", 0)
    if all(ord(ch) < 0x80 for ch in s):
        raw = s.encode("ascii") + b"\x00"
        return struct.pack("<i", len(raw)) + raw
    raw = (s + "\x00").encode("utf-16-le")
    return struct.pack("<i", -(len(s) + 1)) + raw


def _build_synthetic_zen_asset(export0: bytes, export1: bytes = b"") -> bytes:
    """Build a minimal valid UE5 FZenPackageHeader + 1 or 2 FExportMapEntry records + export payloads."""
    export_count = 2 if export1 else 1
    summary_size = 52  # 13 x uint32/int32
    export_map_offset = summary_size
    export_bundle_offset = export_map_offset + export_count * 72
    header_size = export_bundle_offset + 16  # 16 bytes dummy bundle area

    summary = struct.pack(
        "<IIQIIiiiiiii",
        0,                    # bHasVersioningInfo
        header_size,          # HeaderSize
        0,                    # Name (FMappedName 8B)
        0,                    # PackageFlags
        header_size,          # CookedHeaderSize
        export_map_offset,    # ImportedPublicExportHashesOffset
        export_map_offset,    # ImportMapOffset
        export_map_offset,    # ExportMapOffset
        export_bundle_offset, # ExportBundleEntriesOffset
        header_size,          # DependencyBundleHeadersOffset
        header_size,          # DependencyBundleEntriesOffset
        header_size,          # ImportedPackageNamesOffset
    )
    assert len(summary) == summary_size

    entries = bytearray()
    # Export 0
    e0 = bytearray(72)
    struct.pack_into("<QQ", e0, 0, header_size, len(export0))
    entries.extend(e0)
    if export1:
        e1 = bytearray(72)
        struct.pack_into("<QQ", e1, 0, header_size + len(export0), len(export1))
        entries.extend(e1)

    bundle_pad = b"\x00" * 16
    return summary + bytes(entries) + bundle_pad + export0 + export1


class TestUnrealZenAsset(unittest.TestCase):
    def test_patch_fstring_length_change_and_ascii_to_utf16(self) -> None:
        from engines.unreal.zen_asset import (
            extract_zen_fstring_table,
            parse_zen_header,
            patch_zen_fstring_table,
        )

        export0 = (
            b"\x01\x02\x03\x04"
            + _fstr("Start Game")
            + _fstr("ゲーム開始")
            + _fstr("Spiel starten")
            + b"\xAA\xBB"
        )
        export1 = b"\xDE\xAD\xBE\xEF"
        asset = _build_synthetic_zen_asset(export0, export1)

        hdr = parse_zen_header(asset)
        self.assertIsNotNone(hdr)
        assert hdr is not None
        self.assertEqual(len(hdr.exports), 2)
        self.assertEqual(hdr.exports[0].cooked_serial_size, len(export0))

        rows = extract_zen_fstring_table(asset, "Game/Content/Text/DA_LocalizeTextData_UI.uasset")
        self.assertEqual([r.source for r in rows], ["Start Game", "ゲーム開始", "Spiel starten"])

        new_text = "Selamat datang — uji panjang teks!"
        patched, count = patch_zen_fstring_table(asset, {rows[0].byte_offset: new_text}, partial=True)
        self.assertEqual(count, 1)

        delta = len(_fstr(new_text)) - len(_fstr("Start Game"))
        hdr2 = parse_zen_header(patched)
        assert hdr2 is not None
        self.assertEqual(hdr2.exports[0].cooked_serial_size, len(export0) + delta)
        self.assertEqual(hdr2.exports[1].cooked_serial_offset, hdr.exports[1].cooked_serial_offset + delta)
        self.assertEqual(hdr2.exports[1].cooked_serial_size, len(export1))

        # Re-extract verifies updated UTF-16LE string and untouched following strings + tail bytes
        rows2 = extract_zen_fstring_table(patched, "Game/Content/Text/DA_LocalizeTextData_UI.uasset")
        self.assertEqual([r.source for r in rows2], [new_text, "ゲーム開始", "Spiel starten"])
        self.assertTrue(patched.endswith(b"\xAA\xBB\xDE\xAD\xBE\xEF"))

    def test_patch_partial_skips_empty_translations(self) -> None:
        from engines.unreal.zen_asset import extract_zen_fstring_table, patch_zen_fstring_table

        export0 = _fstr("New Game") + _fstr("Continue")
        asset = _build_synthetic_zen_asset(export0)
        rows = extract_zen_fstring_table(asset, "Game/Content/Text/DA_UI.uasset")
        self.assertEqual(len(rows), 2)

        patched, count = patch_zen_fstring_table(
            asset,
            {rows[0].byte_offset: "Permainan Baru", rows[1].byte_offset: "   "},
            partial=True,
        )
        self.assertEqual(count, 1)
        rows2 = extract_zen_fstring_table(patched, "Game/Content/Text/DA_UI.uasset")
        self.assertEqual([r.source for r in rows2], ["Permainan Baru", "Continue"])

    def test_ue58_relative_offset_and_structured_multilang_table(self) -> None:
        from engines.unreal.zen_asset import (
            extract_zen_fstring_table,
            parse_zen_header,
            patch_zen_asset_by_keys,
        )

        # Build a realistic UE5.8 ULocalizeTextData asset with:
        # - CookedSerialOffset = 0 (relative to HeaderSize)
        # - 2-byte root unversioned header (0x01 0x05)
        # - Languages = ["ja", "en", "fr"]
        # - 2 rows with 2-byte row header (0x00 0x05), Key, and 3 Texts
        # - 4-byte export trailer (0x00000000) + 4-byte PACKAGE_FILE_TAG (c1 83 2a 9e)
        payload = bytearray()
        payload.extend(b"\x01\x05")
        payload.extend(struct.pack("<i", 3))
        for lang in ("ja", "en", "fr"):
            payload.extend(_fstr(lang))
        payload.extend(struct.pack("<i", 2))
        # Row 0
        payload.extend(b"\x00\x05")
        payload.extend(_fstr("SYS_05BTN_ING_000"))
        payload.extend(struct.pack("<i", 3))
        payload.extend(_fstr("チェンジ"))
        payload.extend(_fstr("Change"))
        payload.extend(_fstr("Changement"))
        # Row 1
        payload.extend(b"\x00\x05")
        payload.extend(_fstr("SYS_05BTN_ING_001"))
        payload.extend(struct.pack("<i", 3))
        payload.extend(_fstr("これで勝負"))
        payload.extend(_fstr("Lock In"))
        payload.extend(_fstr("Jouer ce shot"))
        payload.extend(b"\x00\x00\x00\x00")  # in-export trailer

        summary_size = 52
        export_map_offset = summary_size
        export_bundle_offset = export_map_offset + 72
        header_size = export_bundle_offset + 16
        summary = struct.pack(
            "<IIQIIiiiiiii",
            0,
            header_size,
            0,
            0x80002200,
            header_size + 100,
            export_map_offset,
            export_map_offset,
            export_map_offset,
            export_bundle_offset,
            header_size,
            header_size,
            header_size,
        )
        e0 = bytearray(72)
        struct.pack_into("<QQ", e0, 0, 0, len(payload))  # relative CookedSerialOffset = 0!
        eof_tag = bytes.fromhex("c1832a9e")
        asset = summary + bytes(e0) + (b"\x00" * 16) + bytes(payload) + eof_tag

        hdr = parse_zen_header(asset)
        self.assertIsNotNone(hdr)
        assert hdr is not None
        self.assertTrue(hdr.offsets_relative_to_header)
        self.assertEqual(hdr.exports[0].file_offset, header_size)
        self.assertEqual(hdr.exports[0].cooked_serial_size, len(payload))

        rows = extract_zen_fstring_table(
            asset,
            "Game/Content/Bacchus/Text/DA_LocalizeTextData_UI.uasset",
            source_locale="en",
        )
        self.assertEqual([(r.key, r.source) for r in rows], [
            ("SYS_05BTN_ING_000", "Change"),
            ("SYS_05BTN_ING_001", "Lock In"),
        ])

        new_text = "Ganti — Sekarang!"
        patched, count = patch_zen_asset_by_keys(
            asset,
            "Game/Content/Bacchus/Text/DA_LocalizeTextData_UI.uasset",
            {"SYS_05BTN_ING_000": new_text, "SYS_05BTN_ING_001": ""},
            partial=True,
            source_locale="en",
        )
        self.assertEqual(count, 1)
        self.assertTrue(patched.endswith(eof_tag))

        delta = len(_fstr(new_text)) - len(_fstr("Change"))
        hdr2 = parse_zen_header(patched)
        assert hdr2 is not None
        self.assertEqual(hdr2.exports[0].cooked_serial_size, len(payload) + delta)

        # Verify patched EN text AND untouched JA/FR languages
        rows_en = extract_zen_fstring_table(patched, "DA_LocalizeTextData_UI.uasset", source_locale="en")
        rows_ja = extract_zen_fstring_table(patched, "DA_LocalizeTextData_UI.uasset", source_locale="ja")
        rows_fr = extract_zen_fstring_table(patched, "DA_LocalizeTextData_UI.uasset", source_locale="fr")
        self.assertEqual([r.source for r in rows_en], [new_text, "Lock In"])
        self.assertEqual([r.source for r in rows_ja], ["チェンジ", "これで勝負"])
        self.assertEqual([r.source for r in rows_fr], ["Changement", "Jouer ce shot"])

        # Test appending a brand-new 4th language ('id') + extra button label row without touching EN/JA/FR
        from engines.unreal.zen_asset import append_language_to_zen_multilang_table, parse_zen_multilang_table

        appended, app_count = append_language_to_zen_multilang_table(
            asset,
            target_locale="id",
            translations={"SYS_05BTN_ING_000": "Ganti — Sekarang!", "SYS_05BTN_ING_001": ""},
            source_locale="en",
            partial=True,
            extra_rows=[("SYS_05BTN_LNG_150", "Bahasa Indonesia")],
        )
        self.assertEqual(app_count, 1)
        self.assertTrue(appended.endswith(eof_tag))

        ml_after = parse_zen_multilang_table(appended)
        self.assertIsNotNone(ml_after)
        assert ml_after is not None
        self.assertEqual(ml_after.languages, ["ja", "en", "fr", "id"])
        self.assertEqual(len(ml_after.rows), 3)
        # Original EN remains untouched!
        en_after = extract_zen_fstring_table(appended, "DA_LocalizeTextData_UI.uasset", source_locale="en")
        id_after = extract_zen_fstring_table(appended, "DA_LocalizeTextData_UI.uasset", source_locale="id")
        self.assertEqual([(r.key, r.source) for r in en_after], [
            ("SYS_05BTN_ING_000", "Change"),
            ("SYS_05BTN_ING_001", "Lock In"),
            ("SYS_05BTN_LNG_150", "Bahasa Indonesia"),
        ])
        self.assertEqual([(r.key, r.source) for r in id_after], [
            ("SYS_05BTN_ING_000", "Ganti — Sekarang!"),
            ("SYS_05BTN_ING_001", "Lock In"),
            ("SYS_05BTN_LNG_150", "Bahasa Indonesia"),
        ])
        hdr3 = parse_zen_header(appended)
        assert hdr3 is not None
        self.assertEqual(hdr3.exports[0].cooked_serial_size, len(appended) - hdr3.header_size - len(eof_tag))


if __name__ == "__main__":
    unittest.main()
