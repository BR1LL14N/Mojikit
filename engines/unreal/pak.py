"""Pure-Python Unreal Engine .pak (v8-v12) reader and uncompressed *_P.pak writer."""

from __future__ import annotations

import hashlib
import os
import struct
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from engines.unreal.codecs import decompress_block

PAK_MAGIC = 0x5A6F12E1
_FNV64_OFFSET_BASIS = 0xCBF29CE484222325
_FNV64_PRIME = 0x00000100000001B3


@dataclass(frozen=True)
class PakEntryInfo:
    path: str
    offset: int
    size: int
    uncompressed_size: int
    compression_method: str
    encrypted: bool
    compression_block_count: int = 0
    compression_block_size: int = 0


@dataclass
class PakInfo:
    path: Path
    version: int
    mount_point: str
    encrypted_index: bool
    encryption_guid: str
    compression_methods: list[str]
    entry_count: int
    entries: dict[str, PakEntryInfo] = field(default_factory=dict)


def _read_fstring(buf: bytes, pos: int) -> tuple[str, int]:
    (length,) = struct.unpack_from("<i", buf, pos)
    pos += 4
    if length == 0:
        return "", pos
    if length > 0:
        raw = buf[pos : pos + length]
        return raw.rstrip(b"\x00").decode("utf-8", errors="replace"), pos + length
    nbytes = (-length) * 2
    raw = buf[pos : pos + nbytes]
    return raw.decode("utf-16-le", errors="replace").rstrip("\x00"), pos + nbytes


def _write_fstring(value: str) -> bytes:
    if not value:
        return struct.pack("<i", 0)
    if all(ord(ch) < 0x80 for ch in value):
        raw = value.encode("ascii") + b"\x00"
        return struct.pack("<i", len(raw)) + raw
    raw = (value + "\x00").encode("utf-16-le")
    return struct.pack("<i", -(len(value) + 1)) + raw


def _fnv64_path_hash(path_lower: str, seed: int) -> int:
    """Compute Unreal PathHashIndex FNV1a-64 hash over UTF-16LE lowercased path + seed."""
    h = (_FNV64_OFFSET_BASIS + seed) & 0xFFFFFFFFFFFFFFFF
    for b in path_lower.encode("utf-16-le"):
        h = ((h * _FNV64_PRIME) ^ b) & 0xFFFFFFFFFFFFFFFF
    return h


def _decode_encoded_entry(
    enc: bytes,
    offset: int,
    methods: list[str],
) -> tuple[int, int, int, str, bool, int, int]:
    """Decode bit-packed UE4.25+/UE5 FPakEntry from EncodedPakEntries."""
    (flags,) = struct.unpack_from("<I", enc, offset)
    pos = offset + 4
    comp_method_idx = (flags >> 23) & 0x3F
    is_encrypted = bool((flags >> 22) & 1)
    comp_block_count = (flags >> 6) & 0xFFFF
    comp_block_size = (flags & 0x3F) << 11
    if comp_block_size == 0x3F << 11:
        # Sentinel for custom 32-bit block size stored after flags
        (comp_block_size,) = struct.unpack_from("<I", enc, pos)
        pos += 4

    offset_32 = bool((flags >> 31) & 1)
    uncomp_32 = bool((flags >> 30) & 1)
    size_32 = bool((flags >> 29) & 1)

    if offset_32:
        (file_offset,) = struct.unpack_from("<I", enc, pos)
        pos += 4
    else:
        (file_offset,) = struct.unpack_from("<Q", enc, pos)
        pos += 8

    if uncomp_32:
        (uncomp_size,) = struct.unpack_from("<I", enc, pos)
        pos += 4
    else:
        (uncomp_size,) = struct.unpack_from("<Q", enc, pos)
        pos += 8

    if comp_method_idx != 0:
        if size_32:
            (comp_size,) = struct.unpack_from("<I", enc, pos)
            pos += 4
        else:
            (comp_size,) = struct.unpack_from("<Q", enc, pos)
            pos += 8
    else:
        comp_size = uncomp_size

    method_name = methods[comp_method_idx] if comp_method_idx < len(methods) else f"Method#{comp_method_idx}"
    return (
        file_offset,
        comp_size,
        uncomp_size,
        method_name,
        is_encrypted,
        comp_block_count,
        comp_block_size,
    )


def inspect_pak(pak_path: str | Path) -> PakInfo:
    """Inspect an Unreal .pak file (v8-v12) without decompressing any payload blocks."""
    path = Path(pak_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"PAK archive not found: {path}")

    file_size = path.stat().st_size
    if file_size < 44:
        raise ValueError(f"File too small to be a valid Unreal .pak: {path}")

    with path.open("rb") as handle:
        tail_len = min(512, file_size)
        handle.seek(file_size - tail_len)
        tail = handle.read(tail_len)
        magic_idx = tail.rfind(struct.pack("<I", PAK_MAGIC))
        if magic_idx == -1:
            raise ValueError(f"Unreal PAK magic 0x{PAK_MAGIC:08X} not found in {path.name}")

        footer_start = file_size - tail_len + magic_idx - 17
        if footer_start < 0:
            raise ValueError(f"Unsupported pre-v7 PAK footer layout in {path.name}")

        handle.seek(footer_start)
        footer = handle.read(file_size - footer_start)
        if len(footer) < 61:
            raise ValueError(f"Truncated Unreal PAK footer in {path.name}")

        enc_guid = footer[0:16].hex()
        b_encrypted_index = bool(footer[16])
        _magic, version, index_offset, index_size = struct.unpack_from("<IIQQ", footer, 17)
        expected_index_sha1 = footer[41:61].hex()

        comp_methods_named: list[str] = []
        for off in range(61, len(footer), 32):
            slot = footer[off : off + 32]
            if len(slot) < 32:
                break
            name = slot.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
            if name:
                comp_methods_named.append(name)

        if b_encrypted_index:
            return PakInfo(
                path=path,
                version=version,
                mount_point="",
                encrypted_index=True,
                encryption_guid=enc_guid,
                compression_methods=comp_methods_named,
                entry_count=0,
                entries={},
            )

        handle.seek(index_offset)
        idx_data = handle.read(index_size)
        if len(idx_data) != index_size:
            raise ValueError(f"Truncated PAK index in {path.name}")
        actual_sha1 = hashlib.sha1(idx_data).hexdigest()
        if actual_sha1 != expected_index_sha1:
            raise ValueError(f"PAK index SHA-1 mismatch in {path.name}")

        methods_indexed = ["None"] + comp_methods_named
        entries: dict[str, PakEntryInfo] = {}

        pos = 0
        mount_point, pos = _read_fstring(idx_data, pos)
        (num_entries,) = struct.unpack_from("<i", idx_data, pos)
        pos += 4

        if version >= 10:
            _path_hash_seed, has_path_hash = struct.unpack_from("<Qi", idx_data, pos)
            pos += 12
            if has_path_hash:
                pos += 16 + 20  # offset(8) + size(8) + sha1(20)
            (has_full_dir,) = struct.unpack_from("<i", idx_data, pos)
            pos += 4
            fd_offset = 0
            fd_size = 0
            if has_full_dir:
                fd_offset, fd_size = struct.unpack_from("<QQ", idx_data, pos)
                pos += 16 + 20
            (enc_entries_size,) = struct.unpack_from("<i", idx_data, pos)
            pos += 4
            enc_entries = idx_data[pos : pos + enc_entries_size]
            pos += enc_entries_size

            (unencoded_count,) = struct.unpack_from("<i", idx_data, pos)
            pos += 4
            unencoded_entries: list[PakEntryInfo] = []
            for _ in range(max(0, unencoded_count)):
                u_off, u_sz, u_uncomp, u_cm = struct.unpack_from("<QQQI", idx_data, pos)
                pos += 28 + 20  # skip 20-byte SHA-1
                u_blk_cnt = 0
                if u_cm != 0:
                    (u_blk_cnt,) = struct.unpack_from("<I", idx_data, pos)
                    pos += 4 + u_blk_cnt * 16
                u_flags, u_blk_sz = struct.unpack_from("<BI", idx_data, pos)
                pos += 5
                cm_name = methods_indexed[u_cm] if u_cm < len(methods_indexed) else f"Method#{u_cm}"
                unencoded_entries.append(
                    PakEntryInfo(
                        path="",
                        offset=u_off,
                        size=u_sz,
                        uncompressed_size=u_uncomp,
                        compression_method=cm_name,
                        encrypted=bool(u_flags & 1),
                        compression_block_count=u_blk_cnt,
                        compression_block_size=u_blk_sz,
                    )
                )

            if has_full_dir and fd_size > 0:
                handle.seek(fd_offset)
                fd_data = handle.read(fd_size)
                dpos = 0
                (dir_count,) = struct.unpack_from("<i", fd_data, dpos)
                dpos += 4
                for _ in range(dir_count):
                    dir_name, dpos = _read_fstring(fd_data, dpos)
                    (file_count,) = struct.unpack_from("<i", fd_data, dpos)
                    dpos += 4
                    for _ in range(file_count):
                        file_name, dpos = _read_fstring(fd_data, dpos)
                        (entry_loc,) = struct.unpack_from("<i", fd_data, dpos)
                        dpos += 4
                        rel_path = f"{dir_name}{file_name}".lstrip("/")
                        if entry_loc >= 0:
                            (
                                f_off,
                                f_sz,
                                f_uncomp,
                                f_cm,
                                f_enc,
                                f_blk_cnt,
                                f_blk_sz,
                            ) = _decode_encoded_entry(enc_entries, entry_loc, methods_indexed)
                            entries[rel_path] = PakEntryInfo(
                                path=rel_path,
                                offset=f_off,
                                size=f_sz,
                                uncompressed_size=f_uncomp,
                                compression_method=f_cm,
                                encrypted=f_enc,
                                compression_block_count=f_blk_cnt,
                                compression_block_size=f_blk_sz,
                            )
                        else:
                            u_idx = -(entry_loc + 1)
                            if 0 <= u_idx < len(unencoded_entries):
                                base_e = unencoded_entries[u_idx]
                                entries[rel_path] = PakEntryInfo(
                                    path=rel_path,
                                    offset=base_e.offset,
                                    size=base_e.size,
                                    uncompressed_size=base_e.uncompressed_size,
                                    compression_method=base_e.compression_method,
                                    encrypted=base_e.encrypted,
                                    compression_block_count=base_e.compression_block_count,
                                    compression_block_size=base_e.compression_block_size,
                                )
        else:
            # Pak v8/v9 direct entry list
            for _ in range(num_entries):
                rel_path, pos = _read_fstring(idx_data, pos)
                rel_path = rel_path.lstrip("/")
                e_off, e_sz, e_uncomp, e_cm = struct.unpack_from("<QQQI", idx_data, pos)
                pos += 28 + 20
                blk_cnt = 0
                if e_cm != 0:
                    (blk_cnt,) = struct.unpack_from("<I", idx_data, pos)
                    pos += 4 + blk_cnt * 16
                e_flags, blk_sz = struct.unpack_from("<BI", idx_data, pos)
                pos += 5
                cm_name = methods_indexed[e_cm] if e_cm < len(methods_indexed) else f"Method#{e_cm}"
                entries[rel_path] = PakEntryInfo(
                    path=rel_path,
                    offset=e_off,
                    size=e_sz,
                    uncompressed_size=e_uncomp,
                    compression_method=cm_name,
                    encrypted=bool(e_flags & 1),
                    compression_block_count=blk_cnt,
                    compression_block_size=blk_sz,
                )

        return PakInfo(
            path=path,
            version=version,
            mount_point=mount_point,
            encrypted_index=False,
            encryption_guid=enc_guid,
            compression_methods=comp_methods_named,
            entry_count=num_entries,
            entries=entries,
        )


def read_pak_entry(
    pak_path: str | Path,
    entry_path: str,
    *,
    pak_info: PakInfo | None = None,
    oodle_dll_path: str | Path | None = None,
) -> bytes:
    """Read and decompress a single file from an Unreal .pak archive."""
    info = pak_info if pak_info is not None else inspect_pak(pak_path)
    if info.encrypted_index:
        raise ValueError(
            f"PAK archive {info.path.name} uses an AES-encrypted index (GUID={info.encryption_guid}); "
            "AES decryption is not supported."
        )

    norm = entry_path.replace("\\", "/").lstrip("/")
    entry = info.entries.get(norm)
    if entry is None:
        # Case-insensitive fallback lookup
        norm_lower = norm.lower()
        for k, v in info.entries.items():
            if k.lower() == norm_lower:
                entry = v
                break
    if entry is None:
        raise KeyError(f"Entry {entry_path!r} not found in {info.path.name}")

    if entry.encrypted:
        raise ValueError(
            f"PAK entry {entry.path!r} in {info.path.name} is AES-encrypted; AES decryption is not supported."
        )

    with info.path.open("rb") as handle:
        handle.seek(entry.offset)
        # Read inline FPakEntry header: offset(8)+size(8)+uncomp(8)+comp_method(4)+sha1(20) = 48 bytes
        inline_head = handle.read(48)
        if len(inline_head) < 48:
            raise ValueError(f"Truncated inline FPakEntry header for {entry.path!r}")
        _off, _sz, _uncomp, comp_method_idx = struct.unpack_from("<QQQI", inline_head, 0)

        blocks: list[tuple[int, int]] = []
        if comp_method_idx != 0:
            (blk_count,) = struct.unpack("<I", handle.read(4))
            for _ in range(blk_count):
                b_start, b_end = struct.unpack("<QQ", handle.read(16))
                blocks.append((b_start, b_end))

        _flags, inline_blk_size = struct.unpack("<BI", handle.read(5))

        if comp_method_idx == 0:
            return handle.read(entry.uncompressed_size)

        blk_size = inline_blk_size or entry.compression_block_size or 65536
        out = bytearray()
        remaining = entry.uncompressed_size
        for b_start, b_end in blocks:
            comp_len = b_end - b_start
            # In Pak v8+, block offsets are relative to entry.offset
            file_pos = entry.offset + b_start if info.version >= 8 else b_start
            handle.seek(file_pos)
            comp_bytes = handle.read(comp_len)
            expected_uncomp = min(blk_size, remaining) if remaining > 0 else blk_size
            out.extend(
                decompress_block(
                    comp_bytes,
                    expected_uncomp,
                    entry.compression_method,
                    oodle_dll_path=oodle_dll_path,
                )
            )
            remaining -= expected_uncomp

        return bytes(out)


def write_uncompressed_pak(
    out_pak_path: str | Path,
    files: dict[str, bytes],
    *,
    mount_point: str = "../../../",
    version: int = 11,
) -> Path:
    """Build an uncompressed UE4/UE5 Pak v11 archive (*_P.pak) with valid indexes and SHA-1 hashes."""
    if version < 10:
        raise ValueError(f"write_uncompressed_pak requires Pak version >= 10 (got {version})")

    out_path = Path(out_pak_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    normalized: list[tuple[str, bytes]] = []
    seen_lower: set[str] = set()
    for rel, payload in sorted(files.items(), key=lambda kv: kv[0].lower()):
        clean = rel.replace("\\", "/").lstrip("/")
        if not clean or ".." in clean.split("/"):
            raise ValueError(f"Invalid PAK entry path: {rel!r}")
        if clean.lower() in seen_lower:
            raise ValueError(f"Duplicate PAK entry path (case-insensitive): {clean!r}")
        seen_lower.add(clean.lower())
        normalized.append((clean, payload))

    data_section = bytearray()
    encoded_entries = bytearray()
    path_hash_items: list[tuple[int, int]] = []
    dir_tree: dict[str, list[tuple[str, int]]] = {}
    path_hash_seed = 0

    for rel_path, payload in normalized:
        entry_file_offset = len(data_section)
        payload_len = len(payload)
        payload_sha1 = hashlib.sha1(payload).digest()

        # Inline FPakEntry (53 bytes, uncompressed)
        data_section.extend(struct.pack("<QQQI", 0, payload_len, payload_len, 0))
        data_section.extend(payload_sha1)
        data_section.extend(struct.pack("<BI", 0, 0))
        data_section.extend(payload)

        # Bit-packed EncodedPakEntry
        enc_off = len(encoded_entries)
        off_32 = entry_file_offset <= 0x7FFFFFFF
        uncomp_32 = payload_len <= 0x7FFFFFFF
        flags = (int(off_32) << 31) | (int(uncomp_32) << 30) | (1 << 29)
        encoded_entries.extend(struct.pack("<I", flags))
        encoded_entries.extend(
            struct.pack("<I" if off_32 else "<Q", entry_file_offset)
        )
        encoded_entries.extend(
            struct.pack("<I" if uncomp_32 else "<Q", payload_len)
        )

        path_hash_items.append((_fnv64_path_hash(rel_path.lower(), path_hash_seed), enc_off))

        if "/" in rel_path:
            dir_part, file_part = rel_path.rsplit("/", 1)
            dir_key = f"{dir_part}/"
        else:
            dir_key = "/"
            file_part = rel_path
        dir_tree.setdefault(dir_key, []).append((file_part, enc_off))

    # Build PathHashIndex
    path_hash_buf = bytearray()
    path_hash_buf.extend(struct.pack("<i", len(path_hash_items)))
    for h_val, enc_off in path_hash_items:
        path_hash_buf.extend(struct.pack("<Qi", h_val, enc_off))
    path_hash_offset = len(data_section)
    path_hash_sha1 = hashlib.sha1(path_hash_buf).digest()

    # Build FullDirectoryIndex
    full_dir_buf = bytearray()
    full_dir_buf.extend(struct.pack("<i", len(dir_tree)))
    for dir_name in sorted(dir_tree.keys()):
        full_dir_buf.extend(_write_fstring(dir_name))
        file_list = dir_tree[dir_name]
        full_dir_buf.extend(struct.pack("<i", len(file_list)))
        for fname, enc_off in file_list:
            full_dir_buf.extend(_write_fstring(fname))
            full_dir_buf.extend(struct.pack("<i", enc_off))
    full_dir_offset = path_hash_offset + len(path_hash_buf)
    full_dir_sha1 = hashlib.sha1(full_dir_buf).digest()

    # Build PrimaryIndex
    primary_idx = bytearray()
    primary_idx.extend(_write_fstring(mount_point))
    primary_idx.extend(struct.pack("<i", len(normalized)))
    primary_idx.extend(struct.pack("<Qi", path_hash_seed, 1))
    primary_idx.extend(struct.pack("<QQ", path_hash_offset, len(path_hash_buf)))
    primary_idx.extend(path_hash_sha1)
    primary_idx.extend(struct.pack("<i", 1))
    primary_idx.extend(struct.pack("<QQ", full_dir_offset, len(full_dir_buf)))
    primary_idx.extend(full_dir_sha1)
    primary_idx.extend(struct.pack("<i", len(encoded_entries)))
    primary_idx.extend(encoded_entries)
    primary_idx.extend(struct.pack("<i", 0))  # 0 unencoded entries

    primary_idx_offset = full_dir_offset + len(full_dir_buf)
    primary_idx_sha1 = hashlib.sha1(primary_idx).digest()

    # 221-byte v11 Footer
    footer = (
        (b"\x00" * 16)  # EncryptionKeyGuid
        + b"\x00"       # bEncryptedIndex = False
        + struct.pack("<IIQQ", PAK_MAGIC, version, primary_idx_offset, len(primary_idx))
        + primary_idx_sha1
        + (b"\x00" * (5 * 32))
    )

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(out_path.parent),
            prefix=f".{out_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(data_section)
            tmp.write(path_hash_buf)
            tmp.write(full_dir_buf)
            tmp.write(primary_idx)
            tmp.write(footer)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, out_path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return out_path
