"""Page-by-page document OCR with CPU layout and a local llama.cpp vision server."""

from __future__ import annotations

from contextlib import closing
import base64
import io
import math
import os
from pathlib import Path
import re
import time

import numpy as np
from PIL import Image
import pypdfium2 as pdfium


# Match only a complete numeric Celsius measurement inside a math span.
# Keeping the delimiters in the pattern leaves larger equations untouched.
_TEX_SPACE = r"(?:[ \t]|\\[ ,;:!])*"
_CELSIUS = re.compile(
    _TEX_SPACE + r"(?P<number>[+\-−]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+))"
    + _TEX_SPACE + r"(?:℃|(?:°|(?:\{\})?\^\s*(?:\{\s*\\circ\s*\}|\\circ))"
    + _TEX_SPACE + r"(?:C|\\(?:mathrm|text|textrm)\{\s*C\s*\}))" + _TEX_SPACE
)
_MATH_SPANS = (
    re.compile(r"(?<![\\$])(?P<delimiter>\${1,2})(?!\$)(?P<body>(?:\\.|[^\\$])*)(?P=delimiter)(?!\$)"),
    re.compile(r"\\\((?P<body>.*?)\\\)", re.DOTALL),
    re.compile(r"\\\[(?P<body>.*?)\\\]", re.DOTALL),
)


def readable_celsius(text: str) -> str:
    def replace_span(span):
        measurement = _CELSIUS.fullmatch(span["body"])
        if measurement:
            return measurement["number"].replace("−", "-") + "℃"
        return span[0]

    for pattern in _MATH_SPANS:
        text = pattern.sub(replace_span, text)
    return text


_PADDLE_CENTER = re.compile(r'<div style="text-align: center;">(.*?)</div>', re.DOTALL)
_PADDLE_IMAGE_PATH = r"imgs/img_in_[\w-]+_box_[\d_.-]+\.jpg"
_PADDLE_IMAGE = re.compile(
    rf'<img src="(?P<html>{_PADDLE_IMAGE_PATH})" alt="Image" width="\d+%" />'
    rf'|!\[[^\]\n]*\]\((?P<markdown>{_PADDLE_IMAGE_PATH})\)'
)
THUMBNAIL_MAX_BYTES = 128 * 1024


def portable_markdown(result, remaining_bytes):
    """Inline Paddle's in-memory picture crops in a standalone Markdown export."""
    text = readable_celsius(result["markdown_texts"])
    text = _PADDLE_CENTER.sub(r"\1", text)
    images = result.get("markdown_images", {})

    def inline_image(match):
        nonlocal remaining_bytes
        source = images.get(match["html"] or match["markdown"])
        if isinstance(source, Image.Image) and remaining_bytes > 0:
            with source.convert("RGB") as thumbnail:
                for side in (800, 480, 240):
                    thumbnail.thumbnail((side, side), Image.Resampling.LANCZOS)
                    with io.BytesIO() as output:
                        thumbnail.save(output, format="JPEG", quality=75)
                        jpeg = output.getvalue()
                    if len(jpeg) <= min(remaining_bytes, THUMBNAIL_MAX_BYTES):
                        remaining_bytes -= len(jpeg)
                        data = base64.b64encode(jpeg).decode("ascii")
                        return f"![插图](data:image/jpeg;base64,{data})"
        return "（本页插图，预览不可用）"

    return _PADDLE_IMAGE.sub(inline_image, text), remaining_bytes


class ParseError(Exception):
    def __init__(self, status: int, code: str, message: str | None = None):
        self.status = status
        self.code = code
        super().__init__(message or code)


def vlm_url() -> str:
    return os.getenv("OCR_VLM_URL", "http://ocr-inference:8080/v1").rstrip("/")


def load_pipeline():
    from paddleocr import PaddleOCRVL
    from .review import cpu_settings

    layout_dir = os.environ.get("OCR_LAYOUT_MODEL_DIR", "/models/PP-DocLayoutV3")
    if not (Path(layout_dir) / "inference.pdiparams").is_file():
        raise FileNotFoundError(f"Missing PP-DocLayoutV3 in {layout_dir}")
    return PaddleOCRVL(
        pipeline_version="v1.6",
        layout_detection_model_dir=layout_dir,
        device="cpu",
        vl_rec_backend="llama-cpp-server",
        vl_rec_server_url=vlm_url(),
        vl_rec_api_model_name="paddleocr-vl-1.6",
        vl_rec_max_concurrency=1,
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_chart_recognition=True,
        use_seal_recognition=True,
        use_queues=False,
        markdown_ignore_labels=[], **cpu_settings(),
    )


def selected_pages(page_range: str | None, total: int) -> list[int]:
    if total < 1:
        raise ParseError(400, "invalid_pdf")
    max_pages = max(1, int(os.getenv("OCR_ADAPTER_MAX_PDF_PAGES", "30")))
    if not page_range or not page_range.strip():
        if total > max_pages:
            raise ParseError(413, "pdf_page_limit_exceeded")
        return list(range(1, total + 1))

    numbers = set()
    for token in page_range.split(","):
        if not token.strip():
            continue
        match = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", token)
        if not match:
            raise ParseError(400, "invalid_page_range")
        start = int(match[1])
        end = int(match[2] or match[1])
        if start < 1 or end < start:
            raise ParseError(400, "invalid_page_range")
        clipped_end = min(end, total)
        if clipped_end - start + 1 > max_pages:
            raise ParseError(413, "pdf_page_limit_exceeded")
        numbers.update(range(start, clipped_end + 1))
        if len(numbers) > max_pages:
            raise ParseError(413, "pdf_page_limit_exceeded")
    if not numbers:
        raise ParseError(400, "page_range_out_of_bounds")
    return sorted(numbers)


def page_images(content: bytes, extension: str, page_range: str | None):
    max_side = max(1, int(os.getenv("OCR_MAX_PAGE_SIDE", "3072")))
    if extension != ".pdf":
        try:
            with Image.open(io.BytesIO(content)) as source:
                width, height = source.size
                source.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                rgb = source.convert("RGB")
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise ParseError(400, "invalid_image") from exc
        with rgb:
            yield 1, rgb, width, height
        return

    try:
        document = pdfium.PdfDocument(content)
    except pdfium.PdfiumError as exc:
        raise ParseError(400, "invalid_pdf") from exc
    with closing(document):
        for number in selected_pages(page_range, len(document)):
            try:
                with closing(document[number - 1]) as page:
                    width, height = page.get_size()
                    # DOCX crops from a scale=2 rendering of this original page.
                    # Render large pages directly at the inference size to bound RAM.
                    scale = min(2.0, max_side / max(width, height))
                    with closing(page.render(scale=scale)) as bitmap:
                        with bitmap.to_pil() as rendered:
                            rgb = rendered.convert("RGB")
            except (pdfium.PdfiumError, ValueError, ZeroDivisionError) as exc:
                raise ParseError(400, "invalid_pdf", f"page_{number}: {exc}") from exc
            with rgb:
                yield number, rgb, math.ceil(width * 2), math.ceil(height * 2)


def parse_events(pipeline, content, extension, page_range, options=None):
    from .review import page_blocks, prepare_page, structure_candidates, validated_options

    options = validated_options(options or {})
    remaining_image_bytes = 4 * 1024 * 1024
    if extension == ".pdf":
        try:
            with closing(pdfium.PdfDocument(content)) as pdf:
                numbers = selected_pages(page_range, len(pdf))
        except pdfium.PdfiumError as exc:
            raise ParseError(400, "invalid_pdf") from exc
    else:
        numbers = [1]
    yield {"event": "start", "page_numbers": numbers}
    structure_pages = []
    with closing(page_images(content, extension, page_range)) as images:
        for number, image, width, height in images:
            started = time.perf_counter()
            try:
                bgr = np.ascontiguousarray(np.asarray(image)[:, :, ::-1])
                bgr, geometry, corrected = prepare_page(bgr, (width, height), options)
                result, = pipeline.predict(bgr, temperature=0, max_new_tokens=4096,
                                           use_ocr_for_image_block=options.get("image_ocr", False))
                native = result.json["res"]["parsing_res_list"]
                markdown, remaining_image_bytes = portable_markdown(result.markdown, remaining_image_bytes)
                blocks = page_blocks(native, number, (bgr.shape[1], bgr.shape[0]),
                                     (geometry["width"], geometry["height"]))
                if options.get("merge_tables") or options.get("relevel_titles"):
                    structure_pages.append((number, blocks))
                page = {"page_number": number, "processing_seconds": round(time.perf_counter() - started, 6),
                        "data": {**geometry, "blocks": blocks}}
                event = {"event": "page", "page": page, "markdown_text": markdown}
                if corrected:
                    event["corrected_image"] = corrected
                yield event
            except ParseError:
                raise
            except Exception as exc:
                raise inference_error(exc, number) from exc
    yield {"event": "done", "document_structure": structure_candidates(pipeline, structure_pages, options)}


def inference_error(exc, number=None):
    message = str(exc)
    detail = f"page_{number}: {message}" if number is not None else message
    if "out of memory" in message.lower() or "cudamalloc failed" in message.lower():
        return ParseError(503, "oom", detail)
    if "timed out" in message.lower() or "timeout" in message.lower():
        return ParseError(504, "ocr_timeout", detail)
    return ParseError(502, "ocr_inference_failed", detail)


def parse_document(pipeline, content: bytes, extension: str, page_range: str | None):
    pages, markdown = [], []
    for event in parse_events(pipeline, content, extension, page_range):
        if event["event"] == "page":
            pages.append(event["page"])
            if event["markdown_text"]:
                markdown.append(event["markdown_text"])
    return {"markdown_text": "\n\n".join(markdown), "json_data": {"pages": pages},
            "meta": {"source": "PaddleOCR-VL-1.6"}}
