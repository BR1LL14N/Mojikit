"""Pure-Python UE4/UE5 IoStore (.utoc / .ucas, v3-v8) reader and uncompressed patch container writer."""

from __future__ import annotations

import hashlib
import os
import struct
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from engines.unreal.codecs import decompress_block

UTOC_MAGIC = b"-==--==--==--==-"
_NONE_INDEX = 0xFFFFFFFF
_DEFAULT_PARTITION_SIZE = 0xFFFFFFFFFFFFFFFF
_FNV64_OFFSET_BASIS = 0xCBF29CE484222325
_FNV64_PRIME = 0x00000100000001B3


def hash_chunk_id_with_seed(seed: int, chunk_id: bytes) -> int:
    """UE5 FIoStoreTocResource::HashChunkIdWithSeed (64-bit FNV-1a over 12-byte FIoChunkId)."""
    h = (seed & 0xFFFFFFFFFFFFFFFF) if seed != 0 else _FNV64_OFFSET_BASIS
    for b in chunk_id:
        h = ((h * _FNV64_PRIME) ^ b) & 0xFFFFFFFFFFFFFFFF
    return h


def generate_perfect_hash_map(
    chunk_ids: list[bytes],
    *,
    max_seed_tries: int = 100000,
) -> tuple[list[int], list[int], list[int]]:
    """Build a genuine UE5 IoStore Minimal Perfect Hash table (CHD algorithm).

    Returns (ordered_source_indices, seeds, overflow_indices):
      - ordered_source_indices[slot] = original index into chunk_ids placed at TOC slot `slot`
      - seeds[bucket]: 0=empty, <0 => direct slot (-seed - 1), >0 => hash seed
      - overflow_indices: slot indices of any chunks that could not be placed in perfect hash
    """
    n = len(chunk_ids)
    if n == 0:
        return [], [], []
    if n == 1:
        return [0], [-1], []

    seed_count = max(1, (n + 1) // 2)
    buckets: list[list[int]] = [[] for _ in range(seed_count)]
    for orig_idx, cid in enumerate(chunk_ids):
        b = hash_chunk_id_with_seed(0, cid) % seed_count
        buckets[b].append(orig_idx)

    # Sort buckets largest-first (classic CHD)
    bucket_order = sorted(range(seed_count), key=lambda bi: len(buckets[bi]), reverse=True)
    slots: list[int | None] = [None] * n
    seeds: list[int] = [0] * seed_count
    overflow_orig: list[int] = []

    free_cursor = 0
    for b_idx in bucket_order:
        items = buckets[b_idx]
        if not items:
            continue
        if len(items) == 1:
            while free_cursor < n and slots[free_cursor] is not None:
                free_cursor += 1
            slots[free_cursor] = items[0]
            seeds[b_idx] = -(free_cursor + 1)
            free_cursor += 1
            continue

        # Multi-item bucket: find smallest positive seed placing all items in unoccupied unique slots
        placed = False
        for seed in range(1, max_seed_tries + 1):
            candidate_slots: list[int] = []
            seen_local: set[int] = set()
            ok = True
            for orig_idx in items:
                s = hash_chunk_id_with_seed(seed, chunk_ids[orig_idx]) % n
                if slots[s] is not None or s in seen_local:
                    ok = False
                    break
                seen_local.add(s)
                candidate_slots.append(s)
            if ok:
                for orig_idx, s in zip(items, candidate_slots):
                    slots[s] = orig_idx
                seeds[b_idx] = seed
                placed = True
                break
        if not placed:
            overflow_orig.extend(items)

    overflow_slots: list[int] = []
    for orig_idx in overflow_orig:
        while free_cursor < n and slots[free_cursor] is not None:
            free_cursor += 1
        slots[free_cursor] = orig_idx
        overflow_slots.append(free_cursor)
        free_cursor += 1

    ordered = [idx for idx in slots if idx is not None]
    assert len(ordered) == n
    return ordered, seeds, overflow_slots


@dataclass(frozen=True)
class UtocBlockInfo:
    ucas_offset: int
    compressed_size: int
    uncompressed_size: int
    compression_method: str


@dataclass(frozen=True)
class UtocEntryInfo:
    path: str
    toc_index: int
    chunk_id: bytes
    uncompressed_offset: int
    uncompressed_size: int
    compression_methods: tuple[str, ...]


@dataclass
class UtocInfo:
    utoc_path: Path
    ucas_path: Path
    version: int
    container_id: int
    container_flags: int
    encrypted: bool
    signed: bool
    compression_block_size: int
    compression_methods: list[str]
    mount_point: str
    entries: dict[str, UtocEntryInfo] = field(default_factory=dict)
    blocks: list[UtocBlockInfo] = field(default_factory=list)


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


def _atomic_write_bytes(target: Path, payload: bytes) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return target


def inspect_utoc(utoc_path: str | Path) -> UtocInfo:
    """Parse an Unreal IoStore .utoc (v3-v8) table of contents without decompressing .ucas payloads."""
    path = Path(utoc_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"IoStore .utoc not found: {path}")
    ucas_path = path.with_suffix(".ucas")

    data = path.read_bytes()
    if len(data) < 144 or data[:16] != UTOC_MAGIC:
        raise ValueError(f"Invalid IoStore .utoc magic or truncated header: {path.name}")

    (
        version,
        _res0,
        _res1,
        header_size,
        entry_count,
        comp_block_entry_count,
        comp_block_entry_size,
        comp_method_name_count,
        comp_method_name_len,
        comp_block_size,
        dir_index_size,
        _partition_count,
        container_id,
    ) = struct.unpack_from("<BBHIIIIIIIIIQ", data, 16)
    container_flags = data[80]
    seeds_count, _part_size, no_hash_count = struct.unpack_from("<IQI", data, 84)

    is_encrypted = bool(container_flags & 0x02)
    is_signed = bool(container_flags & 0x04)

    if is_encrypted:
        return UtocInfo(
            utoc_path=path,
            ucas_path=ucas_path,
            version=version,
            container_id=container_id,
            container_flags=container_flags,
            encrypted=True,
            signed=is_signed,
            compression_block_size=comp_block_size,
            compression_methods=[],
            mount_point="",
            entries={},
            blocks=[],
        )

    pos = header_size
    chunk_ids = [data[pos + i * 12 : pos + (i + 1) * 12] for i in range(entry_count)]
    pos += entry_count * 12

    chunk_ols: list[tuple[int, int]] = []
    for i in range(entry_count):
        ol = data[pos + i * 10 : pos + (i + 1) * 10]
        c_off = int.from_bytes(ol[0:5], "big")
        c_len = int.from_bytes(ol[5:10], "big")
        chunk_ols.append((c_off, c_len))
    pos += entry_count * 10

    if version >= 4:
        pos += seeds_count * 4
        pos += no_hash_count * 4

    raw_blocks_start = pos
    pos += comp_block_entry_count * comp_block_entry_size

    comp_methods_named: list[str] = []
    for i in range(comp_method_name_count):
        slot = data[pos + i * comp_method_name_len : pos + (i + 1) * comp_method_name_len]
        comp_methods_named.append(slot.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip())
    pos += comp_method_name_count * comp_method_name_len

    methods_indexed = ["None"] + comp_methods_named
    blocks: list[UtocBlockInfo] = []
    for bi in range(comp_block_entry_count):
        b = data[raw_blocks_start + bi * comp_block_entry_size : raw_blocks_start + (bi + 1) * comp_block_entry_size]
        u_off = int.from_bytes(b[0:5], "little")
        c_sz = int.from_bytes(b[5:8], "little")
        u_sz = int.from_bytes(b[8:11], "little")
        cm_idx = b[11]
        cm_name = methods_indexed[cm_idx] if cm_idx < len(methods_indexed) else f"Method#{cm_idx}"
        blocks.append(
            UtocBlockInfo(
                ucas_offset=u_off,
                compressed_size=c_sz,
                uncompressed_size=u_sz,
                compression_method=cm_name,
            )
        )

    if is_signed:
        (hash_size,) = struct.unpack_from("<i", data, pos)
        pos += 4 + hash_size + hash_size + comp_block_entry_count * 20

    mount_point = ""
    entries: dict[str, UtocEntryInfo] = {}
    if dir_index_size > 0 and pos + dir_index_size <= len(data):
        dir_buf = data[pos : pos + dir_index_size]
        dpos = 0
        mount_point, dpos = _read_fstring(dir_buf, dpos)
        (dir_cnt,) = struct.unpack_from("<i", dir_buf, dpos)
        dpos += 4
        dir_entries = [struct.unpack_from("<IIII", dir_buf, dpos + i * 16) for i in range(dir_cnt)]
        dpos += dir_cnt * 16
        (file_cnt,) = struct.unpack_from("<i", dir_buf, dpos)
        dpos += 4
        file_entries = [struct.unpack_from("<III", dir_buf, dpos + i * 12) for i in range(file_cnt)]
        dpos += file_cnt * 12
        (str_cnt,) = struct.unpack_from("<i", dir_buf, dpos)
        dpos += 4
        strings: list[str] = []
        for _ in range(str_cnt):
            s_val, dpos = _read_fstring(dir_buf, dpos)
            strings.append(s_val)

        def _record_file(rel_path: str, toc_idx: int) -> None:
            if not (0 <= toc_idx < entry_count):
                return
            c_off, c_len = chunk_ols[toc_idx]
            if c_len == 0 or comp_block_size <= 0:
                blk_methods: tuple[str, ...] = ("None",)
            else:
                b0 = c_off // comp_block_size
                b1 = (c_off + c_len - 1) // comp_block_size
                blk_methods = tuple(
                    sorted(
                        {
                            blocks[bi].compression_method
                            for bi in range(b0, min(b1 + 1, len(blocks)))
                        }
                    )
                )
            entries[rel_path] = UtocEntryInfo(
                path=rel_path,
                toc_index=toc_idx,
                chunk_id=chunk_ids[toc_idx],
                uncompressed_offset=c_off,
                uncompressed_size=c_len,
                compression_methods=blk_methods,
            )

        def _walk(dir_idx: int, prefix: str) -> None:
            name_idx, first_child, _next_sib, first_file = dir_entries[dir_idx]
            cur = prefix
            if name_idx != _NONE_INDEX and name_idx < len(strings):
                seg = strings[name_idx]
                cur = f"{prefix}/{seg}" if prefix else seg
            fidx = first_file
            while fidx != _NONE_INDEX and fidx < len(file_entries):
                fn_idx, next_f, user_data = file_entries[fidx]
                fname = strings[fn_idx] if fn_idx < len(strings) else ""
                full = f"{cur}/{fname}" if cur else fname
                _record_file(full.lstrip("/"), user_data)
                fidx = next_f
            cidx = first_child
            while cidx != _NONE_INDEX and cidx < len(dir_entries):
                _walk(cidx, cur)
                cidx = dir_entries[cidx][2]

        if dir_entries:
            _, fc0, _, ff0 = dir_entries[0]
            fidx = ff0
            while fidx != _NONE_INDEX and fidx < len(file_entries):
                fn_idx, next_f, user_data = file_entries[fidx]
                _record_file(strings[fn_idx].lstrip("/"), user_data)
                fidx = next_f
            cidx = fc0
            while cidx != _NONE_INDEX and cidx < len(dir_entries):
                _walk(cidx, "")
                cidx = dir_entries[cidx][2]

    return UtocInfo(
        utoc_path=path,
        ucas_path=ucas_path,
        version=version,
        container_id=container_id,
        container_flags=container_flags,
        encrypted=False,
        signed=is_signed,
        compression_block_size=comp_block_size,
        compression_methods=comp_methods_named,
        mount_point=mount_point,
        entries=entries,
        blocks=blocks,
    )


def read_utoc_chunk(
    utoc_info: UtocInfo,
    entry_path: str,
    *,
    oodle_dll_path: str | Path | None = None,
) -> bytes:
    """Read and decompress a single asset chunk from an IoStore .ucas container."""
    if utoc_info.encrypted:
        raise ValueError(
            f"IoStore container {utoc_info.utoc_path.name} is AES-encrypted; AES decryption is not supported."
        )
    if not utoc_info.ucas_path.is_file():
        raise FileNotFoundError(f"Matching .ucas payload file not found: {utoc_info.ucas_path}")

    norm = entry_path.replace("\\", "/").lstrip("/")
    entry = utoc_info.entries.get(norm)
    if entry is None:
        norm_lower = norm.lower()
        for k, v in utoc_info.entries.items():
            if k.lower() == norm_lower:
                entry = v
                break
    if entry is None:
        raise KeyError(f"Asset {entry_path!r} not found in {utoc_info.utoc_path.name}")

    if entry.uncompressed_size == 0:
        return b""

    blk_size = utoc_info.compression_block_size
    b_start = entry.uncompressed_offset // blk_size
    b_end = (entry.uncompressed_offset + entry.uncompressed_size - 1) // blk_size
    first_slice_off = entry.uncompressed_offset % blk_size

    buf = bytearray()
    with utoc_info.ucas_path.open("rb") as handle:
        for bi in range(b_start, b_end + 1):
            blk = utoc_info.blocks[bi]
            handle.seek(blk.ucas_offset)
            raw = handle.read(blk.compressed_size)
            decoded = decompress_block(
                raw,
                blk.uncompressed_size,
                blk.compression_method,
                oodle_dll_path=oodle_dll_path,
            )
            buf.extend(decoded)

    return bytes(buf[first_slice_off : first_slice_off + entry.uncompressed_size])


def _build_directory_index(mount_point: str, files_with_indices: list[tuple[str, int]]) -> bytes:
    """Serialize Unreal IoStore FIoDirectoryIndexResource."""
    strings: list[str] = []
    str_to_idx: dict[str, int] = {}

    def _intern(s: str) -> int:
        idx = str_to_idx.get(s)
        if idx is None:
            idx = len(strings)
            str_to_idx[s] = idx
            strings.append(s)
        return idx

    # Tree nodes: each dir has {name_idx, children: dict[str, int], files: list[tuple[int, int]]}
    dirs: list[dict] = [{"name_idx": _NONE_INDEX, "children": {}, "files": []}]

    for rel_path, toc_idx in files_with_indices:
        parts = [p for p in rel_path.replace("\\", "/").strip("/").split("/") if p]
        if not parts:
            raise ValueError(f"Invalid IoStore asset path: {rel_path!r}")
        cur_dir = 0
        for seg in parts[:-1]:
            child_idx = dirs[cur_dir]["children"].get(seg)
            if child_idx is None:
                child_idx = len(dirs)
                dirs.append({"name_idx": _intern(seg), "children": {}, "files": []})
                dirs[cur_dir]["children"][seg] = child_idx
            cur_dir = child_idx
        dirs[cur_dir]["files"].append((_intern(parts[-1]), toc_idx))

    dir_records: list[tuple[int, int, int, int]] = [(_NONE_INDEX, _NONE_INDEX, _NONE_INDEX, _NONE_INDEX)] * len(dirs)
    file_records: list[tuple[int, int, int]] = []

    for d_idx, node in enumerate(dirs):
        child_ids = list(node["children"].values())
        first_child = child_ids[0] if child_ids else _NONE_INDEX

        first_file = _NONE_INDEX
        prev_file_rec = -1
        for fn_idx, toc_idx in node["files"]:
            rec_idx = len(file_records)
            file_records.append((fn_idx, _NONE_INDEX, toc_idx))
            if first_file == _NONE_INDEX:
                first_file = rec_idx
            if prev_file_rec >= 0:
                prev_fn, _, prev_ud = file_records[prev_file_rec]
                file_records[prev_file_rec] = (prev_fn, rec_idx, prev_ud)
            prev_file_rec = rec_idx

        dir_records[d_idx] = (node["name_idx"], first_child, _NONE_INDEX, first_file)

    # Link sibling pointers for child directories
    for node in dirs:
        child_ids = list(node["children"].values())
        for i in range(len(child_ids) - 1):
            cur_c = child_ids[i]
            next_c = child_ids[i + 1]
            n_idx, fc, _, ff = dir_records[cur_c]
            dir_records[cur_c] = (n_idx, fc, next_c, ff)

    out = bytearray()
    out.extend(_write_fstring(mount_point))
    out.extend(struct.pack("<i", len(dir_records)))
    for rec in dir_records:
        out.extend(struct.pack("<IIII", *rec))
    out.extend(struct.pack("<i", len(file_records)))
    for frec in file_records:
        out.extend(struct.pack("<III", *frec))
    out.extend(struct.pack("<i", len(strings)))
    for s_val in strings:
        out.extend(_write_fstring(s_val))
    return bytes(out)


_CONTAINER_HEADER_SIGNATURE = 0x496F436E
_CHUNK_TYPE_EXPORT_BUNDLE = 1
_CHUNK_TYPE_CONTAINER_HEADER = 6


def build_container_header_v5(
    container_id: int,
    package_ids: list[int],
    *,
    imported_packages_by_pkg: dict[int, list[int]] | None = None,
    shader_hashes_by_pkg: dict[int, list[bytes]] | None = None,
) -> bytes:
    """Serialize a UE5.4-5.8 FIoContainerHeader (Version 5) chunk for FPackageStore mounting."""
    pkg_count = len(package_ids)
    imp_map = imported_packages_by_pkg or {}
    sh_map = shader_hashes_by_pkg or {}

    # Layout of StoreEntries buffer:
    # - pkg_count * 16 bytes of FFilePackageStoreEntry (imp_cnt, imp_rel_off, sh_cnt, sh_rel_off)
    # - followed by contiguous imported FPackageId (u64) arrays and FSHAHash (20B) arrays
    fixed_table_size = pkg_count * 16
    extra_buf = bytearray()
    fixed_buf = bytearray()

    for idx, pid in enumerate(package_ids):
        entry_base = idx * 16
        imps = imp_map.get(pid) or []
        shs = sh_map.get(pid) or []

        if imps:
            # Align extra_buf to 8 bytes for u64 FPackageId array
            pad = (-len(extra_buf)) & 7
            if pad:
                extra_buf.extend(b"\x00" * pad)
            imp_rel = (fixed_table_size + len(extra_buf)) - entry_base
            for imp_id in imps:
                extra_buf.extend(struct.pack("<Q", imp_id & 0xFFFFFFFFFFFFFFFF))
            imp_cnt = len(imps)
        else:
            imp_cnt = 0
            imp_rel = 0

        if shs:
            sh_rel = (fixed_table_size + len(extra_buf)) - (entry_base + 8)
            for h20 in shs:
                extra_buf.extend(h20[:20].ljust(20, b"\x00"))
            sh_cnt = len(shs)
        else:
            sh_cnt = 0
            sh_rel = 0

        fixed_buf.extend(struct.pack("<4i", imp_cnt, imp_rel, sh_cnt, sh_rel))

    store_entries = bytes(fixed_buf) + bytes(extra_buf)

    out = bytearray()
    out.extend(
        struct.pack(
            "<IIQI",
            _CONTAINER_HEADER_SIGNATURE,
            5,
            container_id & 0xFFFFFFFFFFFFFFFF,
            pkg_count,
        )
    )
    for pid in package_ids:
        out.extend(struct.pack("<Q", pid & 0xFFFFFFFFFFFFFFFF))
    out.extend(struct.pack("<i", len(store_entries)))
    out.extend(store_entries)

    # Version 5 tail (40 bytes):
    # OptionalSegmentPackageIds(0), OptionalSegmentStoreEntries(0), RedirectsNameMap(0),
    # CulturePackageMap(0), PackageRedirects(0), SoftPackageReferencesOffset(u64),
    # SoftPackageReferencesSize(u64=4), SoftPackageReferences count(i32=0)
    soft_ref_off = len(out) + 20 + 16
    out.extend(struct.pack("<5IQQI", 0, 0, 0, 0, 0, soft_ref_off, 4, 0))
    return bytes(out)


def write_uncompressed_iostore_patch(
    out_utoc_path: str | Path,
    out_ucas_path: str | Path,
    chunks: list[tuple[str, bytes, bytes]],
    *,
    mount_point: str = "../../../",
    version: int = 8,
    container_id: int | None = None,
    compression_block_size: int = 65536,
    include_container_header: bool = True,
) -> tuple[Path, Path]:
    """Build an uncompressed UE5 IoStore patch container (*_P.utoc + *_P.ucas) preserving ChunkIds."""
    if not chunks:
        raise ValueError("IoStore patch container requires at least one chunk")
    if compression_block_size <= 0:
        raise ValueError(f"Invalid compression_block_size: {compression_block_size}")

    utoc_out = Path(out_utoc_path).resolve()
    ucas_out = Path(out_ucas_path).resolve()

    if container_id is None:
        digest = hashlib.sha256(utoc_out.stem.lower().encode("utf-8")).digest()
        container_id = int.from_bytes(digest[:8], "little")

    for rel_path, chunk_id, _payload in chunks:
        if len(chunk_id) != 12:
            raise ValueError(f"IoStore ChunkId must be exactly 12 bytes (got {len(chunk_id)} for {rel_path!r})")

    all_chunks: list[tuple[str, bytes, bytes]] = list(chunks)
    if include_container_header and version >= 5:
        has_hdr = any(cid[11] == _CHUNK_TYPE_CONTAINER_HEADER for _, cid, _ in all_chunks)
        pkg_ids = [
            int.from_bytes(cid[:8], "little")
            for _, cid, _ in all_chunks
            if cid[11] == _CHUNK_TYPE_EXPORT_BUNDLE
        ]
        if pkg_ids and not has_hdr:
            hdr_cid = (container_id & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "little") + bytes(
                [0, 0, 0, _CHUNK_TYPE_CONTAINER_HEADER]
            )
            hdr_payload = build_container_header_v5(container_id, pkg_ids)
            # Empty rel_path signals internal metadata chunk (excluded from DirectoryIndex)
            all_chunks.append(("", hdr_cid, hdr_payload))

    # Reorder chunks to match UE5 Minimal Perfect Hash slots (so FindChunkIndex resolves in O(1))
    if version >= 4:
        ordered_indices, ph_seeds, ph_overflow = generate_perfect_hash_map([c[1] for c in all_chunks])
        ordered_chunks = [all_chunks[i] for i in ordered_indices]
    else:
        ordered_chunks = list(all_chunks)
        ph_seeds = []
        ph_overflow = []

    ucas_buf = bytearray()
    chunk_ids_buf = bytearray()
    chunk_ol_buf = bytearray()
    comp_blocks_buf = bytearray()
    chunk_metas_buf = bytearray()
    files_for_dir: list[tuple[str, int]] = []

    logical_offset = 0
    for toc_idx, (rel_path, chunk_id, payload) in enumerate(ordered_chunks):
        clean_path = rel_path.replace("\\", "/").lstrip("/")
        if clean_path:
            files_for_dir.append((clean_path, toc_idx))
        chunk_ids_buf.extend(chunk_id)

        payload_len = len(payload)
        chunk_ol_buf.extend(logical_offset.to_bytes(5, "big"))
        chunk_ol_buf.extend(payload_len.to_bytes(5, "big"))

        # Split payload into uncompressed blocks aligned to compression_block_size
        pos = 0
        if payload_len == 0:
            ucas_off = len(ucas_buf)
            comp_blocks_buf.extend(ucas_off.to_bytes(5, "little"))
            comp_blocks_buf.extend((0).to_bytes(3, "little"))
            comp_blocks_buf.extend((0).to_bytes(3, "little"))
            comp_blocks_buf.append(0)
            logical_offset += compression_block_size
        else:
            while pos < payload_len:
                blk_bytes = payload[pos : pos + compression_block_size]
                ucas_off = len(ucas_buf)
                ucas_buf.extend(blk_bytes)
                # 16-byte pad between blocks in .ucas for clean alignment
                pad = (-len(ucas_buf)) & 15
                if pad:
                    ucas_buf.extend(b"\x00" * pad)

                comp_blocks_buf.extend(ucas_off.to_bytes(5, "little"))
                comp_blocks_buf.extend(len(blk_bytes).to_bytes(3, "little"))
                comp_blocks_buf.extend(len(blk_bytes).to_bytes(3, "little"))
                comp_blocks_buf.append(0)  # method 0 = None (uncompressed)
                pos += len(blk_bytes)
                logical_offset += compression_block_size

        # FIoStoreTocEntryMeta:
        # - IoStore v8+ (UE5.4+): 20-byte FIoHash + 4-byte flags/pad = 24 bytes
        # - IoStore <= v7: 32-byte FIoChunkHash + 1-byte flags = 33 bytes
        if version >= 8:
            chunk_hash = hashlib.sha1(payload).digest()
            chunk_metas_buf.extend(chunk_hash)
            chunk_metas_buf.extend(b"\x00\x00\x00\x00")
        else:
            chunk_hash = hashlib.sha256(payload).digest()
            chunk_metas_buf.extend(chunk_hash)
            chunk_metas_buf.append(0)

    entry_count = len(ordered_chunks)
    comp_block_count = len(comp_blocks_buf) // 12
    dir_index_buf = _build_directory_index(mount_point, files_for_dir)

    seeds_buf = bytearray()
    for s in ph_seeds:
        seeds_buf.extend(struct.pack("<i", s))
    no_hash_buf = bytearray()
    for idx in ph_overflow:
        no_hash_buf.extend(struct.pack("<i", idx))
    seeds_count = len(ph_seeds)
    no_hash_count = len(ph_overflow)

    header = bytearray(144)
    header[0:16] = UTOC_MAGIC
    struct.pack_into(
        "<BBHIIIIIIIIIQ",
        header,
        16,
        version,
        0,
        0,
        144,                       # TocHeaderSize
        entry_count,               # TocEntryCount
        comp_block_count,          # TocCompressedBlockEntryCount
        12,                        # TocCompressedBlockEntrySize
        0,                         # CompressionMethodNameCount (uncompressed)
        32,                        # CompressionMethodNameLength
        compression_block_size,    # CompressionBlockSize
        len(dir_index_buf),        # DirectoryIndexSize
        1,                         # PartitionCount
        container_id,              # ContainerId
    )
    header[80] = 0x08  # ContainerFlags = Indexed (uncompressed, unencrypted, unsigned)
    struct.pack_into(
        "<IQI",
        header,
        84,
        seeds_count,               # TocChunkPerfectHashSeedsCount
        _DEFAULT_PARTITION_SIZE,   # PartitionSize
        no_hash_count,             # TocChunksWithoutPerfectHashCount
    )

    utoc_bytes = (
        bytes(header)
        + bytes(chunk_ids_buf)
        + bytes(chunk_ol_buf)
        + bytes(seeds_buf)
        + bytes(no_hash_buf)
        + bytes(comp_blocks_buf)
        + dir_index_buf
        + bytes(chunk_metas_buf)
    )

    _atomic_write_bytes(ucas_out, bytes(ucas_buf))
    _atomic_write_bytes(utoc_out, utoc_bytes)
    return utoc_out, ucas_out
