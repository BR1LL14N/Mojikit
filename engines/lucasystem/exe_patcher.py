"""Safe, strictly-bounded in-place .rdata string patcher for LucaSystem PE executables."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_PRINTF_TOKEN_RE = re.compile(r"%%|%[0-9.\-+]*[dfsxX]")
_LUCA_TAG_RE = re.compile(r"\$[A-Za-z][0-9]*")


def _extract_format_tokens(text: str) -> list[str]:
    tokens = _PRINTF_TOKEN_RE.findall(text) + _LUCA_TAG_RE.findall(text)
    return sorted(tokens)


def validate_exe_entry(
    exe_bytes: bytes | bytearray,
    entry: dict[str, Any],
) -> tuple[int, int, bytes, bytes]:
    """Validate an EXE .rdata string entry against exact file bytes and slot bounds.

    Returns ``(offset, max_bytes, src_bytes, tgt_bytes)`` or raises ``ValueError``.
    """
    raw_offset = entry.get("offset")
    offset = int(raw_offset, 0) if isinstance(raw_offset, str) else int(raw_offset)
    max_bytes = int(entry["max_bytes"])
    source = str(entry["source"])
    target = str(entry["target"])

    src_bytes = source.encode("utf-8")
    tgt_bytes = target.encode("utf-8")

    if offset < 0 or offset + max_bytes + 1 > len(exe_bytes):
        raise ValueError(
            f"EXE patch offset 0x{offset:x} (+{max_bytes + 1}) out of bounds (size={len(exe_bytes)})"
        )
    if len(src_bytes) > max_bytes:
        raise ValueError(
            f"EXE entry 0x{offset:x}: source length {len(src_bytes)} exceeds max_bytes={max_bytes}"
        )
    if b"\x00" in tgt_bytes:
        raise ValueError(f"EXE entry 0x{offset:x}: target contains embedded NUL byte")
    if len(tgt_bytes) > max_bytes:
        raise ValueError(
            f"EXE entry 0x{offset:x} ({source!r}): target UTF-8 length {len(tgt_bytes)} "
            f"exceeds slot capacity {max_bytes} ({target!r})"
        )

    # Verify exact original bytes and strictly-NUL padding through offset + max_bytes + 1
    actual_src = bytes(exe_bytes[offset : offset + len(src_bytes)])
    if actual_src != src_bytes:
        raise ValueError(
            f"EXE entry 0x{offset:x}: source mismatch! expected {src_bytes!r}, got {actual_src!r}"
        )
    actual_pad = bytes(exe_bytes[offset + len(src_bytes) : offset + max_bytes + 1])
    if any(b != 0 for b in actual_pad):
        raise ValueError(
            f"EXE entry 0x{offset:x}: non-zero byte inside claimed padding slot "
            f"(max_bytes={max_bytes}): {actual_pad!r}"
        )

    # Verify printf / LucaSystem control tags match
    if _extract_format_tokens(source) != _extract_format_tokens(target):
        raise ValueError(
            f"EXE entry 0x{offset:x}: format/tag mismatch: "
            f"expected {_extract_format_tokens(source)}, got {_extract_format_tokens(target)}"
        )

    return offset, max_bytes, src_bytes, tgt_bytes


def patch_exe_bytes(
    exe_bytes: bytes,
    entries: list[dict[str, Any]],
) -> tuple[bytes, dict[str, Any]]:
    """Apply strictly-bounded in-place UTF-8 replacements to an EXE image.

    Preserves exact file length, PE headers, code sections, and every byte outside
    validated NUL-terminated ``.rdata`` string slots.
    """
    buf = bytearray(exe_bytes)
    seen_ranges: list[tuple[int, int]] = []
    patched = 0
    unchanged = 0

    for entry in entries:
        target = str(entry.get("target") or "")
        if not target.strip():
            unchanged += 1
            continue
        offset, max_bytes, src_bytes, tgt_bytes = validate_exe_entry(exe_bytes, entry)
        slot_end = offset + max_bytes + 1
        for prev_start, prev_end in seen_ranges:
            if not (slot_end <= prev_start or offset >= prev_end):
                raise ValueError(
                    f"Overlapping EXE patch slots: 0x{offset:x}..0x{slot_end:x} "
                    f"overlaps 0x{prev_start:x}..0x{prev_end:x}"
                )
        seen_ranges.append((offset, slot_end))

        if tgt_bytes == src_bytes:
            unchanged += 1
            continue

        pad_len = (max_bytes + 1) - len(tgt_bytes)
        buf[offset:slot_end] = tgt_bytes + (b"\x00" * pad_len)
        patched += 1

    if len(buf) != len(exe_bytes):
        raise AssertionError("In-place EXE patch must never change file size")

    audit = {
        "entries_total": len(entries),
        "entries_patched": patched,
        "entries_unchanged": unchanged,
        "file_size": len(buf),
    }
    return bytes(buf), audit


def load_exe_strings_manifest(manifest_path: str | Path) -> dict[str, Any]:
    path = Path(manifest_path)
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError(f"Invalid EXE strings manifest: {path}")
    return data
