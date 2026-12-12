"""Ren'Py engine adapter with pure-Python RPA-2.0/3.0 reader and partial-safe tl/ build."""

from __future__ import annotations

import io
import os
import pickle
import re
import zlib
from collections import OrderedDict
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

from core.config import load_project_config
from core.io_utils import atomic_write_text, read_text_smart
from core.qa import validate_tsv_file
from core.schema import read_master_tsv, write_master_tsv
from engines.base import (
    EngineAdapter,
    resolve_source_tsv,
    resolve_tag_profile,
    resolve_target_locale,
)

_LOCALE_TO_RENPY_INFO: dict[str, tuple[str, str]] = {
    "id": ("indonesian", "Bahasa Indonesia"),
    "es": ("spanish", "Español"),
    "fr": ("french", "Français"),
    "de": ("german", "Deutsch"),
    "pt": ("portuguese", "Português"),
    "pt-br": ("brazilian_portuguese", "Português (Brasil)"),
    "vi": ("vietnamese", "Tiếng Việt"),
    "th": ("thai", "ไทย"),
    "ja": ("japanese", "日本語"),
    "ko": ("korean", "한국어"),
    "zh": ("schinese", "简体中文"),
    "ru": ("russian", "Русский"),
}

_NON_SAY_KEYWORDS = {
    "label",
    "scene",
    "show",
    "hide",
    "play",
    "stop",
    "queue",
    "voice",
    "sustain",
    "image",
    "define",
    "default",
    "transform",
    "style",
    "screen",
    "python",
    "init",
    "jump",
    "call",
    "return",
    "if",
    "elif",
    "else",
    "while",
    "for",
    "with",
    "pause",
    "window",
    "camera",
    "translate",
    "old",
    "new",
    "key",
    "timer",
    "use",
    "add",
    "frame",
    "vbox",
    "hbox",
    "grid",
    "fixed",
    "viewport",
    "bar",
    "vbar",
    "hotspot",
    "hotbar",
    "imagemap",
    "action",
    "set",
    "renpy",
    "$",
    "pass",
    "continue",
    "break",
    "import",
    "from",
    "def",
    "class",
}

_GETTEXT_RE = re.compile(r'__?\(\s*("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')\s*\)')
_SCREEN_TEXT_RE = re.compile(
    r'^(?:text|textbutton|tooltip)\s+("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')'
)
_MENU_CHOICE_RE = re.compile(
    r'^("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')\s*(?:if\s+.*)?:\s*(?:#.*)?$'
)
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_VERSION_HINT_RE = re.compile(r"Ren['’]?Py\s+([0-9]+\.[0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)


def _is_safe_archive_path(raw_name: str) -> str | None:
    """Validate and normalize a relative POSIX archive member path, blocking traversal."""
    if not raw_name or "\x00" in raw_name:
        return None
    normalized = raw_name.replace("\\", "/").strip()
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return None
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


class _RestrictedRpaUnpickler(pickle.Unpickler):
    """Restricted Unpickler that rejects any global/callable lookup in RPA indices."""

    def find_class(self, module: str, name: str) -> Any:
        raise pickle.UnpicklingError(f"Forbidden pickle global: {module}.{name}")


def _decode_pickle_index(raw_bytes: bytes) -> dict[Any, Any]:
    try:
        data = _RestrictedRpaUnpickler(io.BytesIO(raw_bytes)).load()
    except UnicodeDecodeError:
        data = _RestrictedRpaUnpickler(io.BytesIO(raw_bytes), encoding="latin1").load()
    if not isinstance(data, dict):
        raise ValueError("Invalid RPA archive index: expected dict")
    return data


def read_rpa_index(rpa_path: str | Path) -> dict[str, list[tuple[int, int, bytes]]]:
    """Read and decode an RPA-2.0 or RPA-3.0 archive index (stdlib zlib+pickle only)."""
    path = Path(rpa_path)
    with path.open("rb") as handle:
        header_raw = handle.readline(128)
        try:
            header = header_raw.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise ValueError(f"Unrecognized RPA header in {path}") from exc

        parts = header.split()
        if len(parts) >= 3 and parts[0] == "RPA-3.0":
            index_offset = int(parts[1], 16)
            key = int(parts[2], 16)
        elif len(parts) >= 2 and parts[0] == "RPA-2.0":
            index_offset = int(parts[1], 16)
            key = 0
        else:
            raise ValueError(f"Unsupported RPA format header in {path}: {header!r}")

        handle.seek(index_offset)
        compressed = handle.read()

    raw_index = zlib.decompress(compressed)
    decoded = _decode_pickle_index(raw_index)

    safe_index: dict[str, list[tuple[int, int, bytes]]] = {}
    for raw_name, entries in decoded.items():
        name_str = (
            raw_name.decode("utf-8", errors="replace")
            if isinstance(raw_name, bytes)
            else str(raw_name)
        )
        safe_name = _is_safe_archive_path(name_str)
        if safe_name is None or not isinstance(entries, list):
            continue

        norm_entries: list[tuple[int, int, bytes]] = []
        for item in entries:
            if not isinstance(item, (tuple, list)) or len(item) < 2:
                continue
            off = int(item[0]) ^ key
            length = int(item[1]) ^ key
            prefix_raw = item[2] if len(item) >= 3 else b""
            if isinstance(prefix_raw, str):
                prefix_bytes = prefix_raw.encode("latin1")
            elif isinstance(prefix_raw, (bytes, bytearray)):
                prefix_bytes = bytes(prefix_raw)
            else:
                prefix_bytes = b""
            if off < 0 or length < 0:
                continue
            norm_entries.append((off, length, prefix_bytes))
        if norm_entries:
            safe_index[safe_name] = norm_entries

    return safe_index


def iter_rpa_files(
    rpa_path: str | Path,
    suffix: str | None = None,
) -> Iterator[tuple[str, bytes]]:
    """Yield safe (relative_posix_path, file_bytes) pairs from an RPA-2.0/3.0 archive."""
    path = Path(rpa_path)
    index = read_rpa_index(path)
    want_suffix = suffix.lower() if suffix else None

    with path.open("rb") as handle:
        for rel_name in sorted(index.keys()):
            if want_suffix and not rel_name.lower().endswith(want_suffix):
                continue
            chunks: list[bytes] = []
            for offset, length, prefix in index[rel_name]:
                if prefix:
                    chunks.append(prefix)
                read_len = max(0, length - len(prefix))
                if read_len > 0:
                    handle.seek(offset)
                    chunks.append(handle.read(read_len))
            yield rel_name, b"".join(chunks)


def _unescape_renpy_literal(literal: str) -> str:
    """Decode a single- or double-quoted Ren'Py string literal."""
    if len(literal) < 2:
        return literal
    quote = literal[0]
    inner = literal[1:-1]
    out: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n:
            nxt = inner[i + 1]
            if nxt == "n":
                out.append("\n")
            elif nxt == "t":
                out.append("\t")
            elif nxt == "r":
                out.append("\r")
            elif nxt in ("\\", '"', "'"):
                out.append(nxt)
            else:
                out.append("\\" + nxt)
            i += 2
            continue
        if ch == quote:
            out.append(ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _escape_renpy_literal(text: str) -> str:
    """Escape text for inclusion inside a Ren'Py double-quoted string."""
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
    )


def _scan_quoted_literals(text: str) -> list[tuple[int, int, str]]:
    """Find quoted string literals in a Ren'Py line outside comments."""
    results: list[tuple[int, int, str]] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "#":
            break
        if ch in ('"', "'"):
            quote = ch
            start = i
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    results.append((start, i, text[start:i]))
                    break
                i += 1
            else:
                break
            continue
        i += 1
    return results


def _strip_comment(line: str) -> str:
    """Strip trailing # comment outside quoted literals."""
    i = 0
    n = len(line)
    in_quote: str | None = None
    while i < n:
        ch = line[i]
        if in_quote:
            if ch == "\\":
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == "#":
                return line[:i]
        i += 1
    return line


def _parse_rpy_script(rel_path: str, content: str) -> list[dict[str, Any]]:
    """Extract dialogue, menu choices, and UI text strings from a Ren'Py .rpy script."""
    entries: list[dict[str, Any]] = []
    block_stack: list[tuple[int, str]] = []  # (indent, kind: 'menu'|'screen'|'python'|'other')

    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        stripped_ws = raw_line.lstrip(" \t")
        if not stripped_ws or stripped_ws.startswith("#"):
            continue
        indent = len(raw_line) - len(stripped_ws)

        while block_stack and indent <= block_stack[-1][0]:
            block_stack.pop()

        current_block = block_stack[-1][1] if block_stack else ""
        code_line = _strip_comment(stripped_ws).strip()
        if not code_line:
            continue

        extracted_on_line: list[tuple[str, str]] = []  # (text, speaker)

        # 1. Always capture explicit _(...) / __(...) gettext UI calls
        gettext_texts: set[str] = set()
        for match in _GETTEXT_RE.finditer(code_line):
            txt = _unescape_renpy_literal(match.group(1))
            if txt.strip():
                gettext_texts.add(txt)
                extracted_on_line.append((txt, ""))

        # 2. Track block headers
        if re.match(r"^menu(?:\s+.*)?:\s*$", code_line):
            block_stack.append((indent, "menu"))
        elif re.match(r"^screen\s+.*:\s*$", code_line):
            block_stack.append((indent, "screen"))
        elif re.match(r"^(?:init(?:\s+-?\d+)?\s+)?python(?:\s+.*)?:\s*$", code_line):
            block_stack.append((indent, "python"))
        elif current_block == "menu":
            m_choice = _MENU_CHOICE_RE.match(code_line)
            if m_choice:
                choice_txt = _unescape_renpy_literal(m_choice.group(1))
                if choice_txt.strip() and choice_txt not in gettext_texts:
                    extracted_on_line.append((choice_txt, ""))
                block_stack.append((indent, "other"))
        elif current_block == "screen":
            m_scr = _SCREEN_TEXT_RE.match(code_line)
            if m_scr:
                scr_txt = _unescape_renpy_literal(m_scr.group(1))
                if scr_txt.strip() and scr_txt not in gettext_texts:
                    extracted_on_line.append((scr_txt, ""))
        elif current_block != "python":
            # Check for narration or character dialogue say statements
            literals = _scan_quoted_literals(code_line)
            if literals and not code_line.endswith(":"):
                first_start, first_end, first_lit = literals[0]
                prefix = code_line[:first_start].strip()
                first_word = prefix.split()[0].lower() if prefix else ""

                if not prefix:
                    # Narration: "Hello" (possibly with trailing `with ...`)
                    say_txt = _unescape_renpy_literal(first_lit)
                    if say_txt.strip() and say_txt not in gettext_texts:
                        extracted_on_line.append((say_txt, ""))
                elif first_word not in _NON_SAY_KEYWORDS:
                    prefix_tokens = prefix.split()
                    if prefix_tokens and all(_IDENT_RE.match(tok) for tok in prefix_tokens):
                        # Character dialogue: speaker [attrs] "text" (ignoring trailing arguments/with clauses)
                        say_txt = _unescape_renpy_literal(first_lit)
                        if say_txt.strip() and say_txt not in gettext_texts:
                            extracted_on_line.append((say_txt, prefix_tokens[0]))

        for idx, (src_text, speaker) in enumerate(extracted_on_line):
            rec: dict[str, Any] = {
                "key": f"renpy:{rel_path}:{line_no}:{idx}",
                "context": rel_path,
                "source": src_text,
                "target": "",
            }
            if speaker:
                rec["speaker"] = speaker
            entries.append(rec)

    return entries


def _is_tl_path(rel_posix: str) -> bool:
    parts = [p.lower() for p in PurePosixPath(rel_posix).parts]
    return "tl" in parts or "cache" in parts


def _detect_renpy_version(game_dir: Path) -> str:
    for rel in ("renpy/__init__.py", "renpy/vc_version.py"):
        cand = game_dir / rel
        if cand.is_file():
            try:
                text = cand.read_text(encoding="utf-8", errors="replace")
                m = _VERSION_HINT_RE.search(text)
                if m:
                    return m.group(1)
                m_vc = re.search(r"version_tuple\s*=\s*\(([^)]+)\)", text)
                if m_vc:
                    return m_vc.group(1).replace(" ", "").replace(",", ".")
            except OSError:
                pass
    return "unknown"


class RenpyAdapter(EngineAdapter):
    """Adapter for Ren'Py games supporting RPA-2.0/3.0 archives, loose .rpy, and partial-safe tl/."""

    name = "renpy"

    def probe(self, game_dir: Path) -> dict[str, Any]:
        root = Path(game_dir).resolve()
        search_root = root / "game" if (root / "game").is_dir() else root

        rpa_archives: list[dict[str, Any]] = []
        rpy_files: list[str] = []
        rpyc_files: list[str] = []

        for dirpath, dirnames, filenames in os.walk(search_root):
            dirnames[:] = sorted(d for d in dirnames if d.lower() not in {"cache", "__pycache__"})
            cur = Path(dirpath)
            for fname in sorted(filenames):
                fpath = cur / fname
                rel = fpath.relative_to(root).as_posix()
                low = fname.lower()
                if low.endswith(".rpa"):
                    try:
                        idx = read_rpa_index(fpath)
                        rpy_in_arc = sum(1 for k in idx if k.lower().endswith(".rpy"))
                        rpyc_in_arc = sum(1 for k in idx if k.lower().endswith(".rpyc"))
                        rpa_archives.append(
                            {
                                "path": rel,
                                "member_count": len(idx),
                                "rpy_count": rpy_in_arc,
                                "rpyc_count": rpyc_in_arc,
                            }
                        )
                    except (OSError, EOFError, ValueError, zlib.error, pickle.UnpicklingError) as exc:
                        rpa_archives.append({"path": rel, "error": str(exc)})
                elif low.endswith(".rpy") and not _is_tl_path(rel):
                    rpy_files.append(rel)
                elif low.endswith(".rpyc") and not _is_tl_path(rel):
                    rpyc_files.append(rel)

        notes: list[str] = []
        if rpyc_files and not rpy_files and not any(a.get("rpy_count", 0) > 0 for a in rpa_archives):
            notes.append(
                "Only compiled .rpyc scripts detected; decompile with unrpyc before extracting source dialogue."
            )
        else:
            notes.append("Ren'Py scripts ready; build() emits game/tl/indonesian/*.rpy safely.")

        return {
            "engine": self.name,
            "game_dir": str(root),
            "version_hint": _detect_renpy_version(root),
            "rpa_count": len(rpa_archives),
            "rpy_count": len(rpy_files),
            "rpyc_count": len(rpyc_files),
            "rpa_archives": rpa_archives,
            "rpy_files": rpy_files,
            "rpyc_files": rpyc_files,
            "notes": notes,
        }

    def extract(self, game_dir: Path, project_dir: Path) -> list[dict[str, Any]]:
        root = Path(game_dir).resolve()
        proj = Path(project_dir).resolve()
        search_root = root / "game" if (root / "game").is_dir() else root

        scripts: OrderedDict[str, str] = OrderedDict()

        # 1. Read .rpy files inside .rpa archives first
        for rpa_path in sorted(search_root.rglob("*.rpa")):
            try:
                for member_rel, raw_bytes in iter_rpa_files(rpa_path, suffix=".rpy"):
                    norm_rel = f"game/{member_rel}" if not member_rel.startswith("game/") else member_rel
                    if _is_tl_path(norm_rel):
                        continue
                    try:
                        text = raw_bytes.decode("utf-8-sig")
                    except UnicodeDecodeError:
                        text = raw_bytes.decode("utf-8", errors="replace")
                    scripts[norm_rel] = text
            except (OSError, EOFError, ValueError, zlib.error, pickle.UnpicklingError):
                continue

        # 2. Loose .rpy files override or extend archive scripts
        for rpy_path in sorted(search_root.rglob("*.rpy")):
            rel = rpy_path.relative_to(root).as_posix()
            if _is_tl_path(rel):
                continue
            text, _ = read_text_smart(rpy_path)
            scripts[rel] = text

        if not scripts:
            probe_info = self.probe(root)
            if probe_info["rpyc_count"] > 0 or any(
                a.get("rpyc_count", 0) > 0 for a in probe_info["rpa_archives"]
            ):
                raise RuntimeError(
                    "No .rpy source scripts found (only compiled .rpyc bytecode detected). "
                    "Decompile .rpyc files with unrpyc first."
                )
            raise FileNotFoundError(f"No .rpy scripts or readable .rpa archives found under {root}")

        # Preserve any existing targets if master_en.tsv already exists
        master_out = proj / "data" / "master_en.tsv"
        existing_targets: dict[tuple[str, str], str] = {}
        if master_out.is_file():
            for row in read_master_tsv(master_out):
                if str(row.get("target") or "").strip():
                    existing_targets[(row["key"], row["context"])] = row["target"]

        all_entries: list[dict[str, Any]] = []
        for rel_path, content in scripts.items():
            for rec in _parse_rpy_script(rel_path, content):
                prev_tgt = existing_targets.get((rec["key"], rec["context"]))
                if prev_tgt:
                    rec["target"] = prev_tgt
                all_entries.append(rec)

        write_master_tsv(master_out, all_entries, schema="canonical")
        return all_entries

    def build(
        self,
        game_dir: Path,
        project_dir: Path,
        partial: bool = False,
    ) -> list[tuple[str, str]]:
        proj = Path(project_dir).resolve()
        tsv_path = resolve_source_tsv(proj)
        profile = resolve_tag_profile(proj, default="renpy")
        locale = resolve_target_locale(proj, default="id")
        cfg = load_project_config(proj)
        default_renpy_lang, display_label = _LOCALE_TO_RENPY_INFO.get(
            locale,
            (re.sub(r"[^a-z0-9_]+", "_", locale).strip("_") or "indonesian", locale.upper()),
        )
        renpy_lang = str(cfg.get("renpy_language") or default_renpy_lang).strip() or default_renpy_lang
        renpy_lang = re.sub(r"[^a-z0-9_]+", "_", renpy_lang.lower()).strip("_") or "indonesian"
        locale_slug = re.sub(r"[^a-z0-9_]+", "_", locale.lower()).strip("_") or "id"

        report = validate_tsv_file(tsv_path, profile=profile, allow_empty=partial)
        if report["error_count"] > 0:
            preview = "; ".join(report["errors"][:5])
            raise ValueError(
                f"Ren'Py TSV QA failed for {tsv_path} ({report['error_count']} errors): {preview}"
            )

        rows = read_master_tsv(tsv_path)

        build_tl_dir = proj / "build" / "game" / "tl" / renpy_lang
        if build_tl_dir.exists():
            for stale in build_tl_dir.rglob("*.rpy"):
                stale.unlink()
        build_tl_dir.mkdir(parents=True, exist_ok=True)

        grouped: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        seen_old_strings: set[str] = set()

        for row in rows:
            target_text = str(row.get("target") or "")
            # CRITICAL partial-safe guard: omit untranslated lines so Ren'Py falls back to original source
            if not target_text.strip():
                continue

            source_text = str(row.get("source") or "")
            if not source_text or source_text in seen_old_strings:
                continue
            seen_old_strings.add(source_text)

            ctx = str(row.get("context") or "script.rpy").replace("\\", "/")
            if ctx.startswith("game/"):
                ctx = ctx[len("game/") :]
            safe_rel = _is_safe_archive_path(ctx) or "script.rpy"
            if not safe_rel.lower().endswith(".rpy"):
                safe_rel = f"{PurePosixPath(safe_rel).stem}.rpy"
            grouped.setdefault(safe_rel, []).append(row)

        mappings: list[tuple[str, str]] = []

        for rel_rpy, group_rows in grouped.items():
            out_file = build_tl_dir / rel_rpy
            lines = [
                f"# Auto-generated {display_label} ({locale}) translation file from {tsv_path.name}",
                f"translate {renpy_lang} strings:",
                "",
            ]
            for row in group_rows:
                speaker = str(row.get("speaker") or "").strip()
                comment_meta = f"# {row['key']}" + (f" (speaker: {speaker})" if speaker else "")
                old_esc = _escape_renpy_literal(str(row["source"]))
                new_esc = _escape_renpy_literal(str(row["target"]))
                lines.append(f"    {comment_meta}")
                lines.append(f'    old "{old_esc}"')
                lines.append(f'    new "{new_esc}"')
                lines.append("")

            atomic_write_text(out_file, "\n".join(lines), encoding="utf-8")
            mappings.append(
                (
                    f"build/game/tl/{renpy_lang}/{rel_rpy}",
                    f"game/tl/{renpy_lang}/{rel_rpy}",
                )
            )

        # Always generate screens_lang_<locale>.rpy language selector helper
        helper_filename = f"screens_lang_{locale_slug}.rpy"
        lang_helper_path = build_tl_dir / helper_filename
        lang_helper_content = "\n".join(
            [
                f"# {display_label} ({locale}) language helper generated by Game-Localization-Research",
                f"# Default new sessions to {renpy_lang} while preserving player Language() choices:",
                "init python:",
                f'    config.default_language = "{renpy_lang}"',
                "",
                f"screen {renpy_lang}_language_toggle():",
                "    hbox:",
                "        spacing 12",
                '        textbutton "English" action Language(None)',
                f'        textbutton "{display_label}" action Language("{renpy_lang}")',
                "",
            ]
        )
        atomic_write_text(lang_helper_path, lang_helper_content, encoding="utf-8")
        mappings.append(
            (
                f"build/game/tl/{renpy_lang}/{helper_filename}",
                f"game/tl/{renpy_lang}/{helper_filename}",
            )
        )

        return mappings
