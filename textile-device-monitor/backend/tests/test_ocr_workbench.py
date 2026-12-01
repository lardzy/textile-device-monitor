"""Work through persisted batches, page streams, revisions and final downloads."""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from app.api import ocr
from app.database import Base
from app.models import OcrBatch, OcrJob
from app.services import ocr_jobs as service
from app.services import ocr_review
from fastapi import FastAPI, HTTPException
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def image_bytes(size=(120, 80), color="blue"):
    with BytesIO() as out, Image.new("RGB", size, color) as image:
        image.save(out, "PNG")
        return out.getvalue()


def page(number=1, corrected=False):
    return {
        "page_number": number,
        "processing_seconds": 0.4,
        "data": {
            "width": 80 if corrected else 120,
            "height": 120 if corrected else 80,
            "source_width": 120,
            "source_height": 80,
            "coordinate_space": "corrected" if corrected else "original",
            "blocks": [
                {
                    "id": f"p{number}-b0",
                    "block_id": 0,
                    "label": "text",
                    "content": "检测项",
                    "bbox_2d": [2, 5, 40, 25],
                },
                {
                    "id": f"p{number}-b1",
                    "block_id": 1,
                    "label": "table",
                    "content": "<table><tr><td>重量</td></tr></table>",
                    "bbox_2d": [2, 26, 70, 65],
                },
            ],
        },
    }


def stream(numbers=(1,), corrected=False):
    yield {"event": "start", "page_numbers": list(numbers)}
    for number in numbers:
        yield {
            "event": "page",
            "page": page(number, corrected),
            "markdown_text": "检测项",
            "corrected_image": base64.b64encode(image_bytes((80, 120), "red")).decode()
            if corrected
            else None,
        }
    yield {"event": "done", "document_structure": {"groups": [], "headings": []}}


@pytest.fixture()
def workbench(tmp_path, monkeypatch):
    # Each test owns a file-backed database. Worker and request sessions must see the same state.
    engine = create_engine(
        service.settings.DATABASE_URL
        if service.settings.DATABASE_URL.startswith("postgresql")
        else "sqlite:///" + str(tmp_path / "workbench_test.sqlite")
    )
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(OcrJob.__table__.delete())
        conn.execute(OcrBatch.__table__.delete())
    monkeypatch.setattr(
        service, "SessionLocal", sessionmaker(bind=engine, autoflush=False)
    )
    monkeypatch.setattr(service.settings, "OCR_OUTPUT_DIR", str(tmp_path / "results"))
    monkeypatch.setattr(service.settings, "OCR_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(service.settings, "OCR_ENABLED", True)
    monkeypatch.setattr(service.OcrJobManager, "start", lambda self: None)
    manager = service.OcrJobManager()
    monkeypatch.setattr(ocr, "ocr_job_manager", manager)
    source = tmp_path / "检验.png"
    source.write_bytes(image_bytes())
    yield manager, source
    engine.dispose()


def finish(manager, monkeypatch, events=None):
    claim = manager._claim()
    assert claim
    monkeypatch.setattr(
        manager, "_events", lambda job: iter(events if events is not None else stream())
    )
    manager._run_job(claim)
    return claim.id


def test_atomic_batch_validation_ownership_partial_and_restart(workbench, monkeypatch):
    manager, source = workbench
    with pytest.raises(HTTPException):
        manager.create_batch(
            [(source, "ok.png", "", {}), (source, "bad.png", "", {"invalid": True})],
            "alice",
        )
    assert manager.list_batches("alice") == []
    assert not any(Path(service.settings.OCR_OUTPUT_DIR).iterdir())
    batch = manager.create_batch(
        [(source, "扫描.pdf", "3,5", {}), (source, "照片.png", "", {})], "alice"
    )
    source.unlink()
    first, second = batch["jobs"]
    assert [first["upload_index"], second["upload_index"]] == [1, 2]
    with pytest.raises(HTTPException) as denied:
        manager.get_job(first["job_id"], "other")
    assert denied.value.status_code == 404
    assert manager.list_batches(None) == manager.list_batches("other") == []
    claim = manager._claim()

    def partial(_):
        events = iter(stream((3, 5)))
        yield next(events)
        yield next(events)
        status = manager.get_job(claim.id, "alice")
        assert (status["completed_page_numbers"], status["current_page"]) == ([3], 5)
        assert manager.get_result(claim.id, "alice")["partial"]
        yield from events

    monkeypatch.setattr(manager, "_events", partial)
    manager._run_job(claim)
    recovered = service.OcrJobManager()
    result = recovered.get_result(claim.id, "alice")
    assert [p["page_number"] for p in result["json_data"]["pages"]] == [3, 5]
    assert (
        recovered.get_batch(batch["batch_id"], "alice")["jobs"][0]["status"]
        == "succeeded"
    )
    assert not result["partial"]


def test_revision_compare_and_swap_raw_export_and_ttl(workbench, monkeypatch):
    manager, source = workbench
    batch = manager.create_batch([(source, "样图.png", None, {})], "alice")
    job_id = finish(manager, monkeypatch)
    original = manager.get_result(job_id, "alice")["json_data"]["pages"][0]["data"][
        "blocks"
    ]
    with service.SessionLocal.begin() as db:
        db.get(OcrBatch, batch["batch_id"]).expires_at = service.now() + timedelta(
            minutes=1
        )
    edits = deepcopy(original)
    edits[0].update(content="当前检测值", reviewed=True)
    saved = manager.save_page(job_id, 1, "alice", 0, edits[::-1])
    assert saved["revision"] == 1
    assert manager.get_job(job_id, "alice")["expires_at"] > service.now() + timedelta(
        days=6
    )
    with pytest.raises(HTTPException) as stale:
        manager.save_page(job_id, 1, "alice", 0, original)
    assert stale.value.status_code == 409
    assert (
        manager.get_result(job_id, "alice", raw=True)["json_data"]["pages"][0]["data"][
            "blocks"
        ][0]
        == original[0]
    )
    result = manager.get_result(job_id, "alice")
    assert result["markdown_text"].endswith("当前检测值")
    assert (
        result["json_data"]["pages"][0]["data"]["blocks"][1]["id"] == original[0]["id"]
    )
    for kind in ["docx", "xlsx", "md", "json"]:
        path, name = manager.export(kind, [job_id], "alice", {job_id: 1})
        assert name.endswith("." + kind) and path.stat().st_size > 0
    with pytest.raises(HTTPException) as stale_export:
        manager.export("json", [job_id], "alice", {job_id: 0})
    assert stale_export.value.status_code == 409


def test_region_uses_corrected_pixels_and_leaves_manuscript_alone(
    workbench, monkeypatch
):
    manager, source = workbench
    manager.create_batch([(source, "原图.png", None, {"orientation": True})], "alice")
    job_id = finish(manager, monkeypatch, stream(corrected=True))
    for space, color, size in [
        ("original", (0, 0, 255), (120, 80)),
        ("corrected", (255, 0, 0), (80, 120)),
    ]:
        with Image.open(BytesIO(manager.page_image(job_id, 1, space, "alice"))) as img:
            assert (img.getpixel((0, 0)), img.size) == (color, size)
    payload = {
        "label": "text",
        "content": "ABC",
        "spotting": {
            "rec_texts": ["ABC"],
            "rec_polys": [[[0, 0], [10, 0], [10, 7], [0, 7]]],
        },
    }
    response = MagicMock(ok=True)
    response.__enter__.return_value = response
    response.json.return_value = payload

    def post(url, files, data, timeout):
        assert url.endswith("/v1/ocr/region") and data["mode"] == "spotting"
        with Image.open(BytesIO(files["file"][1])) as img:
            assert img.size == (10, 7) and img.getpixel((0, 0)) == (255, 0, 0)
        return response

    monkeypatch.setattr(service.requests, "post", post)
    box = [2, 3, 12, 10]
    candidate = manager.recognize_region(
        job_id, 1, "alice", 0, box, "corrected", "spotting"
    )["candidate"]
    assert candidate["spotting"]["rec_polys"][0] == [[2, 3], [12, 3], [12, 10], [2, 10]]
    assert manager.get_job(job_id, "alice")["revision"] == 0
    with pytest.raises(HTTPException) as wrong:
        manager.recognize_region(job_id, 1, "alice", 0, box, "original", "ocr")
    assert wrong.value.detail == "coordinate_space_mismatch"


def test_interruption_retry_retains_source_and_fences_old_attempt(
    workbench, monkeypatch
):
    manager, source = workbench
    job = manager.create_job(source, "x.png")
    lost = manager._claim()
    with service.SessionLocal.begin() as db:
        db.get(OcrJob, lost.id).lease_until = service.now() - timedelta(seconds=1)
    assert manager._claim() is None
    assert manager.get_job(job["job_id"])["error_code"] == "ocr_interrupted"
    assert manager.retry(lost.id, None)["status"] == "queued"
    with pytest.raises(service.OcrJobError):
        manager._progress(lost, status="succeeded")
    finish(manager, monkeypatch)
    assert manager.get_job(lost.id)["status"] == "succeeded"


def test_partial_failed_job_and_active_cleanup(workbench, monkeypatch):
    manager, source = workbench
    batch = manager.create_batch([(source, "scan.pdf", None, {})], "alice")
    with service.SessionLocal.begin() as db:
        db.get(OcrBatch, batch["batch_id"]).expires_at = service.now() - timedelta(
            minutes=10
        )
    assert manager.cleanup_expired(168) == 0
    with pytest.raises(HTTPException) as busy:
        manager.delete_batch(batch["batch_id"], "alice")
    assert busy.value.status_code == 409
    events = list(stream((1, 2)))[:2] + [
        {"event": "error", "error_code": "oom", "message": "page_2: OOM"}
    ]
    job_id = finish(manager, monkeypatch, events)
    assert manager.get_job(job_id, "alice")["error_code"] == "oom"
    assert (
        manager.get_result(job_id, "alice")["json_data"]["pages"][0]["page_number"] == 1
    )
    manager.delete_batch(batch["batch_id"], "alice")
    assert not (Path(service.settings.OCR_OUTPUT_DIR) / job_id).exists()
    assert manager.list_batches("alice") == []


def test_http_scoped_history_original_image_and_file_options(workbench, monkeypatch):
    manager, source = workbench
    app = FastAPI()
    app.include_router(ocr.router, prefix="/api")

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            headers = {"X-OCR-Browser-ID": "alice"}
            response = await client.post(
                "/api/ocr/jobs/batch",
                files=[("files", ("a.png", source.read_bytes(), "image/png"))],
                data={
                    "file_options": '[{"page_range":"1","options":{"image_ocr":true}}]'
                },
                headers=headers,
            )
            assert response.status_code == 200, response.text
            batch = response.json()
            job_id = finish(manager, monkeypatch)
            assert (await client.get("/api/ocr/batches", headers=headers)).json()[
                "items"
            ][0]["batch_id"] == batch["batch_id"]
            assert (
                await client.get("/api/ocr/jobs/" + job_id, headers=headers)
            ).json()["options"]["image_ocr"]
            assert (
                await client.get("/api/ocr/jobs/" + job_id + "/pages/1/image")
            ).status_code == 404
            assert (
                await client.get(
                    "/api/ocr/jobs/" + job_id + "/pages/1/image", headers=headers
                )
            ).headers["Content-Type"] == "image/png"
            monkeypatch.setattr(service.settings, "OCR_ENABLED", False)
            assert (
                await client.get(
                    "/api/ocr/jobs/" + job_id + "/result?view=original", headers=headers
                )
            ).status_code == 200
            assert (
                await client.post(
                    "/api/ocr/jobs/export/xlsx",
                    json={"job_ids": [job_id]},
                    headers=headers,
                )
            ).status_code == 200
            assert (
                await client.delete(
                    "/api/ocr/batches/" + batch["batch_id"], headers=headers
                )
            ).status_code == 204

    asyncio.run(scenario())


def test_preserve_glm_orphan_and_existing_paddle_block_ids(workbench):
    manager, source = workbench
    legacy_id = "1" * 32
    root = Path(service.settings.OCR_OUTPUT_DIR) / legacy_id
    root.mkdir(parents=True)
    (root / "result.md").write_text("历史识别", encoding="utf-8")
    ocr_review.atomic_json(
        root / "result.json", {"pages": [{"data": {"layout": [{"type": "text"}]}}]}
    )
    old = manager.get_result(legacy_id)
    assert old["markdown_text"] == "历史识别"
    assert old["json_data"]["pages"][0]["data"]["layout"]
    assert manager.get_job(legacy_id)["page_numbers"] == []
    assert not manager.list_batches("alice")
    original = page()
    for b in original["data"]["blocks"]:
        del b["id"], b["block_id"]
    modern_id = "2" * 32
    root = root.parent / modern_id
    root.mkdir()
    (root / "source.png").write_bytes(source.read_bytes())
    (root / "result.md").write_text("检测项", encoding="utf-8")
    ocr_review.atomic_json(root / "result.json", {"pages": [original]})
    blocks = manager.get_result(modern_id)["json_data"]["pages"][0]["data"]["blocks"]
    assert [b["id"] for b in blocks] == ["p1-b0", "p1-b1"]
    assert not manager.list_batches("alice")


def test_confirmed_group_keeps_source_page_ids_and_rejects_gaps(workbench, monkeypatch):
    manager, source = workbench
    manager.create_job(source, "source.pdf")
    events = list(stream((1, 2, 4)))
    groups = []
    for start, end in [(1, 2), (2, 4)]:
        groups.append(
            {
                "id": f"g{start}",
                "sources": [
                    {"page_number": n, "block_id": f"p{n}-b1"} for n in (start, end)
                ],
            }
        )
    events[-1]["document_structure"] = {
        "groups": groups,
        "headings": [{"page_number": 1, "block_id": "p1-b0", "level": 1}],
    }
    job_id = finish(manager, monkeypatch, events)
    assert not manager.get_result(job_id)["json_data"]["document_structure"][
        "accepted_groups"
    ]
    with pytest.raises(HTTPException):
        manager.save_structure(job_id, None, 0, ["g2"], [])
    accepted = manager.save_structure(
        job_id, None, 0, ["g1"], [{"page_number": 1, "block_id": "p1-b0", "level": 2}]
    )
    assert accepted["revision"] == 1
    live = manager.get_result(job_id)["json_data"]
    assert [p["page_number"] for p in live["pages"]] == [1, 2, 4]
    assert live["document_structure"]["accepted_groups"] == [groups[0]]
    assert live["document_structure"]["accepted_headings"][0]["level"] == 2
    # Removing a source table invalidates the accepted link, leaving the other original pages intact.
    manager.save_page(job_id, 1, None, 1, live["pages"][0]["data"]["blocks"][:1])
    assert not manager.get_result(job_id)["json_data"]["document_structure"][
        "accepted_groups"
    ]


def test_parallel_editors_never_overwrite_a_confirmed_change(workbench, monkeypatch):
    if service.settings.DATABASE_URL.startswith("sqlite"):
        pytest.skip("PostgreSQL row lock / CAS concurrency gate")
    manager, source = workbench
    manager.create_job(source, "source.png")
    job_id = finish(manager, monkeypatch)
    original = manager.get_result(job_id)["json_data"]["pages"][0]["data"]["blocks"]

    def attempt(name):
        updated = deepcopy(original)
        updated[0]["content"] = name
        try:
            return manager.save_page(job_id, 1, None, 0, updated)["revision"]
        except HTTPException as exc:
            assert exc.detail["current_revision"] == 1
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as threads:
        assert sorted(threads.map(attempt, ["先提交", "另一窗口"])) == [1, 409]
