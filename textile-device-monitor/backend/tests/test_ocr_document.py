from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.oxml.ns import qn
from PIL import Image
import pytest

from app.config import settings
from app.services.ocr_document import write_ocr_document
from app.services.ocr_jobs import OcrJobManager
from app.services import ocr_review
from app.database import SessionLocal
from app.models import OcrJob


TABLE = """<table><tr><th rowspan="2">项目</th><th colspan="2">指标</th></tr>
<tr><td>甲</td><td>乙<br/>分项</td></tr></table>"""


def test_export_selected_third_page_in_reading_order(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "OCR_ENABLED", False)
    monkeypatch.setattr(settings, "OCR_OUTPUT_DIR", str(tmp_path / "jobs"))
    pdf_path = tmp_path / "scan.pdf"
    pages = [Image.new("RGB", (100, 60), color) for color in ["red", "green", "white"]]
    try:
        pages[2].paste("blue", (50, 0, 100, 60))
        pages[0].save(pdf_path, save_all=True, append_images=pages[1:], resolution=72)
    finally:
        for page in pages:
            page.close()
    manager = OcrJobManager()
    job = manager.create_job(str(pdf_path), "scan.pdf", page_range="3")
    job_id = job["job_id"]
    pdf_path.unlink()  # The queued upload is transient. Export must read the preserved copy.
    blocks = [
        {"label": "text", "content": "表前"},
        {"label": "table", "content": TABLE},
        {"label": "figure_title", "content": "图前说明"},
        {"label": "image", "bbox_2d": [25, 0, 50, 30], "content": ""},
        {"label": "text", "content": "图后"},
    ]
    data = {"pages": [{"page_number": 3, "data": {"width": 50, "height": 30, "blocks": blocks}}]}
    with SessionLocal.begin() as db:
        record = db.get(OcrJob, job_id)
        record.status = "succeeded"
        record.page_numbers = [3]
        record.completed_numbers = [3]
        ocr_review.store_page(record, data["pages"][0], "第三页识别摘要", None)
        ocr_review.atomic_json(ocr_review.run_directory(record) / "result.json", data)
        (ocr_review.run_directory(record) / "result.md").write_text("第三页识别摘要", encoding="utf-8")

    path, _ = manager.export_jobs_docx([job_id])
    output = Document(path)
    assert [el.tag.split("}")[-1] for el in output.element.body] == ["p", "tbl", "p", "p", "p", "sectPr"]
    assert [p.text for p in output.paragraphs] == ["表前", "图前说明", "", "图后"]
    assert output.paragraphs[2]._p.xpath(".//w:drawing")
    table = output.tables[0]
    assert table.cell(0, 0)._tc is table.cell(1, 0)._tc
    assert table.cell(0, 1)._tc is table.cell(0, 2)._tc
    assert table.cell(1, 2).text == "乙\n分项"
    assert table.cell(0, 1)._tc.tcPr.find(qn("w:gridSpan")).get(qn("w:val")) == "2"
    with ZipFile(path) as archive:
        filename, = [name for name in archive.namelist() if name.startswith("word/media/")]
        with Image.open(BytesIO(archive.read(filename))) as crop:
            assert crop.size == (100, 120)
            r, g, b = crop.getpixel((50, 60))
            assert b > 220 and max(r, g) < 25


@pytest.mark.parametrize("attr", ['rowspan="300000"', 'colspan="-1"', 'colspan="x"'])
def test_invalid_table_keeps_recognized_text_and_later_blocks(attr):
    document = Document()
    markup = f'<table><tr><td {attr}>检测</td><td>结果</td></tr></table>'
    blocks = [{"label": "table", "content": markup}, {"label": "text", "content": "表后"}]
    write_ocr_document(document, "", {"pages": [{"data": {"blocks": blocks}}]}, None)
    assert not document.tables
    assert [p.text for p in document.paragraphs] == ["检测\t结果", "表后"]


def test_legacy_markdown_and_unstructured_layout_remain_exportable(tmp_path):
    path = tmp_path / "source.png"
    Image.new("RGB", (50, 30), "red").save(path)
    document = Document()
    write_ocr_document(document, "旧格式第一行\n第二行", {"layout": [
        {"native_label": "figure", "bbox_2d": [0, 0, 40, 20]},
    ]}, path)
    assert [p.text for p in document.paragraphs] == ["旧格式第一行", "第二行", ""]
    assert len(document.inline_shapes) == 1
