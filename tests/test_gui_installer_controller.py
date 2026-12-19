import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


def _make_sample_mv_project(root: Path) -> tuple[Path, Path, Path]:
    game_dir = root / "SampleGame"
    (game_dir / "www" / "data").mkdir(parents=True)
    (game_dir / "www" / "js").mkdir(parents=True)
    (game_dir / "www" / "js" / "rpg_core.js").write_text("// mv\n", encoding="utf-8")
    (game_dir / "www" / "data" / "System.json").write_text(
        json.dumps({"gameTitle": "Sample RPG"}, indent=2),
        encoding="utf-8",
    )

    proj_dir = root / "games" / "sample-rpg"
    (proj_dir / "data").mkdir(parents=True)
    (proj_dir / "game.json").write_text(
        json.dumps(
            {
                "slug": "sample-rpg",
                "title": "Sample RPG",
                "engine": "rpgmaker-mv-mz",
                "target_locale": "id",
                "tag_profile": "rpgmaker",
                "files": {"translation": "data/id.tsv"},
            }
        ),
        encoding="utf-8",
    )
    (proj_dir / "game.local.json").write_text(
        json.dumps({"game_dir": str(game_dir)}),
        encoding="utf-8",
    )
    (proj_dir / "data" / "id.tsv").write_text(
        "key\tcontext\tsource\ttarget\n"
        "System.json#gameTitle\tSystem.json\tSample RPG\tContoh RPG\n",
        encoding="utf-8",
    )

    friend_game_dir = root / "FriendPC" / "SampleGame"
    shutil.copytree(game_dir, friend_game_dir)
    return game_dir, proj_dir, friend_game_dir


class TestGuiInstallerController(unittest.TestCase):
    def test_controller_load_compatibility_install_verify_uninstall_headless(self):
        from core.patcher import create_patch_package
        from gui.installer import InstallerController

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _game_dir, _proj_dir, friend_dir = _make_sample_mv_project(tmp_path)
            patch_path = tmp_path / "sample-rpg-id-1.0.0.mjkpatch"
            create_patch_package(
                "sample-rpg",
                patch_path,
                mode="rebuild",
                games_root=tmp_path / "games",
                patch_version="1.0.0",
                author="Translator",
            )

            ctrl = InstallerController()
            loaded = ctrl.load_patch(patch_path)
            self.assertTrue(loaded["ok"])
            self.assertEqual(loaded["summary"]["title"], "Sample RPG")
            self.assertEqual(loaded["summary"]["engine"], "rpgmaker-mv-mz")
            self.assertEqual(loaded["summary"]["mode"], "rebuild")
            self.assertEqual(loaded["summary"]["patch_version"], "1.0.0")

            # Pending before game_dir is selected
            self.assertEqual(ctrl.check_compatibility()["status"], "pending")

            set_res = ctrl.set_game_dir(friend_dir)
            self.assertTrue(set_res["ok"])
            compat = ctrl.check_compatibility()
            self.assertEqual(compat["status"], "compatible")

            inst = ctrl.install(force=False)
            self.assertTrue(inst["ok"], msg=str(inst))
            self.assertEqual(inst["result"]["package_key"], "sample-rpg-id")

            listed = ctrl.refresh_installed()
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["package_key"], "sample-rpg-id")

            ver = ctrl.verify("sample-rpg-id")
            self.assertTrue(ver["ok"], msg=str(ver))

            un = ctrl.uninstall("sample-rpg-id")
            self.assertTrue(un["ok"], msg=str(un))
            self.assertEqual(ctrl.refresh_installed(), [])

    def test_controller_handles_missing_corrupt_patch_and_version_mismatch(self):
        from core.patcher import create_patch_package
        from gui.installer import InstallerController

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            _game_dir, _proj_dir, friend_dir = _make_sample_mv_project(tmp_path)
            patch_path = tmp_path / "sample.mjkpatch"
            create_patch_package("sample-rpg", patch_path, mode="rebuild", games_root=tmp_path / "games")

            ctrl = InstallerController()
            bad = ctrl.load_patch(tmp_path / "does_not_exist.mjkpatch")
            self.assertFalse(bad["ok"])
            self.assertIn("not found", bad["error"].lower())

            ctrl.load_patch(patch_path)
            # Mutate friend's System.json to trigger version mismatch
            (friend_dir / "www" / "data" / "System.json").write_text('{"gameTitle": "Other"}', encoding="utf-8")
            ctrl.set_game_dir(friend_dir)
            compat = ctrl.check_compatibility()
            self.assertEqual(compat["status"], "mismatch")

            fail_inst = ctrl.install(force=False)
            self.assertFalse(fail_inst["ok"])
            self.assertIn("mismatch", fail_inst["error"].lower())

    def test_gui_module_help_exits_zero_without_creating_display(self):
        res = subprocess.run(
            [sys.executable, "-B", "-m", "gui.installer", "--help"],
            cwd=str(WORKSPACE_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr + res.stdout)
        self.assertIn("mojikit", res.stdout.lower())

    def test_pyinstaller_helper_command_and_pyproject_entrypoints(self):
        from scripts.build_installer_exe import build_pyinstaller_command

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "dist_exe"
            cmd = build_pyinstaller_command(out_dir, onefile=True)
            self.assertIn("--noconfirm", cmd)
            self.assertIn("--windowed", cmd)
            self.assertIn("--onefile", cmd)
            self.assertIn("MojikitInstaller", cmd)
            self.assertTrue(any("icon.png" in arg for arg in cmd))
            self.assertIn("engines", cmd)

            cmd_dir = build_pyinstaller_command(out_dir, onefile=False)
            self.assertNotIn("--onefile", cmd_dir)
            self.assertIn("--onedir", cmd_dir)

        pyproject_text = (WORKSPACE_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('mojikit-installer = "gui.installer:main"', pyproject_text)
        self.assertIn('packager = ["pyinstaller>=6.0"]', pyproject_text)
        self.assertIn('"gui*"', pyproject_text)


if __name__ == "__main__":
    unittest.main()
