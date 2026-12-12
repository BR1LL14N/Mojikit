import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


class TestCoreConfigAndPaths(unittest.TestCase):
    def test_games_root_respects_env_and_cli_precedence(self):
        from core.config import DEFAULT_GAMES_ROOT, resolve_games_root

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LOC_GAMES_ROOT", None)
            self.assertEqual(resolve_games_root(), DEFAULT_GAMES_ROOT.resolve())

        with tempfile.TemporaryDirectory() as tmp:
            env_root = Path(tmp) / "env_games"
            cli_root = Path(tmp) / "cli_games"
            with mock.patch.dict(os.environ, {"LOC_GAMES_ROOT": str(env_root)}):
                self.assertEqual(resolve_games_root(), env_root.resolve())
                self.assertEqual(resolve_games_root(cli_root), cli_root.resolve())

    def test_load_project_config_merges_local_override_and_resolves_game_dir(self):
        from core.config import load_project_config, resolve_game_dir

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "my-vn"
            proj.mkdir()
            g_rel = proj / "rel_game"
            g_local = Path(tmp) / "GameLocal"
            g_env_generic = Path(tmp) / "GameEnvGeneric"
            g_env_slug = Path(tmp) / "GameEnvSlug"
            g_cli = Path(tmp) / "GameCli"
            for d in (g_rel, g_local, g_env_generic, g_env_slug, g_cli):
                d.mkdir()

            (proj / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "my-vn",
                        "game_dir": "rel_game",
                        "qa": {"protected_speakers": ["Hero"]},
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LOC_GAME_DIR", None)
                os.environ.pop("LOC_GAME_DIR_MY_VN", None)

                cfg_only = load_project_config(proj)
                self.assertEqual(resolve_game_dir("my-vn", proj, cfg_only), g_rel.resolve())

                # game.local.json overrides game.json
                (proj / "game.local.json").write_text(
                    json.dumps({"game_dir": g_local.as_posix()}),
                    encoding="utf-8",
                )
                cfg = load_project_config(proj)
                self.assertEqual(cfg["qa"]["protected_speakers"], ["Hero"])
                self.assertEqual(resolve_game_dir("my-vn", proj, cfg), g_local.resolve())

                # LOC_GAME_DIR overrides game.local.json
                with mock.patch.dict(os.environ, {"LOC_GAME_DIR": str(g_env_generic)}):
                    self.assertEqual(resolve_game_dir("my-vn", proj, cfg), g_env_generic.resolve())

                    # LOC_GAME_DIR_<SLUG> overrides LOC_GAME_DIR
                    with mock.patch.dict(os.environ, {"LOC_GAME_DIR_MY_VN": str(g_env_slug)}):
                        self.assertEqual(resolve_game_dir("my-vn", proj, cfg), g_env_slug.resolve())
                        # CLI override wins over everything
                        self.assertEqual(
                            resolve_game_dir("my-vn", proj, cfg, cli_override=str(g_cli)),
                            g_cli.resolve(),
                        )

    def test_missing_game_dir_raises_helpful_error_and_blocks_project_escape(self):
        from core.config import resolve_game_dir, resolve_project_file

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "empty-proj"
            proj.mkdir()
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LOC_GAME_DIR", None)
                os.environ.pop("LOC_GAME_DIR_EMPTY_PROJ", None)
                with self.assertRaises(ValueError) as ctx:
                    resolve_game_dir("empty-proj", proj, {"slug": "empty-proj", "game_dir": ""})
                msg = str(ctx.exception)
                self.assertIn("--game-dir", msg)
                self.assertIn("LOC_GAME_DIR", msg)
                self.assertIn("game.local.json", msg)

            with self.assertRaises(ValueError):
                resolve_project_file(proj, "../outside.tsv")

    def test_to_portable_path_and_find_project_paths_uses_loc_games_root(self):
        from core.config import to_portable_path
        from core.schema import find_project_paths

        with tempfile.TemporaryDirectory() as tmp:
            games_root = Path(tmp) / "custom_games"
            proj = games_root / "sample-game"
            (proj / "data" / "shards").mkdir(parents=True)
            (proj / "game.json").write_text(
                json.dumps({"slug": "sample-game", "target_locale": "fr"}),
                encoding="utf-8",
            )
            (proj / "game.local.json").write_text(
                json.dumps({"game_dir": str(Path(tmp) / "TargetGame")}),
                encoding="utf-8",
            )

            with mock.patch.dict(os.environ, {"LOC_GAMES_ROOT": str(games_root)}):
                paths = find_project_paths("sample-game")
                self.assertEqual(paths["game_dir"], proj.resolve())
                self.assertEqual(paths["target_tsv"], (proj / "data" / "fr.tsv").resolve())
                self.assertEqual(paths["config"]["game_dir"], str(Path(tmp) / "TargetGame"))
                self.assertEqual(
                    to_portable_path(proj / "data" / "shards" / "001.json", proj),
                    "data/shards/001.json",
                )


if __name__ == "__main__":
    unittest.main()
