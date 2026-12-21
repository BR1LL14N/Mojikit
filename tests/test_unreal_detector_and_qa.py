"""Unit tests for Unreal Engine 4/5 detection, wrapper resolution, and QA tag profile."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


def _write_minimal_pe(path: Path, machine: int = 0x8664) -> None:
    pe_offset = 0x80
    buf = bytearray(pe_offset + 6)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, pe_offset)
    buf[pe_offset : pe_offset + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, pe_offset + 4, machine)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(buf))


def _touch(path: Path, content: bytes = b"") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


class TestUnrealDetectorAndQa(unittest.TestCase):
    def test_detect_unreal_direct_root(self) -> None:
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "MyUnrealGame"
            _write_minimal_pe(root / "MyUnrealGame.exe", 0x8664)
            (root / "Engine" / "Binaries" / "Win64").mkdir(parents=True)
            _touch(root / "MyUnrealGame" / "Content" / "Paks" / "MyUnrealGame-Windows.pak")
            _touch(root / "MyUnrealGame" / "Content" / "Paks" / "MyUnrealGame-Windows.utoc")
            _touch(root / "MyUnrealGame" / "Content" / "Paks" / "MyUnrealGame-Windows.ucas")
            _touch(root / "MyUnrealGame" / "Content" / "Fonts" / "Main.ufont")

            info = detect_engine(str(root))
            self.assertEqual(info["engine"], "unreal")
            self.assertEqual(info["architecture"], "x86_64")
            self.assertEqual(info["tag_profile"], "unreal")
            self.assertEqual(info["title"], "MyUnrealGame")
            self.assertEqual(Path(info["game_dir"]), root.resolve())
            self.assertIn(
                "MyUnrealGame/Content/Paks/MyUnrealGame-Windows.pak",
                info["script_candidates"],
            )
            self.assertIn(
                "MyUnrealGame/Content/Paks/MyUnrealGame-Windows.utoc",
                info["script_candidates"],
            )
            self.assertIn(
                "MyUnrealGame/Content/Fonts/Main.ufont",
                info["font_candidates"],
            )
            self.assertTrue(any("Unreal" in w for w in info["warnings"]))

    def test_detect_unreal_inside_wrapper_dir(self) -> None:
        from core.detector import detect_engine

        with tempfile.TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / "ReleaseWrapper"
            _touch(wrapper / "Read Me.txt", b"readme")
            game_root = wrapper / "COOL UNREAL GAME"
            _write_minimal_pe(game_root / "COOL_UNREAL_GAME.exe", 0x8664)
            (game_root / "Engine" / "Binaries").mkdir(parents=True)
            _touch(game_root / "COOL_UNREAL_GAME" / "Content" / "Paks" / "COOL_UNREAL_GAME-Windows.pak")

            info = detect_engine(str(wrapper))
            self.assertEqual(info["engine"], "unreal")
            self.assertEqual(Path(info["game_dir"]), game_root.resolve())
            self.assertEqual(info["tag_profile"], "unreal")

    def test_unreal_qa_tag_profile(self) -> None:
        from core.qa import TAG_PROFILES, validate_tsv_file

        self.assertIn("unreal", TAG_PROFILES)
        with tempfile.TemporaryDirectory() as tmp:
            ok_tsv = Path(tmp) / "ok.tsv"
            ok_tsv.write_text(
                "key\tcontext\tsource\ttarget\n"
                "k1\tUI\tHello {PlayerName}, you got {Count}|plural(one=item,other=items)!\tHalo {PlayerName}, kamu dapat {Count}|plural(one=item,other=items)!\n"
                "k2\tUI\t<Bold>Press {0}</> to start\t<Bold>Tekan {0}</> untuk mulai\n",
                encoding="utf-8",
            )
            report_ok = validate_tsv_file(ok_tsv, profile="unreal")
            self.assertEqual(report_ok["error_count"], 0, report_ok)

            bad_tsv = Path(tmp) / "bad.tsv"
            bad_tsv.write_text(
                "key\tcontext\tsource\ttarget\n"
                "k1\tUI\t<Bold>Press {0}</>\tTekan tombol\n",
                encoding="utf-8",
            )
            report_bad = validate_tsv_file(bad_tsv, profile="unreal")
            self.assertGreater(report_bad["error_count"], 0)


if __name__ == "__main__":
    unittest.main()
