"""LucaSystem 2-byte aligned bytecode extractor, relocator, and zero-crash verifier."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from typing import Any

from engines.lucasystem.pak import ParsedPak

_NON_CODE_ENTRIES = {
    "_build_time",
    "_arflag",
    "_varnum",
    "_varname",
    "_varstrname",
    "_shakelist",
    "_scissor_trianglelist",
    "_scr_label",
    "_task",
}

_SAY_EN_CANDIDATE_RE = re.compile(rb"\x00\x00([\x00-\xff][\x80-\xff])([^\x00]+)\x00")


@dataclass
class ParsedCmd:
    old_offset: int
    op: int
    body: bytearray
    lineno: int | None


@dataclass
class JumpRef:
    src_script: str
    cmd_idx: int
    body_offset: int
    target_script: str
    old_target_off: int
    expected_op: int
    expected_lineno: int | None


def _is_code_entry(name: str, data: bytes) -> bool:
    if name in _NON_CODE_ENTRIES or data[:4] == b"LZW\x00":
        return False
    return True


def _extract_lineno(body: bytes | bytearray) -> int | None:
    if len(body) >= 3 and body[0] in (1, 3):
        return struct.unpack_from("<H", body, 1)[0]
    return None


def parse_commands(chunk: bytes) -> list[ParsedCmd]:
    """Walk a single 2-byte aligned LucaSystem bytecode script cleanly to EOF."""
    cmds: list[ParsedCmd] = []
    pos = 0
    total = len(chunk)
    while pos + 3 <= total:
        clen = struct.unpack_from("<H", chunk, pos)[0]
        if clen < 3 or pos + clen > total:
            raise ValueError(
                f"Invalid command length {clen} at offset 0x{pos:x} (total={total})"
            )
        op = chunk[pos + 2]
        body = bytearray(chunk[pos + 3 : pos + clen])
        cmds.append(
            ParsedCmd(
                old_offset=pos,
                op=op,
                body=body,
                lineno=_extract_lineno(body),
            )
        )
        pos += clen + (clen & 1)
    if pos != total:
        raise ValueError(f"Unconsumed trailing bytecode bytes: {pos} != {total}")
    return cmds


def _find_say_en_span(body: bytes | bytearray) -> tuple[int, int, str] | None:
    """Return (neg_len_offset, str_end_offset, decoded_utf8) for an op=0x24 English string.

    Scans every overlapping ``\\x00\\x00`` boundary because a preceding UTF-16LE Japanese
    string can contain false ``\\x00\\x00`` pairs whose non-overlapping regex match would
    consume the first null byte of the real English delimiter.
    """
    best: tuple[int, int, str] | None = None
    body_bytes = bytes(body)
    total = len(body_bytes)
    pos = 0
    while True:
        idx = body_bytes.find(b"\x00\x00", pos)
        if idx < 0 or idx + 5 > total:
            break
        neg_off = idx + 2
        neg_val = struct.unpack_from("<h", body_bytes, neg_off)[0]
        if neg_val < 0:
            slen = -neg_val
            str_start = neg_off + 2
            str_end = str_start + slen
            if str_end < total and body_bytes[str_end] == 0:
                raw_str = body_bytes[str_start:str_end]
                if b"\x00" not in raw_str:
                    try:
                        text = raw_str.decode("utf-8")
                    except UnicodeDecodeError:
                        text = None
                    if text and any(ch.isalpha() for ch in text):
                        cand = (neg_off, str_end, text)
                        if best is None:
                            best = cand
                        # Prefer strings with spaces or @Speaker@ over short ASCII tokens
                        elif ("@" in text or " " in text) and (
                            "@" not in best[2] and " " not in best[2]
                        ):
                            best = cand
        pos = idx + 1
    return best


def _find_select_en_span(body: bytes | bytearray) -> tuple[int, int, str] | None:
    """Return (en_len_offset, en_end_offset, decoded_u16) for an op=0x28 SELECT command."""
    if len(body) < 17:
        return None
    jp_len = struct.unpack_from("<H", body, 11)[0]
    jp_end = 13 + jp_len * 2
    if jp_end + 4 > len(body) or body[jp_end : jp_end + 2] != b"\x00\x00":
        return None
    en_pos = jp_end + 2
    en_len = struct.unpack_from("<H", body, en_pos)[0]
    en_end = en_pos + 2 + en_len * 2
    if en_end + 2 > len(body) or body[en_end : en_end + 2] != b"\x00\x00":
        return None
    text = body[en_pos + 2 : en_end].decode("utf-16-le", errors="strict")
    if not text.strip():
        return None
    return en_pos, en_end, text


def _find_varstr_en_span(body: bytes | bytearray) -> tuple[int, int, str] | None:
    """Return (en_len_offset, en_end_offset, decoded_u16) for _varstr op=0x1d."""
    if len(body) < 15 or body[0:3] != b"\x01\x00\x00":
        return None
    neg_sn = struct.unpack_from("<h", body, 3)[0]
    if neg_sn >= 0:
        return None
    sn_end = 5 + (-neg_sn)
    if sn_end + 9 > len(body) or body[sn_end] != 0:
        return None
    jp_pos = sn_end + 3  # skip \0 + uint16 var_id
    jp_len = struct.unpack_from("<H", body, jp_pos)[0]
    jp_end = jp_pos + 2 + jp_len * 2
    if jp_end + 4 > len(body) or body[jp_end : jp_end + 2] != b"\x00\x00":
        return None
    en_pos = jp_end + 2
    en_len = struct.unpack_from("<H", body, en_pos)[0]
    if en_len == 0:
        return None
    en_end = en_pos + 2 + en_len * 2
    if en_end + 2 > len(body) or body[en_end : en_end + 2] != b"\x00\x00":
        return None
    text = body[en_pos + 2 : en_end].decode("utf-16-le", errors="strict")
    if not text.strip():
        return None
    return en_pos, en_end, text


def _find_translatable_span(script_name: str, cmd: ParsedCmd) -> tuple[str, int, int, str] | None:
    if cmd.op == 0x24:
        span = _find_say_en_span(cmd.body)
        if span is not None:
            return ("utf8_neg", span[0], span[1], span[2])
    elif cmd.op == 0x28:
        span = _find_select_en_span(cmd.body)
        if span is not None:
            return ("u16_len", span[0], span[1], span[2])
    elif script_name == "_varstr" and cmd.op == 0x1D:
        span = _find_varstr_en_span(cmd.body)
        if span is not None:
            return ("u16_len", span[0], span[1], span[2])
    return None


def _context_for_entry(script_name: str, op: int) -> str:
    if script_name == "_varstr":
        return "_varstr_chapters_ui"
    if op == 0x28:
        return f"choices_ui_{script_name}"
    return script_name


def extract_pak_strings(parsed_pak: ParsedPak) -> list[dict[str, str]]:
    """Extract canonical localization records from all code scripts in a ParsedPak."""
    records: list[dict[str, str]] = []
    for entry in parsed_pak.entries:
        if not _is_code_entry(entry.name, entry.data):
            continue
        cmds = parse_commands(entry.data)
        for cmd_idx, cmd in enumerate(cmds):
            found = _find_translatable_span(entry.name, cmd)
            if found is None:
                continue
            _kind, _s, _e, source_text = found
            key = f"luca:{entry.name}:0x{cmd.op:02x}:{cmd_idx}"
            records.append(
                {
                    "key": key,
                    "context": _context_for_entry(entry.name, cmd.op),
                    "source": source_text,
                    "target": "",
                }
            )
    return records


def _collect_jump_refs(
    script_name: str,
    cmds: list[ParsedCmd],
    all_cmd_maps: dict[str, dict[int, ParsedCmd]],
) -> list[JumpRef]:
    refs: list[JumpRef] = []
    for cmd_idx, cmd in enumerate(cmds):
        body = cmd.body
        op = cmd.op
        target_script = script_name
        body_off: int | None = None

        if op == 0x0F:
            body_off = 1 if body[0] == 0 else 3
        elif op == 0x11:
            body_off = 3 if body[0] == 0 else 5
        elif op == 0x13:
            body_off = len(body) - 4
        elif op == 0x15:
            hdr_off = 3 if body[0] == 1 else 1
            neg = struct.unpack_from("<h", body, hdr_off)[0]
            str_end = hdr_off + 2 + (-neg) + 1
            if str_end + 4 <= len(body):
                target_script = body[hdr_off + 2 : hdr_off + 2 + (-neg)].decode("utf-8", "strict")
                body_off = str_end
        elif op == 0x16:
            hdr_off = (3 if body[0] == 1 else 1) + 2
            neg = struct.unpack_from("<h", body, hdr_off)[0]
            str_end = hdr_off + 2 + (-neg) + 1
            if str_end + 4 <= len(body):
                target_script = body[hdr_off + 2 : hdr_off + 2 + (-neg)].decode("utf-8", "strict")
                body_off = str_end

        if body_off is None:
            continue

        old_target_off = struct.unpack_from("<I", body, body_off)[0]
        target_map = all_cmd_maps.get(target_script)
        if target_map is None or old_target_off not in target_map:
            raise ValueError(
                f"Unresolved original jump pointer in {script_name} cmd[{cmd_idx}] (op=0x{op:02x}) -> "
                f"{target_script}:0x{old_target_off:x}"
            )
        target_cmd = target_map[old_target_off]
        refs.append(
            JumpRef(
                src_script=script_name,
                cmd_idx=cmd_idx,
                body_offset=body_off,
                target_script=target_script,
                old_target_off=old_target_off,
                expected_op=target_cmd.op,
                expected_lineno=target_cmd.lineno,
            )
        )
    return refs


def rebuild_and_relocate_pak_scripts(
    parsed_pak: ParsedPak,
    translations: dict[str, str],
) -> tuple[list[tuple[str, bytes]], dict[str, Any]]:
    """Rebuild modified scripts and relocate + verify every jump pointer across the PAK."""
    code_scripts: dict[str, list[ParsedCmd]] = {}
    all_old_maps: dict[str, dict[int, ParsedCmd]] = {}

    for entry in parsed_pak.entries:
        if not _is_code_entry(entry.name, entry.data):
            continue
        cmds = parse_commands(entry.data)
        code_scripts[entry.name] = cmds
        all_old_maps[entry.name] = {c.old_offset: c for c in cmds}

    # Capture all original jump references BEFORE mutating any string lengths
    jump_refs: list[JumpRef] = []
    for script_name, cmds in code_scripts.items():
        jump_refs.extend(_collect_jump_refs(script_name, cmds, all_old_maps))

    # Apply string translations and compute new aligned command offsets
    replaced_count = 0
    offset_maps: dict[str, dict[int, int]] = {}
    new_cmd_maps: dict[str, dict[int, ParsedCmd]] = {}

    for script_name, cmds in code_scripts.items():
        s_off_map: dict[int, int] = {}
        s_new_map: dict[int, ParsedCmd] = {}
        cursor = 0
        for cmd_idx, cmd in enumerate(cmds):
            key = f"luca:{script_name}:0x{cmd.op:02x}:{cmd_idx}"
            new_text = translations.get(key, "")
            if new_text:
                found = _find_translatable_span(script_name, cmd)
                if found is not None:
                    kind, span_start, span_end, orig_text = found
                    if new_text != orig_text:
                        if kind == "utf8_neg":
                            new_bytes = new_text.encode("utf-8")
                            replacement = struct.pack("<h", -len(new_bytes)) + new_bytes
                            cmd.body[span_start:span_end] = replacement
                        elif kind == "u16_len":
                            new_u16 = new_text.encode("utf-16-le")
                            char_count = len(new_u16) // 2
                            replacement = struct.pack("<H", char_count) + new_u16
                            cmd.body[span_start:span_end] = replacement
                        replaced_count += 1

            s_off_map[cmd.old_offset] = cursor
            s_new_map[cursor] = cmd
            clen = 3 + len(cmd.body)
            cursor += clen + (clen & 1)

        offset_maps[script_name] = s_off_map
        new_cmd_maps[script_name] = s_new_map

    # Relocate and strictly verify EVERY jump pointer
    jumps_verified = 0
    for ref in jump_refs:
        target_map = offset_maps.get(ref.target_script)
        if target_map is None or ref.old_target_off not in target_map:
            raise ValueError(
                f"Relocation failed: missing target {ref.target_script}:0x{ref.old_target_off:x} "
                f"for {ref.src_script}[{ref.cmd_idx}]"
            )
        new_target_off = target_map[ref.old_target_off]
        dest_cmd = new_cmd_maps[ref.target_script].get(new_target_off)
        if dest_cmd is None:
            raise ValueError(
                f"Relocation invariant failed: new offset 0x{new_target_off:x} is not a command start"
            )
        if dest_cmd.op != ref.expected_op or dest_cmd.lineno != ref.expected_lineno:
            raise ValueError(
                f"Relocation mismatch at {ref.target_script}:0x{new_target_off:x}: "
                f"expected (op=0x{ref.expected_op:02x}, lineno={ref.expected_lineno}), "
                f"got (op=0x{dest_cmd.op:02x}, lineno={dest_cmd.lineno})"
            )
        src_cmd = code_scripts[ref.src_script][ref.cmd_idx]
        struct.pack_into("<I", src_cmd.body, ref.body_offset, new_target_off)
        jumps_verified += 1

    # Serialize entries in exact original order
    rebuilt_entries: list[tuple[str, bytes]] = []
    for entry in parsed_pak.entries:
        if entry.name not in code_scripts:
            rebuilt_entries.append((entry.name, entry.data))
            continue
        out = bytearray()
        for cmd in code_scripts[entry.name]:
            clen = 3 + len(cmd.body)
            out.extend(struct.pack("<HB", clen, cmd.op))
            out.extend(cmd.body)
            if clen % 2 == 1:
                out.append(0)
        rebuilt_entries.append((entry.name, bytes(out)))

    audit = {
        "scripts_processed": len(code_scripts),
        "strings_replaced": replaced_count,
        "jumps_verified": jumps_verified,
        "jumps_failed": 0,
    }
    return rebuilt_entries, audit
