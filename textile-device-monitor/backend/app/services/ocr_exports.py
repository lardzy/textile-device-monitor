"""Export a single saved OCR revision using its original-page coordinates."""

import base64
from copy import deepcopy
from html import escape
from io import BytesIO
import json
from pathlib import Path
import re
from uuid import uuid4

from docx import Document
from lxml import etree
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from PIL import Image

from app.services.ocr_document import (
    _PICTURE_LABELS, _TABLE_HTML, _cell_text, _open_source_image, _page_number,
    _table_grid, _text, chart_table, crop_region, heading_level, page_source,
    table_rows, write_ocr_document,
)


def _block_key(page, block):
    return page, str(block.get("block_id", block.get("id", "")))


def _row_key(row):
    return tuple((_cell_text(cell), cell.get("rowspan", "1"), cell.get("colspan", "1"))
                 for cell in row.xpath("./td|./th"))


def _merge_tables(sources, block_map):
    merged = etree.Element("table")
    header = []
    for index, source in enumerate(sources):
        key = (source["page_number"], str(source["block_id"]))
        rows = table_rows(block_map[key]["content"])
        _table_grid(rows)
        skip = 0
        if index == 0:
            for row in rows:
                if not row.xpath("./th"):
                    break
                header.append(_row_key(row))
            if not header:
                header = [_row_key(rows[0])]
        elif "skip_header_rows" in source:
            skip = int(source["skip_header_rows"])
        else:
            for prior, row in zip(header, rows):
                if prior != _row_key(row):
                    break
                skip += 1
        if not 0 <= skip < len(rows):
            raise ValueError("invalid continuation header")
        for row in rows[skip:]:
            merged.append(deepcopy(row))
    _table_grid(list(merged))
    return etree.tostring(merged, encoding="unicode", method="html")


def _export_view(data):
    """Build human-facing merged tables and headings without modifying evidence JSON."""
    structure = data.get("document_structure", {}) if isinstance(data, dict) else {}
    groups = structure.get("accepted_groups", [])
    headings = structure.get("accepted_headings", [])
    if not groups and not headings:
        return data
    pages = []
    by_id = {}
    for page in data.get("pages", []):
        number = _page_number(page, len(pages) + 1)
        blocks = [dict(b) for b in page.get("data", {}).get("blocks", [])]
        pages.append({**page, "data": {**page.get("data", {}), "blocks": blocks}})
        by_id.update((_block_key(number, block), block) for block in blocks)
    for item in headings:
        found = by_id.get((item.get("page_number"), str(item.get("block_id"))))
        if found is not None:
            found["heading_level"] = item.get("level")
    consumed = set()
    for group in groups:
        sources = group.get("sources", [])
        keys = [(item.get("page_number"), str(item.get("block_id"))) for item in sources]
        if len(keys) < 2 or not all(key in by_id for key in keys):
            continue
        first = by_id[keys[0]]
        try:
            first["content"] = _merge_tables(sources, by_id)
        except (ValueError, OverflowError, KeyError, etree.ParserError):
            # A correction can invalidate the original table structure. Retain all source rows.
            continue
        first["source_pages"] = [key[0] for key in keys]
        consumed.update(keys[1:])
    for index, page in enumerate(pages, 1):
        page["data"]["blocks"] = [b for b in page["data"]["blocks"]
                                  if _block_key(_page_number(page, index), b) not in consumed]
    return {**data, "pages": pages}


def _thumbnail(source, block, size, budget):
    crop = crop_region(source, block.get("bbox_2d"), size)
    if crop is None:
        return "（原图不可用）", 0
    with crop:
        for side in (800, 480, 240):
            crop.thumbnail((side, side), Image.Resampling.LANCZOS)
            with BytesIO() as out:
                crop.save(out, format="JPEG", quality=75)
                size_bytes = out.tell()
                if size_bytes <= min(budget, 128 * 1024):
                    encoded = base64.b64encode(out.getvalue()).decode("ascii")
                    return f"![原页裁片](data:image/jpeg;base64,{encoded})", size_bytes
    return "（插图请查看原件）", 0


def effective_markdown(result, source_path=None, corrected_paths=None):
    data = _export_view(result.get("json_data", {}))
    pages = data.get("pages", []) if isinstance(data, dict) else []
    if not pages or any(not isinstance(p.get("data", {}).get("blocks"), list) for p in pages):
        return result.get("markdown_text", "")
    parts = []
    budget = 4 * 1024 * 1024
    for index, page in enumerate(pages, 1):
        layout = page["data"]
        size = (layout.get("width"), layout.get("height"))
        number = _page_number(page, index)
        blocks = layout["blocks"]
        image = None
        if any(b.get("label") in _PICTURE_LABELS for b in blocks):
            path, source_number = page_source(page, source_path, corrected_paths, number)
            image = _open_source_image(path, source_number)
        try:
            parts.append(f"<!-- 原文第 {number} 页 -->")
            for block in blocks:
                label = block.get("label", "text")
                content = _text(block.get("content")).strip()
                if label in _PICTURE_LABELS:
                    preview, used = _thumbnail(image, block, size, budget)
                    budget -= used
                    parts.append(preview)
                if content:
                    if label in {"doc_title", "paragraph_title", "heading", "title"} or block.get("heading_level"):
                        content = "#" * min(6, heading_level(block)) + " " + content
                    elif label in {"formula", "display_formula", "equation"} and not content.startswith(("$", r"\[")):
                        content = "$$\n" + content + "\n$$"
                    elif label == "chart":
                        content = chart_table(content) or content
                    parts.append(content)
        finally:
            if image is not None:
                image[0].close()
    return "\n\n".join(parts)


def _sheet_name(book, name):
    base = re.sub(r"[\\/*?:\[\]\x00-\x1f]", "-", name).strip("' ").strip() or "结果"
    title = base[:31]
    taken = {key.casefold() for key in book.sheetnames}
    i = 2
    while title.casefold() in taken:
        suffix = f" ({i})"
        title = base[:31 - len(suffix)] + suffix
        i += 1
    return title


def _excel_cell(cell, value, header=False):
    value = _text(value)
    if len(value) > 32767:
        raise ValueError("excel_cell_too_long")
    cell.value = value
    cell.data_type = "s"  # OCR contains identifiers, leading zeroes and literal equals signs.
    cell.alignment = Alignment(vertical="center", wrap_text=True)
    cell.font = Font(name="Microsoft YaHei", size=10, bold=header, color="FFFFFF" if header else "253545")
    if header:
        cell.fill = PatternFill("solid", fgColor="285267")


def _excel_table(book, name, content):
    rows = table_rows(content)
    width, cells = _table_grid(rows)
    sheet = book.create_sheet(_sheet_name(book, name))
    widths = [12] * width
    for cell in cells:
        row, col = cell.row + 1, cell.column + 1
        if cell.rows > 1 or cell.columns > 1:
            sheet.merge_cells(start_row=row, start_column=col, end_row=row + cell.rows - 1,
                              end_column=col + cell.columns - 1)
        _excel_cell(sheet.cell(row, col), cell.text, row == 1 or bool(rows[cell.row].xpath("./th")))
        estimated = sum(2 if ord(c) > 127 else 1 for c in cell.text)
        widths[col-1] = max(widths[col-1], min(64, estimated // cell.columns + 3))
    for col, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = True


def _excel_file(book, meta, result):
    data = _export_view(result.get("json_data", {}))
    name = Path(meta.get("original_filename") or "文档").stem
    notes = []
    tables = 0
    for index, page in enumerate(data.get("pages", []) if isinstance(data, dict) else [], 1):
        number = _page_number(page, index)
        for block in page.get("data", {}).get("blocks", []):
            content = _text(block.get("content")).strip()
            if not content:
                continue
            label = block.get("label", "text")
            markup = content if label == "table" else chart_table(content) if label == "chart" else None
            if markup:
                try:
                    _excel_table(book, f"{name}-p{number}-表{tables+1}", markup)
                    tables += 1
                    continue
                except (ValueError, OverflowError, etree.ParserError) as exc:
                    if str(exc) == "excel_cell_too_long":
                        raise
            notes.append((str(number), label, content))
    if not notes and not tables:
        markdown = result.get("markdown_text", "")
        for table in _TABLE_HTML.finditer(markdown):
            try:
                _excel_table(book, f"{name}-表{tables+1}", table[0])
                tables += 1
            except (ValueError, OverflowError, etree.ParserError) as exc:
                if str(exc) == "excel_cell_too_long":
                    raise
        # Older JSON may have no page map. Preserve the available text separately.
        notes.extend(("", "原文", line) for line in markdown.splitlines() if line.strip())
    if notes or not tables:
        sheet = book.create_sheet(_sheet_name(book, f"{name}-文字"))
        for col, (heading, width) in enumerate((("原页", 8), ("类型", 20), ("内容", 75)), 1):
            _excel_cell(sheet.cell(1, col), heading, True)
            sheet.column_dimensions[get_column_letter(col)].width = width
        row = 2
        for number, label, content in notes:
            for start in range(0, len(content), 32767):
                for col, value in enumerate((number, label, content[start:start + 32767]), 1):
                    _excel_cell(sheet.cell(row, col), value)
                row += 1
        sheet.freeze_panes = "C2"


def write_export(kind, entries, output_dir):
    """Entries arrive in upload order. The caller holds each requested revision snapshot."""
    if kind not in {"md", "json", "xlsx", "docx"} or not entries:
        raise ValueError("invalid_export")
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid4().hex}.{kind}"
    name = Path(entries[0][0].get("original_filename") or "OCR").stem if len(entries) == 1 else "OCR-批量"
    filename = f"{name}.{kind}"
    try:
        if kind == "xlsx":
            book = Workbook()
            book.remove(book.active)
            try:
                for meta, result, _ in entries:
                    _excel_file(book, meta, result)
                for sheet in book.worksheets:
                    sheet.sheet_properties.pageSetUpPr.fitToPage = True
                    sheet.page_setup.fitToWidth = 1
                    sheet.page_setup.fitToHeight = 0
                book.save(path)
            finally:
                book.close()
        elif kind == "docx":
            document = Document()
            for index, (meta, result, source) in enumerate(entries):
                if index:
                    document.add_page_break()
                write_ocr_document(document, result.get("markdown_text", ""), _export_view(result.get("json_data", {})),
                                   source, meta.get("page_range"), meta.get("corrected_paths"))
            document.save(path)
        elif kind == "md":
            sections = []
            for meta, result, source in entries:
                body = result.get("markdown_text", "")
                if not body:
                    body = effective_markdown(result, source, meta.get("corrected_paths"))
                if len(entries) > 1:
                    sections.append(f"## {escape(meta.get('original_filename', '文档'))}")
                sections.append(body)
            path.write_text("\n\n".join(sections), encoding="utf-8")
        else:
            if len(entries) == 1:
                payload = entries[0][1]["json_data"]
            else:
                payload = {"files": [{"original_filename": m.get("original_filename"), "job_id": m.get("job_id"),
                                      "revision": r.get("revision", m.get("revision", 0)), "json_data": r["json_data"]}
                                     for m, r, _ in entries]}
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path, filename
