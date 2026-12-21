"""Pure-Python Unreal Engine .locres (v0 Legacy through v3 Optimized) binary parser and serializer."""

from __future__ import annotations

import struct
import zlib
from collections import OrderedDict
from dataclasses import dataclass

LOCRES_MAGIC = bytes.fromhex("0E147475674A03FC4A15909DC3377F1B")


@dataclass
class LocresEntry:
    namespace: str
    key: str
    source_hash: int
    text: str
    ns_hash: int | None = None
    key_hash: int | None = None

    @property
    def full_key(self) -> str:
        return f"{self.namespace}::{self.key}" if self.namespace else self.key


@dataclass
class LocresData:
    version: int
    entries: list[LocresEntry]


def _read_fstring(buf: bytes, pos: int) -> tuple[str, int]:
    (length,) = struct.unpack_from("<i", buf, pos)
    pos += 4
    if length == 0:
        return "", pos
    if length > 0:
        raw = buf[pos : pos + length]
        if len(raw) != length:
            raise ValueError("Truncated ASCII FString in .locres")
        return raw.rstrip(b"\x00").decode("utf-8", errors="replace"), pos + length
    nbytes = (-length) * 2
    raw = buf[pos : pos + nbytes]
    if len(raw) != nbytes:
        raise ValueError("Truncated UTF-16LE FString in .locres")
    return raw.decode("utf-16-le", errors="replace").rstrip("\x00"), pos + nbytes


def _write_fstring(value: str) -> bytes:
    if not value:
        return struct.pack("<i", 0)
    if all(ord(ch) < 0x80 for ch in value):
        raw = value.encode("ascii") + b"\x00"
        return struct.pack("<i", len(raw)) + raw
    raw = (value + "\x00").encode("utf-16-le")
    return struct.pack("<i", -(len(value) + 1)) + raw


def _default_str_hash(value: str) -> int:
    if not value:
        return 0
    return zlib.crc32(value.encode("utf-16-le")) & 0xFFFFFFFF


def parse_locres(data: bytes) -> LocresData:
    """Parse Unreal Engine .locres binary payload (versions 0, 1, 2, and 3)."""
    if len(data) < 4:
        raise ValueError("Truncated .locres payload")

    if data[:16] != LOCRES_MAGIC:
        # Version 0: Legacy (no magic header)
        pos = 0
        (ns_count,) = struct.unpack_from("<I", data, pos)
        pos += 4
        entries: list[LocresEntry] = []
        for _ in range(ns_count):
            ns, pos = _read_fstring(data, pos)
            (key_count,) = struct.unpack_from("<I", data, pos)
            pos += 4
            for _ in range(key_count):
                key, pos = _read_fstring(data, pos)
                (src_hash,) = struct.unpack_from("<I", data, pos)
                pos += 4
                text, pos = _read_fstring(data, pos)
                entries.append(LocresEntry(namespace=ns, key=key, source_hash=src_hash, text=text))
        return LocresData(version=0, entries=entries)

    if len(data) < 25:
        raise ValueError("Truncated .locres header")

    version = data[16]
    if version not in (1, 2, 3):
        raise ValueError(f"Unsupported .locres version: {version}")

    (str_array_offset,) = struct.unpack_from("<q", data, 17)
    if str_array_offset < 25 or str_array_offset > len(data):
        raise ValueError(f"Invalid .locres string array offset: {str_array_offset}")

    # Parse localized string array
    spos = str_array_offset
    (str_count,) = struct.unpack_from("<i", data, spos)
    spos += 4
    strings: list[str] = []
    for _ in range(str_count):
        s_val, spos = _read_fstring(data, spos)
        if version >= 2:
            spos += 4  # int32 ref_count
        strings.append(s_val)

    pos = 25
    if version >= 2:
        # uint32 total entry count
        pos += 4

    (ns_count,) = struct.unpack_from("<I", data, pos)
    pos += 4

    entries = []
    for _ in range(ns_count):
        ns_hash: int | None = None
        if version >= 2:
            (ns_hash,) = struct.unpack_from("<I", data, pos)
            pos += 4
        ns, pos = _read_fstring(data, pos)
        (key_count,) = struct.unpack_from("<I", data, pos)
        pos += 4
        for _ in range(key_count):
            key_hash: int | None = None
            if version >= 2:
                (key_hash,) = struct.unpack_from("<I", data, pos)
                pos += 4
            key, pos = _read_fstring(data, pos)
            (src_hash,) = struct.unpack_from("<I", data, pos)
            pos += 4
            (str_idx,) = struct.unpack_from("<i", data, pos)
            pos += 4
            if not (0 <= str_idx < len(strings)):
                raise ValueError(f"Out-of-range .locres string index {str_idx} (table size={len(strings)})")
            entries.append(
                LocresEntry(
                    namespace=ns,
                    key=key,
                    source_hash=src_hash,
                    text=strings[str_idx],
                    ns_hash=ns_hash,
                    key_hash=key_hash,
                )
            )

    return LocresData(version=version, entries=entries)


def serialize_locres(locres: LocresData) -> bytes:
    """Serialize LocresData back into Unreal Engine .locres binary format."""
    version = locres.version
    if version not in (0, 1, 2, 3):
        raise ValueError(f"Unsupported .locres version for serialization: {version}")

    # Group entries by namespace preserving insertion order
    ns_groups: OrderedDict[str, list[LocresEntry]] = OrderedDict()
    ns_hashes: dict[str, int] = {}
    for entry in locres.entries:
        ns_groups.setdefault(entry.namespace, []).append(entry)
        if entry.namespace not in ns_hashes:
            ns_hashes[entry.namespace] = (
                entry.ns_hash if entry.ns_hash is not None else _default_str_hash(entry.namespace)
            )

    if version == 0:
        out = bytearray()
        out.extend(struct.pack("<I", len(ns_groups)))
        for ns, group in ns_groups.items():
            out.extend(_write_fstring(ns))
            out.extend(struct.pack("<I", len(group)))
            for entry in group:
                out.extend(_write_fstring(entry.key))
                out.extend(struct.pack("<I", entry.source_hash & 0xFFFFFFFF))
                out.extend(_write_fstring(entry.text))
        return bytes(out)

    # Deduplicate localized strings and compute reference counts
    str_to_idx: dict[str, int] = {}
    str_list: list[str] = []
    str_refs: list[int] = []
    entry_str_indices: list[int] = []
    for entry in locres.entries:
        idx = str_to_idx.get(entry.text)
        if idx is None:
            idx = len(str_list)
            str_to_idx[entry.text] = idx
            str_list.append(entry.text)
            str_refs.append(1)
        else:
            str_refs[idx] += 1
        entry_str_indices.append(idx)

    body = bytearray()
    if version >= 2:
        body.extend(struct.pack("<I", len(locres.entries)))
    body.extend(struct.pack("<I", len(ns_groups)))

    idx_map: dict[int, int] = {id(entry): sidx for entry, sidx in zip(locres.entries, entry_str_indices)}
    for ns, group in ns_groups.items():
        if version >= 2:
            body.extend(struct.pack("<I", ns_hashes[ns] & 0xFFFFFFFF))
        body.extend(_write_fstring(ns))
        body.extend(struct.pack("<I", len(group)))
        for entry in group:
            if version >= 2:
                k_hash = entry.key_hash if entry.key_hash is not None else _default_str_hash(entry.key)
                body.extend(struct.pack("<I", k_hash & 0xFFFFFFFF))
            body.extend(_write_fstring(entry.key))
            body.extend(struct.pack("<I", entry.source_hash & 0xFFFFFFFF))
            body.extend(struct.pack("<i", idx_map[id(entry)]))

    str_table = bytearray()
    str_table.extend(struct.pack("<i", len(str_list)))
    for text, ref_count in zip(str_list, str_refs):
        str_table.extend(_write_fstring(text))
        if version >= 2:
            str_table.extend(struct.pack("<i", ref_count))

    str_array_offset = 16 + 1 + 8 + len(body)
    return LOCRES_MAGIC + struct.pack("<Bq", version, str_array_offset) + bytes(body) + bytes(str_table)


def patch_locres_bytes(
    original: bytes,
    translations: dict[str, str],
    *,
    partial: bool = False,
) -> tuple[bytes, int]:
    """Apply key->target translations onto a .locres payload while preserving version and hashes."""
    locres = parse_locres(original)
    patched = 0
    for entry in locres.entries:
        candidate = translations.get(entry.full_key)
        if candidate is None and not entry.namespace:
            candidate = translations.get(entry.key)
        if candidate is None:
            continue
        if partial and not candidate.strip():
            continue
        if not candidate.strip():
            continue
        if candidate != entry.text:
            entry.text = candidate
        patched += 1

    return serialize_locres(locres), patched
