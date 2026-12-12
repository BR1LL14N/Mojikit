"""Workload estimator and boundary-preserving tiered shard planner."""

from __future__ import annotations

import re
from collections import OrderedDict
from pathlib import Path
from typing import Any

from core.schema import read_master_tsv

TIERS: tuple[str, ...] = ("P1_foundation", "P2_story_main", "P3_story_extra")
TIER_ORDER: dict[str, int] = {tier: idx for idx, tier in enumerate(TIERS)}

_P3_KEYWORDS = (
    "random",
    "extra",
    "side",
    "omake",
    "debug",
    "gallery",
    "achievement",
    "misc",
    "other",
    "patch note",
    "bonus",
    "credit",
    "dlc",
    "replay",
    "デバッグ",
    "cs用",
)

_P1_KEYWORDS = (
    "ui",
    "gui",
    "menu",
    "setting",
    "system",
    "tutorial",
    "glossary",
    "item",
    "skill",
    "actor",
    "talent",
    "potion",
    "hud",
    "title",
    "label",
    "button",
    "common",
    "inventory",
    "trad",
    "difficulty",
    "experience",
    "popularity",
    "upgrade",
    "garden",
    "alchemy",
    "ingredient",
    "effect",
    "legendary",
    "localization",
    "decor",
    "goal",
    "haggl",
    "save",
    "load",
    "weapon",
    "armor",
    "stat",
    "state",
    "status",
    "shop",
    "tooltip",
    "prompt",
    "config",
    "option",
    "control",
    "keybind",
    "term",
)

_P2_KEYWORDS = (
    "prologue",
    "intro",
    "chapter",
    "route_main",
    "main",
    "story",
    "dialogue",
    "dialog",
    "scenario",
    "map",
    "event",
    "quest",
    "scene",
    "epilogue",
    "script",
    "プロローグ",
    "日常",
    "エピローグ",
    "共通",
    "エンディング",
)

_SHORT_TOKEN_KEYWORDS = {"ui", "gui", "hud", "stat", "term", "npc", "dlc", "side", "other"}
_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])")
_TOKEN_SPLIT_RE = re.compile(r"[^a-z0-9]+")
_CHAPTER_SHORT_RE = re.compile(r"(?:^|[_\-\s/])(?:ch|act)\d+(?:$|[_\-\s/\.])")


def load_tier_keywords(project_cfg: dict[str, Any] | None = None) -> dict[str, tuple[str, ...]] | None:
    """Read optional planner.tier_keywords mapping from game.json."""
    if not isinstance(project_cfg, dict):
        return None
    planner_cfg = project_cfg.get("planner")
    if not isinstance(planner_cfg, dict):
        return None
    raw = planner_cfg.get("tier_keywords")
    if not isinstance(raw, dict):
        return None
    cleaned: dict[str, tuple[str, ...]] = {}
    for tier in TIERS:
        items = raw.get(tier)
        if isinstance(items, (list, tuple)):
            vals = tuple(str(x).strip().lower() for x in items if str(x).strip())
            if vals:
                cleaned[tier] = vals
    return cleaned or None


def _matches_keywords(lower: str, tokens: set[str], keywords: tuple[str, ...]) -> bool:
    for kw in keywords:
        if kw in _SHORT_TOKEN_KEYWORDS:
            if kw in tokens or f"{kw}s" in tokens:
                return True
        elif kw in lower:
            return True
    return False


_SCRIPT_STORY_EXTS = (".rpy", ".ks")


def classify_context_tier(
    context: str,
    tier_keywords: dict[str, list[str] | tuple[str, ...]] | None = None,
) -> str:
    """Classify a context/category/filename into P1_foundation, P2_story_main, or P3_story_extra."""
    raw = (context or "").strip()
    if not raw:
        return "P3_story_extra"
    lower = raw.lower()
    camel_normalized = _CAMEL_SPLIT_RE.sub(r"\1_\2", raw).lower()
    tokens = {tok for tok in _TOKEN_SPLIT_RE.split(camel_normalized) if tok}
    extra_p3 = tuple(str(k).strip().lower() for k in (tier_keywords or {}).get("P3_story_extra", ()) if str(k).strip())
    extra_p1 = tuple(str(k).strip().lower() for k in (tier_keywords or {}).get("P1_foundation", ()) if str(k).strip())
    extra_p2 = tuple(str(k).strip().lower() for k in (tier_keywords or {}).get("P2_story_main", ()) if str(k).strip())
    if _matches_keywords(lower, tokens, _P3_KEYWORDS + extra_p3):
        return "P3_story_extra"
    if _matches_keywords(lower, tokens, _P1_KEYWORDS + extra_p1):
        return "P1_foundation"
    if (
        _matches_keywords(lower, tokens, _P2_KEYWORDS + extra_p2)
        or _CHAPTER_SHORT_RE.search(lower)
        or lower.endswith(_SCRIPT_STORY_EXTS)
    ):
        return "P2_story_main"
    return "P3_story_extra"


def _word_count(text: str) -> int:
    return len(text.split()) if text else 0


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return slug[:28] or "misc"


def _make_chunk(chunk_idx: int, tier: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
    contexts: list[str] = []
    seen_ctx: set[str] = set()
    words = 0
    for entry in entries:
        ctx = str(entry.get("context") or "")
        if ctx not in seen_ctx:
            seen_ctx.add(ctx)
            contexts.append(ctx)
        words += _word_count(str(entry.get("source") or ""))

    tier_short = tier.split("_", 1)[0]
    primary = contexts[0] if contexts else "misc"
    chunk_id = f"{chunk_idx:03d}_{tier_short}_{_slugify(primary)}"
    entry_count = len(entries)
    est_tokens = int(words * 1.8 + entry_count * 25)
    return {
        "id": chunk_id,
        "tier": tier,
        "contexts": contexts,
        "entry_count": entry_count,
        "word_count": words,
        "est_tokens": est_tokens,
        "entries": [
            {
                "key": "" if e["key"] is None else str(e["key"]),
                "context": "" if e.get("context") is None else str(e.get("context")),
                "source": "" if e.get("source") is None else str(e.get("source")),
                "target": "" if e.get("target") is None else str(e.get("target")),
                **(
                    {"speaker": str(e["speaker"])}
                    if e.get("speaker") is not None and str(e.get("speaker")).strip()
                    else {}
                ),
            }
            for e in entries
        ],
    }


def estimate_workload(
    master_path: str | Path,
    max_words: int = 6000,
    tier_keywords: dict[str, list[str] | tuple[str, ...]] | None = None,
) -> dict[str, Any]:
    """Estimate localization workload and build a boundary-preserving tiered chunk plan."""
    if max_words <= 0:
        raise ValueError(f"max_words must be positive, got {max_words}")

    rows = read_master_tsv(master_path)

    total_keys = len(rows)
    already_translated = 0
    total_source_words = 0
    remaining_source_words = 0

    by_tier_context: dict[str, OrderedDict[str, list[dict[str, Any]]]] = {
        tier: OrderedDict() for tier in TIERS
    }

    for row in rows:
        words = _word_count(str(row.get("source") or ""))
        total_source_words += words
        if str(row.get("target") or "").strip():
            already_translated += 1
        else:
            remaining_source_words += words

        ctx = str(row.get("context") or "")
        tier = classify_context_tier(ctx, tier_keywords=tier_keywords)
        by_tier_context[tier].setdefault(ctx, []).append(row)

    remaining_keys = total_keys - already_translated
    estimated_output_tokens = int(remaining_source_words * 1.8 + remaining_keys * 25)

    chunks: list[dict[str, Any]] = []
    chunk_idx = 1

    for tier in TIERS:
        current_entries: list[dict[str, Any]] = []
        current_words = 0

        for _ctx, group_entries in by_tier_context[tier].items():
            group_words = sum(_word_count(str(e.get("source") or "")) for e in group_entries)

            if group_words <= max_words:
                if current_entries and current_words + group_words > max_words:
                    chunks.append(_make_chunk(chunk_idx, tier, current_entries))
                    chunk_idx += 1
                    current_entries = []
                    current_words = 0
                current_entries.extend(group_entries)
                current_words += group_words
            else:
                # Oversized context: flush pending small contexts first, then split cleanly
                if current_entries:
                    chunks.append(_make_chunk(chunk_idx, tier, current_entries))
                    chunk_idx += 1
                    current_entries = []
                    current_words = 0

                for entry in group_entries:
                    ewords = _word_count(str(entry.get("source") or ""))
                    if current_entries and current_words + ewords > max_words:
                        chunks.append(_make_chunk(chunk_idx, tier, current_entries))
                        chunk_idx += 1
                        current_entries = []
                        current_words = 0
                    current_entries.append(entry)
                    current_words += ewords

        if current_entries:
            chunks.append(_make_chunk(chunk_idx, tier, current_entries))
            chunk_idx += 1

    return {
        "total_keys": total_keys,
        "already_translated": already_translated,
        "remaining_keys": remaining_keys,
        "total_source_words": total_source_words,
        "remaining_source_words": remaining_source_words,
        "estimated_output_tokens": estimated_output_tokens,
        "recommended_chunks": len(chunks),
        "chunks": chunks,
    }
