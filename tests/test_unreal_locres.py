"""Unit tests for pure-Python Unreal Engine .locres (v0-v3) parser and writer."""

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
    if all(ord(c) < 0x80 for c in s):
        b = s.encode("ascii") + b"\x00"
        return struct.pack("<i", len(b)) + b
    b = (s + "\x00").encode("utf-16-le")
    return struct.pack("<i", -(len(s) + 1)) + b


class TestUnrealLocres(unittest.TestCase):
    def test_locres_v3_roundtrip_and_utf16_upgrade(self) -> None:
        from engines.unreal.locres import (
            LocresData,
            LocresEntry,
            parse_locres,
            patch_locres_bytes,
            serialize_locres,
        )

        orig = LocresData(
            version=3,
            entries=[
                LocresEntry(namespace="UI", key="PLAY", source_hash=0x11223344, text="Start Game", ns_hash=0xAA, key_hash=0xBB),
                LocresEntry(namespace="UI", key="QUIT", source_hash=0x55667788, text="Exit", ns_hash=0xAA, key_hash=0xCC),
                LocresEntry(namespace="", key="GLOBAL_OK", source_hash=0x99AABBCC, text="OK", ns_hash=0, key_hash=0xDD),
            ],
        )
        raw = serialize_locres(orig)
        parsed = parse_locres(raw)
        self.assertEqual(parsed.version, 3)
        self.assertEqual(len(parsed.entries), 3)
        self.assertEqual(parsed.entries[0].text, "Start Game")
        self.assertEqual(parsed.entries[0].source_hash, 0x11223344)
        self.assertEqual(parsed.entries[0].ns_hash, 0xAA)
        self.assertEqual(parsed.entries[0].key_hash, 0xBB)

        patched_raw, patched_count = patch_locres_bytes(
            raw,
            {
                "UI::PLAY": "Mulai Permainan — Babak 1…",
                "GLOBAL_OK": "Oke",
            },
            partial=True,
        )
        self.assertEqual(patched_count, 2)
        reparsed = parse_locres(patched_raw)
        by_key = {(e.namespace, e.key): e for e in reparsed.entries}
        self.assertEqual(by_key[("UI", "PLAY")].text, "Mulai Permainan — Babak 1…")
        self.assertEqual(by_key[("UI", "PLAY")].source_hash, 0x11223344)
        self.assertEqual(by_key[("UI", "QUIT")].text, "Exit")
        self.assertEqual(by_key[("", "GLOBAL_OK")].text, "Oke")

    def test_locres_v0_legacy_and_v1_compact_parse(self) -> None:
        from engines.unreal.locres import LOCRES_MAGIC, parse_locres

        # Legacy v0 (no magic)
        v0 = (
            struct.pack("<I", 1)
            + _fstr("Menu")
            + struct.pack("<I", 1)
            + _fstr("TITLE")
            + struct.pack("<I", 0xCAFEBABE)
            + _fstr("Legacy Title")
        )
        p0 = parse_locres(v0)
        self.assertEqual(p0.version, 0)
        self.assertEqual(len(p0.entries), 1)
        self.assertEqual(p0.entries[0].text, "Legacy Title")
        self.assertEqual(p0.entries[0].source_hash, 0xCAFEBABE)

        # Compact v1
        body = (
            struct.pack("<I", 1)
            + _fstr("Menu")
            + struct.pack("<I", 1)
            + _fstr("SUBTITLE")
            + struct.pack("<I", 0x12345678)
            + struct.pack("<i", 0)
        )
        str_off = 16 + 1 + 8 + len(body)
        str_table = struct.pack("<i", 1) + _fstr("Compact Subtitle")
        v1 = LOCRES_MAGIC + struct.pack("<Bq", 1, str_off) + body + str_table
        p1 = parse_locres(v1)
        self.assertEqual(p1.version, 1)
        self.assertEqual(p1.entries[0].text, "Compact Subtitle")

    def test_locres_partial_preserves_untranslated_source(self) -> None:
        from engines.unreal.locres import (
            LocresData,
            LocresEntry,
            parse_locres,
            patch_locres_bytes,
            serialize_locres,
        )

        raw = serialize_locres(
            LocresData(
                version=2,
                entries=[
                    LocresEntry(namespace="HUD", key="HP", source_hash=1, text="Health"),
                    LocresEntry(namespace="HUD", key="MP", source_hash=2, text="Mana"),
                ],
            )
        )
        patched, count = patch_locres_bytes(
            raw,
            {"HUD::HP": "Nyawa", "HUD::MP": "   "},
            partial=True,
        )
        self.assertEqual(count, 1)
        reparsed = parse_locres(patched)
        by_key = {e.key: e.text for e in reparsed.entries}
        self.assertEqual(by_key["HP"], "Nyawa")
        self.assertEqual(by_key["MP"], "Mana")


if __name__ == "__main__":
    unittest.main()
