"""Unit tests for pure-Python Unreal Engine .pak (v8-v12) reader and uncompressed *_P.pak writer."""

from __future__ import annotations

import hashlib
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


class TestUnrealPak(unittest.TestCase):
    def test_write_and_read_pak_v11_roundtrip(self) -> None:
        from engines.unreal.pak import inspect_pak, read_pak_entry, write_uncompressed_pak

        files = {
            "MyGame/Content/Localization/Game/en/Game.locres": b"\x0e\x14locres-payload-1",
            "MyGame/Content/Localization/Game/id/Game.locres": "Halo dunia — UE5!".encode("utf-8"),
            "MyGame/Config/DefaultGame.ini": b"[/Script/EngineSettings.GeneralProjectSettings]\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_pak = Path(tmp) / "MyGame-Windows_999_P.pak"
            written = write_uncompressed_pak(out_pak, files, mount_point="../../../", version=11)
            self.assertEqual(written, out_pak.resolve())

            info = inspect_pak(out_pak)
            self.assertEqual(info.version, 11)
            self.assertEqual(info.mount_point, "../../../")
            self.assertFalse(info.encrypted_index)
            self.assertEqual(info.entry_count, 3)
            self.assertEqual(set(info.entries.keys()), set(files.keys()))

            for rel, expected in files.items():
                actual = read_pak_entry(out_pak, rel, pak_info=info)
                self.assertEqual(actual, expected)

    def test_inspect_encrypted_pak_graceful(self) -> None:
        from engines.unreal.pak import PAK_MAGIC, inspect_pak, read_pak_entry

        with tempfile.TemporaryDirectory() as tmp:
            enc_pak = Path(tmp) / "Encrypted.pak"
            # Minimal encrypted footer: 16B GUID + 1B bEncryptedIndex=1 + magic + ver=11 + idx_off + idx_sz + 20B hash + 160B methods
            footer = (
                b"\x11" * 16
                + b"\x01"
                + struct.pack("<IIQQ", PAK_MAGIC, 11, 0, 0)
                + (b"\x00" * 20)
                + (b"\x00" * 160)
            )
            enc_pak.write_bytes(footer)

            info = inspect_pak(enc_pak)
            self.assertTrue(info.encrypted_index)
            self.assertEqual(info.version, 11)
            self.assertEqual(info.entries, {})

            with self.assertRaises(ValueError) as ctx:
                read_pak_entry(enc_pak, "Game/Content/test.locres", pak_info=info)
            self.assertIn("AES", str(ctx.exception))

    def test_read_zlib_compressed_pak_entry(self) -> None:
        from engines.unreal.pak import PAK_MAGIC, inspect_pak, read_pak_entry

        raw_payload = b"Compressed Unreal Engine Zlib payload! " * 30
        comp_payload = zlib.compress(raw_payload)
        raw_sha1 = hashlib.sha1(raw_payload).digest()

        # Build inline FPakEntry for single Zlib block (v11: relative block offsets from entry start)
        # Header size before compressed blocks: 8+8+8+4+20 = 48
        # Blocks array: 4 (count=1) + 16 (start, end) = 20
        # Flags (1) + CompBlockSize (4) = 5 -> total inline header = 73 bytes
        inline_hdr_size = 48 + 4 + 16 + 5
        inline_hdr = (
            struct.pack("<QQQI", 0, len(comp_payload), len(raw_payload), 1)
            + raw_sha1
            + struct.pack("<IQQ", 1, inline_hdr_size, inline_hdr_size + len(comp_payload))
            + struct.pack("<BI", 0, 65536)
        )
        assert len(inline_hdr) == inline_hdr_size

        data_blob = inline_hdr + comp_payload

        # Build EncodedPakEntries for 1 entry:
        # flags: offset32(31) | uncomp32(30) | size32(29) | comp_method=1(23..28) | blk_cnt=1(6..21) | blk_sz=(65536>>11)=32(0..5)
        flags = (1 << 31) | (1 << 30) | (1 << 29) | (1 << 23) | (1 << 6) | 32
        enc_entries = struct.pack("<IIII", flags, 0, len(raw_payload), len(comp_payload))

        def _fstr(s: str) -> bytes:
            b = s.encode("utf-8") + b"\x00"
            return struct.pack("<i", len(b)) + b

        # FullDirectoryIndex at offset = len(data_blob)
        fd_offset = len(data_blob)
        fd_blob = struct.pack("<i", 1) + _fstr("Game/Content/") + struct.pack("<i", 1) + _fstr("test.txt") + struct.pack("<i", 0)
        fd_hash = hashlib.sha1(fd_blob).digest()

        # PrimaryIndex
        idx_offset = fd_offset + len(fd_blob)
        primary_idx = (
            _fstr("../../../")
            + struct.pack("<i", 1)
            + struct.pack("<Qi", 0, 0)  # seed=0, no path hash idx
            + struct.pack("<iQQ", 1, fd_offset, len(fd_blob))
            + fd_hash
            + struct.pack("<i", len(enc_entries))
            + enc_entries
            + struct.pack("<i", 0)
        )
        idx_hash = hashlib.sha1(primary_idx).digest()

        methods = b"Zlib".ljust(32, b"\x00") + (b"\x00" * (4 * 32))
        footer = (
            (b"\x00" * 16)
            + b"\x00"
            + struct.pack("<IIQQ", PAK_MAGIC, 11, idx_offset, len(primary_idx))
            + idx_hash
            + methods
        )

        with tempfile.TemporaryDirectory() as tmp:
            pak_file = Path(tmp) / "ZlibTest.pak"
            pak_file.write_bytes(data_blob + fd_blob + primary_idx + footer)
            info = inspect_pak(pak_file)
            self.assertEqual(info.compression_methods, ["Zlib"])
            self.assertEqual(read_pak_entry(pak_file, "Game/Content/test.txt", pak_info=info), raw_payload)


if __name__ == "__main__":
    unittest.main()
