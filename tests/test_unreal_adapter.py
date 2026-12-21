"""Integration tests for UnrealAdapter, registry wiring, deploy, and .mjkpatch workflows."""

from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))


def _fstr(s: str) -> bytes:
    if not s:
        return struct.pack("<i", 0)
    if all(ord(ch) < 0x80 for ch in s):
        raw = s.encode("ascii") + b"\x00"
        return struct.pack("<i", len(raw)) + raw
    raw = (s + "\x00").encode("utf-16-le")
    return struct.pack("<i", -(len(s) + 1)) + raw


def _build_synthetic_zen_asset(export0: bytes) -> bytes:
    summary_size = 52
    export_map_offset = summary_size
    export_bundle_offset = export_map_offset + 72
    header_size = export_bundle_offset + 16
    summary = struct.pack(
        "<IIQIIiiiiiii",
        0,
        header_size,
        0,
        0,
        header_size,
        export_map_offset,
        export_map_offset,
        export_map_offset,
        export_bundle_offset,
        header_size,
        header_size,
        header_size,
    )
    e0 = bytearray(72)
    struct.pack_into("<QQ", e0, 0, header_size, len(export0))
    return summary + bytes(e0) + (b"\x00" * 16) + export0


class TestUnrealAdapter(unittest.TestCase):
    def test_unreal_registry_lookup(self) -> None:
        from engines.registry import get_adapter, list_supported_engines

        self.assertIn("unreal", list_supported_engines())
        adapter = get_adapter("unreal")
        self.assertEqual(adapter.name, "unreal")

    def test_unreal_locres_full_pipeline_deploy_and_mjkpatch(self) -> None:
        from core.deployer import deploy_files, uninstall_deploy, verify_deploy
        from core.patcher import (
            create_patch_package,
            inspect_patch_package,
            install_patch_package,
            uninstall_installed_patch,
            verify_installed_patch,
        )
        from core.schema import read_master_tsv, write_master_tsv
        from engines.registry import get_adapter
        from engines.unreal.locres import LocresData, LocresEntry, parse_locres, serialize_locres
        from engines.unreal.pak import inspect_pak, read_pak_entry, write_uncompressed_pak

        locres_bytes = serialize_locres(
            LocresData(
                version=3,
                entries=[
                    LocresEntry(namespace="UI", key="PLAY", source_hash=111, text="Play Now"),
                    LocresEntry(namespace="UI", key="OPTIONS", source_hash=222, text="Options"),
                ],
            )
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "SampleUE4"
            (game_dir / "Engine" / "Binaries" / "Win64").mkdir(parents=True)
            paks_dir = game_dir / "SampleUE4" / "Content" / "Paks"
            paks_dir.mkdir(parents=True)
            base_pak = paks_dir / "SampleUE4-Windows.pak"
            write_uncompressed_pak(
                base_pak,
                {
                    "SampleUE4/Content/Localization/Game/en/Game.locres": locres_bytes,
                },
            )
            base_pak_bytes_before = base_pak.read_bytes()

            proj_dir = tmp_path / "proj"
            (proj_dir / "data").mkdir(parents=True)
            (proj_dir / "state").mkdir(parents=True)
            (proj_dir / "build").mkdir(parents=True)
            (proj_dir / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "sample-ue4",
                        "title": "Sample UE4",
                        "engine": "unreal",
                        "target_locale": "id",
                        "tag_profile": "unreal",
                        "unreal": {
                            "mode": "locres",
                            "source_locale": "en",
                        },
                    }
                ),
                encoding="utf-8",
            )

            adapter = get_adapter("unreal")
            probe = adapter.probe(game_dir)
            self.assertEqual(probe["engine"], "unreal")
            self.assertEqual(probe["mode"], "locres")
            self.assertFalse(probe["encrypted"])
            self.assertIn("SampleUE4/Content/Localization/Game/en/Game.locres", probe["locres_candidates"])

            rows = adapter.extract(game_dir, proj_dir)
            self.assertEqual(len(rows), 2)

            # Translate only first row (partial=True safety test)
            tsv_path = proj_dir / "data" / "id.tsv"
            tsv_rows = read_master_tsv(tsv_path)
            tsv_rows[0]["target"] = "Mainkan Sekarang — Uji!"
            write_master_tsv(tsv_path, tsv_rows)

            mappings = adapter.build(game_dir, proj_dir, partial=True)
            self.assertEqual(len(mappings), 1)
            local_rel, game_rel = mappings[0]
            self.assertTrue(game_rel.endswith("_P.pak"))

            built_pak = proj_dir / local_rel
            built_info = inspect_pak(built_pak)
            patched_locres = parse_locres(
                read_pak_entry(
                    built_pak,
                    "SampleUE4/Content/Localization/Game/en/Game.locres",
                    pak_info=built_info,
                )
            )
            texts = {e.key: e.text for e in patched_locres.entries}
            self.assertEqual(texts["PLAY"], "Mainkan Sekarang — Uji!")
            self.assertEqual(texts["OPTIONS"], "Options")

            # Deploy -> verify -> uninstall -> base untouched
            manifest_path = proj_dir / "state" / "deploy_manifest.json"
            abs_maps = [(proj_dir / l, g) for l, g in mappings]
            deploy_files(game_dir, abs_maps, manifest_path)
            ok, details = verify_deploy(game_dir, abs_maps, manifest_path)
            self.assertTrue(ok, details)
            uninstall_deploy(game_dir, manifest_path)
            self.assertEqual(base_pak.read_bytes(), base_pak_bytes_before)
            self.assertEqual(sorted(p.name for p in paks_dir.iterdir()), ["SampleUE4-Windows.pak"])

            # .mjkpatch overlay export -> install -> upgrade reinstall (no stray .bak!) -> verify -> uninstall
            patch_zip = tmp_path / "sample-ue4-id-1.0.0.mjkpatch"
            create_patch_package(
                proj_dir,
                patch_zip,
                mode="overlay",
                patch_version="1.0.0",
                game_dir=game_dir,
                partial=True,
            )
            insp = inspect_patch_package(patch_zip)
            self.assertEqual(insp["engine"], "unreal")
            self.assertEqual(insp["mode"], "overlay")

            install_patch_package(patch_zip, game_dir)
            # Reinstall / upgrade idempotency check (Review Focus #5)
            install_patch_package(patch_zip, game_dir)
            self.assertFalse(any(p.name.endswith(".bak") for p in paks_dir.iterdir()))

            v_ok, v_details = verify_installed_patch(game_dir, "sample-ue4-id")
            self.assertTrue(v_ok, v_details)

            uninstall_installed_patch(game_dir, "sample-ue4-id")
            self.assertEqual(sorted(p.name for p in paks_dir.iterdir()), ["SampleUE4-Windows.pak"])
            self.assertEqual(base_pak.read_bytes(), base_pak_bytes_before)

    def test_unreal_iostore_full_pipeline_and_overlay_mjkpatch(self) -> None:
        from core.patcher import (
            create_patch_package,
            install_patch_package,
            uninstall_installed_patch,
            verify_installed_patch,
        )
        from core.schema import read_master_tsv, write_master_tsv
        from engines.registry import get_adapter
        from engines.unreal.pak import write_uncompressed_pak
        from engines.unreal.utoc import inspect_utoc, read_utoc_chunk, write_uncompressed_iostore_patch
        from engines.unreal.zen_asset import extract_zen_fstring_table

        asset_rel = "MyUE5/Content/Game/Text/DA_LocalizeTextData_UI.uasset"
        chunk_id = bytes.fromhex("a1a2a3a4a5a6a7a8a9aaab01")
        raw_asset = _build_synthetic_zen_asset(_fstr("Start Story") + _fstr("Load Save"))

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "SampleUE5"
            (game_dir / "Engine" / "Binaries" / "Win64").mkdir(parents=True)
            paks_dir = game_dir / "MyUE5" / "Content" / "Paks"
            paks_dir.mkdir(parents=True)
            write_uncompressed_pak(
                paks_dir / "MyUE5-Windows.pak",
                {"Engine/Content/Localization/Engine/en/Engine.locres": b"dummy"},
            )
            write_uncompressed_iostore_patch(
                paks_dir / "MyUE5-Windows.utoc",
                paks_dir / "MyUE5-Windows.ucas",
                chunks=[(asset_rel, chunk_id, raw_asset)],
                version=8,
            )

            proj_dir = tmp_path / "proj_ue5"
            (proj_dir / "data").mkdir(parents=True)
            (proj_dir / "state").mkdir(parents=True)
            (proj_dir / "build").mkdir(parents=True)
            (proj_dir / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "sample-ue5",
                        "title": "Sample UE5",
                        "engine": "unreal",
                        "target_locale": "id",
                        "tag_profile": "unreal",
                        "unreal": {
                            "mode": "iostore",
                            "iostore_text_globs": ["**/Text/DA_LocalizeTextData_*.uasset"],
                        },
                    }
                ),
                encoding="utf-8",
            )

            adapter = get_adapter("unreal")
            probe = adapter.probe(game_dir)
            self.assertEqual(probe["mode"], "iostore")
            self.assertIn(asset_rel, probe["text_asset_candidates"])

            rows = adapter.extract(game_dir, proj_dir)
            self.assertEqual(len(rows), 2)

            tsv_path = proj_dir / "data" / "id.tsv"
            tsv_rows = read_master_tsv(tsv_path)
            tsv_rows[0]["target"] = "Mulai Cerita — Babak Baru"
            write_master_tsv(tsv_path, tsv_rows)

            mappings = adapter.build(game_dir, proj_dir, partial=True)
            exts = sorted(Path(g).suffix for _, g in mappings)
            self.assertEqual(exts, [".pak", ".ucas", ".utoc"])

            # Verify built *_P.utoc preserves original ChunkId and contains patched string
            built_utoc = next(proj_dir / l for l, g in mappings if g.endswith(".utoc"))
            utoc_info = inspect_utoc(built_utoc)
            self.assertEqual(utoc_info.entries[asset_rel].chunk_id, chunk_id)
            patched_bytes = read_utoc_chunk(utoc_info, asset_rel)
            patched_rows = extract_zen_fstring_table(patched_bytes, asset_rel)
            self.assertEqual([r.source for r in patched_rows], ["Mulai Cerita — Babak Baru", "Load Save"])

            # .mjkpatch overlay install -> verify -> uninstall
            patch_zip = tmp_path / "sample-ue5-id-1.0.0.mjkpatch"
            create_patch_package(
                proj_dir,
                patch_zip,
                mode="overlay",
                patch_version="1.0.0",
                game_dir=game_dir,
                partial=True,
            )
            install_patch_package(patch_zip, game_dir)
            v_ok, v_details = verify_installed_patch(game_dir, "sample-ue5-id")
            self.assertTrue(v_ok, v_details)
            uninstall_installed_patch(game_dir, "sample-ue5-id")
            self.assertEqual(
                sorted(p.name for p in paks_dir.iterdir()),
                ["MyUE5-Windows.pak", "MyUE5-Windows.ucas", "MyUE5-Windows.utoc"],
            )

    def test_unreal_iostore_append_language_and_pak_ini_patch(self) -> None:
        from core.schema import read_master_tsv, write_master_tsv
        from engines.registry import get_adapter
        from engines.unreal.pak import inspect_pak, read_pak_entry, write_uncompressed_pak
        from engines.unreal.utoc import inspect_utoc, read_utoc_chunk, write_uncompressed_iostore_patch
        from engines.unreal.zen_asset import extract_zen_fstring_table, parse_zen_multilang_table

        # Build UE5.8 multilang DataAsset (ja, en) with relative serial offset + c1832a9e EOF tag
        payload = bytearray(b"\x01\x05")
        payload.extend(struct.pack("<i", 2))
        payload.extend(_fstr("ja") + _fstr("en"))
        payload.extend(struct.pack("<i", 2))
        payload.extend(b"\x00\x05" + _fstr("SYS_TTL_000") + struct.pack("<i", 2) + _fstr("新規") + _fstr("New Game"))
        payload.extend(b"\x00\x05" + _fstr("SYS_TTL_010") + struct.pack("<i", 2) + _fstr("続き") + _fstr("Continue"))
        payload.extend(b"\x00\x00\x00\x00")
        summary_size = 52
        export_map_offset = summary_size
        export_bundle_offset = export_map_offset + 72
        header_size = export_bundle_offset + 16
        summary = struct.pack(
            "<IIQIIiiiiiii",
            0, header_size, 0, 0x80002200, header_size + 50,
            export_map_offset, export_map_offset, export_map_offset, export_bundle_offset,
            header_size, header_size, header_size,
        )
        e0 = bytearray(72)
        struct.pack_into("<QQ", e0, 0, 0, len(payload))
        raw_asset = summary + bytes(e0) + (b"\x00" * 16) + bytes(payload) + bytes.fromhex("c1832a9e")

        asset_rel = "MyUE5/Content/Game/Text/DA_LocalizeTextData_UI.uasset"
        chunk_id = bytes.fromhex("b1b2b3b4b5b6b7b8b9babb01")
        base_ini = (
            "[/Script/Game.UserSettings]\n"
            '+SupportedLanguages=(CultureName="en",DisplayName=LOCTABLE("DA_LocalizeTextData_UI", "SYS_LNG_000"))\n'
            "DefaultVolume=100\n"
        ).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game_dir = tmp_path / "SampleUE5Append"
            (game_dir / "Engine" / "Binaries" / "Win64").mkdir(parents=True)
            paks_dir = game_dir / "MyUE5" / "Content" / "Paks"
            paks_dir.mkdir(parents=True)
            write_uncompressed_pak(
                paks_dir / "MyUE5-Windows.pak",
                {"MyUE5/Config/DefaultGame.ini": base_ini},
            )
            write_uncompressed_iostore_patch(
                paks_dir / "MyUE5-Windows.utoc",
                paks_dir / "MyUE5-Windows.ucas",
                chunks=[(asset_rel, chunk_id, raw_asset)],
                version=8,
            )

            proj_dir = tmp_path / "proj"
            (proj_dir / "data").mkdir(parents=True)
            (proj_dir / "state").mkdir(parents=True)
            (proj_dir / "build").mkdir(parents=True)
            (proj_dir / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "sample-ue5-append",
                        "title": "Sample UE5 Append",
                        "engine": "unreal",
                        "target_locale": "id",
                        "tag_profile": "unreal",
                        "unreal": {
                            "mode": "iostore",
                            "source_locale": "en",
                            "multilang_strategy": "append",
                            "iostore_text_globs": ["**/Text/DA_LocalizeTextData_*.uasset"],
                            "extra_rows_by_asset": {
                                "DA_LocalizeTextData_UI.uasset": {
                                    "SYS_LNG_150": "Bahasa Indonesia",
                                }
                            },
                            "pak_ini_patches": [
                                {
                                    "ini_path": "MyUE5/Config/DefaultGame.ini",
                                    "section": "[/Script/Game.UserSettings]",
                                    "append_lines": [
                                        '+SupportedLanguages=(CultureName="id",DisplayName=LOCTABLE("DA_LocalizeTextData_UI", "SYS_LNG_150"))'
                                    ],
                                }
                            ],
                        },
                    }
                ),
                encoding="utf-8",
            )

            adapter = get_adapter("unreal")
            adapter.extract(game_dir, proj_dir)
            tsv_path = proj_dir / "data" / "id.tsv"
            rows = read_master_tsv(tsv_path)
            rows[0]["target"] = "Permainan Baru"
            write_master_tsv(tsv_path, rows)

            mappings = adapter.build(game_dir, proj_dir, partial=True)
            built_pak = next(proj_dir / l for l, g in mappings if g.endswith(".pak"))
            built_utoc = next(proj_dir / l for l, g in mappings if g.endswith(".utoc"))

            # Verify patched DefaultGame.ini inside *_P.pak
            pinfo = inspect_pak(built_pak)
            patched_ini = read_pak_entry(built_pak, "MyUE5/Config/DefaultGame.ini", pak_info=pinfo).decode("utf-8")
            self.assertIn('CultureName="id"', patched_ini)
            self.assertIn('CultureName="en"', patched_ini)

            # Verify appended 3rd language 'id' + extra row inside *_P.utoc/.ucas while keeping EN untouched
            uinfo = inspect_utoc(built_utoc)
            patched_uasset = read_utoc_chunk(uinfo, asset_rel)
            ml = parse_zen_multilang_table(patched_uasset)
            assert ml is not None
            self.assertEqual(ml.languages, ["ja", "en", "id"])
            en_rows = extract_zen_fstring_table(patched_uasset, asset_rel, source_locale="en")
            id_rows = extract_zen_fstring_table(patched_uasset, asset_rel, source_locale="id")
            self.assertEqual([r.source for r in en_rows], ["New Game", "Continue", "Bahasa Indonesia"])
            self.assertEqual([r.source for r in id_rows], ["Permainan Baru", "Continue", "Bahasa Indonesia"])

    def test_overlay_export_after_local_deploy_installs_cleanly_on_fresh_friend_pc(self) -> None:
        import shutil
        from core.deployer import deploy_files
        from core.patcher import (
            create_patch_package,
            inspect_patch_package,
            install_patch_package,
            verify_installed_patch,
        )
        from core.schema import read_master_tsv, write_master_tsv
        from engines.registry import get_adapter
        from engines.unreal.locres import LocresData, LocresEntry, serialize_locres
        from engines.unreal.pak import write_uncompressed_pak

        locres_bytes = serialize_locres(
            LocresData(
                version=3,
                entries=[LocresEntry(namespace="UI", key="PLAY", source_hash=1, text="Play")],
            )
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dev_game = tmp_path / "DevGame"
            (dev_game / "Engine" / "Binaries" / "Win64").mkdir(parents=True)
            paks_dir = dev_game / "MyUE" / "Content" / "Paks"
            paks_dir.mkdir(parents=True)
            write_uncompressed_pak(
                paks_dir / "MyUE-Windows.pak",
                {"MyUE/Content/Localization/Game/en/Game.locres": locres_bytes},
            )
            # Clean copy simulating friend's PC before any patch
            friend_game = tmp_path / "FriendGame"
            shutil.copytree(dev_game, friend_game)

            proj_dir = tmp_path / "proj"
            (proj_dir / "data").mkdir(parents=True)
            (proj_dir / "state").mkdir(parents=True)
            (proj_dir / "build").mkdir(parents=True)
            (proj_dir / "game.json").write_text(
                json.dumps(
                    {
                        "slug": "my-ue",
                        "title": "My UE",
                        "engine": "unreal",
                        "target_locale": "id",
                        "tag_profile": "unreal",
                        "unreal": {"mode": "locres", "source_locale": "en"},
                    }
                ),
                encoding="utf-8",
            )

            adapter = get_adapter("unreal")
            adapter.extract(dev_game, proj_dir)
            rows = read_master_tsv(proj_dir / "data" / "id.tsv")
            rows[0]["target"] = "Mainkan"
            write_master_tsv(proj_dir / "data" / "id.tsv", rows)

            # Deploy locally first so *_999_P.pak ALREADY exists in dev_game
            mappings = adapter.build(dev_game, proj_dir, partial=False)
            deploy_files(dev_game, [(proj_dir / l, g) for l, g in mappings], proj_dir / "state" / "deploy_manifest.json")

            # Now export .mjkpatch while local deploy is active!
            patch_zip = tmp_path / "my-ue-id-1.0.0.mjkpatch"
            create_patch_package(proj_dir, patch_zip, mode="overlay", patch_version="1.0.0", game_dir=dev_game)
            insp = inspect_patch_package(patch_zip)
            # Must NOT fingerprint the added *_999_P.pak; must fingerprint the pristine base .pak instead!
            self.assertFalse(any(k.lower().endswith("_p.pak") for k in insp["base_fingerprints"]), insp["base_fingerprints"])
            self.assertIn("MyUE/Content/Paks/MyUE-Windows.pak", insp["base_fingerprints"])

            # Installing on fresh FriendGame (no *_999_P.pak present) must succeed!
            install_patch_package(patch_zip, friend_game)
            ok, details = verify_installed_patch(friend_game, "my-ue-id")
            self.assertTrue(ok, details)


if __name__ == "__main__":
    unittest.main()
