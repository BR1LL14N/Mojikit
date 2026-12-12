"""Gettext (.po/.pot) and XLIFF 1.2 bidirectional interchange converters."""

from __future__ import annotations

import ast
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from core.io_utils import atomic_write_text, read_text_smart
from core.schema import detect_tsv_schema, read_master_tsv, write_master_tsv

_XLIFF_NS = "urn:oasis:names:tc:xliff:document:1.2"


def _po_escape_line(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\t", "\\t")
        .replace("\r", "\\r")
    )


def _format_po_field(directive: str, value: str) -> list[str]:
    norm = (value or "").replace("\r\n", "\n")
    if "\n" not in norm:
        return [f'{directive} "{_po_escape_line(norm)}"']
    lines = [f'{directive} ""']
    parts = norm.split("\n")
    for idx, part in enumerate(parts):
        suffix = "\\n" if idx < len(parts) - 1 else ""
        if idx == len(parts) - 1 and part == "":
            continue
        lines.append(f'"{_po_escape_line(part)}{suffix}"')
    return lines


def _unquote_po_literal(raw_quoted: str) -> str:
    s = raw_quoted.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return ast.literal_eval(s)
    return s


def parse_po_text(text: str) -> list[dict[str, str]]:
    """Parse Gettext .po/.pot entries preserving msgctxt, msgid, msgstr, and comments."""
    blocks: list[dict[str, str]] = []
    cur_field: str | None = None
    cur_data: dict[str, Any] = {}

    def _flush() -> None:
        nonlocal cur_data, cur_field
        if "msgid" in cur_data:
            blocks.append(
                {
                    "msgctxt": "".join(cur_data.get("msgctxt", [])),
                    "msgid": "".join(cur_data.get("msgid", [])),
                    "msgstr": "".join(cur_data.get("msgstr", [])),
                    "context": "\n".join(cur_data.get("comments", [])).strip(),
                }
            )
        cur_data = {}
        cur_field = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            _flush()
            continue
        if line.startswith("#"):
            if line.startswith("#."):
                cur_data.setdefault("comments", []).append(line[2:].strip())
            elif line.startswith("#:"):
                cur_data.setdefault("comments", []).append(line[2:].strip())
            continue
        matched_dir = False
        for directive in ("msgctxt", "msgid", "msgstr"):
            if line.startswith(directive + " ") or line.startswith(directive + "\t"):
                cur_field = directive
                rest = line[len(directive) :].strip()
                cur_data.setdefault(directive, []).append(_unquote_po_literal(rest))
                matched_dir = True
                break
        if matched_dir:
            continue
        if line.startswith('"') and cur_field is not None:
            cur_data.setdefault(cur_field, []).append(_unquote_po_literal(line))

    _flush()
    return [b for b in blocks if b["msgid"] or b["msgctxt"]]


def export_po_from_tsv(
    tsv_path: str | Path,
    out_po: str | Path,
    target_locale: str = "id",
    source_locale: str = "en",
) -> dict[str, Any]:
    """Export localization rows from a TSV file into a Gettext .po catalog."""
    rows = read_master_tsv(tsv_path)
    lines = [
        'msgid ""',
        'msgstr ""',
        f'"Language: {target_locale}\\n"',
        f'"X-Source-Language: {source_locale}\\n"',
        '"Content-Type: text/plain; charset=UTF-8\\n"',
        '"Content-Transfer-Encoding: 8bit\\n"',
        "",
    ]
    for row in rows:
        ctx = str(row.get("context") or "").strip()
        if ctx:
            lines.append(f"#. {ctx}")
        lines.extend(_format_po_field("msgctxt", str(row["key"])))
        lines.extend(_format_po_field("msgid", str(row.get("source") or "")))
        lines.extend(_format_po_field("msgstr", str(row.get("target") or "")))
        lines.append("")

    atomic_write_text(out_po, "\n".join(lines), encoding="utf-8")
    return {"out_po": str(Path(out_po).resolve()), "count": len(rows)}


def import_po_to_tsv(
    po_path: str | Path,
    base_tsv: str | Path,
    out_tsv: str | Path,
) -> dict[str, Any]:
    """Import translations from a Gettext .po catalog back onto a project's TSV."""
    text, _ = read_text_smart(po_path)
    po_entries = parse_po_text(text)

    by_msgctxt: dict[str, str] = {}
    by_msgid: dict[str, str] = {}
    for item in po_entries:
        tgt = item["msgstr"]
        if not tgt:
            continue
        if item["msgctxt"]:
            by_msgctxt[item["msgctxt"]] = tgt
        if item["msgid"]:
            by_msgid.setdefault(item["msgid"], tgt)

    base_path = Path(base_tsv)
    out_path = Path(out_tsv)
    schema = detect_tsv_schema(base_path)
    rows = read_master_tsv(base_path)

    existing_targets: dict[tuple[str, str], str] = {}
    if out_path.is_file() and out_path.resolve() != base_path.resolve():
        for r in read_master_tsv(out_path):
            if str(r.get("target") or "").strip():
                existing_targets[(r["key"], r.get("context", ""))] = r["target"]

    updated = 0
    out_rows: list[dict[str, Any]] = []
    for row in rows:
        merged = dict(row)
        pair = (row["key"], row.get("context", ""))
        if row["key"] in by_msgctxt:
            merged["target"] = by_msgctxt[row["key"]]
            updated += 1
        elif row.get("source", "") in by_msgid:
            merged["target"] = by_msgid[row.get("source", "")]
            updated += 1
        elif not str(merged.get("target") or "").strip() and pair in existing_targets:
            merged["target"] = existing_targets[pair]
        out_rows.append(merged)

    write_master_tsv(out_path, out_rows, schema=schema)
    return {"out_tsv": str(out_path.resolve()), "total": len(out_rows), "updated": updated}


def export_xliff_from_tsv(
    tsv_path: str | Path,
    out_xliff: str | Path,
    target_locale: str = "id",
    source_locale: str = "en",
    original_name: str | None = None,
) -> dict[str, Any]:
    """Export localization rows from a TSV file into an XLIFF 1.2 XML document."""
    rows = read_master_tsv(tsv_path)
    ET.register_namespace("", _XLIFF_NS)
    xliff = ET.Element(f"{{{_XLIFF_NS}}}xliff", {"version": "1.2"})
    file_el = ET.SubElement(
        xliff,
        f"{{{_XLIFF_NS}}}file",
        {
            "original": original_name or Path(tsv_path).name,
            "source-language": source_locale,
            "target-language": target_locale,
            "datatype": "plaintext",
        },
    )
    body = ET.SubElement(file_el, f"{{{_XLIFF_NS}}}body")

    for idx, row in enumerate(rows, start=1):
        tu = ET.SubElement(
            body,
            f"{{{_XLIFF_NS}}}trans-unit",
            {"id": str(idx), "resname": str(row["key"])},
        )
        src_el = ET.SubElement(tu, f"{{{_XLIFF_NS}}}source")
        src_el.text = str(row.get("source") or "")
        tgt_el = ET.SubElement(tu, f"{{{_XLIFF_NS}}}target")
        tgt_el.text = str(row.get("target") or "")
        ctx = str(row.get("context") or "").strip()
        if ctx:
            note_el = ET.SubElement(tu, f"{{{_XLIFF_NS}}}note")
            note_el.text = ctx

    if hasattr(ET, "indent"):
        ET.indent(xliff, space="  ")
    xml_bytes = ET.tostring(xliff, encoding="unicode", xml_declaration=True) + "\n"
    atomic_write_text(out_xliff, xml_bytes, encoding="utf-8")
    return {"out_xliff": str(Path(out_xliff).resolve()), "count": len(rows)}


def import_xliff_to_tsv(
    xliff_path: str | Path,
    base_tsv: str | Path,
    out_tsv: str | Path,
) -> dict[str, Any]:
    """Import translations from an XLIFF 1.2 file back onto a project's TSV."""
    tree = ET.parse(xliff_path)
    root = tree.getroot()

    by_resname: dict[str, str] = {}
    by_source: dict[str, str] = {}
    for el in root.iter():
        if not el.tag.endswith("trans-unit"):
            continue
        resname = el.attrib.get("resname", "")
        src_text = ""
        tgt_text = ""
        for child in el:
            if child.tag.endswith("source"):
                src_text = "".join(child.itertext())
            elif child.tag.endswith("target"):
                tgt_text = "".join(child.itertext())
        if tgt_text:
            if resname:
                by_resname[resname] = tgt_text
            if src_text:
                by_source.setdefault(src_text, tgt_text)

    base_path = Path(base_tsv)
    out_path = Path(out_tsv)
    schema = detect_tsv_schema(base_path)
    rows = read_master_tsv(base_path)

    existing_targets: dict[tuple[str, str], str] = {}
    if out_path.is_file() and out_path.resolve() != base_path.resolve():
        for r in read_master_tsv(out_path):
            if str(r.get("target") or "").strip():
                existing_targets[(r["key"], r.get("context", ""))] = r["target"]

    updated = 0
    out_rows: list[dict[str, Any]] = []
    for row in rows:
        merged = dict(row)
        pair = (row["key"], row.get("context", ""))
        if row["key"] in by_resname:
            merged["target"] = by_resname[row["key"]]
            updated += 1
        elif row.get("source", "") in by_source:
            merged["target"] = by_source[row.get("source", "")]
            updated += 1
        elif not str(merged.get("target") or "").strip() and pair in existing_targets:
            merged["target"] = existing_targets[pair]
        out_rows.append(merged)

    write_master_tsv(out_path, out_rows, schema=schema)
    return {"out_tsv": str(out_path.resolve()), "total": len(out_rows), "updated": updated}
