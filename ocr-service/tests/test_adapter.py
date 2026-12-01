"""Exercise the public adapter contract with deterministic layout detections."""
import io
import base64
from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import engine, main


class Layout:
    def __init__(self, fail=False):
        self.fail = fail
        self.shapes = []

    def predict(self, bgr, **kwargs):
        if self.fail:
            raise RuntimeError("CUDA out of memory")
        h, w = bgr.shape[:2]
        self.shapes.append((w, h))
        table = '<table><tr><td colspan="2">纸浆</td></tr></table>'
        return [SimpleNamespace(markdown={"markdown_texts": table}, json={"res": {
            "parsing_res_list": [
                {"block_label": "table", "block_content": table, "block_bbox": [0, 0, w, h]},
                {"block_label": "image", "block_content": "", "block_bbox": [w / 2, h / 2, w, h]},
            ],
        }})]


@pytest.fixture
def client(monkeypatch):
    # Exercise the actual ASGI route, including its serial worker and error mapping.
    async def initialize(app):
        app.state.layout_status = {"status": "ready"}
        app.state.pipeline = Layout()
        app.state.layout_ready_at = 0

    monkeypatch.setattr(main, "initialize", initialize)
    monkeypatch.setattr(main.requests, "get", lambda *a, **kw: SimpleNamespace(
        status_code=200, ok=True, json=lambda: {"status": "ok"}))
    monkeypatch.setenv("OCR_MAX_PAGE_SIDE", "80")
    with TestClient(main.app) as test_client:
        yield test_client


def content(fmt, pages=1):
    output = io.BytesIO()
    with Image.new("RGB", (200, 100), "white") as img:
        if fmt == "PDF":
            img.save(output, format=fmt, save_all=True, append_images=[img] * (pages - 1),
                     resolution=72)
        else:
            img.save(output, format=fmt)
    return output.getvalue()


def test_pdf_original_page_and_coordinates(client):
    resp = client.post("/v1/ocr/parse", files={"file": ("来源.pdf", content("PDF", 3))},
                       data={"page_range": "3,1,3"})
    assert resp.status_code == 200
    payload = resp.json()
    pages = payload["json_data"]["pages"]
    assert [p["page_number"] for p in pages] == [1, 3]
    assert main.app.state.pipeline.shapes == [(80, 40), (80, 40)]
    for p in pages:
        assert p["processing_seconds"] >= 0
        assert (p["data"]["width"], p["data"]["height"]) == (400, 200)
        assert p["data"]["blocks"][1]["bbox_2d"] == [200, 100, 400, 200]
        assert 'colspan="2"' in p["data"]["blocks"][0]["content"]
    assert payload["markdown_text"].count("纸浆") == 2


@pytest.mark.parametrize(("ext", "fmt"), [("png", "PNG"), ("jpg", "JPEG"), ("webp", "WEBP")])
def test_image_source_space(client, ext, fmt):
    payload = client.post("/v1/ocr/parse", files={"file": (f"sample.{ext}", content(fmt))}).json()
    page, = payload["json_data"]["pages"]
    assert page["page_number"] == 1
    assert page["data"]["blocks"][1]["bbox_2d"] == [100, 50, 200, 100]


def test_readiness_and_errors(client, monkeypatch):
    assert client.get("/health").json()["status"] == "ready"
    main.app.state.layout_status = {"status": "loading"}
    assert client.get("/health").status_code == 503
    resp = client.post("/v1/ocr/parse", files={"file": ("sample.png", b"")})
    assert (resp.status_code, resp.json()["error_code"]) == (503, "ocr_model_loading")
    main.app.state.layout_status = {"status": "ready"}
    main.app.state.pipeline.fail = True
    resp = client.post("/v1/ocr/parse", files={"file": ("sample.png", content("PNG"))})
    assert (resp.status_code, resp.json()["error_code"]) == (503, "oom")
    resp = client.post("/v1/ocr/parse", files={"file": ("bad.pdf", b"not pdf")})
    assert (resp.status_code, resp.json()["error_code"]) == (400, "invalid_pdf")
    resp = client.post("/v1/ocr/parse", files={"file": ("bad.png", b"not image")})
    assert (resp.status_code, resp.json()["error_code"]) == (400, "invalid_image")
    monkeypatch.setattr(main.requests, "get", lambda *a, **kw: SimpleNamespace(
        ok=False, status_code=503, json=lambda: {"error": {"message": "Loading model"}}))
    assert client.get("/health").json()["status"] == "loading"
    monkeypatch.setattr(main.requests, "get", lambda *a, **kw: SimpleNamespace(
        ok=False, status_code=500, json=lambda: {"error": "invalid model"}))
    assert client.get("/health").json()["status"] == "error"


def test_single_selected_page_and_limits(client, monkeypatch):
    monkeypatch.setenv("OCR_ADAPTER_MAX_PDF_PAGES", "1")
    raw = content("PDF", 3)
    def submit(value):
        return client.post("/v1/ocr/parse", files={"file": ("doc.pdf", raw)}, data={"page_range": value})
    assert submit("2").json()["json_data"]["pages"][0]["page_number"] == 2
    assert submit("4-8").json()["error_code"] == "page_range_out_of_bounds"
    assert submit("1-9999999999999").json()["error_code"] == "pdf_page_limit_exceeded"
    assert submit("2-1").json()["error_code"] == "invalid_page_range"


def test_readable_celsius_in_markdown_and_blocks(client, monkeypatch):
    measured = r"试验温度： $ 23.5\ ^{\circ}C $；环境温度： $ 20.0\,^{\circ}\mathrm{C} $"
    expected = "试验温度： 23.5℃；环境温度： 20.0℃"
    result = SimpleNamespace(markdown={"markdown_texts": measured}, json={"res": {
        "parsing_res_list": [{"block_label": "text", "block_bbox": [0, 0, 20, 20],
                              "block_content": measured}],
    }})
    monkeypatch.setattr(main.app.state.pipeline, "predict", lambda *a, **kw: [result])
    payload = client.post("/v1/ocr/parse", files={"file": ("temp.png", content("PNG"))}).json()
    assert payload["markdown_text"] == expected
    assert payload["json_data"]["pages"][0]["data"]["blocks"][0]["content"] == expected
    assert engine.readable_celsius(r"\(-2.3{}^\circ C\)") == "-2.3℃"
    assert engine.readable_celsius(r"$$−1\,°\text{C}$$") == "-1℃"
    other_math = r"$ x=23.5^{\circ}C $, $20^{\circ}F$, $ a^2+b^2 $, 90°C; $x$ 23℃ $y$"
    assert engine.readable_celsius(other_math) == other_math


def test_paddle_markdown_image_is_portable_and_caption_is_plain():
    path = "imgs/img_in_image_box_106_457_869_857.jpg"
    result = {"markdown_texts": (
        f'<div style="text-align: center;"><img src="{path}" alt="Image" width="76%" /></div>\n\n'
        '<div style="text-align: center;">图1 建筑外观</div>'
    )}
    with Image.new("RGB", (1500, 750), "green") as crop:
        result["markdown_images"] = {path: crop}
        markdown, remaining = engine.portable_markdown(result, 256 * 1024)
    assert markdown.startswith("![插图](data:image/jpeg;base64,")
    assert markdown.endswith(")\n\n图1 建筑外观")
    assert "imgs/" not in markdown
    encoded = markdown.partition("base64,")[2].partition(")")[0]
    jpeg = base64.b64decode(encoded, validate=True)
    assert remaining == 256 * 1024 - len(jpeg)
    with Image.open(io.BytesIO(jpeg)) as thumbnail:
        assert (thumbnail.format, thumbnail.size) == ("JPEG", (800, 400))
    del result["markdown_images"]
    missing, _ = engine.portable_markdown(result, 0)
    assert missing == "（本页插图，预览不可用）\n\n图1 建筑外观"


def test_partial_pages_survive_stream_failure_and_preserve_polygons(client, monkeypatch):
    seen = []

    def predict(image, **kwargs):
        seen.append(image.shape)
        if len(seen) == 2:
            raise RuntimeError('sample inference failure')
        native = {"block_id": 4, "block_order": None, "group_id": 9,
                  "block_bbox": [2, 2, 16, 8], "block_polygon_points": [[2, 3], [16, 2], [15, 8], [3, 7]],
                  "block_label": "chart", "block_content": "A=2"}
        return [SimpleNamespace(markdown={"markdown_texts": "测试"}, json={"res": {"parsing_res_list": [native]}})]

    monkeypatch.setattr(main.app.state.pipeline, "predict", predict)
    reply = client.post("/v1/ocr/parse-stream", files={"file": ("x.pdf", content("PDF", 3))},
                        data={"page_range": "1,3"})
    import json
    start, first, error = [json.loads(line) for line in reply.text.splitlines()]
    assert start == {"event": "start", "page_numbers": [1, 3]}
    assert error["event"] == "error" and error["error_code"] == "ocr_inference_failed"
    region, = first['page']['data']['blocks']
    assert region == {"id":"p1-b4", "block_id":4,"block_order":None,"group_id":9,"bbox_2d":[10,10,80,40],
                      "polygon":[[10,15],[80,10],[75,40],[15,35]],"label":"chart","content":"A=2"}


def test_exif_and_corrected_assets_have_separate_coordinates(client, monkeypatch):
    import json
    from app import review
    import numpy as np
    incoming = io.BytesIO()
    with Image.new('RGB', (200, 100), 'white') as img:
        exif = Image.Exif(); exif[274] = 6
        img.save(incoming, format='JPEG', exif=exif)
    file = {"file": ("photo.jpg", incoming.getvalue())}
    original = client.post('/v1/ocr/parse', files=file).json()['json_data']['pages'][0]['data']
    assert (original['width'], original['height'], original['coordinate_space']) == (200, 100, 'original')
    monkeypatch.setattr(review, 'capabilities', lambda: dict.fromkeys(review.OPTION_NAMES | review.REGION_MODES, True))
    def predict(image):
        assert image.shape[:2] == (40, 80)
        return [{'angle':90,'output_img':np.ones((80,40,3),dtype=np.uint8)*128}]
    monkeypatch.setattr(review, 'preprocessor', lambda *args: SimpleNamespace(predict=predict))
    stream = client.post('/v1/ocr/parse-stream', files=file, data={'options': '{"orientation":true,"unwarp":true}'})
    event = json.loads(stream.text.splitlines()[1]); data = event['page']['data']
    assert (data['source_width'],data['source_height'],data['width'],data['height']) == (200,100,40,80)
    assert (data['coordinate_space'],data['unwarped'],data['rotation_degrees']) == ('corrected', True, 90)
    with Image.open(io.BytesIO(base64.b64decode(event['corrected_image']))) as corrected:
        assert corrected.format == 'PNG' and corrected.size == (40,80)
    assert data['blocks'][0]['bbox_2d'] == [0,0,40,80]


def test_options_and_region_errors(client):
    file = {'file':('x.png', content('PNG'))}
    for invalid in ['{', '{"orientation":"false"}', '{"unknown":true}', 'null']:
        assert client.post('/v1/ocr/parse-stream',files=file,data={'options':invalid}).status_code == 400
    assert client.post('/v1/ocr/region',files=file,data={'mode':'unknown'}).status_code == 400
    assert client.post('/v1/ocr/region',files={'file':('source.pdf', content('PDF'))},data={'mode':'ocr'}).status_code == 400


def test_restructure_groups_only_consecutive_selected_pages_and_keeps_source_content(monkeypatch, tmp_path):
    monkeypatch.setenv("PADDLE_PDX_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
    from app.review import structure_candidates
    from paddlex.inference.pipelines.paddleocr_vl.pipeline import _PaddleOCRVLPipeline
    runner = SimpleNamespace(restructure_pages=lambda pages, **kw: _PaddleOCRVLPipeline.restructure_pages(None, pages, **kw))
    def table(page):
        return {"id":f"p{page}-b0","label":"table", "group_id":0,"bbox_2d":[0,0,100,100],
                "content":f'<table><tr><th>编号</th></tr><tr><td>{page:04d}</td></tr></table>'}
    pages = [(n,[table(n)]) for n in (1,2,4)]
    result = structure_candidates(runner,pages,{"merge_tables":True})
    group, = result['groups']
    assert [s['page_number'] for s in group['sources']] == [1,2]
    assert group['sources'][1]['skip_header_rows'] == 1 and '0002' in group['content']
    assert all(blocks[0]['content'] == table(n)['content'] for n,blocks in pages)


def test_spotting_uses_separate_model_and_returns_crop_local_quads(client, monkeypatch):
    from app import review
    monkeypatch.setattr(review, 'capabilities', lambda: dict.fromkeys(review.REGION_MODES, True))
    def predict(bgr, **options):
        assert bgr.shape[:2] == (40, 80) and options['prompt_label'] == 'spotting'
        assert options['use_layout_detection'] is False
        page = {'parsing_res_list': [{'block_content': '样品'}], 'spotting_res': {
            'rec_texts': ['样品'], 'rec_polys': [[[1, 2], [30, 2], [32, 6], [1, 7]]]}}
        return [SimpleNamespace(json={'res':page})]
    monkeypatch.setattr(review, 'spotting_pipeline', lambda: SimpleNamespace(predict=predict))
    result = client.post('/v1/ocr/region', files={'file':('crop.png',content('PNG'))}, data={'mode':'spotting'})
    assert result.status_code == 200
    assert result.json()['spotting'] == {'rec_texts':['样品'], 'rec_polys':[[[2,5],[75,5],[80,15],[2,18]]]}


def test_router_health_distinguishes_initial_load_crash_and_optional_spotting(client, monkeypatch):
    monkeypatch.setenv('OCR_ROUTER_MODE', 'true')
    models = {'paddleocr-vl-1.6':{'value':'loading'},'paddleocr-vl-1.6-spotting':{'value':'unloaded'}}
    def get(url, **kwargs):
        body = ({'status':'ok'} if url.endswith('/health') else {
            'data':[{'id': key,'status': val} for key,val in models.items()]})
        return SimpleNamespace(ok=True,status_code=200,json=lambda: body,raise_for_status=lambda: None)
    monkeypatch.setattr(main.requests,'get',get)
    assert client.get('/health').json()['status'] == 'loading'
    models['paddleocr-vl-1.6'].update(value='loaded')
    assert client.get('/health').status_code == 200
    models['paddleocr-vl-1.6-spotting'].update(failed=True)
    assert client.get('/health').json()['capabilities']['spotting'] is False
    models['paddleocr-vl-1.6'].update(value='unloaded',failed=True)
    assert client.get('/health').json()['status'] == 'error'
