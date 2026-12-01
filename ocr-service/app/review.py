"""Page geometry, local preprocessing and structured review candidates."""

from __future__ import annotations

import base64
from functools import lru_cache
import io
import json
from itertools import groupby
import os
from pathlib import Path

import numpy as np
from PIL import Image

from .engine import ParseError, readable_celsius, vlm_url

OPTION_NAMES = {"orientation", "unwarp", "image_ocr", "merge_tables", "relevel_titles"}
REGION_MODES = {"ocr", "table", "formula", "chart", "seal", "spotting"}


def resources_root():
    return Path(os.getenv("OCR_ENHANCED_MODELS_DIR", "/models"))


def capabilities():
    root = resources_root()
    def model_available(name):
        return all((root / name / f).is_file() for f in ("inference.json", "inference.yml", "inference.pdiparams"))

    features = {
        **dict.fromkeys(REGION_MODES | OPTION_NAMES, True),
        "orientation": model_available("PP-LCNet_x1_0_doc_ori"),
        "unwarp": model_available("UVDoc"),
        "spotting": os.getenv("OCR_ROUTER_MODE", "false").lower() == "true"
        and (root / "spotting-mmproj.gguf").is_file(),
    }
    status = os.getenv("OCR_MODEL_PREPARATION_STATUS")
    if status:
        try:
            unavailable = json.loads(Path(status).read_text()).get("optional_errors", {})
        except (OSError, ValueError):
            unavailable = {"orientation", "unwarp", "spotting"}
        for name in unavailable:
            if name in features:
                features[name] = False
    return features


def validated_options(value):
    if not isinstance(value, dict) or value.keys() - OPTION_NAMES or any(type(v) is not bool for v in value.values()):
        raise ParseError(400, "invalid_options", "无效的文档识别选项")
    available = capabilities()
    missing = [key for key, enabled in value.items() if enabled and not available[key]]
    if missing:
        raise ParseError(503, "ocr_capability_unavailable", "缺少增强模型：" + ", ".join(missing))
    return value


def cpu_settings():
    threads = os.getenv("OCR_PADDLE_CPU_THREADS")
    return {"enable_mkldnn": False, "cpu_threads": max(1, int(threads))} if threads else {}


@lru_cache(maxsize=3)
def preprocessor(orientation, unwarp):
    from paddleocr import DocPreprocessor
    root = resources_root()
    return DocPreprocessor(
        device="cpu", use_doc_orientation_classify=orientation, use_doc_unwarping=unwarp,
        doc_orientation_classify_model_dir=str(root / "PP-LCNet_x1_0_doc_ori"),
        doc_unwarping_model_dir=str(root / "UVDoc"), **cpu_settings(),
    )


def prepare_page(bgr, source_size, options):
    width, height = source_size
    geometry = {"coordinate_space": "original", "width": width, "height": height,
                "source_width": width, "source_height": height, "rotation_degrees": 0,
                "unwarped": False}
    orientation, unwarp = options.get("orientation", False), options.get("unwarp", False)
    if not orientation and not unwarp:
        return bgr, geometry, None
    prediction, = preprocessor(orientation, unwarp).predict(bgr)
    corrected = np.ascontiguousarray(prediction["output_img"])
    h, w = corrected.shape[:2]
    geometry.update(coordinate_space="corrected", width=w, height=h,
                    rotation_degrees=max(0, int(prediction["angle"])), unwarped=unwarp)
    with Image.fromarray(corrected[:, :, ::-1]) as image, io.BytesIO() as stream:
        image.save(stream, format="PNG", compress_level=2)
        encoded = base64.b64encode(stream.getbuffer()).decode("ascii")
    return corrected, geometry, encoded


def scaled_points(points, src_size, dst_size):
    src_w, src_h = src_size
    dst_w, dst_h = dst_size
    return [[max(0, min(dst_w, round(x * dst_w / src_w))),
             max(0, min(dst_h, round(y * dst_h / src_h)))] for x, y in points]


def page_blocks(blocks, number, src_size, dst_size):
    result = []
    for index, block in enumerate(blocks):
        x1, y1, x2, y2 = block["block_bbox"]
        corners = scaled_points([(x1, y1), (x2, y2)], src_size, dst_size)
        native_id = block.get("block_id", index)
        poly = block.get("block_polygon_points")
        result.append({
            "id": f"p{number}-b{native_id}", "block_id": native_id,
            "block_order": block.get("block_order"), "group_id": block.get("group_id", native_id),
            "label": block["block_label"], "content": readable_celsius(block["block_content"] or ""),
            "bbox_2d": corners[0] + corners[1],
            "polygon": scaled_points(poly, src_size, dst_size) if poly is not None and len(poly) >= 3 else None,
        })
    return result


def structure_candidates(pipeline, pages, options):
    suggestions = {"groups": [], "headings": []}
    merge = options.get("merge_tables", False)
    titles = options.get("relevel_titles", False)
    if not pages or not (merge or titles):
        return suggestions
    from bs4 import BeautifulSoup
    from paddlex.inference.pipelines.layout_parsing.merge_table import detect_table_headers
    # Gaps break both table and heading continuity. Keep original blocks immutable.
    for _, run in groupby(enumerate(pages), key=lambda pair: pair[1][0] - pair[0]):
        originals = [page for _, page in run]
        inputs = []
        refs = []
        for number, blocks in originals:
            raw = [{"block_label": b["label"], "block_content": b["content"],
                    "block_bbox": b["bbox_2d"], "group_id": b["group_id"]} for b in blocks]
            inputs.append({"res": {"parsing_res_list": raw, "model_settings": {
                "use_layout_detection": True, "use_chart_recognition": True}, "page_index": number - 1}})
            refs.extend(({"page_number": number, "block_id": b["id"]}, b["content"]) for b in blocks)
        grouped = {}
        for rebuilt in pipeline.restructure_pages(inputs, merge_tables=merge, relevel_titles=titles,
                                                 concatenate_pages=False):
            for b in rebuilt["parsing_res_list"]:
                ref, original = refs[b.global_block_id]
                if b.label == "table" and merge:
                    grouped.setdefault(b.global_group_id, []).append((ref, original, b.content))
                if titles and b.label in {"doc_title", "paragraph_title"} and b.content.strip():
                    level = getattr(b, "title_level", None)
                    if b.label == "doc_title" or level is not None:
                        suggestions["headings"].append({**ref, "level": max(1, int(level or 0) + 1), "title": original})
        for parts in grouped.values():
            if len(parts) < 2:
                continue
            sources = [parts[0][0]]
            for previous, current in zip(parts, parts[1:]):
                repeated, _ = detect_table_headers(BeautifulSoup(previous[1], "html.parser"),
                                                   BeautifulSoup(current[1], "html.parser"))
                sources.append({**current[0], "skip_header_rows": repeated})
            suggestions["groups"].append({"id": "table-" + sources[0]["block_id"],
                                          "sources": sources, "content": parts[0][2]})
    return suggestions


@lru_cache(maxsize=1)
def spotting_pipeline():
    from paddleocr import PaddleOCRVL
    return PaddleOCRVL(pipeline_version="v1.6", device="cpu", use_layout_detection=False,
                       use_doc_orientation_classify=False, use_doc_unwarping=False, use_queues=False,
                       vl_rec_backend="llama-cpp-server", vl_rec_server_url=vlm_url(),
                       vl_rec_api_model_name="paddleocr-vl-1.6-spotting", vl_rec_max_concurrency=1,
                       **cpu_settings())


def recognize_region(pipeline, image, mode, source_size):
    if mode not in REGION_MODES:
        raise ParseError(400, "invalid_region_mode")
    if not capabilities()[mode]:
        raise ParseError(503, "ocr_capability_unavailable", "定位模型尚未准备好")
    if mode == "spotting":
        pipeline = spotting_pipeline()
    bgr = np.ascontiguousarray(np.asarray(image)[:, :, ::-1])
    result, = pipeline.predict(bgr, use_layout_detection=False, prompt_label=mode,
                               temperature=0, max_new_tokens=4096)
    native = result.json["res"]
    answer = {"label": mode, "content": "\n".join(readable_celsius(b["block_content"] or "")
                                                   for b in native["parsing_res_list"])}
    if mode == "spotting":
        spots = native.get("spotting_res") or {}
        pairs = [(str(t), scaled_points(poly, image.size, source_size)) for t, poly in
                 zip(spots.get("rec_texts", []), spots.get("rec_polys", [])) if str(t).strip() and len(poly) == 4]
        answer["spotting"] = {"rec_texts": [t for t, _ in pairs], "rec_polys": [p for _, p in pairs]}
    return answer
