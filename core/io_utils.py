"""I/O utilities: lossless TSV field escaping, smart encoding detection, and atomic writes."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

_UNESCAPE_MAP = {
    "\\\\": "\\",
    "\\r": "\r",
    "\\n": "\n",
    "\\t": "\t",
}
_UNESCAPE_RE = re.compile(r"\\(\\|r|n|t)")


def escape_tsv_field(text: str) -> str:
    """Escape backslashes, CR, LF, and TAB so every record fits on one TSV line."""
    return (
        text.replace("\\", "\\\\")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def unescape_tsv_field(text: str) -> str:
    """Reverse escape_tsv_field in a single pass."""
    return _UNESCAPE_RE.sub(lambda m: _UNESCAPE_MAP[m.group(0)], text)


def read_text_smart(path: str | Path) -> tuple[str, str]:
    """Read text trying utf-8-sig (when BOM is present), utf-8, then cp932."""
    raw = Path(path).read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("cp932"), "cp932"


def atomic_write_text(path: str | Path, content: str, encoding: str = "utf-8") -> None:
    """Atomically write text via a temporary file in the destination directory."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            newline="\n",
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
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


def atomic_write_json(path: str | Path, data: Any, indent: int = 2) -> None:
    """Serialize data as UTF-8 JSON and atomically write it to path."""
    payload = json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
    atomic_write_text(path, payload, encoding="utf-8")
