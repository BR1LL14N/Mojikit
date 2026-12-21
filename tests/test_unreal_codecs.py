"""Unit tests for Unreal Engine pluggable block decompression codecs."""

from __future__ import annotations

import os
import sys
import unittest
import zlib
from pathlib import Path
from unittest import mock

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


class TestUnrealCodecs(unittest.TestCase):
    def test_decompress_none_passthrough(self) -> None:
        from engines.unreal.codecs import decompress_block, supported_native_methods

        self.assertIn("None", supported_native_methods())
        self.assertIn("Zlib", supported_native_methods())
        payload = b"hello unreal block"
        self.assertEqual(decompress_block(payload, len(payload), "None"), payload)
        self.assertEqual(decompress_block(payload, len(payload), ""), payload)

    def test_decompress_zlib_roundtrip(self) -> None:
        from engines.unreal.codecs import decompress_block

        payload = b"Unreal Engine localization text block! " * 12
        compressed = zlib.compress(payload)
        self.assertEqual(decompress_block(compressed, len(payload), "Zlib"), payload)

    def test_decompress_oodle_missing_raises_actionable_error(self) -> None:
        from engines.unreal.codecs import MissingCodecError, decompress_block, detect_oodle_backend

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MOJIKIT_OODLE_DLL", None)
            with mock.patch("engines.unreal.codecs._try_import_ooz", return_value=None):
                status = detect_oodle_backend(dll_path=None)
                self.assertFalse(status["available"])
                self.assertEqual(status["kind"], "none")
                with self.assertRaises(MissingCodecError) as ctx:
                    decompress_block(b"\x8c\x06\x00\x00", 16, "Oodle")
                msg = str(ctx.exception)
                self.assertIn("MOJIKIT_OODLE_DLL", msg)
                self.assertIn("oo2core", msg)

    def test_decompress_size_mismatch_raises_value_error(self) -> None:
        from engines.unreal.codecs import decompress_block

        payload = b"short"
        with self.assertRaises(ValueError):
            decompress_block(payload, 99, "None")

        compressed = zlib.compress(payload)
        with self.assertRaises(ValueError):
            decompress_block(compressed, 99, "Zlib")


if __name__ == "__main__":
    unittest.main()
