from io import BytesIO
import json
from zipfile import ZipFile

from docx import Document
from openpyxl import load_workbook
from PIL import Image

from app.services.ocr_exports import effective_markdown, write_export


def page(n, blocks):
    return {"page_number": n, "data": {"width": 80, "height": 40, "blocks": blocks}}


def test_four_formats_share_edited_content_and_sources(tmp_path):
    header = "<tr><th colspan='2'>检测结果</th></tr><tr><th>编号</th><th>长度</th></tr>"
    def table(bid, value, length):
        return {"block_id": bid, "label": "table", "content":
                f"<table>{header}<tr><td>{value}</td><td>{length}</td></tr></table>"}
    data = {"pages": [
        page(2, [{"block_id": "t", "label": "text", "content": "已校对"}, table("a", "00042", "2.47 mm")]),
        page(3, [table("b", "=123", "3.08 mm")])
    ], "document_structure": {
        "accepted_groups": [{"sources": [{"page_number": 2, "block_id": "a"}, {"page_number": 3, "block_id": "b"}]}],
        "accepted_headings": [{"page_number": 2, "block_id": "t", "level": 2}]}}
    result = {"json_data": data, "markdown_text": "未改", "revision": 1}
    result["markdown_text"] = effective_markdown(result)
    entry = [({"original_filename": "测试.pdf"}, result, None)]
    def export(kind):
        return write_export(kind, entry, tmp_path)[0]
    md = export("md").read_text()
    assert "## 已校对" in md and "未改" not in md and md.count("检测结果") == 1
    assert "2.47 mm" in md and "3.08 mm" in md
    assert json.loads(export("json").read_text()) == data
    doc = Document(export("docx"))
    assert doc.paragraphs[0].style.name == "Heading 2"
    assert len(doc.tables) == 1 and len(doc.tables[0].rows) == 4
    assert doc.tables[0].cell(2, 1).text == "2.47 mm"
    book = load_workbook(export("xlsx"))
    assert len(book.sheetnames) == 2
    assert all(s.sheet_properties.pageSetUpPr.fitToPage and s.page_setup.fitToWidth == 1
               for s in book.worksheets)
    sheet = book.worksheets[0]
    assert str(sheet.merged_cells) == "A1:B1"
    assert sheet['A3'].value == '00042' and sheet['A4'].data_type == 's' and sheet['A4'].value == '=123'
    assert sheet['B3'].value == '2.47 mm' and sheet['B4'].value == '3.08 mm'
    assert book.worksheets[1]['C2'].value == '已校对'
    book.close()


def test_corrected_frame_and_chart_data_export_together(tmp_path):
    raw, rectified = tmp_path/'source.png', tmp_path/'corrected.png'
    Image.new('RGB', (80,40), 'red').save(raw)
    Image.new('RGB', (80,40), 'blue').save(rectified)
    p = page(1, [{"block_id":"c", "label":"chart", "content":"|含量\n甲|8.2", "bbox_2d":[0,0,20,30]}])
    p['data']['coordinate_space'] = 'corrected'
    entry = [({"corrected_paths": {"1":str(rectified)}}, {"json_data":{"pages":[p]}, "revision": 2}, raw)]
    word = write_export("docx", entry, tmp_path)[0]
    with ZipFile(word) as z:
        pic, = [n for n in z.namelist() if n.startswith("word/media/")]
        with Image.open(BytesIO(z.read(pic))) as im:
            assert im.size == (20,30) and im.getpixel((0,0)) == (0,0,255)
    assert Document(word).tables[0].cell(1,1).text == "8.2"
    book = load_workbook(write_export("xlsx", entry, tmp_path)[0])
    assert book.worksheets[0]["B1"].value == "含量"
    assert book.worksheets[0]["B2"].value == "8.2"
    book.close()
    markdown = write_export("md", entry, tmp_path)[0].read_text()
    assert "data:image/jpeg;base64," in markdown and "8.2" in markdown
