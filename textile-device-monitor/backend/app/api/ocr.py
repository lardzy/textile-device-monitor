from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import requests
from app.config import settings
from app.services.ocr_jobs import check_options, ocr_job_manager
from fastapi import APIRouter, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

router = APIRouter(prefix="/ocr", tags=["ocr"])
ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
INVALID_FILENAME_CHARS = re.compile(r"[^\w.\- ]+")
FILE_UPLOAD = File(..., alias="file")
BATCH_UPLOADS = File(..., alias="files")
BROWSER_HEADER = Header(default=None, alias="X-OCR-Browser-ID", max_length=256)


class OcrExportRequest(BaseModel):
    job_ids: list[str] = Field(min_length=1, max_length=100)
    revisions: dict[str, int] = Field(default_factory=dict)
    view: str = "current"


class PageEdit(BaseModel):
    expected_revision: int = Field(ge=0)
    blocks: list[dict[str, Any]] = Field(max_length=2000)


class StructureEdit(BaseModel):
    expected_revision: int = Field(ge=0)
    accepted_groups: list[str] = Field(max_length=1000)
    accepted_headings: list[dict] = Field(max_length=2000)


class RegionRequest(BaseModel):
    expected_revision: int = Field(ge=0)
    bbox_2d: list[float] = Field(min_length=4, max_length=4)
    mode: str = "ocr"
    coordinate_space: str | None = None


def _ensure_enabled():
    if not settings.OCR_ENABLED:
        raise HTTPException(503, "ocr_disabled")


@router.get("/status")
def get_ocr_status():
    if not settings.OCR_ENABLED:
        return {"status": "disabled"}
    try:
        response = requests.get(
            settings.OCR_SERVICE_URL.rstrip("/") + "/health", timeout=3
        )
        payload = response.json()
    except (requests.RequestException, ValueError):
        return {"status": "unavailable"}
    state = payload.get("status") if isinstance(payload, dict) else None
    result = {
        "status": "ready"
        if response.ok and state == "ready"
        else state
        if state in ("loading", "error")
        else "unavailable"
    }
    if isinstance(payload, dict) and isinstance(payload.get("capabilities"), dict):
        result["capabilities"] = {
            k: v for k, v in payload["capabilities"].items() if type(v) is bool
        }
    return result


async def _save_upload_file(file):
    filename = (
        INVALID_FILENAME_CHARS.sub("_", Path(file.filename or "upload").name.strip())
        or "upload"
    )
    if Path(filename).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, "invalid_file_type")
    if len(filename) > 240:
        filename = Path(filename).stem[:220] + Path(filename).suffix
    upload_dir = Path(settings.OCR_UPLOAD_DIR)
    upload_dir.mkdir(parents=True, exist_ok=True)
    upload = upload_dir / (uuid4().hex + Path(filename).suffix.lower())
    limit = max(1, settings.OCR_MAX_UPLOAD_MB) * 1024 * 1024
    size = 0
    try:
        with upload.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, "file_too_large")
                output.write(chunk)
        return upload, filename
    except BaseException:
        upload.unlink(missing_ok=True)
        raise
    finally:
        await file.close()


def _file_specs(raw, files, page_range):
    if raw is None:
        return [(page_range, {}) for _ in files]
    try:
        values = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(400, "invalid_file_options") from exc
    if not isinstance(values, list) or len(values) != len(files):
        raise HTTPException(400, "invalid_file_options")
    specs = []
    for value in values:
        if not isinstance(value, dict):
            raise HTTPException(400, "invalid_file_options")
        selected = value.get("page_range", page_range)
        if selected is not None and (
            not isinstance(selected, str) or len(selected) > 2048
        ):
            raise HTTPException(400, "invalid_page_range")
        specs.append((selected, check_options(value.get("options", {}))))
    return specs


@router.post("/jobs")
async def create_ocr_job(
    file: UploadFile = FILE_UPLOAD,
    page_range: str | None = Form(None),
    note: str | None = Form(None),
    options: str | None = Form(None),
    browser_id: str | None = BROWSER_HEADER,
):
    _ensure_enabled()
    try:
        parsed = check_options(json.loads(options) if options else {})
    except ValueError as exc:
        raise HTTPException(400, "invalid_ocr_options") from exc
    path, filename = await _save_upload_file(file)
    try:
        return ocr_job_manager.create_job(
            path, filename, page_range, note, browser_id, parsed
        )
    finally:
        path.unlink(missing_ok=True)


@router.post("/jobs/batch")
async def create_ocr_jobs_batch(
    files: list[UploadFile] = BATCH_UPLOADS,
    page_range: str | None = Form(None),
    note: str | None = Form(None),
    file_options: str | None = Form(None),
    browser_id: str | None = BROWSER_HEADER,
):
    _ensure_enabled()
    if not files or len(files) > max(1, settings.OCR_MAX_BATCH_FILES):
        raise HTTPException(400, "too_many_files" if files else "empty_file_list")
    specs = _file_specs(file_options, files, page_range)
    saved = []
    try:
        for file, (selected, options) in zip(files, specs):
            path, name = await _save_upload_file(file)
            saved.append((path, name, selected, options))
        return ocr_job_manager.create_batch(saved, browser_id, note)
    finally:
        for path, *_ in saved:
            path.unlink(missing_ok=True)


@router.get("/batches")
def history(browser_id: str | None = BROWSER_HEADER):
    return {"items": ocr_job_manager.list_batches(browser_id)}


@router.get("/batches/{batch_id}")
def get_batch(batch_id: str, browser_id: str | None = BROWSER_HEADER):
    return ocr_job_manager.get_batch(batch_id, browser_id)


@router.delete("/batches/{batch_id}", status_code=204)
def delete_batch(batch_id: str, browser_id: str | None = BROWSER_HEADER):
    ocr_job_manager.delete_batch(batch_id, browser_id)
    return Response(status_code=204)


@router.get("/jobs/{job_id}")
def get_ocr_job(job_id: str, browser_id: str | None = BROWSER_HEADER):
    return ocr_job_manager.get_job(job_id, browser_id)


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: str, browser_id: str | None = BROWSER_HEADER):
    _ensure_enabled()
    return ocr_job_manager.retry(job_id, browser_id)


@router.get("/jobs/{job_id}/result")
def get_ocr_result(
    job_id: str,
    browser_id: str | None = BROWSER_HEADER,
    view: str = Query("current", pattern="^(current|original)$"),
):
    result = ocr_job_manager.get_result(job_id, browser_id, view == "original")
    result["artifact_urls"] = {
        k: f"/api/ocr/jobs/{job_id}/artifacts/{k}"
        for k in ("md", "json", "xlsx", "docx")
    }
    return result


@router.get("/jobs/{job_id}/pages/{number}/image")
def page_image(
    job_id: str,
    number: int,
    browser_id: str | None = BROWSER_HEADER,
    view: str = "original",
):
    return Response(
        ocr_job_manager.page_image(job_id, number, view, browser_id),
        media_type="image/png",
    )


@router.put("/jobs/{job_id}/pages/{number}")
def save_page(
    job_id: str, number: int, payload: PageEdit, browser_id: str | None = BROWSER_HEADER
):
    return ocr_job_manager.save_page(
        job_id, number, browser_id, payload.expected_revision, payload.blocks
    )


@router.put("/jobs/{job_id}/structure")
def save_structure(
    job_id: str, payload: StructureEdit, browser_id: str | None = BROWSER_HEADER
):
    return ocr_job_manager.save_structure(
        job_id,
        browser_id,
        payload.expected_revision,
        payload.accepted_groups,
        payload.accepted_headings,
    )


@router.post("/jobs/{job_id}/pages/{number}/recognize-region")
def recognize_region(
    job_id: str,
    number: int,
    payload: RegionRequest,
    browser_id: str | None = BROWSER_HEADER,
):
    _ensure_enabled()
    return ocr_job_manager.recognize_region(
        job_id,
        number,
        browser_id,
        payload.expected_revision,
        payload.bbox_2d,
        payload.coordinate_space,
        payload.mode,
    )


def _export(kind, ids, browser_id, revisions, view):
    if view not in ("current", "original"):
        raise HTTPException(400, "invalid_export_view")
    path, name = ocr_job_manager.export(
        kind, ids, browser_id, revisions, view == "original"
    )
    mime = {
        "md": "text/markdown; charset=utf-8",
        "json": "application/json",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
    return FileResponse(
        path,
        media_type=mime[kind],
        filename=name,
        background=BackgroundTask(Path(path).unlink, missing_ok=True),
    )


@router.get("/jobs/{job_id}/artifacts/{kind}")
def download_artifact(
    job_id: str,
    kind: str,
    browser_id: str | None = BROWSER_HEADER,
    view: str = "current",
):
    return _export(kind, [job_id], browser_id, None, view)


@router.post("/jobs/export/{kind}")
def export_jobs(
    kind: str, payload: OcrExportRequest, browser_id: str | None = BROWSER_HEADER
):
    return _export(kind, payload.job_ids, browser_id, payload.revisions, payload.view)
