"""Optional read-only live verification test for Unreal Engine 4/5 game directories."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

_ENV_UNREAL_DIR = os.environ.get("LOC_TEST_UNREAL_DIR", "").strip()
_LIVE_UNREAL_DIR = Path(_ENV_UNREAL_DIR) if _ENV_UNREAL_DIR else None


class TestUnrealLiveOptional(unittest.TestCase):
    @unittest.skipUnless(
        _LIVE_UNREAL_DIR is not None and _LIVE_UNREAL_DIR.is_dir(),
        "Set LOC_TEST_UNREAL_DIR to run optional live Unreal Engine read-only probe test",
    )
    def test_detect_and_probe_live_unreal_readonly(self) -> None:
        from core.detector import detect_engine
        from engines.registry import get_adapter

        assert _LIVE_UNREAL_DIR is not None
        info = detect_engine(str(_LIVE_UNREAL_DIR))
        self.assertEqual(info["engine"], "unreal")
        self.assertEqual(info["tag_profile"], "unreal")

        adapter = get_adapter("unreal")
        probe = adapter.probe(Path(info["game_dir"]))
        self.assertEqual(probe["engine"], "unreal")
        self.assertTrue(probe["paks"] or probe["utocs"])


if __name__ == "__main__":
    unittest.main()
