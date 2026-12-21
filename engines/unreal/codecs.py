"""Pluggable block decompression codecs for Unreal Engine .pak and IoStore .ucas containers."""

from __future__ import annotations

import ctypes
import importlib
import os
import zlib
from pathlib import Path
from typing import Any

_NATIVE_METHODS: tuple[str, ...] = ("None", "Zlib")
_OODLE_CACHE: dict[str, Any] = {}


class MissingCodecError(RuntimeError):
    """Raised when an archive requires an optional decompressor that is not installed/configured."""


def supported_native_methods() -> tuple[str, ...]:
    """Return Unreal compression methods supported via Python standard library only."""
    return _NATIVE_METHODS


def _try_import_ooz() -> Any | None:
    for mod_name in ("ooz", "pyoodle", "oodle"):
        try:
            return importlib.import_module(mod_name)
        except ImportError:
            continue
    return None


def _resolve_oodle_dll_path(dll_path: str | Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if dll_path is not None and str(dll_path).strip():
        candidates.append(Path(str(dll_path).strip()))
    env_dll = os.environ.get("MOJIKIT_OODLE_DLL", "").strip()
    if env_dll:
        candidates.append(Path(env_dll))
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def detect_oodle_backend(dll_path: str | Path | None = None) -> dict[str, Any]:
    """Detect whether an optional Oodle decompressor (ctypes DLL or Python ooz module) is ready."""
    resolved_dll = _resolve_oodle_dll_path(dll_path)
    if resolved_dll is not None:
        return {"available": True, "kind": "ctypes_dll", "path": str(resolved_dll)}

    ooz_mod = _try_import_ooz()
    if ooz_mod is not None:
        return {
            "available": True,
            "kind": "ooz",
            "path": getattr(ooz_mod, "__file__", None),
        }

    return {"available": False, "kind": "none", "path": None}


def _decompress_oodle_dll(dll_file: Path, data: bytes, uncompressed_size: int) -> bytes:
    key = str(dll_file)
    func = _OODLE_CACHE.get(key)
    if func is None:
        lib = ctypes.CDLL(key)
        fn = getattr(lib, "OodleLZ_Decompress", None)
        if fn is None:
            raise MissingCodecError(
                f"Loaded Oodle DLL {dll_file} does not export OodleLZ_Decompress."
            )
        fn.argtypes = [
            ctypes.c_void_p,   # compBuf
            ctypes.c_ssize_t,  # compBufSize
            ctypes.c_void_p,   # rawBuf
            ctypes.c_ssize_t,  # rawLen
            ctypes.c_int,      # fuzzSafe
            ctypes.c_int,      # checkCRC
            ctypes.c_int,      # verbosity
            ctypes.c_void_p,   # decBufBase
            ctypes.c_ssize_t,  # decBufSize
            ctypes.c_void_p,   # fpCallback
            ctypes.c_void_p,   # callbackUserData
            ctypes.c_void_p,   # decoderMemory
            ctypes.c_ssize_t,  # decoderMemorySize
            ctypes.c_int,      # threadPhase
        ]
        fn.restype = ctypes.c_ssize_t
        _OODLE_CACHE[key] = fn
        func = fn

    out_buf = ctypes.create_string_buffer(uncompressed_size)
    res = func(
        ctypes.c_char_p(data),
        len(data),
        out_buf,
        uncompressed_size,
        1,     # fuzzSafe = Yes
        0,     # checkCRC = No
        0,     # verbosity = None
        None,
        0,
        None,
        None,
        None,
        0,
        3,     # threadPhase = Unthreaded
    )
    if res != uncompressed_size:
        raise ValueError(
            f"OodleLZ_Decompress failed: expected {uncompressed_size} bytes, got {res}"
        )
    return out_buf.raw


def _decompress_oodle(data: bytes, uncompressed_size: int, dll_path: str | Path | None = None) -> bytes:
    resolved_dll = _resolve_oodle_dll_path(dll_path)
    if resolved_dll is not None:
        return _decompress_oodle_dll(resolved_dll, data, uncompressed_size)

    ooz_mod = _try_import_ooz()
    if ooz_mod is not None:
        decompress_fn = getattr(ooz_mod, "decompress", None)
        if callable(decompress_fn):
            out = bytes(decompress_fn(data, uncompressed_size))
            if len(out) != uncompressed_size:
                raise ValueError(
                    f"Oodle (ooz) size mismatch: expected {uncompressed_size} bytes, got {len(out)}"
                )
            return out

    raise MissingCodecError(
        "Oodle-compressed Unreal archive block encountered, but no Oodle decoder is configured. "
        "Provide an oo2core_*_win64.dll via environment variable MOJIKIT_OODLE_DLL or "
        "game.local.json (unreal.oodle_dll_path), or install the optional open-source package "
        "'pyooz' (pip install pyooz). "
        "Note: building and installing *_P patch containers does NOT require Oodle."
    )


def decompress_block(
    data: bytes,
    uncompressed_size: int,
    method: str,
    *,
    oodle_dll_path: str | Path | None = None,
) -> bytes:
    """Decompress a single Unreal .pak or IoStore .ucas block using the named method."""
    if uncompressed_size < 0:
        raise ValueError(f"Invalid uncompressed_size: {uncompressed_size}")

    norm = (method or "None").strip()
    norm_lower = norm.lower()

    if norm_lower in ("", "none"):
        if len(data) != uncompressed_size:
            raise ValueError(
                f"Uncompressed block size mismatch: expected {uncompressed_size}, got {len(data)}"
            )
        return data

    if norm_lower == "zlib":
        out = zlib.decompress(data)
        if len(out) != uncompressed_size:
            raise ValueError(
                f"Zlib block size mismatch: expected {uncompressed_size}, got {len(out)}"
            )
        return out

    if norm_lower == "lz4":
        try:
            import lz4.block  # type: ignore[import-not-found]
        except ImportError as exc:
            raise MissingCodecError(
                "LZ4-compressed Unreal block requires optional package 'lz4' (pip install lz4)."
            ) from exc
        out = lz4.block.decompress(data, uncompressed_size=uncompressed_size)
        if len(out) != uncompressed_size:
            raise ValueError(
                f"LZ4 block size mismatch: expected {uncompressed_size}, got {len(out)}"
            )
        return out

    if norm_lower == "zstd":
        try:
            import zstandard  # type: ignore[import-not-found]
        except ImportError as exc:
            raise MissingCodecError(
                "Zstd-compressed Unreal block requires optional package 'zstandard' (pip install zstandard)."
            ) from exc
        out = zstandard.ZstdDecompressor().decompress(data, max_output_size=uncompressed_size)
        if len(out) != uncompressed_size:
            raise ValueError(
                f"Zstd block size mismatch: expected {uncompressed_size}, got {len(out)}"
            )
        return out

    if norm_lower == "oodle":
        return _decompress_oodle(data, uncompressed_size, dll_path=oodle_dll_path)

    raise MissingCodecError(f"Unsupported Unreal compression method: {method!r}")
