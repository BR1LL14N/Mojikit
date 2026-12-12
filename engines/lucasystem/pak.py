"""Reader and deterministic writer for LucaSystem / PROTOTYPE .PAK v3/v4 archives."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

_PAK_MAGIC_FLAGS = b"\x01\x06\x0b\x08"
_HEADER_SIZE = 0x2C


def xxh64(data: bytes, seed: int = 0) -> bytes:
    """Compute little-endian 8-byte XXH64 digest using pure Python stdlib."""
    p1 = 0x9E3779B185EBCA87
    p2 = 0xC2B2AE3D27D4EB4F
    p3 = 0x165667B19E3779F9
    p4 = 0x85EBCA77C2B2AE63
    p5 = 0x27D4EB2F165667C5
    mask = 0xFFFFFFFFFFFFFFFF

    def rotl(val: int, bits: int) -> int:
        return ((val << bits) | (val >> (64 - bits))) & mask

    def rnd(acc: int, lane: int) -> int:
        acc = (acc + lane * p2) & mask
        return (rotl(acc, 31) * p1) & mask

    def merge_round(acc: int, val: int) -> int:
        acc ^= rnd(0, val)
        return ((acc * p1) + p4) & mask

    n = len(data)
    pos = 0
    if n >= 32:
        v1 = (seed + p1 + p2) & mask
        v2 = (seed + p2) & mask
        v3 = seed & mask
        v4 = (seed - p1) & mask
        while pos <= n - 32:
            l1, l2, l3, l4 = struct.unpack_from("<4Q", data, pos)
            v1 = rnd(v1, l1)
            v2 = rnd(v2, l2)
            v3 = rnd(v3, l3)
            v4 = rnd(v4, l4)
            pos += 32
        h = (rotl(v1, 1) + rotl(v2, 7) + rotl(v3, 12) + rotl(v4, 18)) & mask
        h = merge_round(h, v1)
        h = merge_round(h, v2)
        h = merge_round(h, v3)
        h = merge_round(h, v4)
    else:
        h = (seed + p5) & mask

    h = (h + n) & mask
    while pos <= n - 8:
        lane = struct.unpack_from("<Q", data, pos)[0]
        h = ((rotl(h ^ rnd(0, lane), 27) * p1) + p4) & mask
        pos += 8
    if pos <= n - 4:
        lane32 = struct.unpack_from("<I", data, pos)[0]
        h = ((rotl(h ^ ((lane32 * p1) & mask), 23) * p2) + p3) & mask
        pos += 4
    while pos < n:
        h = (rotl(h ^ ((data[pos] * p5) & mask), 11) * p1) & mask
        pos += 1

    h ^= h >> 33
    h = (h * p2) & mask
    h ^= h >> 29
    h = (h * p3) & mask
    h ^= h >> 32
    return struct.pack("<Q", h)


@dataclass
class PakHeader:
    data_start: int
    count: int
    unk1: int = 1
    align: int = 4
    reserved: bytes = b"\x00" * 16
    flags: bytes = _PAK_MAGIC_FLAGS


@dataclass
class PakEntry:
    name: str
    data: bytes
    xxh64: bytes


@dataclass
class ParsedPak:
    header: PakHeader
    entries: list[PakEntry]


def unpack_pak(raw_or_path: bytes | str | Path) -> ParsedPak:
    """Parse a LucaSystem .PAK archive and verify XXH64 integrity when present."""
    raw = (
        Path(raw_or_path).read_bytes()
        if isinstance(raw_or_path, (str, Path))
        else raw_or_path
    )
    if len(raw) < _HEADER_SIZE:
        raise ValueError(f"PAK buffer too small ({len(raw)} bytes)")

    data_start, count, unk1, align = struct.unpack_from("<4I", raw, 0)
    if align <= 0 or data_start > len(raw):
        raise ValueError(f"Invalid PAK header: data_start={data_start}, align={align}")

    reserved = raw[0x10:0x20]
    flags = raw[0x20:0x24]
    names_end, names_start = struct.unpack_from("<II", raw, 0x24)
    if flags != _PAK_MAGIC_FLAGS:
        raise ValueError(f"Unsupported LucaSystem PAK flags {flags.hex()} (expected {_PAK_MAGIC_FLAGS.hex()})")
    if names_start > names_end or names_end > data_start:
        raise ValueError(f"Invalid PAK name table bounds: {names_start}..{names_end} (data_start={data_start})")

    name_chunks = [c for c in raw[names_start:names_end].split(b"\x00") if c]
    if len(name_chunks) != count:
        raise ValueError(f"PAK name count mismatch: expected {count}, got {len(name_chunks)}")

    entries: list[PakEntry] = []
    pos = _HEADER_SIZE
    for i in range(count):
        off_div, size = struct.unpack_from("<II", raw, pos)
        pos += 8
        abs_off = off_div * align
        if abs_off < data_start or abs_off + size > len(raw):
            raise ValueError(f"PAK entry {i} out of bounds: off={abs_off}, size={size}")
        payload = raw[abs_off : abs_off + size]
        stored_hash = raw[names_end + i * 8 : names_end + (i + 1) * 8]
        entries.append(
            PakEntry(
                name=name_chunks[i].decode("utf-8", errors="replace"),
                data=payload,
                xxh64=stored_hash,
            )
        )

    return ParsedPak(
        header=PakHeader(
            data_start=data_start,
            count=count,
            unk1=unk1,
            align=align,
            reserved=reserved,
            flags=flags,
        ),
        entries=entries,
    )


def pack_pak(
    entries: dict[str, bytes] | Iterable[tuple[str, bytes]],
    header: PakHeader | None = None,
) -> bytes:
    """Pack named entries into a valid LucaSystem .PAK archive with XXH64 table."""
    items = list(entries.items()) if isinstance(entries, dict) else list(entries)
    count = len(items)
    align = header.align if header is not None else 4
    unk1 = header.unk1 if header is not None else 1
    reserved = header.reserved if header is not None else (b"\x00" * 16)
    flags = header.flags if header is not None else _PAK_MAGIC_FLAGS

    names_start = _HEADER_SIZE + count * 8
    name_blob = b"\x00".join(name.encode("utf-8") for name, _ in items) + b"\x00"
    names_end = names_start + len(name_blob)
    hash_table_end = names_end + count * 8
    pad_hdr = (align - (hash_table_end % align)) % align
    data_start = hash_table_end + pad_hdr

    entry_table = bytearray()
    hash_table = bytearray()
    payload_buf = bytearray()

    for _name, payload in items:
        abs_off = data_start + len(payload_buf)
        if abs_off % align != 0:
            raise ValueError(f"Internal alignment error at offset {abs_off}")
        entry_table.extend(struct.pack("<II", abs_off // align, len(payload)))
        hash_table.extend(xxh64(payload, seed=0))
        payload_buf.extend(payload)
        rem = len(payload) % align
        if rem:
            payload_buf.extend(b"\x00" * (align - rem))

    hdr_buf = bytearray(_HEADER_SIZE)
    struct.pack_into("<4I", hdr_buf, 0, data_start, count, unk1, align)
    hdr_buf[0x10:0x20] = reserved[:16].ljust(16, b"\x00")
    hdr_buf[0x20:0x24] = flags[:4]
    struct.pack_into("<II", hdr_buf, 0x24, names_end, names_start)

    return bytes(hdr_buf) + bytes(entry_table) + name_blob + bytes(hash_table) + (b"\x00" * pad_hdr) + bytes(payload_buf)
