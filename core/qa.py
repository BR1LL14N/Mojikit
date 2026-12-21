"""Multi-engine tag-preservation QA validator and VN line-width checker."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from core.glossary import check_glossary_consistency
from core.io_utils import read_text_smart, unescape_tsv_field
from core.schema import CANONICAL_HEADER, POTION_CRAFT_HEADER

TAG_PROFILES: dict[str, re.Pattern[str]] = {
    "unity_potion_craft": re.compile(
        r"\{[^}\r\n]+\}|<[^>\r\n]+>|\[[^\]\r\n]+\]|\r?\n"
    ),
    "unity_tmp": re.compile(
        r"\{[^}\r\n]+\}|<[^>\r\n]+>|\[[^\]\r\n]+\]|\r?\n"
    ),
    "renpy": re.compile(
        r"%\([^)\r\n]+\)[A-Za-z]|(?<!\{)\{[^{}\r\n]+\}(?!\})|(?<!\[)\[[^\[\]\r\n]+\](?!\])|\r?\n"
    ),
    "rpgmaker": re.compile(
        r"\\[VvNnCcIiPp]\[\d+\]|\\[\{\}\|\.\!\<\>\^\$Gg\\]|\r?\n"
    ),
    "kirikiri": re.compile(
        r"\[[^\]\r\n]+\]|^@[^\r\n]+|%[A-Za-z0-9_]+|\r?\n",
        re.MULTILINE,
    ),
    "lucasystem": re.compile(
        r"\[[^\]\r\n]+\]|<[^>\r\n]+>|\{[^}\r\n]+\}|#\d+|\$d|\r?\n"
    ),
    "unreal": re.compile(
        r"\{[^}\r\n]+\}(?:\|(?:plural|gender|ordinal|hpp)\([^)\r\n]*\))?|<[^>\r\n]+>|%[sdif]|\r?\n"
    ),
    "generic": re.compile(
        r"\{[^}\r\n]+\}|<[^>\r\n]+>|\[[^\]\r\n]+\]|%[sdif]|\r?\n"
    ),
}

_STYLE_TAG_PAIRS: tuple[tuple[str, str], ...] = (
    ("[i]", "[/i]"),
    ("[b]", "[/b]"),
    ("[title]", "[/title]"),
    ("[color]", "[/color]"),
    ("<u>", "</u>"),
)
_STYLE_OPEN_TO_CLOSE = dict(_STYLE_TAG_PAIRS)
_STYLE_CLOSE_TO_OPEN = {close_t: open_t for open_t, close_t in _STYLE_TAG_PAIRS}
_STYLE_TOKEN_RE = re.compile(
    "|".join(re.escape(tok) for pair in _STYLE_TAG_PAIRS for tok in pair)
)

_DELIMITER_CHECKS: dict[str, tuple[str, ...]] = {
    "unity_potion_craft": ("[", "]", "{", "}", "<", ">"),
    "unity_tmp": ("[", "]", "{", "}", "<", ">"),
    "renpy": ("[", "]", "{", "}"),
    "rpgmaker": ("[", "]"),
    "kirikiri": ("[", "]"),
    "lucasystem": ("[", "]", "{", "}"),
    "unreal": ("{", "}", "<", ">"),
    "generic": ("[", "]", "{", "}"),
}

_RENPY_ESCAPED_RE = re.compile(r"\{\{|\}\}|\[\[|\]\]")

_SPEAKER_RE = re.compile(r"^@([^@\r\n]+)@")


def load_protected_speakers(
    project_cfg: dict[str, Any] | None = None,
    glossary_path: str | Path | None = None,
) -> frozenset[str]:
    """Load configured speaker names whose exact name must remain unchanged in QA."""
    names: set[str] = set()
    if isinstance(project_cfg, dict):
        qa_cfg = project_cfg.get("qa")
        if isinstance(qa_cfg, dict):
            raw = qa_cfg.get("protected_speakers")
            if isinstance(raw, (list, tuple, set)):
                names.update(str(item).strip() for item in raw if str(item).strip())
    if glossary_path:
        gpath = Path(glossary_path)
        if gpath.is_file():
            try:
                gdata = json.loads(gpath.read_text(encoding="utf-8-sig"))
                if isinstance(gdata, dict):
                    raw_g = gdata.get("protected_speakers")
                    if isinstance(raw_g, (list, tuple, set)):
                        names.update(str(item).strip() for item in raw_g if str(item).strip())
            except (OSError, ValueError):
                pass
    return frozenset(names)


def _extract_tokens(text: str, profile: str) -> Counter[str]:
    pattern = TAG_PROFILES.get(profile, TAG_PROFILES["generic"])
    cleaned = _RENPY_ESCAPED_RE.sub("", text) if profile == "renpy" else text
    tokens = ["\n" if tok in ("\n", "\r\n") else tok for tok in pattern.findall(cleaned)]
    return Counter(tokens)


def _count_stray_delimiters(text: str, profile: str) -> Counter[str]:
    pattern = TAG_PROFILES.get(profile, TAG_PROFILES["generic"])
    work = _RENPY_ESCAPED_RE.sub("", text) if profile == "renpy" else text
    stripped = pattern.sub("", work)
    delims = _DELIMITER_CHECKS.get(profile, ("[", "]", "{", "}"))
    return Counter(ch for ch in stripped if ch in delims)


def _check_style_tag_balance(text: str) -> list[str]:
    errors: list[str] = []
    stack: list[str] = []
    for token in _STYLE_TOKEN_RE.findall(text):
        if token in _STYLE_OPEN_TO_CLOSE:
            stack.append(token)
        elif token in _STYLE_CLOSE_TO_OPEN:
            expected_open = _STYLE_CLOSE_TO_OPEN[token]
            if not stack:
                errors.append(f"Unmatched closing style tag {token}")
            elif stack[-1] != expected_open:
                errors.append(
                    f"Mismatched closing style tag {token} (expected {_STYLE_OPEN_TO_CLOSE[stack[-1]]})"
                )
            else:
                stack.pop()
    for unclosed in stack:
        errors.append(f"Unclosed style tag {unclosed}")
    return errors


def validate_entry(
    key: str,
    source: str,
    target: str,
    profile: str = "generic",
    allow_empty: bool = False,
    protected_speakers: frozenset[str] | set[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Validate a single localization entry and return fatal error messages."""
    errors: list[str] = []
    resolved_profile = profile if profile in TAG_PROFILES else "generic"

    if not key or not key.strip():
        errors.append("Empty or missing key")

    if source.strip() and not target.strip():
        if not allow_empty:
            errors.append("Untranslated/empty target text")
        if source and not source[0].isspace() and target and target[0].isspace():
            errors.append("Accidental leading whitespace in target text")
        return errors

    if not source.strip() and not target:
        return errors

    if "\t" in target and "\t" not in source:
        errors.append("Unexpected raw tab character in target text")

    if source and not source[0].isspace() and target and target[0].isspace():
        errors.append("Accidental leading whitespace in target text")
    if source and not source[-1].isspace() and target and target[-1].isspace():
        errors.append("Accidental trailing whitespace in target text")

    src_tokens = _extract_tokens(source, resolved_profile)
    tgt_tokens = _extract_tokens(target, resolved_profile)
    if src_tokens != tgt_tokens:
        errors.append(
            f"Tag/placeholder mismatch ({resolved_profile}): "
            f"expected {dict(sorted(src_tokens.items()))}, "
            f"got {dict(sorted(tgt_tokens.items()))}"
        )

    src_stray = _count_stray_delimiters(source, resolved_profile)
    tgt_stray = _count_stray_delimiters(target, resolved_profile)
    for delim, count in sorted(tgt_stray.items()):
        if count > src_stray.get(delim, 0):
            errors.append(f"Unclosed or stray delimiter {delim!r} in target text")

    if resolved_profile in {"unity_potion_craft", "unity_tmp"}:
        errors.extend(_check_style_tag_balance(target))

    if resolved_profile == "lucasystem":
        if source.count("@") != target.count("@"):
            errors.append(
                f"Speaker delimiter '@' count mismatch (lucasystem): "
                f"expected {source.count('@')}, got {target.count('@')}"
            )
        if source.startswith("@@"):
            if not target.startswith("@@"):
                errors.append("Missing empty @@ speaker header in lucasystem target text")
        elif source.startswith("@") and not re.match(r"^@[^@\r\n]+@", target):
            errors.append("Missing or empty @Speaker@ header in lucasystem target text")
        protected = frozenset(str(s).strip() for s in (protected_speakers or ()) if str(s).strip())
        src_match = _SPEAKER_RE.match(source)
        tgt_match = _SPEAKER_RE.match(target)
        if protected and src_match and tgt_match:
            src_names = frozenset(
                n.strip() for n in src_match.group(1).split("&") if n.strip()
            )
            tgt_names = frozenset(
                n.strip() for n in tgt_match.group(1).split("&") if n.strip()
            )
            main_src = src_names & protected
            main_tgt = tgt_names & protected
            if main_src and main_src != main_tgt:
                errors.append(
                    f"Main character speaker mismatch (lucasystem): "
                    f"expected @{src_match.group(1)}@, got @{tgt_match.group(1)}@"
                )
        # Quote balance: opening/closing curly quotes must match between source and target
        if source.count("❝") != target.count("❝") or source.count("❞") != target.count("❞"):
            errors.append(
                f"Curly quote imbalance (lucasystem): "
                f"expected ❝{source.count('❝')}❞{source.count('❞')}, "
                f"got ❝{target.count('❝')}❞{target.count('❞')}"
            )
        # Guard: plain narration (no @Speaker@ and no ❝ quote anywhere in source)
        # must not become a dialogue line in target.
        if not source.startswith("@") and "❝" not in source:
            if target.startswith("@") or target.lstrip().startswith("❝"):
                errors.append(
                    "Narration became dialogue (lucasystem): "
                    "source has no speaker/quote but target starts with @Speaker@ or ❝"
                )

    return errors


def check_vn_line_width(key: str, target: str, max_line_chars: int = 0) -> list[str]:
    """Warn if any logical newline-split line in target exceeds max_line_chars."""
    if max_line_chars <= 0 or not target:
        return []
    warnings: list[str] = []
    for idx, line in enumerate(target.replace("\r\n", "\n").split("\n"), start=1):
        if len(line) > max_line_chars:
            warnings.append(
                f"{key} (line {idx}): length {len(line)} exceeds max_line_chars={max_line_chars}"
            )
    return warnings


def validate_tsv_file(
    tsv_path: str | Path,
    profile: str = "generic",
    allow_empty: bool = False,
    max_line_chars: int = 0,
    protected_speakers: frozenset[str] | set[str] | tuple[str, ...] | None = None,
    glossary_rules: dict[str, Any] | None = None,
    strict_glossary: bool = False,
) -> dict[str, Any]:
    """Validate a canonical or legacy 4-column TSV file and return a structured QA report."""
    text, _ = read_text_smart(tsv_path)
    lines = text.splitlines()
    errors: list[str] = []
    warnings: list[str] = []
    seen_pairs: set[tuple[str, str]] = set()
    total = 0
    translated = 0
    empty = 0

    if not lines:
        errors.append("TSV file is empty")
        return {
            "total": 0,
            "translated": 0,
            "empty": 0,
            "errors": errors,
            "warnings": warnings,
            "error_count": len(errors),
        }

    header_cols = tuple(lines[0].split("\t"))
    if header_cols[:4] not in (CANONICAL_HEADER, POTION_CRAFT_HEADER):
        errors.append(
            f"Line 1: invalid TSV header {lines[0]!r} "
            f"(expected 'key\\tcontext\\tsource\\ttarget' or 'key\\tcategory\\ten\\tid')"
        )
        return {
            "total": 0,
            "translated": 0,
            "empty": 0,
            "errors": errors,
            "warnings": warnings,
            "error_count": len(errors),
        }

    expected_cols = len(header_cols)
    for line_no, raw_line in enumerate(lines[1:], start=2):
        if not raw_line:
            continue
        cols = raw_line.split("\t")
        if len(cols) != expected_cols:
            errors.append(
                f"Line {line_no}: expected {expected_cols} tab-separated columns, got {len(cols)}"
            )
            continue

        total += 1
        key = unescape_tsv_field(cols[0])
        context = unescape_tsv_field(cols[1])
        source = unescape_tsv_field(cols[2])
        target = unescape_tsv_field(cols[3])

        pair = (key, context)
        if pair in seen_pairs:
            errors.append(f"Line {line_no} ({key!r}, {context!r}): duplicate key in TSV")
            continue
        seen_pairs.add(pair)

        if target.strip():
            translated += 1
        elif source.strip():
            empty += 1

        for err in validate_entry(
            key,
            source,
            target,
            profile=profile,
            allow_empty=allow_empty,
            protected_speakers=protected_speakers,
        ):
            errors.append(f"Line {line_no} ({key!r}): {err}")

        if max_line_chars > 0 and target.strip():
            warnings.extend(check_vn_line_width(key, target, max_line_chars=max_line_chars))

        if glossary_rules and target.strip():
            g_errs, g_warns = check_glossary_consistency(
                key,
                source,
                target,
                glossary_rules,
                strict=strict_glossary,
            )
            for err in g_errs:
                errors.append(f"Line {line_no}: {err}")
            for warn in g_warns:
                warnings.append(f"Line {line_no}: {warn}")

    return {
        "total": total,
        "translated": translated,
        "empty": empty,
        "errors": errors,
        "warnings": warnings,
        "error_count": len(errors),
    }
