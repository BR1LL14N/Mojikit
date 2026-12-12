"""Lossless LucaSystem / PROTOTYPE image PAK (flags 02060301) and CZ1 codec."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from PIL import Image


def _require_pil_image() -> Any:
    try:
        from PIL import Image
    except ImportError as exc:
        raise ImportError(
            "Pillow is required for CZ1 image decoding/encoding. "
            "Install with: pip install Pillow (or pip install -e .[images])"
        ) from exc
    return Image

_IMAGE_PAK_FLAGS = b"\x02\x06\x03\x01"
_CZ1_MAGIC = b"CZ1\x00"
_CZ1_MAX_PART_CODES = 65277  # 0xFEFD: resets LZW dict before hitting 0xFFFF


@dataclass
class ImagePakEntry:
    name: str
    data: bytes
    offset_units: int
    size: int


@dataclass
class ParsedImagePak:
    header_size: int
    file_count: int
    block_size: int
    raw_prefix_header: bytes  # bytes 0x00..0x34
    raw_tail_header: bytes    # bytes 0x34 + file_count*8 .. header_size (names + hash table)
    entries: list[ImagePakEntry]


@dataclass
class Cz1Meta:
    raw_header: bytes         # exact original header bytes (typically 28 bytes)
    width: int
    height: int
    bpp: int
    colorblock: int
    palette: bytes | None     # 1024-byte RGBA palette when bpp in (8, 248)


def unpack_image_pak(source: str | Path | bytes) -> ParsedImagePak:
    """Parse an unencrypted LucaSystem image PAK (PARTS.PAK, SYSCG.PAK, OTHCG.PAK)."""
    raw = source if isinstance(source, (bytes, bytearray)) else Path(source).read_bytes()
    if len(raw) < 0x34:
        raise ValueError(f"Image PAK too small ({len(raw)} bytes)")
    flags = raw[0x20:0x24]
    if flags != _IMAGE_PAK_FLAGS:
        raise ValueError(
            f"Unsupported image PAK flags {flags.hex()} (expected {_IMAGE_PAK_FLAGS.hex()})"
        )

    header_size, file_count, _unk2, block_size = struct.unpack_from("<IIII", raw, 0)
    u32s = struct.unpack_from("<13I", raw, 0)
    table_end = 0x34 + file_count * 8
    if header_size < table_end or header_size > len(raw):
        raise ValueError(f"Invalid image PAK header_size=0x{header_size:x}")

    name_off = u32s[12] if u32s[12] >= table_end else u32s[4]
    cur = name_off
    z0 = raw.find(b"\x00", cur)
    if z0 > cur and raw[cur:z0].decode("cp932", errors="ignore").endswith("/"):
        cur = z0 + 1

    names: list[str] = []
    for _ in range(file_count):
        z = raw.find(b"\x00", cur)
        if z < 0 or z >= header_size:
            raise ValueError("Truncated image PAK name table")
        names.append(raw[cur:z].decode("cp932", errors="ignore"))
        cur = z + 1

    entries: list[ImagePakEntry] = []
    for i, name in enumerate(names):
        off_u, sz = struct.unpack_from("<II", raw, 0x34 + i * 8)
        byte_off = off_u * block_size
        if byte_off + sz > len(raw):
            raise ValueError(f"Image PAK entry {name!r} out of bounds")
        entries.append(
            ImagePakEntry(
                name=name,
                data=bytes(raw[byte_off : byte_off + sz]),
                offset_units=off_u,
                size=sz,
            )
        )

    return ParsedImagePak(
        header_size=header_size,
        file_count=file_count,
        block_size=block_size,
        raw_prefix_header=bytes(raw[:0x34]),
        raw_tail_header=bytes(raw[table_end:header_size]),
        entries=entries,
    )


def pack_image_pak(
    parsed: ParsedImagePak,
    replacements: dict[str, bytes] | None = None,
) -> bytes:
    """Repack a ParsedImagePak while preserving its exact name/hash table."""
    rep = replacements or {}
    bsz = parsed.block_size
    if parsed.header_size % bsz != 0:
        raise ValueError(
            f"header_size 0x{parsed.header_size:x} not aligned to block_size {bsz}"
        )

    cur_units = parsed.header_size // bsz
    table = bytearray()
    body = bytearray()

    for ent in parsed.entries:
        data = rep.get(ent.name, ent.data)
        sz = len(data)
        table.extend(struct.pack("<II", cur_units, sz))
        body.extend(data)
        padded_sz = ((sz + bsz - 1) // bsz) * bsz if sz > 0 else 0
        if padded_sz > sz:
            body.extend(b"\x00" * (padded_sz - sz))
        cur_units += padded_sz // bsz

    out = bytearray()
    out.extend(parsed.raw_prefix_header)
    out.extend(table)
    out.extend(parsed.raw_tail_header)
    if len(out) != parsed.header_size:
        raise AssertionError(f"Header mismatch: {len(out)} != {parsed.header_size}")
    out.extend(body)
    return bytes(out)


def decode_cz1(data: bytes) -> tuple[Image.Image, Cz1Meta]:
    """Decode a Prototype/LucaSystem CZ1 image (32bpp RGBA, 8bpp, or 248bpp indexed)."""
    if len(data) < 28 or data[:4] != _CZ1_MAGIC:
        raise ValueError(f"Invalid CZ1 magic: {data[:4]!r}")

    hdr_len, w, h, bpp, colorblock = struct.unpack_from("<IHHHH", data, 4)
    pos = hdr_len
    palette: bytes | None = None
    if bpp in (8, 248):
        palette = bytes(data[pos : pos + 1024])
        pos += 1024
    elif bpp != 32:
        raise ValueError(f"Unsupported CZ1 bpp={bpp}")

    part_count = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    parts = [struct.unpack_from("<II", data, pos + i * 8) for i in range(part_count)]
    pos += part_count * 8

    raw_out = bytearray()
    for code_count, raw_sz in parts:
        codes = struct.unpack_from(f"<{code_count}H", data, pos)
        pos += code_count * 2
        dic = [bytes([i]) for i in range(256)] + [b""]  # 256 reserved; new entries start at 257
        out = bytearray()
        if codes:
            prev = dic[codes[0]]
            out.extend(prev)
            for c in codes[1:]:
                if c < len(dic):
                    entry = dic[c]
                elif c == len(dic):
                    entry = prev + prev[:1]
                else:
                    raise ValueError(f"Invalid CZ1 LZW code {c} (dict={len(dic)})")
                out.extend(entry)
                if len(dic) < 0x10000:
                    dic.append(prev + entry[:1])
                prev = entry
        raw_out.extend(out[:raw_sz])

    Image = _require_pil_image()
    if bpp == 32:
        img = Image.frombytes("RGBA", (w, h), bytes(raw_out[: w * h * 4]))
    else:
        assert palette is not None
        pal_lut = [palette[i * 4 : i * 4 + 4] for i in range(256)]
        rgba = bytearray(w * h * 4)
        for idx, px in enumerate(raw_out[: w * h]):
            rgba[idx * 4 : idx * 4 + 4] = pal_lut[px]
        img = Image.frombytes("RGBA", (w, h), bytes(rgba))

    meta = Cz1Meta(
        raw_header=bytes(data[:hdr_len]),
        width=w,
        height=h,
        bpp=bpp,
        colorblock=colorblock,
        palette=palette,
    )
    return img, meta


def _lzw_compress_cz1_parts(raw_pixels: bytes) -> list[tuple[bytes, int]]:
    """Compress raw pixel bytes into Prototype CZ1 16-bit LZW parts."""
    parts: list[tuple[bytes, int]] = []
    n = len(raw_pixels)
    pos = 0
    while pos < n:
        # Dictionary maps byte-string -> uint16 code; 0..255 literals, 256 reserved, new start at 257
        dic: dict[bytes, int] = {bytes([i]): i for i in range(256)}
        next_code = 257
        codes: list[int] = []
        part_start = pos

        cur = raw_pixels[pos : pos + 1]
        pos += 1
        while pos < n and len(codes) < _CZ1_MAX_PART_CODES - 1:
            nxt = raw_pixels[pos : pos + 1]
            cand = cur + nxt
            if cand in dic:
                cur = cand
                pos += 1
            else:
                codes.append(dic[cur])
                if next_code < 0xFFFF:
                    dic[cand] = next_code
                    next_code += 1
                cur = nxt
                pos += 1
        codes.append(dic[cur])
        part_raw_len = pos - part_start
        comp_bytes = struct.pack(f"<{len(codes)}H", *codes)
        parts.append((comp_bytes, part_raw_len))
    return parts


def _quantize_to_palette(img: Image.Image, palette: bytes) -> bytes:
    """Map an RGBA image onto an existing 256-entry (1024-byte) RGBA palette."""
    rgba = img.convert("RGBA")
    pal_entries = [
        (palette[i * 4], palette[i * 4 + 1], palette[i * 4 + 2], palette[i * 4 + 3])
        for i in range(256)
    ]
    exact_map: dict[tuple[int, int, int, int], int] = {}
    for idx, col in enumerate(pal_entries):
        if col not in exact_map:
            exact_map[col] = idx

    # Pre-group unique palette colors for fast nearest-neighbor lookup on cache misses
    unique_pal = list(exact_map.items())
    cache: dict[tuple[int, int, int, int], int] = dict(exact_map)

    pixels = list(rgba.getdata())
    out = bytearray(len(pixels))
    for i, px in enumerate(pixels):
        idx = cache.get(px)
        if idx is None:
            r, g, b, a = px
            best_idx = 0
            best_dist = 1 << 60
            for (pr, pg, pb, pa), pidx in unique_pal:
                # Weight alpha heavily so transparent stays transparent
                da = a - pa
                if a == 0 and pa == 0:
                    dist = 0
                else:
                    dr = r - pr
                    dg = g - pg
                    db = b - pb
                    dist = dr * dr + dg * dg + db * db + 4 * da * da
                if dist < best_dist:
                    best_dist = dist
                    best_idx = pidx
                    if dist == 0:
                        break
            cache[px] = best_idx
            idx = best_idx
        out[i] = idx
    return bytes(out)


def encode_cz1(img: Image.Image, meta: Cz1Meta) -> bytes:
    """Encode a PIL Image back to CZ1 matching the original Cz1Meta header & bpp."""
    rgba = img.convert("RGBA")
    if rgba.size != (meta.width, meta.height):
        raise ValueError(
            f"CZ1 dimensions mismatch: image {rgba.size} != expected {(meta.width, meta.height)}"
        )

    if meta.bpp == 32:
        raw_pixels = rgba.tobytes()
    elif meta.bpp in (8, 248):
        if meta.palette is None or len(meta.palette) != 1024:
            raise ValueError(f"CZ1 bpp={meta.bpp} requires 1024-byte palette")
        raw_pixels = _quantize_to_palette(rgba, meta.palette)
    else:
        raise ValueError(f"Unsupported CZ1 bpp={meta.bpp}")

    parts = _lzw_compress_cz1_parts(raw_pixels)
    out = bytearray()
    out.extend(meta.raw_header)
    if meta.palette is not None:
        out.extend(meta.palette)
    out.extend(struct.pack("<I", len(parts)))
    for comp_bytes, raw_sz in parts:
        out.extend(struct.pack("<II", len(comp_bytes) // 2, raw_sz))
    for comp_bytes, _raw_sz in parts:
        out.extend(comp_bytes)
    return bytes(out)
