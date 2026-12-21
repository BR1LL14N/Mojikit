"""UE5 Zen Package (FZenPackageHeader) parser and binary-safe FString text extractor/patcher."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path

_EXPORT_ENTRY_SIZE = 72
_SUMMARY_MIN_SIZE = 52
_MAX_FSTRING_CHARS = 16384
_LANG_TAG_RE = re.compile(r"^[a-z]{2,3}(?:-[a-z0-9]{2,8}){0,2}$", re.IGNORECASE)


@dataclass(frozen=True)
class ZenExportEntry:
    index: int
    entry_offset: int
    cooked_serial_offset: int
    cooked_serial_size: int
    file_offset: int


@dataclass(frozen=True)
class ZenHeaderInfo:
    header_size: int
    cooked_header_size: int
    export_map_offset: int
    export_bundle_entries_offset: int
    exports: list[ZenExportEntry]
    offsets_relative_to_header: bool = True


@dataclass(frozen=True)
class ZenTextRow:
    key: str
    context: str
    source: str
    target: str
    byte_offset: int
    byte_length: int


@dataclass(frozen=True)
class MultilangCellSpan:
    text: str
    byte_offset: int
    byte_length: int


@dataclass(frozen=True)
class MultilangRowSpan:
    key: str
    cells: list[MultilangCellSpan]
    row_header: bytes = b"\x00\x05"


@dataclass(frozen=True)
class MultilangTableInfo:
    languages: list[str]
    rows: list[MultilangRowSpan]
    export_index: int
    root_header: bytes = b"\x01\x05"
    trailing_bytes: bytes = b"\x00\x00\x00\x00"


def _encode_fstring(value: str) -> bytes:
    if not value:
        return struct.pack("<i", 0)
    if all(ord(ch) < 0x80 for ch in value):
        raw = value.encode("ascii") + b"\x00"
        return struct.pack("<i", len(raw)) + raw
    raw = (value + "\x00").encode("utf-16-le")
    return struct.pack("<i", -(len(value) + 1)) + raw


def _read_fstring_exact(buf: bytes, pos: int, limit: int) -> tuple[str, int, int] | None:
    """Read an Unreal FString strictly within buf[pos:limit], including empty strings (len==0)."""
    if pos + 4 > limit:
        return None
    (length,) = struct.unpack_from("<i", buf, pos)
    if length == 0:
        return "", 4, pos + 4
    if 1 <= length <= _MAX_FSTRING_CHARS:
        end = pos + 4 + length
        if end > limit or buf[end - 1] != 0:
            return None
        try:
            text = buf[pos + 4 : end - 1].decode("utf-8")
        except UnicodeDecodeError:
            return None
        return text, 4 + length, end
    if -_MAX_FSTRING_CHARS <= length <= -1:
        nbytes = (-length) * 2
        end = pos + 4 + nbytes
        if end > limit or buf[end - 2 : end] != b"\x00\x00":
            return None
        try:
            text = buf[pos + 4 : end - 2].decode("utf-16-le")
        except UnicodeDecodeError:
            return None
        return text, 4 + nbytes, end
    return None


def _try_decode_fstring_at(buf: bytes, pos: int, limit: int) -> tuple[str, int] | None:
    """Try to decode a valid non-empty printable null-terminated Unreal FString at buf[pos:limit]."""
    if pos + 4 > limit:
        return None
    (length,) = struct.unpack_from("<i", buf, pos)
    if length == 0:
        return None

    if 2 <= length <= _MAX_FSTRING_CHARS:
        end = pos + 4 + length
        if end > limit or buf[end - 1] != 0:
            return None
        raw = buf[pos + 4 : end - 1]
        if b"\x00" in raw:
            return None
        try:
            text = raw.decode("ascii")
        except UnicodeDecodeError:
            return None
        if not text or not all(0x20 <= ord(ch) < 0x7F or ch in "\r\n\t" for ch in text):
            return None
        if not any(ch.isalnum() for ch in text):
            return None
        return text, 4 + length

    if -_MAX_FSTRING_CHARS <= length <= -2:
        char_count = -length
        nbytes = char_count * 2
        end = pos + 4 + nbytes
        if end > limit or buf[end - 2 : end] != b"\x00\x00":
            return None
        raw = buf[pos + 4 : end - 2]
        try:
            text = raw.decode("utf-16-le")
        except UnicodeDecodeError:
            return None
        if "\x00" in text or not text:
            return None
        if not all(ord(ch) >= 0x20 or ch in "\r\n\t" for ch in text):
            return None
        if not any(ch.isalnum() or ord(ch) >= 0x00C0 for ch in text):
            return None
        return text, 4 + nbytes

    return None


def parse_zen_header(asset_bytes: bytes) -> ZenHeaderInfo | None:
    """Parse UE5 FZenPackageSummary & FExportMapEntry table (handles both relative & absolute serial offsets)."""
    total_len = len(asset_bytes)
    if total_len < _SUMMARY_MIN_SIZE:
        return None

    (
        has_ver,
        header_size,
        _name,
        _pkg_flags,
        cooked_header_size,
        _pub_hashes_off,
        _import_map_off,
        export_map_off,
        export_bundle_off,
        _dep_hdr_off,
        _dep_ent_off,
        _imp_pkg_off,
    ) = struct.unpack_from("<IIQIIiiiiiii", asset_bytes, 0)

    if has_ver not in (0, 1):
        return None
    if header_size < _SUMMARY_MIN_SIZE or header_size > total_len:
        return None
    if not (_SUMMARY_MIN_SIZE <= export_map_off < export_bundle_off <= header_size):
        return None
    map_bytes = export_bundle_off - export_map_off
    if map_bytes % _EXPORT_ENTRY_SIZE != 0:
        return None

    export_count = map_bytes // _EXPORT_ENTRY_SIZE
    raw_entries: list[tuple[int, int, int, int]] = []
    for idx in range(export_count):
        e_off = export_map_off + idx * _EXPORT_ENTRY_SIZE
        serial_off, serial_sz = struct.unpack_from("<QQ", asset_bytes, e_off)
        raw_entries.append((idx, e_off, serial_off, serial_sz))

    # Real UE5 Zen packages store CookedSerialOffset relative to HeaderSize (Export 0 starts at 0).
    # Synthetic fixtures may also store absolute file offsets (>= HeaderSize).
    is_relative = all(
        header_size + s_off + s_sz <= total_len
        for _, _, s_off, s_sz in raw_entries
    ) and any(s_off < header_size for _, _, s_off, _ in raw_entries)

    if is_relative:
        exports = [
            ZenExportEntry(
                index=idx,
                entry_offset=e_off,
                cooked_serial_offset=s_off,
                cooked_serial_size=s_sz,
                file_offset=header_size + s_off,
            )
            for idx, e_off, s_off, s_sz in raw_entries
        ]
        return ZenHeaderInfo(
            header_size=header_size,
            cooked_header_size=cooked_header_size,
            export_map_offset=export_map_off,
            export_bundle_entries_offset=export_bundle_off,
            exports=exports,
            offsets_relative_to_header=True,
        )

    is_absolute = all(
        header_size <= s_off and s_off + s_sz <= total_len
        for _, _, s_off, s_sz in raw_entries
    )
    if not is_absolute:
        return None

    exports = [
        ZenExportEntry(
            index=idx,
            entry_offset=e_off,
            cooked_serial_offset=s_off,
            cooked_serial_size=s_sz,
            file_offset=s_off,
        )
        for idx, e_off, s_off, s_sz in raw_entries
    ]
    return ZenHeaderInfo(
        header_size=header_size,
        cooked_header_size=cooked_header_size,
        export_map_offset=export_map_off,
        export_bundle_entries_offset=export_bundle_off,
        exports=exports,
        offsets_relative_to_header=False,
    )


def parse_zen_multilang_table(asset_bytes: bytes) -> MultilangTableInfo | None:
    """Detect and parse structured multi-language DataAssets (e.g., ULocalizeTextData) inside a Zen export."""
    hdr = parse_zen_header(asset_bytes)
    if hdr is None or not hdr.exports:
        return None

    for exp in hdr.exports:
        start = exp.file_offset
        end = exp.file_offset + exp.cooked_serial_size
        if end - start < 16:
            continue

        # Expect 2-byte FUnversionedHeader + int32 language count (2..64)
        root_hdr = asset_bytes[start : start + 2]
        pos = start + 2
        (lang_count,) = struct.unpack_from("<i", asset_bytes, pos)
        pos += 4
        if not (2 <= lang_count <= 64):
            continue

        languages: list[str] = []
        valid_langs = True
        for _ in range(lang_count):
            item = _read_fstring_exact(asset_bytes, pos, end)
            if item is None:
                valid_langs = False
                break
            lang_str, _, pos = item
            if not _LANG_TAG_RE.fullmatch(lang_str):
                valid_langs = False
                break
            languages.append(lang_str)
        if not valid_langs or pos + 4 > end:
            continue

        (row_count,) = struct.unpack_from("<i", asset_bytes, pos)
        pos += 4
        if not (0 <= row_count <= 200000):
            continue

        rows: list[MultilangRowSpan] = []
        valid_rows = True
        for _ in range(row_count):
            if pos + 2 > end:
                valid_rows = False
                break
            row_hdr = asset_bytes[pos : pos + 2]
            pos += 2  # 2-byte per-row FUnversionedHeader (e.g. 0x00 0x05)
            key_item = _read_fstring_exact(asset_bytes, pos, end)
            if key_item is None:
                valid_rows = False
                break
            key_str, _, pos = key_item
            if not key_str or pos + 4 > end:
                valid_rows = False
                break
            (txt_count,) = struct.unpack_from("<i", asset_bytes, pos)
            pos += 4
            if not (0 <= txt_count <= 64):
                valid_rows = False
                break
            cells: list[MultilangCellSpan] = []
            for _ in range(txt_count):
                cell_off = pos
                txt_item = _read_fstring_exact(asset_bytes, pos, end)
                if txt_item is None:
                    valid_rows = False
                    break
                txt_val, txt_len, pos = txt_item
                cells.append(MultilangCellSpan(text=txt_val, byte_offset=cell_off, byte_length=txt_len))
            if not valid_rows:
                break
            rows.append(MultilangRowSpan(key=key_str, cells=cells, row_header=row_hdr))

        if not valid_rows:
            continue
        # Trailing bytes in export must be small (typically 4-byte 0x00000000 UObject trailer)
        if 0 <= (end - pos) <= 16:
            return MultilangTableInfo(
                languages=languages,
                rows=rows,
                export_index=exp.index,
                root_header=root_hdr,
                trailing_bytes=asset_bytes[pos:end],
            )

    return None


def _resolve_language_index(
    languages: list[str],
    *,
    source_locale: str | None = None,
    source_column_index: int = 0,
) -> int:
    if source_locale:
        target_low = source_locale.strip().lower()
        for idx, lang in enumerate(languages):
            if lang.strip().lower() == target_low:
                return idx
        # Prefix match fallback (e.g. "en" -> "en-us")
        for idx, lang in enumerate(languages):
            if lang.strip().lower().startswith(f"{target_low}-"):
                return idx
    return max(0, min(source_column_index, len(languages) - 1))


def update_zen_package_export_sizes(
    asset_bytes: bytes,
    export_index: int,
    old_export_len: int,
    new_export_len: int,
) -> bytes:
    """Update FExportMapEntry CookedSerialSize and shift subsequent export offsets by delta."""
    delta = new_export_len - old_export_len
    if delta == 0:
        return asset_bytes

    hdr = parse_zen_header(asset_bytes)
    if hdr is None:
        return asset_bytes
    if not (0 <= export_index < len(hdr.exports)):
        raise IndexError(f"Export index {export_index} out of range (count={len(hdr.exports)})")

    buf = bytearray(asset_bytes)
    target = hdr.exports[export_index]
    new_size = target.cooked_serial_size + delta
    if new_size < 0:
        raise ValueError(f"Negative CookedSerialSize after resize: {new_size}")
    struct.pack_into("<Q", buf, target.entry_offset + 8, new_size)

    for later in hdr.exports[export_index + 1 :]:
        new_off = later.cooked_serial_offset + delta
        min_off = 0 if hdr.offsets_relative_to_header else hdr.header_size
        if new_off < min_off:
            raise ValueError(f"Invalid shifted CookedSerialOffset: {new_off}")
        struct.pack_into("<Q", buf, later.entry_offset, new_off)

    return bytes(buf)


def extract_zen_fstring_table(
    asset_bytes: bytes,
    asset_rel_path: str,
    *,
    source_locale: str | None = "en",
    source_column_index: int = 0,
    language_columns: list[str] | None = None,
    entry_stride: int | None = None,
) -> list[ZenTextRow]:
    """Extract localized text rows from a UE5 Zen DataAsset (structured multi-lang table or generic FString scan)."""
    clean_rel = asset_rel_path.replace("\\", "/").lstrip("/")
    stem = Path(clean_rel).stem

    # 1. Prefer structured multi-language DataAsset layout when detected
    ml_table = parse_zen_multilang_table(asset_bytes)
    if ml_table is not None:
        col_idx = _resolve_language_index(
            ml_table.languages,
            source_locale=source_locale,
            source_column_index=source_column_index,
        )
        rows: list[ZenTextRow] = []
        for r in ml_table.rows:
            if col_idx >= len(r.cells):
                continue
            cell = r.cells[col_idx]
            rows.append(
                ZenTextRow(
                    key=r.key,
                    context=clean_rel,
                    source=cell.text,
                    target="",
                    byte_offset=cell.byte_offset,
                    byte_length=cell.byte_length,
                )
            )
        return rows

    # 2. Fallback: generic FString scan inside export serial payloads
    hdr = parse_zen_header(asset_bytes)
    if hdr is not None and hdr.exports:
        ranges = [
            (exp.file_offset, exp.file_offset + exp.cooked_serial_size)
            for exp in hdr.exports
        ]
    else:
        ranges = [(0, len(asset_bytes))]

    found: list[tuple[int, int, str]] = []
    for start, end in ranges:
        pos = start
        while pos < end - 4:
            decoded = _try_decode_fstring_at(asset_bytes, pos, end)
            if decoded is not None:
                text, byte_len = decoded
                found.append((pos, byte_len, text))
                pos += byte_len
            else:
                pos += 1

    stride = entry_stride
    if stride is None and language_columns:
        stride = len(language_columns)

    rows = []
    if stride and stride > 1:
        col = max(0, min(source_column_index, stride - 1))
        for idx in range(col, len(found), stride):
            b_off, b_len, text = found[idx]
            rows.append(
                ZenTextRow(
                    key=f"{stem}@{b_off:08x}",
                    context=clean_rel,
                    source=text,
                    target="",
                    byte_offset=b_off,
                    byte_length=b_len,
                )
            )
    else:
        for b_off, b_len, text in found:
            rows.append(
                ZenTextRow(
                    key=f"{stem}@{b_off:08x}",
                    context=clean_rel,
                    source=text,
                    target="",
                    byte_offset=b_off,
                    byte_length=b_len,
                )
            )

    return rows


def patch_zen_fstring_table(
    asset_bytes: bytes,
    replacements: dict[int, str],
    *,
    partial: bool = False,
) -> tuple[bytes, int]:
    """Patch FStrings at exact byte offsets and update UE5 FExportMapEntry sizes/offsets safely."""
    if not replacements:
        return asset_bytes, 0

    hdr = parse_zen_header(asset_bytes)
    buf = bytearray(asset_bytes)
    export_deltas: dict[int, int] = {}
    patched_count = 0

    # Apply replacements from highest byte offset to lowest so earlier offsets stay valid
    for b_off in sorted(replacements.keys(), reverse=True):
        new_text = replacements[b_off]
        if new_text is None or (partial and not new_text.strip()) or not new_text.strip():
            continue

        decoded = _read_fstring_exact(asset_bytes, b_off, len(asset_bytes))
        if decoded is None:
            raise ValueError(f"No valid FString found at byte offset 0x{b_off:08x}")
        old_text, old_byte_len, _ = decoded
        if new_text == old_text:
            continue

        encoded_new = _encode_fstring(new_text)
        delta = len(encoded_new) - old_byte_len
        buf[b_off : b_off + old_byte_len] = encoded_new
        patched_count += 1

        if hdr is not None and delta != 0:
            for exp in hdr.exports:
                if exp.file_offset <= b_off < exp.file_offset + exp.cooked_serial_size:
                    export_deltas[exp.index] = export_deltas.get(exp.index, 0) + delta
                    break

    if hdr is not None and export_deltas:
        cumulative_shift = 0
        for exp in hdr.exports:
            exp_delta = export_deltas.get(exp.index, 0)
            new_off = exp.cooked_serial_offset + cumulative_shift
            new_sz = exp.cooked_serial_size + exp_delta
            if new_sz < 0:
                raise ValueError(f"Negative export size after patching export {exp.index}: {new_sz}")
            struct.pack_into("<QQ", buf, exp.entry_offset, new_off, new_sz)
            cumulative_shift += exp_delta

    return bytes(buf), patched_count


def patch_zen_asset_by_keys(
    asset_bytes: bytes,
    asset_rel_path: str,
    translations: dict[str, str],
    *,
    partial: bool = False,
    source_locale: str | None = "en",
    source_column_index: int = 0,
) -> tuple[bytes, int]:
    """Patch a Zen asset using semantic keys (multi-lang DataAsset) or '<stem>@<hex_offset>' keys."""
    ml_table = parse_zen_multilang_table(asset_bytes)
    if ml_table is not None:
        col_idx = _resolve_language_index(
            ml_table.languages,
            source_locale=source_locale,
            source_column_index=source_column_index,
        )
        offset_map: dict[int, str] = {}
        for r in ml_table.rows:
            if col_idx >= len(r.cells):
                continue
            cand = translations.get(r.key)
            if cand is not None:
                offset_map[r.cells[col_idx].byte_offset] = cand
        return patch_zen_fstring_table(asset_bytes, offset_map, partial=partial)

    stem = Path(asset_rel_path.replace("\\", "/")).stem
    prefix = f"{stem}@"
    offset_map = {}
    for key, val in translations.items():
        if not key.startswith(prefix):
            continue
        hex_part = key[len(prefix) :]
        try:
            b_off = int(hex_part, 16)
        except ValueError:
            continue
        offset_map[b_off] = val
    return patch_zen_fstring_table(asset_bytes, offset_map, partial=partial)


def append_language_to_zen_multilang_table(
    asset_bytes: bytes,
    target_locale: str,
    translations: dict[str, str],
    *,
    source_locale: str = "en",
    partial: bool = False,
    extra_rows: list[tuple[str, str]] | None = None,
) -> tuple[bytes, int]:
    """Append a new language column (and optional extra rows) to a UE5 multi-language DataAsset cleanly."""
    clean_locale = (target_locale or "").strip()
    if not clean_locale:
        raise ValueError("target_locale must be non-empty")

    hdr = parse_zen_header(asset_bytes)
    ml = parse_zen_multilang_table(asset_bytes)
    if hdr is None or ml is None:
        raise ValueError("Asset does not contain a recognized UE5 multi-language DataAsset table")

    exp = hdr.exports[ml.export_index]
    src_idx = _resolve_language_index(ml.languages, source_locale=source_locale)
    existing_target_idx: int | None = None
    for idx, lang in enumerate(ml.languages):
        if lang.strip().lower() == clean_locale.lower():
            existing_target_idx = idx
            break

    new_languages = list(ml.languages)
    if existing_target_idx is None:
        new_languages.append(clean_locale)
        target_col_idx = len(new_languages) - 1
    else:
        target_col_idx = existing_target_idx

    num_langs = len(new_languages)
    default_row_hdr = ml.rows[0].row_header if ml.rows else b"\x00\x05"

    new_export = bytearray()
    new_export.extend(ml.root_header)
    new_export.extend(struct.pack("<i", num_langs))
    for lang in new_languages:
        new_export.extend(_encode_fstring(lang))

    # Deduplicate any extra_rows that already exist in ml.rows
    existing_keys = {r.key for r in ml.rows}
    pending_extra = [
        (k, v) for (k, v) in (extra_rows or [])
        if str(k).strip() and str(k) not in existing_keys
    ]

    total_rows = len(ml.rows) + len(pending_extra)
    new_export.extend(struct.pack("<i", total_rows))

    patched_count = 0
    for row in ml.rows:
        orig_texts = [cell.text for cell in row.cells]
        fallback_src = orig_texts[src_idx] if src_idx < len(orig_texts) else (orig_texts[0] if orig_texts else "")
        cand = translations.get(row.key)
        if cand is not None and cand.strip():
            chosen = cand
            patched_count += 1
        elif partial or cand is None or not cand.strip():
            chosen = fallback_src
        else:
            chosen = fallback_src

        if existing_target_idx is None:
            row_texts = orig_texts + [chosen]
        else:
            row_texts = list(orig_texts)
            while len(row_texts) < num_langs:
                row_texts.append(fallback_src)
            row_texts[target_col_idx] = chosen

        new_export.extend(row.row_header)
        new_export.extend(_encode_fstring(row.key))
        new_export.extend(struct.pack("<i", len(row_texts)))
        for txt in row_texts:
            new_export.extend(_encode_fstring(txt))

    for extra_key, extra_label in pending_extra:
        new_export.extend(default_row_hdr)
        new_export.extend(_encode_fstring(str(extra_key)))
        new_export.extend(struct.pack("<i", num_langs))
        for _ in range(num_langs):
            new_export.extend(_encode_fstring(str(extra_label)))

    new_export.extend(ml.trailing_bytes)

    exp_start = exp.file_offset
    exp_end = exp.file_offset + exp.cooked_serial_size
    delta = len(new_export) - exp.cooked_serial_size

    out = bytearray(asset_bytes[:exp_start])
    out.extend(new_export)
    out.extend(asset_bytes[exp_end:])

    # Update FExportMapEntry CookedSerialSize and shift any subsequent exports
    struct.pack_into("<Q", out, exp.entry_offset + 8, len(new_export))
    if delta != 0:
        for later in hdr.exports[ml.export_index + 1 :]:
            struct.pack_into("<Q", out, later.entry_offset, later.cooked_serial_offset + delta)

    return bytes(out), patched_count
