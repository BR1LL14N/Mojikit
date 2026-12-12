import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


def _make_sample_master_rows() -> list[dict[str, str]]:
    rows = [
        {"key": "ui_start", "context": "GUI", "source": "Start New Game", "target": ""},
        {"key": "ui_load", "context": "GUI", "source": "Load Saved Game", "target": ""},
        {"key": "set_vol", "context": "Settings", "source": "Master Audio Volume", "target": ""},
        {"key": "dlg_1", "context": "Prologue", "source": "Welcome to the quiet alchemist village.", "target": ""},
        {"key": "dlg_2", "context": "Prologue", "source": "Please brew a healing potion for me.", "target": ""},
        {"key": "extra_1", "context": "Random_Quest", "source": "Bring three waterbloom herbs before dusk.", "target": ""},
        {"key": "extra_2", "context": "Achievements", "source": "Master of the Cauldron", "target": ""},
    ]
    return rows


class TestCorePlannerAndBatcher(unittest.TestCase):
    def test_estimate_workload_tiers_and_boundary_preservation(self):
        from core.planner import estimate_workload
        from core.schema import write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            master_tsv = tmp_path / "master_en.tsv"
            rows = _make_sample_master_rows()
            # Pre-translate 1 row to verify remaining counts
            rows[0]["target"] = "Mulai Permainan Baru"
            write_master_tsv(master_tsv, rows, schema="canonical")

            plan = estimate_workload(master_tsv, max_words=20)
            self.assertEqual(plan["total_keys"], 7)
            self.assertEqual(plan["already_translated"], 1)
            self.assertEqual(plan["remaining_keys"], 6)
            expected_tokens = int(plan["remaining_source_words"] * 1.8 + plan["remaining_keys"] * 25)
            self.assertEqual(plan["estimated_output_tokens"], expected_tokens)

            # Never mix P1, P2, P3 in one chunk; order P1 -> P2 -> P3
            tiers_seen = [c["tier"] for c in plan["chunks"]]
            tier_rank = {"P1_foundation": 1, "P2_story_main": 2, "P3_story_extra": 3}
            self.assertEqual(tiers_seen, sorted(tiers_seen, key=lambda t: tier_rank[t]))
            for chunk in plan["chunks"]:
                self.assertIn(chunk["tier"], tier_rank)
                self.assertGreater(chunk["entry_count"], 0)

            # Small/medium context "Prologue" stays intact in a single chunk
            prologue_chunks = [c for c in plan["chunks"] if "Prologue" in c["contexts"]]
            self.assertEqual(len(prologue_chunks), 1)
            self.assertEqual(prologue_chunks[0]["tier"], "P2_story_main")
            self.assertEqual(prologue_chunks[0]["entry_count"], 2)

    def test_oversized_context_splits_cleanly(self):
        from core.planner import estimate_workload
        from core.schema import write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            master_tsv = Path(tmp) / "master_en.tsv"
            rows = [
                {"key": f"d_{i}", "context": "Chapter1", "source": "word " * 8, "target": ""}
                for i in range(6)
            ]
            write_master_tsv(master_tsv, rows, schema="canonical")

            plan = estimate_workload(master_tsv, max_words=16)
            self.assertEqual(len(plan["chunks"]), 3)
            self.assertTrue(all(c["tier"] == "P2_story_main" for c in plan["chunks"]))
            self.assertTrue(all(c["word_count"] <= 16 for c in plan["chunks"]))
            self.assertEqual(sum(c["entry_count"] for c in plan["chunks"]), 6)

    def test_cicilan_end_to_end_partial_and_full_merge_and_preserve(self):
        from core.batcher import checkpoint_chunk, get_next_chunks, merge_chunks, plan_and_split
        from core.schema import read_master_tsv, write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            master_tsv = proj / "data" / "master_en.tsv"
            out_tsv = proj / "data" / "id.tsv"
            shards_dir = proj / "data" / "shards"
            progress_json = proj / "state" / "progress.json"
            progress_md = proj / "PROGRESS.md"
            glossary_json = proj / "data" / "glossary.json"

            rows = [
                {"key": "ui_1", "context": "GUI", "source": "Buy Potion", "target": ""},
                {"key": "ui_2", "context": "Settings", "source": "Sound Volume", "target": ""},
                {"key": "story_1", "context": "Dialogue", "source": "Good morning, traveler.", "target": ""},
                {"key": "extra_1", "context": "Random_Quest", "source": "Collect five herbs.", "target": ""},
            ]
            write_master_tsv(master_tsv, rows, schema="canonical")
            glossary_json.parent.mkdir(parents=True, exist_ok=True)
            glossary_json.write_text(
                json.dumps({"world_terms": {"Potion": "Ramuan"}}),
                encoding="utf-8",
            )

            # Split into shards (P1, P2, P3)
            summary = plan_and_split(
                master_tsv,
                shards_dir,
                progress_json,
                progress_md,
                max_words=100,
                preserve_existing=True,
                glossary_path=glossary_json,
            )
            self.assertEqual(len(summary["chunks"]), 3)

            # Session 1: get_next_chunks returns P1 first
            next_1 = get_next_chunks(progress_json, count=1)
            self.assertEqual(len(next_1), 1)
            self.assertEqual(next_1[0]["tier"], "P1_foundation")
            self.assertIn("Potion", next_1[0]["glossary_hits"])

            p1_path = Path(next_1[0]["path"])
            p1_data = json.loads(p1_path.read_text(encoding="utf-8"))
            p1_data["entries"][0]["target"] = "Beli Ramuan"
            p1_data["entries"][1]["target"] = "Volume Suara"
            p1_path.write_text(json.dumps(p1_data, indent=2), encoding="utf-8")

            cp1 = checkpoint_chunk(p1_path, progress_json, progress_md, qa_profile="generic")
            self.assertEqual(cp1["status"], "qa_passed")
            self.assertEqual(cp1["translated_count"], 2)

            prog_data = json.loads(progress_json.read_text(encoding="utf-8"))
            self.assertEqual(prog_data["translated_keys"], 2)
            self.assertAlmostEqual(prog_data["percent"], 50.0)
            self.assertIn("50.0%", progress_md.read_text(encoding="utf-8"))

            # Full merge before 100% must fail cleanly without creating out_tsv
            with self.assertRaises(ValueError):
                merge_chunks(master_tsv, shards_dir, out_tsv, partial=False, qa_profile="generic")
            self.assertFalse(out_tsv.exists())

            # Partial merge succeeds with fallback empty rows for unfinished shards
            partial_res = merge_chunks(master_tsv, shards_dir, out_tsv, partial=True, qa_profile="generic")
            self.assertEqual(partial_res["translated"], 2)
            self.assertEqual(partial_res["empty"], 2)
            merged_rows = read_master_tsv(out_tsv)
            self.assertEqual([r["target"] for r in merged_rows], ["Beli Ramuan", "Volume Suara", "", ""])

            # Re-splitting with preserve_existing=True must NOT lose Session 1 translations
            plan_and_split(
                master_tsv,
                shards_dir,
                progress_json,
                progress_md,
                max_words=100,
                preserve_existing=True,
                glossary_path=glossary_json,
            )
            p1_reloaded = json.loads(p1_path.read_text(encoding="utf-8"))
            self.assertEqual(p1_reloaded["entries"][0]["target"], "Beli Ramuan")
            self.assertEqual(p1_reloaded["entries"][1]["target"], "Volume Suara")

            # Session 2: get_next_chunks returns P2 then P3
            remaining = get_next_chunks(progress_json, count=5)
            self.assertEqual([c["tier"] for c in remaining], ["P2_story_main", "P3_story_extra"])

            p2_path = Path(remaining[0]["path"])
            p2_data = json.loads(p2_path.read_text(encoding="utf-8"))
            p2_data["entries"][0]["target"] = "Selamat pagi, pengembara."
            p2_path.write_text(json.dumps(p2_data, indent=2), encoding="utf-8")
            cp2 = checkpoint_chunk(p2_path, progress_json, progress_md, qa_profile="generic")
            self.assertEqual(cp2["status"], "qa_passed")

            p3_path = Path(remaining[1]["path"])
            p3_data = json.loads(p3_path.read_text(encoding="utf-8"))
            p3_data["entries"][0]["target"] = "Kumpulkan lima herba."
            p3_path.write_text(json.dumps(p3_data, indent=2), encoding="utf-8")
            cp3 = checkpoint_chunk(p3_path, progress_json, progress_md, qa_profile="generic")
            self.assertEqual(cp3["status"], "qa_passed")

            # Now 100% full merge succeeds
            full_res = merge_chunks(master_tsv, shards_dir, out_tsv, partial=False, qa_profile="generic")
            self.assertEqual(full_res["translated"], 4)
            self.assertEqual(full_res["empty"], 0)
            self.assertEqual(full_res["error_count"], 0)

    def test_merge_full_failure_does_not_corrupt_existing_out_tsv(self):
        from core.batcher import merge_chunks, plan_and_split
        from core.schema import write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            master_tsv = proj / "data" / "master_en.tsv"
            out_tsv = proj / "data" / "id.tsv"
            shards_dir = proj / "data" / "shards"
            progress_json = proj / "state" / "progress.json"
            progress_md = proj / "PROGRESS.md"

            write_master_tsv(
                master_tsv,
                [{"key": "k1", "context": "GUI", "source": "Start", "target": ""}],
                schema="canonical",
            )
            out_tsv.parent.mkdir(parents=True, exist_ok=True)
            out_tsv.write_text("SENTINEL", encoding="utf-8")

            plan_and_split(master_tsv, shards_dir, progress_json, progress_md)
            with self.assertRaises(ValueError):
                merge_chunks(master_tsv, shards_dir, out_tsv, partial=False)
            self.assertEqual(out_tsv.read_text(encoding="utf-8"), "SENTINEL")

    def test_loc_cli_estimate_and_validate_with_games_root(self):
        from core.schema import write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            games_root = tmp_path / "games"
            proj = games_root / "sample-unity"
            (proj / "data").mkdir(parents=True)
            (proj / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "sample-unity",
                        "tag_profile": "unity_tmp",
                        "target_locale": "id",
                        "files": {"translation": "data/id.tsv"},
                    }
                ),
                encoding="utf-8",
            )
            write_master_tsv(
                proj / "data" / "id.tsv",
                [
                    {"key": "ui_1", "context": "GUI", "source": "Start [i]Game[/i]", "target": "Mulai [i]Game[/i]"},
                    {"key": "ui_2", "context": "Settings", "source": "Volume: {0}%", "target": "Volume: {0}%"},
                ],
                schema="canonical",
            )

            res_est = subprocess.run(
                [sys.executable, "-B", str(WORKSPACE_ROOT / "loc.py"), "--games-root", str(games_root), "estimate", "sample-unity"],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_est.returncode, 0, msg=res_est.stderr + res_est.stdout)
            self.assertIn("Total Keys             : 2", res_est.stdout)

            res_val = subprocess.run(
                [sys.executable, "-B", str(WORKSPACE_ROOT / "loc.py"), "--games-root", str(games_root), "validate", "sample-unity"],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_val.returncode, 0, msg=res_val.stderr + res_val.stdout)
            self.assertIn("2/2", res_val.stdout)
            self.assertIn("0 fatal errors", res_val.stdout)

    def test_loc_cli_split_next_checkpoint_merge_roundtrip(self):
        from core.schema import write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            (proj / "game.json").write_text(
                json.dumps({"slug": "demo", "tag_profile": "generic", "target_locale": "id"}),
                encoding="utf-8",
            )
            write_master_tsv(
                proj / "data" / "master_en.tsv",
                [
                    {"key": "k1", "context": "GUI", "source": "Start", "target": ""},
                    {"key": "k2", "context": "Dialogue", "source": "Hello", "target": ""},
                ],
                schema="canonical",
            )

            def _run(*cli_args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [sys.executable, "-B", str(WORKSPACE_ROOT / "loc.py"), *cli_args],
                    cwd=str(WORKSPACE_ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )

            r_split = _run("estimate", str(proj), "--split")
            self.assertEqual(r_split.returncode, 0, msg=r_split.stderr + r_split.stdout)
            self.assertTrue((proj / "PROGRESS.md").is_file())

            r_next = _run("next", str(proj), "--count", "1")
            self.assertEqual(r_next.returncode, 0, msg=r_next.stderr + r_next.stdout)
            self.assertIn("P1_foundation", r_next.stdout)

            # Translate P1 shard
            p1_shard = sorted((proj / "data" / "shards").glob("*_P1_*.json"))[0]
            p1_data = json.loads(p1_shard.read_text(encoding="utf-8"))
            p1_data["entries"][0]["target"] = "Mulai"
            p1_shard.write_text(json.dumps(p1_data, indent=2), encoding="utf-8")

            r_cp = _run("checkpoint", str(proj))
            self.assertEqual(r_cp.returncode, 0, msg=r_cp.stderr + r_cp.stdout)
            self.assertIn("qa_passed", r_cp.stdout)

            # Full merge fails before P2 is translated
            r_fail = _run("merge", str(proj))
            self.assertNotEqual(r_fail.returncode, 0)

            # Partial merge succeeds
            r_part = _run("merge", str(proj), "--partial")
            self.assertEqual(r_part.returncode, 0, msg=r_part.stderr + r_part.stdout)
            self.assertTrue((proj / "data" / "id.tsv").is_file())

            # Translate P2 shard, checkpoint, and full merge
            p2_shard = sorted((proj / "data" / "shards").glob("*_P2_*.json"))[0]
            p2_data = json.loads(p2_shard.read_text(encoding="utf-8"))
            p2_data["entries"][0]["target"] = "Halo"
            p2_shard.write_text(json.dumps(p2_data, indent=2), encoding="utf-8")

            self.assertEqual(_run("checkpoint", str(proj), p2_data["chunk_id"]).returncode, 0)
            r_full = _run("merge", str(proj))
            self.assertEqual(r_full.returncode, 0, msg=r_full.stderr + r_full.stdout)
            self.assertEqual(_run("validate", str(proj)).returncode, 0)

    def test_classify_context_tier_tokenizes_short_keywords(self):
        from core.planner import classify_context_tier

        self.assertEqual(classify_context_tier("ruins_map"), "P2_story_main")
        self.assertEqual(classify_context_tier("guild_event"), "P2_story_main")
        self.assertEqual(classify_context_tier("outside.rpy"), "P2_story_main")
        self.assertEqual(classify_context_tier("lakeside_chapter1.rpy"), "P2_story_main")
        self.assertEqual(classify_context_tier("mother_route.rpy"), "P2_story_main")
        self.assertEqual(classify_context_tier("Other"), "P3_story_extra")
        self.assertEqual(classify_context_tier("side_quest"), "P3_story_extra")
        self.assertEqual(classify_context_tier("ui_button"), "P1_foundation")
        self.assertEqual(classify_context_tier("GameUI"), "P1_foundation")
        self.assertEqual(classify_context_tier("HUD"), "P1_foundation")
        self.assertEqual(classify_context_tier("States.json"), "P1_foundation")
        self.assertEqual(classify_context_tier("Terms"), "P1_foundation")

    def test_null_target_coerced_to_empty_and_malformed_json_cli_clean_error(self):
        from core.batcher import checkpoint_chunk, merge_chunks
        from core.schema import read_master_tsv, write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            (proj / "game.json").write_text(
                json.dumps({"slug": "null-demo", "tag_profile": "generic", "target_locale": "id"}),
                encoding="utf-8",
            )
            master_tsv = proj / "data" / "master_en.tsv"
            out_tsv = proj / "data" / "id.tsv"
            shards_dir = proj / "data" / "shards"
            progress_json = proj / "state" / "progress.json"
            progress_md = proj / "PROGRESS.md"
            shards_dir.mkdir(parents=True)
            progress_json.parent.mkdir(parents=True)

            write_master_tsv(
                master_tsv,
                [{"key": "k1", "context": "GUI", "source": "Start", "target": None}],
                schema="canonical",
            )
            self.assertEqual(read_master_tsv(master_tsv)[0]["target"], "")

            shard_path = shards_dir / "001_P1_gui.json"
            shard_path.write_text(
                json.dumps(
                    {
                        "chunk_id": "001_P1_gui",
                        "tier": "P1_foundation",
                        "status": "pending",
                        "contexts": ["GUI"],
                        "entry_count": 1,
                        "translated_count": 0,
                        "word_count": 1,
                        "est_tokens": 26,
                        "glossary_hits": {},
                        "entries": [{"key": "k1", "context": "GUI", "source": "Start", "target": None}],
                    }
                ),
                encoding="utf-8",
            )

            cp = checkpoint_chunk(shard_path, progress_json, progress_md, qa_profile="generic")
            self.assertEqual(cp["translated_count"], 0)
            self.assertEqual(cp["status"], "pending")

            merge_chunks(master_tsv, shards_dir, out_tsv, partial=True, qa_profile="generic")
            self.assertEqual(read_master_tsv(out_tsv)[0]["target"], "")

            # Malformed JSON in checkpoint must exit 1 cleanly without traceback
            shard_path.write_text("{bad json", encoding="utf-8")
            r_bad_cp = subprocess.run(
                [sys.executable, "-B", str(WORKSPACE_ROOT / "loc.py"), "checkpoint", str(proj), str(shard_path)],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_bad_cp.returncode, 1)
            self.assertIn("Error:", r_bad_cp.stderr)
            self.assertNotIn("Traceback", r_bad_cp.stderr)

            (proj / "game.json").write_text("{bad json", encoding="utf-8")
            r_bad_est = subprocess.run(
                [sys.executable, "-B", str(WORKSPACE_ROOT / "loc.py"), "estimate", str(proj), "--split"],
                cwd=str(WORKSPACE_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_bad_est.returncode, 1)
            self.assertIn("Error:", r_bad_est.stderr)
            self.assertNotIn("Traceback", r_bad_est.stderr)

    def test_progress_json_uses_portable_relative_paths(self):
        from core.batcher import checkpoint_chunk, get_next_chunks, plan_and_split
        from core.schema import write_master_tsv

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = tmp_path / "proj_a"
            master_tsv = proj / "data" / "master_en.tsv"
            shards_dir = proj / "data" / "shards"
            progress_json = proj / "state" / "progress.json"
            progress_md = proj / "PROGRESS.md"

            write_master_tsv(master_tsv, _make_sample_master_rows(), schema="canonical")
            plan_and_split(master_tsv, shards_dir, progress_json, progress_md, max_words=100)

            raw_text = progress_json.read_text(encoding="utf-8")
            self.assertNotIn(str(tmp_path), raw_text)
            self.assertNotIn(str(tmp_path.resolve()), raw_text)
            self.assertNotIn("\\", raw_text)

            prog_data = json.loads(raw_text)
            self.assertEqual(prog_data["master_path"], "data/master_en.tsv")
            self.assertEqual(prog_data["shards_dir"], "data/shards")
            for ch in prog_data["chunks"]:
                self.assertFalse(Path(ch["path"]).is_absolute())
                self.assertTrue(ch["path"].startswith("data/shards/"))

            # Move project folder to prove paths are truly portable across workspaces/machines
            moved_proj = tmp_path / "proj_moved"
            proj.rename(moved_proj)
            moved_progress = moved_proj / "state" / "progress.json"
            moved_md = moved_proj / "PROGRESS.md"
            next_chunks = get_next_chunks(moved_progress, count=1)
            self.assertEqual(len(next_chunks), 1)
            shard_path = Path(next_chunks[0]["path"])
            self.assertTrue(shard_path.is_file())
            self.assertEqual(shard_path.resolve().parent, (moved_proj / "data" / "shards").resolve())

            shard_data = json.loads(shard_path.read_text(encoding="utf-8"))
            for entry in shard_data["entries"]:
                entry["target"] = entry["source"]
            shard_path.write_text(json.dumps(shard_data, indent=2), encoding="utf-8")
            checkpoint_chunk(shard_path, moved_progress, moved_md, qa_profile="generic")

            raw_after = moved_progress.read_text(encoding="utf-8")
            self.assertNotIn(str(tmp_path), raw_after)
            self.assertNotIn("\\", raw_after)

    def test_classify_japanese_vn_contexts(self):
        from core.planner import classify_context_tier

        self.assertEqual(classify_context_tier("choices_ui_10_プロローグ0725"), "P1_foundation")
        self.assertEqual(classify_context_tier("_varstr_chapters_ui"), "P1_foundation")
        self.assertEqual(classify_context_tier("10_プロローグ0725"), "P2_story_main")
        self.assertEqual(classify_context_tier("90_エンディング0831"), "P2_story_main")
        self.assertEqual(classify_context_tier("0_デバッグジャンプ"), "P3_story_extra")
        self.assertEqual(classify_context_tier("side_bonus_minigame"), "P3_story_extra")

        # Project-specific keywords work dynamically without hardcoding them into core.planner
        custom_kw = {"P2_story_main": ["ヒロイン", "main_arc"]}
        self.assertEqual(classify_context_tier("20_ヒロイン0729AM", tier_keywords=custom_kw), "P2_story_main")
        self.assertEqual(classify_context_tier("20_ヒロイン0729AM"), "P3_story_extra")


if __name__ == "__main__":
    unittest.main()
