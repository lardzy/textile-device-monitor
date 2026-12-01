"""Write OCR reading-order blocks and editable tables into a Word document."""

from contextlib import ExitStack
from dataclasses import dataclass
from io import BytesIO
from html import escape
import math
from pathlib import Path
import re
from threading import Lock

from docx.shared import Inches
from lxml import etree, html
from PIL import Image
import pypdfium2 as pdfium


# Word supports up to 63 columns. Bound the expanded grid before allocating it.
MAX_COLUMNS = 63
MAX_ROWS = 500
MAX_GRID_CELLS = 8000
MAX_RENDER_PIXELS = 12_000_000
_PDF_RENDER_LOCK = Lock()  # PDFium does not permit concurrent calls across threads.
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_TABLE_HTML = re.compile(r"<table\b[^>]*>.*?</table\s*>", re.IGNORECASE | re.DOTALL)
_PICTURE_LABELS = {"image", "figure", "chart", "picture", "illustration", "插图", "图片", "图像", "seal"}


def _text(value):
    return _INVALID_XML.sub("", value) if isinstance(value, str) else ""


def _paragraphs(document, value):
    for line in _text(value).splitlines():
        document.add_paragraph(line)


@dataclass
class Cell:
    row: int
    column: int
    rows: int
    columns: int
    text: str


def _cell_text(cell):
    return "\n".join(" ".join(line.split()) for line in "".join(cell.itertext()).strip().splitlines())


def _table_grid(rows):
    if not rows or len(rows) > MAX_ROWS:
        raise ValueError("unsupported table height")
    occupied = set()
    cells = []
    width = 0
    for y, row in enumerate(rows):
        x = 0
        for element in row.xpath("./td|./th"):
            while (y, x) in occupied:
                x += 1
            rowspan = int(element.get("rowspan", "1"))
            colspan = int(element.get("colspan", "1"))
            if not (1 <= rowspan <= len(rows) - y and 1 <= colspan <= MAX_COLUMNS - x):
                raise ValueError("invalid cell span")
            width = max(width, x + colspan)
            if width * len(rows) > MAX_GRID_CELLS:
                raise ValueError("table is too large")
            for r in range(y, y + rowspan):
                for c in range(x, x + colspan):
                    if (r, c) in occupied:
                        raise ValueError("overlapping cells")
                    occupied.add((r, c))
            cells.append(Cell(y, x, rowspan, colspan, _cell_text(element)))
            x += colspan
    if not width:
        raise ValueError("empty table")
    return width, cells


def chart_table(content):
    """Paddle returns chart data as pipe-delimited rows or an HTML table."""
    if re.search(r"<table\b", content, re.IGNORECASE):
        return content
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if not lines or "|" not in lines[0]:
        return None
    rows = [line.split("|") for line in lines]
    # A pipe on just the header row can be an empty axis label. Only remove
    # delimiters used as a border on every row.
    if all(line.startswith("|") for line in lines):
        rows = [row[1:] for row in rows]
    if all(line.endswith("|") for line in lines):
        rows = [row[:-1] for row in rows]
    if len(rows[0]) < 2:
        return None
    if any(len(row) != len(rows[0]) for row in rows):
        return None
    return "<table>" + "".join(
        "<tr>" + "".join("<td>" + escape(cell.strip()) + "</td>" for cell in row) + "</tr>"
        for row in rows if not all(re.fullmatch(r":?-{3,}:?", cell.strip()) for cell in row)
    ) + "</table>"


def table_rows(markup):
    root = html.document_fromstring(markup, parser=html.HTMLParser(no_network=True))
    for hidden in root.xpath("//script|//style"):
        hidden.drop_tree()
    for br in root.xpath("//br"):
        br.tail = "\n" + (br.tail or "")
    tables = root.xpath("//table")
    if len(tables) != 1:
        raise ValueError("expected one table")
    return tables[0].xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr")


def _write_table(document, markup):
    rows = []
    try:
        rows = table_rows(markup)
        width, layout = _table_grid(rows)
    except (ValueError, OverflowError, etree.ParserError):
        if rows:
            for row in rows:
                values = [_cell_text(cell) for cell in row.xpath("./th|./td")]
                if values:
                    document.add_paragraph("\t".join(values))
        else:
            _paragraphs(document, markup)
        return
    table = document.add_table(rows=len(rows), cols=width)
    table.style = "Table Grid"
    # Snapshot original cells before merging; table.cell() would rebuild the grid on every lookup.
    base_cells = table._cells
    for spec in layout:
        first = base_cells[spec.row * width + spec.column]
        if spec.rows > 1 or spec.columns > 1:
            last = base_cells[(spec.row + spec.rows - 1) * width + spec.column + spec.columns - 1]
            first = first.merge(last)
        first.text = spec.text


def _number(value):
    return isinstance(value, (int, float)) and math.isfinite(value)


def _open_source_image(path, page_number):
    if not path or not path.is_file() or page_number < 1:
        return None
    try:
        if path.suffix.lower() == ".pdf":
            with _PDF_RENDER_LOCK, ExitStack() as resources:
                pdf = pdfium.PdfDocument(str(path))
                resources.callback(pdf.close)
                if page_number > len(pdf):
                    return None
                page = pdf[page_number - 1]
                resources.callback(page.close)
                width, height = page.get_size()
                if width <= 0 or height <= 0:
                    return None
                scale = min(2.0, math.sqrt(MAX_RENDER_PIXELS / (width * height)), 8192 / max(width, height))
                bitmap = page.render(scale=scale)
                resources.callback(bitmap.close)
                with bitmap.to_pil() as pil:
                    return pil.convert("RGB"), (width * 2, height * 2)
        if page_number == 1:
            with Image.open(path) as pil:
                original = pil.size
                scale = min(1.0, math.sqrt(MAX_RENDER_PIXELS / (pil.width * pil.height)), 8192 / max(pil.size))
                if scale < 1:
                    target = (max(1, round(pil.width * scale)), max(1, round(pil.height * scale)))
                    pil.draft("RGB", target)
                    pil.thumbnail(target)
                return pil.convert("RGB"), original
    except (OSError, ValueError, RuntimeError, Image.DecompressionBombError):
        return None
    return None


def crop_region(source, bbox, coord_size):
    if not source or not isinstance(bbox, list) or len(bbox) < 4 or not all(_number(v) for v in bbox[:4]):
        return None
    image, original = source
    width, height = coord_size if all(_number(v) and v > 0 for v in coord_size) else original
    x1, y1, x2, y2 = bbox[:4]
    left, right = sorted(round(min(width, max(0, x)) / width * image.width) for x in (x1, x2))
    top, bottom = sorted(round(min(height, max(0, y)) / height * image.height) for y in (y1, y2))
    if right <= left or bottom <= top:
        return None
    return image.crop((left, top, right, bottom))


def _picture(document, source, bbox, coord_size):
    cropped = crop_region(source, bbox, coord_size)
    if cropped is None:
        return False
    with cropped as crop, BytesIO() as stream:
        crop.save(stream, format="PNG")
        stream.seek(0)
        section = document.sections[-1]
        max_width = min(Inches(5.8), section.page_width - section.left_margin - section.right_margin)
        max_height = section.page_height - section.top_margin - section.bottom_margin - Inches(0.3)
        document.add_picture(stream, width=int(min(max_width, max_height * crop.width / crop.height)))
    return True


def _write_page(document, blocks, source_path, page_number, size):
    with ExitStack() as resources:
        source = None
        attempted = False
        for block in blocks:
            if not isinstance(block, dict):
                continue
            content = _text(block.get("content"))
            label = str(block.get("label") or block.get("native_label") or "").lower()
            if label in _PICTURE_LABELS:
                if not attempted:
                    source = _open_source_image(source_path, page_number)
                    if source:
                        resources.callback(source[0].close)
                    attempted = True
                rendered = _picture(document, source, block.get("bbox_2d"), size)
                chart = chart_table(content) if label == "chart" else None
                if chart:
                    _write_table(document, chart)
                elif content:
                    _paragraphs(document, content)
                elif not rendered:
                    document.add_paragraph("（原图不可用）")
            elif label == "table" and re.search(r"<table\b", content, re.IGNORECASE):
                _write_table(document, content)
            elif content and (label in {"doc_title", "paragraph_title", "title", "heading"} or block.get("heading_level")):
                document.add_heading(content, level=heading_level(block))
            else:
                _paragraphs(document, content)


def heading_level(block):
    level = block.get("heading_level") or (1 if block.get("label") == "doc_title" else 2)
    return max(1, min(9, level)) if isinstance(level, int) else 2


def page_source(page, original, corrected_paths, number):
    if page["data"].get("coordinate_space", page.get("coordinate_space")) == "corrected":
        path = (corrected_paths or {}).get(str(number))
        return (Path(path) if path else None), 1
    return (Path(original) if original else None), number


def _legacy_pictures(node):
    if isinstance(node, dict):
        label = str(node.get("label") or node.get("native_label") or "").lower()
        if node.get("bbox_2d") and any(token in label for token in _PICTURE_LABELS):
            yield {**node, "label": "image"}
        for child in node.values():
            yield from _legacy_pictures(child)
    elif isinstance(node, list):
        for child in node:
            yield from _legacy_pictures(child)


def _page_blocks(page):
    result = page.get("data") if isinstance(page, dict) else None
    return result.get("blocks") if isinstance(result, dict) else None


def _page_number(page, fallback):
    value = page.get("page_number")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    return number if number > 0 else fallback


def write_ocr_document(document, markdown, data, source_path: Path | None, page_range=None, corrected_paths=None):
    pages = data.get("pages") if isinstance(data, dict) else None
    layouts = [_page_blocks(page) for page in pages] if isinstance(pages, list) else []
    if any(layouts) and all(isinstance(blocks, list) for blocks in layouts):
        for index, (page, blocks) in enumerate(zip(pages, layouts)):
            if index:
                document.add_page_break()
            result = page["data"]
            path, number = page_source(page, source_path, corrected_paths, _page_number(page, index + 1))
            _write_page(
                document, blocks, path, number,
                (result.get("width"), result.get("height")),
            )
        return

    # Older jobs have free-form GLM layout JSON. Their Markdown is the text authority.
    pos = 0
    for match in _TABLE_HTML.finditer(markdown):
        _paragraphs(document, markdown[pos:match.start()])
        _write_table(document, _text(match.group()))
        pos = match.end()
    _paragraphs(document, markdown[pos:])
    if not isinstance(pages, list):
        # The old adapter unwrapped single-page results, including page_range="3".
        first_page = re.match(r"\s*([1-9]\d*)", page_range or "")
        pages = [{"page_number": int(first_page[1]) if first_page else 1, "data": data}]
    for index, page in enumerate(pages):
        if isinstance(page, dict):
            _write_page(
                document, _legacy_pictures(page.get("data")), source_path,
                _page_number(page, index + 1), (None, None),
            )
