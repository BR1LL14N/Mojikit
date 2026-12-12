import importlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


class TestWorkspaceLayoutSmoke(unittest.TestCase):
    def test_core_and_engines_importable(self):
        core_mod = importlib.import_module("core")
        engines_mod = importlib.import_module("engines")
        self.assertTrue(hasattr(core_mod, "__version__"))
        self.assertEqual(core_mod.__version__, "0.1.0")
        self.assertIsNotNone(engines_mod)

    def test_loc_cli_help_exits_zero(self):
        loc_path = WORKSPACE_ROOT / "loc.py"
        self.assertTrue(loc_path.is_file(), f"Missing {loc_path}")
        res = subprocess.run(
            [sys.executable, "-B", str(loc_path), "--help"],
            cwd=str(WORKSPACE_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr + res.stdout)
        self.assertIn("usage:", res.stdout.lower())

    def test_scan_and_probe_synthetic_project_end_to_end(self):
        loc_path = WORKSPACE_ROOT / "loc.py"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "SampleGame"
            (game_dir / "www" / "data").mkdir(parents=True)
            (game_dir / "www" / "js").mkdir(parents=True)
            (game_dir / "www" / "js" / "rpg_core.js").write_text("// mv", encoding="utf-8")
            (game_dir / "www" / "data" / "System.json").write_text(
                json.dumps({"gameTitle": "Sample RPG"}), encoding="utf-8"
            )
            games_root = tmp_path / "games"

            res_scan = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(loc_path),
                    "--games-root",
                    str(games_root),
                    "scan",
                    str(game_dir),
                    "--slug",
                    "sample-rpg",
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_scan.returncode, 0, msg=res_scan.stderr + res_scan.stdout)

            proj_dir = games_root / "sample-rpg"
            data = json.loads((proj_dir / "game.json").read_text(encoding="utf-8"))
            self.assertEqual(data["slug"], "sample-rpg")
            self.assertEqual(data["engine"], "rpgmaker-mv-mz")
            self.assertEqual(data["target_locale"], "id")
            self.assertEqual(data["game_dir"], "")
            self.assertTrue((proj_dir / "research.md").is_file())
            self.assertTrue((proj_dir / data["files"]["glossary"]).is_file())

            res_probe = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(loc_path),
                    "--games-root",
                    str(games_root),
                    "probe",
                    "sample-rpg",
                ],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_probe.returncode, 0, msg=res_probe.stderr + res_probe.stdout)
            self.assertIn("Probe [sample-rpg (rpgmaker-mv-mz)]", res_probe.stdout)


if __name__ == "__main__":
    unittest.main()
