import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

_ENV_LUCASYSTEM_DIR = os.environ.get("LOC_TEST_LUCASYSTEM_DIR", "").strip()
_LIVE_LUCASYSTEM_DIR = Path(_ENV_LUCASYSTEM_DIR) if _ENV_LUCASYSTEM_DIR else None


def _make_minimal_lucasystem_pak(entries: dict[str, bytes]) -> bytes:
    names = list(entries.keys())
    name_blob = b"\x00".join(n.encode("utf-8") for n in names) + b"\x00"
    entry_table_start = 0x2C
    names_start = entry_table_start + len(names) * 8
    names_end = names_start + len(name_blob)
    pad_hdr = (4 - (names_end % 4)) % 4
    data_start = names_end + pad_hdr

    payloads = bytearray()
    meta_entries: list[tuple[int, int]] = []
    for name in names:
        raw = entries[name]
        off_abs = data_start + len(payloads)
        assert off_abs % 4 == 0
        meta_entries.append((off_abs // 4, len(raw)))
        payloads.extend(raw)
        rem = len(raw) % 4
        if rem:
            payloads.extend(b"\x00" * (4 - rem))

    hdr = bytearray(0x2C)
    struct.pack_into("<4I", hdr, 0, data_start, len(names), 1, 4)
    hdr[0x20:0x24] = b"\x01\x06\x0b\x08"
    struct.pack_into("<II", hdr, 0x24, names_end, names_start)

    table = bytearray()
    for off_div4, sz in meta_entries:
        table.extend(struct.pack("<II", off_div4, sz))

    return bytes(hdr) + bytes(table) + name_blob + (b"\x00" * pad_hdr) + bytes(payloads)


class TestLucaSystemDetectorAndQA(unittest.TestCase):
    def test_detect_engine_synthetic_lucasystem(self):
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            game_root = Path(tmp) / "Wrapper" / "SummerPockets"
            files_dir = game_root / "files"
            files_dir.mkdir(parents=True)
            (game_root / "Game.exe").write_bytes(b"MZ" + b"\x00" * 62)
            (files_dir / "SCRIPT.PAK").write_bytes(
                _make_minimal_lucasystem_pak({"10_intro": b"\x04\x00\x00\x00"})
            )
            (files_dir / "PARAM.PAK").write_bytes(
                _make_minimal_lucasystem_pak({"_var": b"\x00\x00\x00\x00"})
            )

            info = detect_engine(str(Path(tmp)))
            self.assertEqual(info["engine"], "lucasystem")
            self.assertEqual(info["tag_profile"], "lucasystem")
            self.assertIn("files/SCRIPT.PAK", info["script_candidates"])
            self.assertIn("files/PARAM.PAK", info["script_candidates"])

    @unittest.skipUnless(
        _LIVE_LUCASYSTEM_DIR is not None and _LIVE_LUCASYSTEM_DIR.exists(),
        "Set LOC_TEST_LUCASYSTEM_DIR to run optional live LucaSystem PAK test",
    )
    def test_detect_real_lucasystem_readonly(self):
        from core.detector import detect_engine

        assert _LIVE_LUCASYSTEM_DIR is not None
        info = detect_engine(str(_LIVE_LUCASYSTEM_DIR))
        self.assertEqual(info["engine"], "lucasystem")
        self.assertEqual(info["tag_profile"], "lucasystem")
        self.assertIn("files/SCRIPT.PAK", info["script_candidates"])

    def test_qa_lucasystem_profile_preserves_speaker_and_choice_markers(self):
        from core.qa import validate_entry

        ok_errs = validate_entry(
            "k1",
            "@Ferry Announcement@\u275dWe will arrive shortly.\u275e",
            "@Pengumuman Feri@\u275dKami akan segera tiba.\u275e",
            profile="lucasystem",
        )
        self.assertEqual(ok_errs, [])

        ok_choice = validate_entry(
            "k2",
            "Choice A$dChoice B$dChoice C",
            "Pilihan A$dPilihan B$dPilihan C",
            profile="lucasystem",
        )
        self.assertEqual(ok_choice, [])

        missing_at = validate_entry(
            "k3",
            "@Hairi@\u275dHello!\u275e",
            "Hairi: Halo!",
            profile="lucasystem",
        )
        self.assertTrue(missing_at)

        missing_choice_sep = validate_entry(
            "k4",
            "Choice A$dChoice B",
            "Pilihan A / Pilihan B",
            profile="lucasystem",
        )
        self.assertTrue(missing_choice_sep)


def _make_cmd(op: int, body: bytes) -> bytes:
    clen = 3 + len(body)
    raw = struct.pack("<HB", clen, op) + body
    if clen % 2 == 1:
        raw += b"\x00"
    return raw


def _make_say_cmd(lineno: int, jp: str, en: str, zh: str) -> bytes:
    jp_b = jp.encode("utf-16-le") + b"\x00\x00"
    en_b = en.encode("utf-8")
    zh_b = zh.encode("utf-16-le")
    body = (
        struct.pack("<BHI", 0x03, lineno, 0)
        + b"\x01\x00"
        + struct.pack("<H", len(jp))
        + jp_b
        + struct.pack("<h", -len(en_b))
        + en_b
        + b"\x00"
        + struct.pack("<H", len(zh))
        + zh_b
    )
    return _make_cmd(0x24, body)


def _make_select_cmd(lineno: int, jp: str, en: str, zh: str) -> bytes:
    jp_b = jp.encode("utf-16-le") + b"\x00\x00"
    en_b = en.encode("utf-16-le") + b"\x00\x00"
    zh_b = zh.encode("utf-16-le") + b"\x00\x00"
    prefix = struct.pack("<BH", 0x01, lineno) + b"\x71\x17\x00\x00\x00\x00\x00\x40"
    body = (
        prefix
        + struct.pack("<H", len(jp))
        + jp_b
        + struct.pack("<H", len(en))
        + en_b
        + struct.pack("<H", len(zh))
        + zh_b
        + b"\x00\x00\x04\x00"
    )
    return _make_cmd(0x28, body)


def _make_varstr_cmd(script_name: str, var_id: int, jp: str, en: str, zh: str) -> bytes:
    sn_b = script_name.encode("utf-8")
    jp_b = jp.encode("utf-16-le") + b"\x00\x00"
    en_b = en.encode("utf-16-le") + b"\x00\x00"
    zh_b = zh.encode("utf-16-le") + b"\x00\x00"
    body = (
        b"\x01\x00\x00"
        + struct.pack("<h", -len(sn_b))
        + sn_b
        + b"\x00"
        + struct.pack("<H", var_id)
        + struct.pack("<H", len(jp))
        + jp_b
        + struct.pack("<H", len(en))
        + en_b
        + struct.pack("<H", len(zh))
        + zh_b
    )
    return _make_cmd(0x1D, body)


class TestLucaSystemPakBytecodeAndAdapter(unittest.TestCase):
    def test_pak_xxh64_and_roundtrip_synthetic(self):
        from engines.lucasystem.pak import pack_pak, unpack_pak, xxh64

        self.assertEqual(xxh64(b""), bytes.fromhex("99e9d85137db46ef"))
        entries = {"00_flow": b"\x08\x00\x0f\x00\x00\x00\x00\x00", "10_intro": b"\x04\x00\x00\x00"}
        raw_pak = pack_pak(entries)
        parsed = unpack_pak(raw_pak)
        self.assertEqual([e.name for e in parsed.entries], ["00_flow", "10_intro"])
        for e in parsed.entries:
            self.assertEqual(e.data, entries[e.name])
            self.assertEqual(e.xxh64, xxh64(e.data))

        rebuilt = pack_pak({e.name: e.data for e in parsed.entries}, header=parsed.header)
        self.assertEqual(raw_pak, rebuilt)

    def test_bytecode_extract_relocate_and_partial_build_synthetic(self):
        from engines.lucasystem.adapter import LucaSystemAdapter
        from engines.lucasystem.pak import pack_pak, unpack_pak
        from engines.registry import get_adapter

        adapter = get_adapter("lucasystem")
        self.assertIsInstance(adapter, LucaSystemAdapter)

        # Build 2 scripts with intra-script jumps (0x0f, 0x11, 0x13) and cross-script jumps (0x15, 0x16)
        say1 = _make_say_cmd(10, "こんにちは", "@Hairi@\u275dHello!\u275e", "你好")
        say2 = _make_say_cmd(20, "はい", "Second line.", "第二行")
        sel1 = _make_select_cmd(30, "選ぶA$d選ぶB", "Choice A$dChoice B", "选择A$d选择B")
        target_in_intro = len(say1) + len(say2) + len(sel1)
        say3 = _make_say_cmd(40, "ジャンプ先", "Jumped destination!", "跳转目标")

        # Put IF (0x13) -> say3, and JUMP (0x0f) -> say3 before say2? Wait: put IF at offset 0 jumping forward!
        expr = b"(#6001==0)"
        dummy_if = _make_cmd(0x13, b"\x01\x05\x00" + struct.pack("<h", -len(expr)) + expr + b"\x00" + struct.pack("<I", 0))
        if_len = len(dummy_if)
        dummy_jmp = _make_cmd(0x0F, struct.pack("<BHI", 1, 6, 0))
        jmp_len = len(dummy_jmp)
        dummy_call = _make_cmd(0x11, struct.pack("<BHHI", 1, 7, 11, 0))
        call_len = len(dummy_call)

        say3_off = if_len + jmp_len + call_len + len(say1) + len(say2) + len(sel1)
        real_if = _make_cmd(0x13, b"\x01\x05\x00" + struct.pack("<h", -len(expr)) + expr + b"\x00" + struct.pack("<I", say3_off))
        real_jmp = _make_cmd(0x0F, struct.pack("<BHI", 1, 6, say3_off))
        real_call = _make_cmd(0x11, struct.pack("<BHHI", 1, 7, 11, say3_off))
        intro_bytes = real_if + real_jmp + real_call + say1 + say2 + sel1 + say3

        # Script 00_flow uses 0x15 & 0x16 jumping directly to say3_off inside 10_intro
        tn = b"10_intro"
        far_goto = _make_cmd(0x15, b"\x01\x01\x00" + struct.pack("<h", -len(tn)) + tn + b"\x00" + struct.pack("<I", say3_off))
        far_call = _make_cmd(0x16, b"\x01\x02\x00\x00\x00" + struct.pack("<h", -len(tn)) + tn + b"\x00" + struct.pack("<I", say3_off))
        flow_bytes = far_goto + far_call

        varstr_bytes = _make_varstr_cmd("10_intro", 202, "プロローグ", "Prologue - July 25th", "序章")

        script_pak = pack_pak({
            "00_flow": flow_bytes,
            "10_intro": intro_bytes,
            "_varstr": varstr_bytes,
        })
        param_pak = pack_pak({"_var": b"\x00\x00\x00\x00"})

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "Game"
            proj_dir = tmp_path / "Project"
            (game_dir / "files").mkdir(parents=True)
            (proj_dir / "data").mkdir(parents=True)
            (game_dir / "SummerPocketsRB.exe").write_bytes(b"MZ" + b"\x00" * 62)
            (game_dir / "files" / "SCRIPT.PAK").write_bytes(script_pak)
            (game_dir / "files" / "PARAM.PAK").write_bytes(param_pak)

            probe = adapter.probe(game_dir)
            self.assertEqual(probe["script_count"], 3)

            extracted = adapter.extract(game_dir, proj_dir)
            self.assertEqual(len(extracted), 5)  # say1, say2, sel1, say3, _varstr

            # Translate ONLY say1 (longer Indonesian string!), leave say2/sel1/say3/_varstr empty for partial build
            from core.schema import read_master_tsv, write_master_tsv
            rows = read_master_tsv(proj_dir / "data" / "master_en.tsv")
            for row in rows:
                if "@Hairi@" in row["source"]:
                    row["target"] = "@Hairi@\u275dHalo semuanya, selamat datang di Pulau Torishiro yang sangat indah!\u275e"
            write_master_tsv(proj_dir / "data" / "id.tsv", rows, schema="canonical")

            mappings = adapter.build(game_dir, proj_dir, partial=True)
            self.assertEqual(len(mappings), 1)
            built_pak_path = proj_dir / mappings[0][0]
            self.assertTrue(built_pak_path.is_file())

            rebuilt = unpack_pak(built_pak_path.read_bytes())
            entry_map = {e.name: e.data for e in rebuilt.entries}
            new_intro = entry_map["10_intro"]
            new_flow = entry_map["00_flow"]

            # Walk new_intro to find command with lineno==40 (say3)
            p = 0
            new_say3_cmd_off = None
            while p + 3 <= len(new_intro):
                cl = struct.unpack_from("<H", new_intro, p)[0]
                if new_intro[p + 2] == 0x24 and b"Jumped destination!" in new_intro[p:p+cl]:
                    new_say3_cmd_off = p
                    break
                p += cl + (cl & 1)
            self.assertIsNotNone(new_say3_cmd_off)
            self.assertGreater(new_say3_cmd_off, say3_off)

            # Check 0x13, 0x0f, 0x11 inside new_intro
            p0 = 0
            c0 = struct.unpack_from("<H", new_intro, p0)[0]
            self.assertEqual(struct.unpack_from("<I", new_intro, p0 + c0 - 4)[0], new_say3_cmd_off)
            p1 = p0 + c0 + (c0 & 1)
            c1 = struct.unpack_from("<H", new_intro, p1)[0]
            self.assertEqual(struct.unpack_from("<I", new_intro, p1 + 6)[0], new_say3_cmd_off)
            p2 = p1 + c1 + (c1 & 1)
            c2 = struct.unpack_from("<H", new_intro, p2)[0]
            self.assertEqual(struct.unpack_from("<I", new_intro, p2 + 8)[0], new_say3_cmd_off)

            # Check 0x15 & 0x16 inside new_flow
            f0 = 0
            fc0 = struct.unpack_from("<H", new_flow, f0)[0]
            self.assertEqual(struct.unpack_from("<I", new_flow, f0 + fc0 - 4)[0], new_say3_cmd_off)
            f1 = f0 + fc0 + (fc0 & 1)
            fc1 = struct.unpack_from("<H", new_flow, f1)[0]
            self.assertEqual(struct.unpack_from("<I", new_flow, f1 + fc1 - 4)[0], new_say3_cmd_off)

            # Partial build MUST reject partial=False when 4 entries are empty
            with self.assertRaises(ValueError):
                adapter.build(game_dir, proj_dir, partial=False)

            # Simulate deployed .bak + modified live SCRIPT.PAK; extract/build must read pristine .bak
            (game_dir / "files" / "SCRIPT.PAK.bak").write_bytes(script_pak)
            (game_dir / "files" / "SCRIPT.PAK").write_bytes(built_pak_path.read_bytes())
            reextracted = adapter.extract(game_dir, proj_dir)
            self.assertEqual(reextracted[0]["source"], "@Hairi@\u275dHello!\u275e")
            rebuilt_from_bak = adapter.build(game_dir, proj_dir, partial=True)
            self.assertEqual(len(rebuilt_from_bak), 1)
            self.assertIn("replaced=1,", (proj_dir / "build" / "lucasystem_audit.txt").read_text(encoding="utf-8"))

    @unittest.skipUnless(
        _LIVE_LUCASYSTEM_DIR is not None and _LIVE_LUCASYSTEM_DIR.exists(),
        "Set LOC_TEST_LUCASYSTEM_DIR to run optional live SCRIPT.PAK stress test",
    )
    def test_real_script_pak_identity_and_stress_relocation(self):
        import hashlib
        from engines.lucasystem.bytecode import (
            extract_pak_strings,
            rebuild_and_relocate_pak_scripts,
        )
        from engines.lucasystem.pak import pack_pak, unpack_pak

        assert _LIVE_LUCASYSTEM_DIR is not None
        cand_dirs = [
            _LIVE_LUCASYSTEM_DIR / "files",
            *sorted(_LIVE_LUCASYSTEM_DIR.glob("*/files")),
        ]
        files_dir = next((d for d in cand_dirs if (d / "SCRIPT.PAK").is_file()), None)
        if files_dir is None:
            self.skipTest("SCRIPT.PAK not found under LOC_TEST_LUCASYSTEM_DIR")
        bak_path = files_dir / "SCRIPT.PAK.bak"
        pak_path = bak_path if bak_path.is_file() else (files_dir / "SCRIPT.PAK")
        raw = pak_path.read_bytes()
        parsed = unpack_pak(raw)
        repacked = pack_pak(
            {e.name: e.data for e in parsed.entries},
            header=parsed.header,
        )
        self.assertEqual(
            hashlib.sha256(repacked).hexdigest(),
            hashlib.sha256(raw).hexdigest(),
            "Identity PAK repack must match original SCRIPT.PAK byte-for-byte",
        )

        # Stress test: lengthen EVERY extracted entry by +25 bytes and verify 100% jump relocation invariant
        extracted = extract_pak_strings(parsed)
        self.assertGreater(len(extracted), 100)
        translations = {
            row["key"]: f"{row['source']} [ID+PAD+SHIFT_TEST_0123]"
            for row in extracted
        }
        new_scripts, audit = rebuild_and_relocate_pak_scripts(parsed, translations)
        self.assertGreater(audit["jumps_verified"], 0)
        self.assertEqual(audit["jumps_failed"], 0)
        self.assertEqual(len(new_scripts), len(parsed.entries))

    def test_say_en_scanner_handles_overlapping_null_traps(self):
        from engines.lucasystem.bytecode import _find_say_en_span

        # Case 1: triple-null before neg_len (e.g. JP ends with ASCII 'S' -> 53 00 + 00 00)
        en1 = "@Shiroha@$S056 \u275dDosukoi!\u275e $S000"
        en1_b = en1.encode("utf-8")
        body1 = (
            b"\x03\x10\x00\x00\x00\x00\x00\x00\x00\x00"
            + b"S\x00\x00\x00"
            + struct.pack("<h", -len(en1_b))
            + en1_b
            + b"\x00\x00"
        )
        span1 = _find_say_en_span(body1)
        self.assertIsNotNone(span1)
        self.assertEqual(span1[2], en1)

        # Case 2: preceding \x00\x00 + false high-bit header whose non-overlapping match
        # would swallow the first null byte of the real English delimiter
        en2 = "A bus passed by me earlier."
        en2_b = en2.encode("utf-8")
        body2 = (
            b"\x03\x20\x00\x00\x00\x00\x00\x00"
            + b"\x00\x00\x80\xff" + b"JP\x02\x30"
            + b"\x00\x00"
            + struct.pack("<h", -len(en2_b))
            + en2_b
            + b"\x00\x00"
        )
        span2 = _find_say_en_span(body2)
        self.assertIsNotNone(span2)
        self.assertEqual(span2[2], en2)

    def test_exe_patcher_bounds_guards_and_idempotency(self):
        import json
        from engines.lucasystem.exe_patcher import patch_exe_bytes
        from engines.lucasystem.adapter import LucaSystemAdapter
        from engines.lucasystem.pak import pack_pak

        fake_exe = (
            b"MZ" + b"\x00" * 14
            + b"English\x00"                # offset 0x10, cap=7
            + b"Long ago.\x00\x00\x00\x00\x00\x00\x00"  # offset 0x18, cap=15
            + b"$A1Quit?\x00\x00\x00\x00"   # offset 0x28, cap=11
            + b"TAIL"
        )
        entries = [
            {"offset": "0x10", "max_bytes": 7, "source": "English", "target": "B. Indo"},
            {"offset": "0x18", "max_bytes": 15, "source": "Long ago.", "target": "Dahulu kala."},
            {"offset": "0x28", "max_bytes": 11, "source": "$A1Quit?", "target": "$A1Keluar?"},
        ]
        patched, audit = patch_exe_bytes(fake_exe, entries)
        self.assertEqual(len(patched), len(fake_exe))
        self.assertEqual(audit["entries_patched"], 3)
        self.assertEqual(patched[0x10:0x18], b"B. Indo\x00")
        self.assertEqual(patched[0x18:0x28], b"Dahulu kala.\x00\x00\x00\x00")
        self.assertEqual(patched[0x28:0x34], b"$A1Keluar?\x00\x00")
        self.assertEqual(patched[0x34:], b"TAIL")

        # Overflow beyond max_bytes MUST raise
        with self.assertRaises(ValueError):
            patch_exe_bytes(fake_exe, [
                {"offset": "0x10", "max_bytes": 7, "source": "English", "target": "Indonesia"}
            ])
        # Non-zero byte in claimed padding MUST raise
        with self.assertRaises(ValueError):
            patch_exe_bytes(fake_exe, [
                {"offset": "0x10", "max_bytes": 9, "source": "English", "target": "Indonesia"}
            ])
        # Format/LucaSystem tag mismatch MUST raise
        with self.assertRaises(ValueError):
            patch_exe_bytes(fake_exe, [
                {"offset": "0x28", "max_bytes": 11, "source": "$A1Quit?", "target": "Keluar?"}
            ])

        # Adapter build must prefer pristine .exe.bak when deployed
        say1 = _make_say_cmd(10, "こんにちは", "@Hairi@\u275dHello!\u275e", "你好")
        script_pak = pack_pak({"10_intro": say1})
        adapter = LucaSystemAdapter()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "Game"
            proj_dir = tmp_path / "Project"
            (game_dir / "files").mkdir(parents=True)
            (proj_dir / "data").mkdir(parents=True)
            (game_dir / "files" / "SCRIPT.PAK").write_bytes(script_pak)
            (game_dir / "SummerPocketsRB.exe.bak").write_bytes(fake_exe)
            (game_dir / "SummerPocketsRB.exe").write_bytes(patched)  # already patched live EXE
            (proj_dir / "data" / "exe_strings.json").write_text(
                json.dumps({"exe_name": "SummerPocketsRB.exe", "entries": entries}),
                encoding="utf-8",
            )
            adapter.extract(game_dir, proj_dir)
            from core.schema import read_master_tsv, write_master_tsv
            rows = read_master_tsv(proj_dir / "data" / "master_en.tsv")
            rows[0]["target"] = "@Hairi@\u275dHalo!\u275e"
            write_master_tsv(proj_dir / "data" / "id.tsv", rows, schema="canonical")
            mappings = adapter.build(game_dir, proj_dir, partial=False)
            self.assertEqual(len(mappings), 2)
            self.assertEqual(mappings[1], ("build/SummerPocketsRB.exe", "SummerPocketsRB.exe"))
            self.assertEqual((proj_dir / "build" / "SummerPocketsRB.exe").read_bytes(), patched)

    def test_image_pak_cz1_lossless_roundtrip_and_real_parts_identity(self):
        import hashlib
        from PIL import Image
        from engines.lucasystem.image_pak import (
            Cz1Meta,
            decode_cz1,
            encode_cz1,
            pack_image_pak,
            unpack_image_pak,
        )

        # Synthetic 32bpp RGBA CZ1 lossless round-trip
        img32 = Image.new("RGBA", (32, 16), (0, 173, 190, 255))
        for x in range(32):
            img32.putpixel((x, x % 16), (255, 255, 255, 255))
        hdr32 = b"CZ1\x00" + struct.pack("<IHHHH", 28, 32, 16, 32, 4) + b"\x00" * 12
        meta32 = Cz1Meta(raw_header=hdr32, width=32, height=16, bpp=32, colorblock=4, palette=None)
        cz32 = encode_cz1(img32, meta32)
        dec32, dec_meta32 = decode_cz1(cz32)
        self.assertEqual(dec_meta32.bpp, 32)
        self.assertEqual(dec32.tobytes(), img32.tobytes())

        # Synthetic 8bpp indexed CZ1 lossless round-trip
        palette = bytearray(1024)
        palette[0:4] = bytes((0, 0, 0, 0))
        palette[4:8] = bytes((255, 255, 255, 255))
        palette[8:12] = bytes((0, 173, 190, 255))
        img8 = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        img8.putpixel((1, 1), (255, 255, 255, 255))
        img8.putpixel((2, 2), (0, 173, 190, 255))
        hdr8 = b"CZ1\x00" + struct.pack("<IHHHH", 28, 16, 16, 8, 4) + b"\x00" * 12
        meta8 = Cz1Meta(raw_header=hdr8, width=16, height=16, bpp=8, colorblock=4, palette=bytes(palette))
        cz8 = encode_cz1(img8, meta8)
        dec8, dec_meta8 = decode_cz1(cz8)
        self.assertEqual(dec_meta8.bpp, 8)
        self.assertEqual(dec8.tobytes(), img8.tobytes())

        # Optional real image PAK identity round-trip
        if _LIVE_LUCASYSTEM_DIR is not None and _LIVE_LUCASYSTEM_DIR.exists():
            cand_imgs = [
                _LIVE_LUCASYSTEM_DIR / "files" / "image",
                *sorted(_LIVE_LUCASYSTEM_DIR.glob("*/files/image")),
            ]
            img_dir = next((d for d in cand_imgs if (d / "PARTS.PAK").is_file()), None)
            if img_dir is not None:
                bak = img_dir / "PARTS.PAK.bak"
                pak_path = bak if bak.is_file() else (img_dir / "PARTS.PAK")
                raw = pak_path.read_bytes()
                parsed = unpack_image_pak(raw)
                repacked = pack_image_pak(parsed)
                self.assertEqual(
                    hashlib.sha256(repacked).hexdigest(),
                    hashlib.sha256(raw).hexdigest(),
                )


if __name__ == "__main__":
    unittest.main()

