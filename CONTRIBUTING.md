# Contributing to Mojikit

Thank you for helping grow this open-source localization engineering framework!

## Ground Rules

1. **No copyrighted game files or binaries**: Never commit game assets, `.exe`/`.dll`/`.pak`/`.rpa`/`.xp3` binaries, proprietary dumps, or completed game-specific translations under `games/`. The `games/*/` directory and `game.local.json` are gitignored so your local game projects stay private on your machine. When sharing patches publicly via `.mjkpatch`, prefer `mode="rebuild"` (shipping only translation data + base SHA-256 hashes) rather than redistributing original game files.
2. **No hardcoded personal paths**: Never commit machine-specific paths (`<drive>:\...`, `/Users/...`, `/home/...`, or game release folder names) into framework modules, templates, or tests. Always use `core.config` (`resolve_games_root`, `resolve_game_dir`, `to_portable_path`) or `tempfile.TemporaryDirectory()` in tests.
3. **Engine-agnostic core**: Keep `core/` clean of single-game assumptions (character names, game slugs, fixed DLL names). Put game-specific overrides in each project's `game.json` (`qa.protected_speakers`, `planner.tier_keywords`, `unity_mono`, `renpy_language`, etc.) or `game.local.json`. External adapters can also be packaged separately using the `game_loc.adapters` Python entry point group.
4. **TDD & Safety**: New engine adapters, QA rules, or codecs require unit tests under `tests/` using synthetic in-memory/temp fixtures. Build and deployment paths must never destructively mutate live game installations without SHA-256 manifest backups.

## Engine Adapter Contract

To promote a scaffold adapter or add a new engine:

1. Implement `EngineAdapter` (`probe`, `extract`, `build`) in `engines/<engine_name>/adapter.py`.
2. Register it in `engines/registry.py` and keep tag profile parity in `core/detector.py`.
3. Honor `resolve_source_tsv()`, `resolve_tag_profile()`, `resolve_target_locale()`, and `partial=True` fallback semantics so unfinished translations never break runtime execution.
4. Run the full test suite before opening a PR:

```bash
python -B -m unittest discover -s tests -v
```
