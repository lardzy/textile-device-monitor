"""Page coordinates, immutable recognition artifacts and user-confirmed OCR changes."""

from __future__ import annotations

import base64
import json
import math
import os
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from app.config import settings
from app.services.ocr_document import _open_source_image
from fastapi import HTTPException
from PIL import Image


def issue(status, code, **details):
    return HTTPException(status, detail={"code": code, **details} if details else code)


def directory(job):
    return Path(settings.OCR_OUTPUT_DIR) / job.id


def source_path(job):
    return directory(job) / ("source" + Path(job.original_filename).suffix.lower())


def run_directory(job):
    return directory(job) / job.attempt


def atomic_bytes(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_name("." + uuid4().hex + ".tmp")
    try:
        staging.write_bytes(content)
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


def atomic_json(path, value):
    atomic_bytes(path, json.dumps(value, ensure_ascii=False, allow_nan=False).encode())


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def normalized_page(page):
    number = int(page["page_number"])
    if number < 1 or not isinstance(page["data"]["blocks"], list):
        raise ValueError("invalid OCR page")
    for index, block in enumerate(page["data"]["blocks"]):
        original_id = block.get("block_id")
        if original_id is not None:
            block["model_block_id"] = original_id
        stable = (
            block.get("id")
            or f"p{number}-b{original_id if original_id is not None else index}"
        )
        block.update(id=str(stable), block_id=str(stable))
    page["data"].setdefault("coordinate_space", "original")
    return page


def store_page(job, page, markdown, corrected):
    page = normalized_page(page)
    number = page["page_number"]
    path = run_directory(job)
    if corrected:
        content = base64.b64decode(corrected, validate=True)
        with Image.open(BytesIO(content)) as image:
            if image.format != "PNG" or image.size != (
                page["data"]["width"],
                page["data"]["height"],
            ):
                raise ValueError("invalid corrected page dimensions")
        atomic_bytes(path / f"corrected-{number}.png", content)
    elif page["data"]["coordinate_space"] == "corrected":
        raise ValueError("missing corrected page")
    atomic_json(path / f"page-{number}.json", {"page": page, "markdown": markdown})
    return number


def get_page(job, number):
    if number not in job.completed_numbers:
        raise issue(404, "page_not_available")
    path = run_directory(job) / f"page-{number}.json"
    if not path.exists():
        raise issue(404, "page_not_available")
    raw = read_json(path)["page"]
    reviewed = (job.review or {}).get("pages", {}).get(str(number))
    if reviewed is not None:
        raw["data"]["blocks"] = reviewed
    return raw


def corrected_paths(job):
    root = run_directory(job)
    return {
        str(n): str(path)
        for n in job.completed_numbers
        if (path := root / f"corrected-{n}.png").is_file()
    }


def render_page(job, number, space):
    if number not in job.page_numbers:
        raise issue(404, "page_not_available")
    if space == "corrected":
        path = run_directory(job) / f"corrected-{number}.png"
        if not path.is_file():
            raise issue(404, "corrected_page_unavailable")
        with Image.open(path) as image:
            return image.convert("RGB"), image.size
    if space != "original":
        raise issue(400, "invalid_coordinate_space")
    rendered = _open_source_image(source_path(job), number)
    if rendered is None:
        raise issue(404, "source_unavailable")
    return rendered


def finite(value):
    return (
        isinstance(value, (float, int))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def bbox(value, size):
    if (
        not isinstance(value, list)
        or len(value) != 4
        or not all(finite(v) for v in value)
    ):
        raise issue(400, "invalid_bbox")
    left, top, right, bottom = value
    if not (0 <= left < right <= size[0] and 0 <= top < bottom <= size[1]):
        raise issue(400, "invalid_bbox")
    return value


def validate_polygons(polys, size):
    if not isinstance(polys, list) or len(polys) > 10000:
        raise issue(400, "invalid_polygon")
    for poly in polys:
        if not isinstance(poly, list) or not 3 <= len(poly) <= 4096:
            raise issue(400, "invalid_polygon")
        for point in poly:
            if (
                not isinstance(point, list)
                or len(point) != 2
                or not all(finite(v) for v in point)
                or not 0 <= point[0] <= size[0]
                or not 0 <= point[1] <= size[1]
            ):
                raise issue(400, "invalid_polygon")


def edited_blocks(page, submitted):
    if len(submitted) > 2000:
        raise issue(400, "too_many_blocks")
    data = page["data"]
    size = (data["width"], data["height"])
    previous = {str(block["id"]): block for block in data["blocks"]}
    edits = []
    seen = set()
    for patch in submitted:
        block_id = patch.get("id") or patch.get("block_id")
        if block_id is None:
            block_id = "u-" + uuid4().hex
            block = {}
        elif (
            not isinstance(block_id, str)
            or block_id in seen
            or block_id not in previous
        ):
            raise issue(400, "invalid_block_id")
        else:
            block = deepcopy(previous[block_id])
        seen.add(block_id)
        content = patch.get("content", block.get("content", ""))
        label = patch.get("label", block.get("label", "text"))
        if (
            not isinstance(content, str)
            or len(content) > 500000
            or not isinstance(label, str)
            or not 0 < len(label) <= 80
        ):
            raise issue(400, "invalid_block_content")
        geometry = patch.get("bbox_2d", block.get("bbox_2d"))
        if geometry is not None:
            block["bbox_2d"] = bbox(geometry, size)
        if patch.get("polygon") is not None:
            validate_polygons([patch["polygon"]], size)
            block["polygon"] = patch["polygon"]
        if "spotting" in patch and patch["spotting"] is not None:
            spotting = patch["spotting"]
            if not isinstance(spotting, dict):
                raise issue(400, "invalid_spotting")
            texts, polys = spotting.get("rec_texts"), spotting.get("rec_polys")
            validate_polygons(polys, size)
            if (
                not isinstance(texts, list)
                or len(texts) != len(polys)
                or not all(isinstance(t, str) for t in texts)
            ):
                raise issue(400, "invalid_spotting")
            block["spotting"] = {"rec_texts": texts, "rec_polys": polys}
        block.update(
            id=block_id,
            block_id=block_id,
            label=label,
            content=content,
            reviewed=bool(patch.get("reviewed", block.get("reviewed", False))),
        )
        edits.append(block)
    return edits


def region_image(job, page, box, space):
    data = page["data"]
    if space != data.get("coordinate_space", "original"):
        raise issue(400, "coordinate_space_mismatch")
    width, height = data["width"], data["height"]
    bbox(box, (width, height))
    image, _ = render_page(job, page["page_number"], space)
    with image:
        xscale, yscale = image.width / width, image.height / height
        rect = (
            math.floor(box[0] * xscale),
            math.floor(box[1] * yscale),
            math.ceil(box[2] * xscale),
            math.ceil(box[3] * yscale),
        )
        with image.crop(rect) as crop, BytesIO() as buf:
            crop.save(buf, format="PNG")
            return buf.getvalue(), (rect[0], rect[1], xscale, yscale)


def map_spotting(value, transform, size):
    if not value:
        return None
    ox, oy, sx, sy = transform
    polys = [
        [
            [max(0, min(size[0], (x + ox) / sx)), max(0, min(size[1], (y + oy) / sy))]
            for x, y in polygon
        ]
        for polygon in value.get("rec_polys", [])
    ]
    return {"rec_texts": value.get("rec_texts", []), "rec_polys": polys}
