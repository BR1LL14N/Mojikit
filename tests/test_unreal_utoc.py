"""Unit tests for pure-Python UE5 IoStore .utoc/.ucas (v3-v8) reader and uncompressed patch writer."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


class TestUnrealUtoc(unittest.TestCase):
    def test_write_and_read_iostore_v8_patch_roundtrip(self) -> None:
        from engines.unreal.utoc import (
            inspect_utoc,
            read_utoc_chunk,
            write_uncompressed_iostore_patch,
        )

        chunk_a_id = bytes.fromhex("0102030405060708090a0b01")
        chunk_b_id = bytes.fromhex("1112131415161718191a1b02")
        payload_a = b"SMALL_ZEN_ASSET_" * 100  # 1,600 bytes (1 block)
        payload_b = (b"LARGE_ZEN_ASSET_BLOCK_" * 4000) + b"TAIL"  # > 65536 bytes (2 blocks)

        with tempfile.TemporaryDirectory() as tmp:
            out_utoc = Path(tmp) / "Game-Windows_999_P.utoc"
            out_ucas = Path(tmp) / "Game-Windows_999_P.ucas"
            written_utoc, written_ucas = write_uncompressed_iostore_patch(
                out_utoc,
                out_ucas,
                chunks=[
                    ("MyGame/Content/Text/DA_UI.uasset", chunk_a_id, payload_a),
                    ("MyGame/Content/Text/DA_Event.uasset", chunk_b_id, payload_b),
                ],
                mount_point="../../../",
                version=8,
            )
            self.assertTrue(written_utoc.is_file())
            self.assertTrue(written_ucas.is_file())

            info = inspect_utoc(out_utoc)
            self.assertEqual(info.version, 8)
            self.assertFalse(info.encrypted)
            self.assertFalse(info.signed)
            self.assertEqual(info.mount_point, "../../../")
            self.assertEqual(
                set(info.entries.keys()),
                {
                    "MyGame/Content/Text/DA_UI.uasset",
                    "MyGame/Content/Text/DA_Event.uasset",
                },
            )
            self.assertEqual(info.entries["MyGame/Content/Text/DA_UI.uasset"].chunk_id, chunk_a_id)
            self.assertEqual(info.entries["MyGame/Content/Text/DA_Event.uasset"].chunk_id, chunk_b_id)

            self.assertEqual(read_utoc_chunk(info, "MyGame/Content/Text/DA_UI.uasset"), payload_a)
            self.assertEqual(read_utoc_chunk(info, "MyGame/Content/Text/DA_Event.uasset"), payload_b)

            # Verify UE5.8 v8 exact ChunkMetas size (24 bytes per entry) and genuine UE5 PerfectHash resolution
            from engines.unreal.utoc import hash_chunk_id_with_seed

            raw_utoc = out_utoc.read_bytes()
            (
                _ver,
                _r0,
                _r1,
                hdr_sz,
                entry_cnt,
                cb_cnt,
                cb_sz,
                cm_cnt,
                cm_len,
                _cb_blk,
                dir_sz,
                _p_cnt,
                _cid,
            ) = struct.unpack_from("<BBHIIIIIIIIIQ", raw_utoc, 16)
            seeds_cnt, _p_sz, no_hash_cnt = struct.unpack_from("<IQI", raw_utoc, 84)
            self.assertGreaterEqual(seeds_cnt, 1)
            self.assertEqual(no_hash_cnt, 0)
            after_dir = hdr_sz + entry_cnt * 22 + (seeds_cnt + no_hash_cnt) * 4 + cb_cnt * cb_sz + cm_cnt * cm_len + dir_sz
            self.assertEqual(len(raw_utoc) - after_dir, entry_cnt * 24)

            # Simulate exact UE5.8 FindChunkIndex(ChunkId) lookup for every chunk (including ContainerHeader)!
            cids = [raw_utoc[hdr_sz + i * 12 : hdr_sz + (i + 1) * 12] for i in range(entry_cnt)]
            seeds = struct.unpack_from(f"<{seeds_cnt}i", raw_utoc, hdr_sz + entry_cnt * 22)
            for expected_idx, cid12 in enumerate(cids):
                bucket = hash_chunk_id_with_seed(0, cid12) % seeds_cnt
                seed = seeds[bucket]
                self.assertNotEqual(seed, 0, "UE5 treats seed==0 as empty bucket (INDEX_NONE)")
                slot = (-seed - 1) if seed < 0 else (hash_chunk_id_with_seed(seed, cid12) % entry_cnt)
                self.assertEqual(slot, expected_idx)
                self.assertEqual(cids[slot], cid12)

            # Verify UE5.8 ContainerHeader (ChunkType=6) is emitted for ExportBundleData packages
            expected_hdr_cid = _cid.to_bytes(8, "little") + b"\x00\x00\x00\x06"
            self.assertIn(expected_hdr_cid, cids)
            self.assertEqual(entry_cnt, 3)  # 2 packages + 1 ContainerHeader (not in DirectoryIndex)
            self.assertEqual(len(info.entries), 2)

    def test_inspect_encrypted_utoc_graceful(self) -> None:
        from engines.unreal.utoc import UTOC_MAGIC, inspect_utoc, read_utoc_chunk

        with tempfile.TemporaryDirectory() as tmp:
            utoc_file = Path(tmp) / "Enc.utoc"
            ucas_file = Path(tmp) / "Enc.ucas"
            ucas_file.write_bytes(b"")

            hdr = bytearray(144)
            hdr[0:16] = UTOC_MAGIC
            struct.pack_into(
                "<BBHIIIIIIIIIQ",
                hdr,
                16,
                8,          # version
                0,
                0,
                144,        # header_size
                0,          # entry_count
                0,          # comp_block_count
                12,         # comp_block_entry_size
                0,          # comp_method_count
                32,         # comp_method_len
                65536,      # comp_block_size
                0,          # dir_index_size
                1,          # partition_count
                0x1234,     # container_id
            )
            hdr[64:80] = b"\xAA" * 16  # EncryptionKeyGuid
            hdr[80] = 0x02             # ContainerFlags = Encrypted
            utoc_file.write_bytes(bytes(hdr))

            info = inspect_utoc(utoc_file)
            self.assertTrue(info.encrypted)
            self.assertEqual(info.entries, {})
            with self.assertRaises(ValueError) as ctx:
                read_utoc_chunk(info, "MyGame/Content/Text/DA_UI.uasset")
            self.assertIn("AES", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
