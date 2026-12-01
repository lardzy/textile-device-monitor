from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing
import json
import logging
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
import requests

from .engine import ParseError, inference_error, load_pipeline, page_images, parse_document, parse_events, vlm_url
from .review import capabilities, recognize_region, validated_options


logger = logging.getLogger(__name__)
ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}


def model_preparation():
    status_file = os.getenv("OCR_MODEL_PREPARATION_STATUS")
    if not status_file:
        return {"status": "ready"}
    try:
        return json.loads(Path(status_file).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"status": "loading", "message": "正在准备本地模型权重"}


async def initialize(app):
    while True:
        try:
            preparation = model_preparation()
            if preparation["status"] == "ready":
                break
            app.state.layout_status = preparation
        except (OSError, KeyError, ValueError) as exc:
            app.state.layout_status = {"status": "error", "message": str(exc)}
        await asyncio.sleep(2)
    app.state.layout_status = {"status": "loading", "message": "正在加载版面模型"}
    try:
        app.state.pipeline = await asyncio.get_running_loop().run_in_executor(
            app.state.worker, load_pipeline
        )
    except Exception as exc:
        logger.exception("Could not load the OCR layout pipeline")
        app.state.layout_status = {"status": "error", "message": str(exc)}
        return
    app.state.layout_ready_at = time.monotonic()
    app.state.layout_status = {"status": "ready"}


@asynccontextmanager
async def lifespan(app):
    # Initialize and run Paddle on the same dedicated thread. Health checks
    # keep responding while a long parsing job owns the pipeline.
    app.state.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr")
    app.state.layout_status = {"status": "loading", "message": "正在加载本地模型"}
    app.state.seen_vlm = False
    app.state.serial = asyncio.Lock()
    task = asyncio.create_task(initialize(app))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        app.state.worker.shutdown(wait=True, cancel_futures=True)


app = FastAPI(title="PaddleOCR Document Service", version="2.0.0", lifespan=lifespan)


def readiness(app):
    layout = app.state.layout_status
    if layout["status"] != "ready":
        return layout
    url = urlsplit(vlm_url())
    try:
        response = requests.get(f"{url.scheme}://{url.netloc}/health", timeout=2)
        data = response.json()
        if response.ok and data.get("status") == "ok":
            features = capabilities()
            if os.getenv("OCR_ROUTER_MODE", "false").lower() == "true":
                models = requests.get(f"{url.scheme}://{url.netloc}/models", timeout=2)
                models.raise_for_status()
                states = {model["id"]: model["status"] for model in models.json().get("data", [])}
                if "paddleocr-vl-1.6" not in states:
                    return {"status": "error", "message": "推理服务缺少文档模型"}
                if states["paddleocr-vl-1.6"].get("failed"):
                    return {"status": "error", "message": "文档模型加载失败，请检查推理服务日志"}
                spot = states.get("paddleocr-vl-1.6-spotting")
                features["spotting"] = features["spotting"] and bool(spot) and not spot.get("failed")
                if not any(state["value"] == "loaded" for state in states.values()) and not app.state.seen_vlm:
                    return {"status": "loading", "message": "正在加载视觉模型"}
            app.state.seen_vlm = True
            return {"status": "ready", "model": "PaddleOCR-VL-1.6", "capabilities": features}
        error = data.get("error") or {}
        message = str(error.get("message", "") if isinstance(error, dict) else error)
        if response.status_code == 503 and "loading" in message.lower():
            return {"status": "loading", "message": "正在加载 OCR 识别模型"}
        return {"status": "error", "message": message or f"推理服务返回 HTTP {response.status_code}"}
    except (requests.RequestException, ValueError, AttributeError, KeyError, TypeError) as exc:
        if not app.state.seen_vlm and time.monotonic() - app.state.layout_ready_at < 90:
            return {"status": "loading", "message": "正在启动 OCR 推理服务"}
        return {"status": "error", "message": f"OCR 推理服务不可达: {exc}"}


@app.get("/health")
def health(request: Request):
    result = readiness(request.app)
    return JSONResponse(result, status_code=200 if result["status"] == "ready" else 503)


def error_response(exc: ParseError):
    return JSONResponse({"error": exc.code, "error_code": exc.code, "message": str(exc)},
                        status_code=exc.status)


async def read_upload(request, file):
    extension = Path(file.filename or "").suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise ParseError(400, "invalid_file_type")
    max_bytes = int(os.getenv("OCR_ADAPTER_MAX_UPLOAD_MB", "30")) * 1024 * 1024
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise ParseError(413, "file_too_large")
    status = await asyncio.to_thread(readiness, request.app)
    if status["status"] != "ready":
        code = "ocr_model_loading" if status["status"] == "loading" else "ocr_service_unreachable"
        raise ParseError(503, code, status.get("message"))
    return content, extension


@app.post("/v1/ocr/parse")
async def parse(request: Request, file: UploadFile = File(...), page_range: str | None = Form(None),
                note: str | None = Form(None), output_format: str | None = Form(None)):
    try:
        content, extension = await read_upload(request, file)
        async with request.app.state.serial:
            return await asyncio.get_running_loop().run_in_executor(
                request.app.state.worker, parse_document, request.app.state.pipeline,
                content, extension, page_range)
    except ParseError as exc:
        return error_response(exc)
    finally:
        await file.close()


@app.post("/v1/ocr/parse-stream")
async def stream(request: Request, file: UploadFile = File(...), page_range: str | None = Form(None),
                 options: str = Form("{}")):
    try:
        try:
            settings = validated_options(json.loads(options))
        except ValueError as exc:
            raise ParseError(400, "invalid_options") from exc
        content, extension = await read_upload(request, file)
    except ParseError as exc:
        return error_response(exc)
    finally:
        await file.close()

    async def runs():
        state = request.app.state
        loop = asyncio.get_running_loop()
        async with state.serial:
            iterator = parse_events(state.pipeline, content, extension, page_range, settings)
            try:
                while True:
                    event = await loop.run_in_executor(state.worker, next, iterator, None)
                    if event is None:
                        break
                    yield json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
            except Exception as exc:
                error = exc if isinstance(exc, ParseError) else inference_error(exc)
                logger.exception("OCR stream failed")
                yield json.dumps({"event": "error", "error_code": error.code, "message": str(error)}, ensure_ascii=False) + "\n"
            finally:
                # Serialize teardown with any in-flight native predict on disconnect.
                await loop.run_in_executor(state.worker, iterator.close)
    return StreamingResponse(runs(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


def region_prediction(pipeline, content, extension, mode):
    if extension == ".pdf":
        raise ParseError(400, "invalid_region_image", "区域识别需要裁片或单页图像")
    with closing(page_images(content, extension, None)) as images:
        _, image, width, height = next(images)
        try:
            return recognize_region(pipeline, image, mode, (width, height))
        except ParseError:
            raise
        except Exception as exc:
            raise inference_error(exc) from exc


@app.post("/v1/ocr/region")
async def region(request: Request, file: UploadFile = File(...), mode: str = Form(...)):
    try:
        content, extension = await read_upload(request, file)
        async with request.app.state.serial:
            return await asyncio.get_running_loop().run_in_executor(
                request.app.state.worker, region_prediction, request.app.state.pipeline, content, extension, mode)
    except ParseError as exc:
        return error_response(exc)
    finally:
        await file.close()
