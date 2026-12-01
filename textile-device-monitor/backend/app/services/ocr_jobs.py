from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from io import BytesIO
from itertools import groupby
from pathlib import Path
from threading import Event, Lock, Thread
from uuid import uuid4

import requests
from app.config import settings
from app.database import SessionLocal
from app.models import OcrBatch, OcrJob
from app.services import ocr_review as review
from app.services.ocr_review import issue
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

logger = logging.getLogger(__name__)
OPTIONS = {"orientation", "unwarp", "image_ocr", "merge_tables", "relevel_titles"}
REGION_MODES = {"ocr", "table", "formula", "chart", "seal", "spotting"}
LEASE_SECONDS = 45


def now():
    return datetime.now(UTC)


def utc(value):
    return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def browser_key(browser_id):
    if not browser_id:
        return None
    if not isinstance(browser_id, str) or len(browser_id) > 256:
        raise issue(400, "invalid_browser_id")
    return hashlib.sha256(browser_id.encode()).hexdigest()


def check_options(options):
    if (
        not isinstance(options, dict)
        or set(options) - OPTIONS
        or not all(type(v) is bool for v in options.values())
    ):
        raise issue(400, "invalid_ocr_options")
    return options


class OcrJobError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _extract_upstream_error(resp):
    message, code = (
        f"OCR service returned status {resp.status_code}",
        "ocr_inference_failed",
    )
    try:
        payload = resp.json()
    except ValueError:
        return code, resp.text or message
    if isinstance(payload, dict):
        message = str(
            payload.get("message")
            or payload.get("detail")
            or payload.get("error")
            or message
        )
        code = str(payload.get("error_code") or payload.get("error") or code)
    return code, message


def record_info(job, batch):
    return {
        "job_id": job.id,
        "batch_id": batch.id,
        "status": job.status,
        "original_filename": job.original_filename,
        "upload_index": job.upload_index,
        "created_at": utc(job.created_at),
        "started_at": utc(job.started_at),
        "finished_at": utc(job.finished_at),
        "expires_at": utc(batch.expires_at),
        "error_code": job.error_code,
        "error_message": job.error_message,
        "options": job.options,
        "page_range": job.page_range,
        "page_count": len(job.page_numbers),
        "page_numbers": job.page_numbers,
        "completed_pages": len(job.completed_numbers),
        "completed_page_numbers": job.completed_numbers,
        "current_page": next(
            (n for n in job.page_numbers if n not in job.completed_numbers), None
        )
        if job.status == "running"
        else None,
        "revision": job.revision,
        "queue_position": None,
    }


def raw_result(job):
    root = review.run_directory(job)
    if job.status == "succeeded" and (root / "result.json").is_file():
        return (root / "result.md").read_text(encoding="utf-8"), review.read_json(
            root / "result.json"
        )
    if job.completed_numbers:
        subset = [
            review.read_json(root / f"page-{n}.json") for n in job.completed_numbers
        ]
        return "\n\n".join(item["markdown"] for item in subset), {
            "pages": [item["page"] for item in subset]
        }
    raise issue(409, job.error_code or "job_not_completed")


def effective_result(job, raw=False):
    markdown, data = raw_result(job)
    edits = {} if raw else (job.review or {})
    if isinstance(data, dict) and isinstance(data.get("pages"), list):
        for page in data["pages"]:
            if (
                not isinstance(page, dict)
                or not isinstance(page.get("data"), dict)
                or "page_number" not in page
            ):
                continue
            if job.attempt == "." and isinstance(page["data"].get("blocks"), list):
                review.normalized_page(page)
            blocks = edits.get("pages", {}).get(str(page["page_number"]))
            if blocks is not None:
                page["data"]["blocks"] = blocks
        structure = data.get("document_structure", {}) or {}
        data["document_structure"] = {
            "suggestions": structure.get("suggestions", structure),
            "accepted_groups": edits.get("accepted_groups", []),
            "accepted_headings": edits.get("accepted_headings", []),
        }
    result = {
        "job_id": job.id,
        "revision": job.revision,
        "markdown_text": markdown,
        "json_data": data,
        "partial": job.status != "succeeded",
        "artifacts": {
            "md": {"filename": "result.md"},
            "json": {"filename": "result.json"},
        },
    }
    if edits:
        from app.services.ocr_exports import effective_markdown

        result["markdown_text"] = effective_markdown(
            result, review.source_path(job), review.corrected_paths(job)
        )
    return result


class OcrJobManager:
    def __init__(self):
        self._stop = Event()
        self._wake = Event()
        self._lock = Lock()
        self._workers = []

    def start(self):
        if not settings.OCR_ENABLED:
            return
        with self._lock:
            if self._workers:
                return
            self._stop.clear()
            for index in range(max(1, settings.OCR_MAX_CONCURRENT_JOBS)):
                worker = Thread(
                    target=self._worker_loop, name=f"ocr-{index}", daemon=True
                )
                self._workers.append(worker)
                worker.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        with self._lock:
            for thread in self._workers:
                thread.join(timeout=1)
            self._workers = [thread for thread in self._workers if thread.is_alive()]

    def create_batch(self, uploads, browser_id=None, note=None):
        stamp = now()
        batch = OcrBatch(
            id=uuid4().hex,
            browser_key=browser_key(browser_id),
            created_at=stamp,
            expires_at=stamp + timedelta(hours=settings.OCR_RETENTION_HOURS),
        )
        directories, jobs = [], []
        try:
            with SessionLocal.begin() as db:
                db.add(batch)
                db.flush()
                for index, (path, filename, page_range, options) in enumerate(
                    uploads, 1
                ):
                    job = OcrJob(
                        id=uuid4().hex,
                        batch_id=batch.id,
                        upload_index=index,
                        original_filename=filename,
                        status="queued",
                        page_range=page_range or None,
                        note=note or None,
                        options=check_options(options),
                        created_at=stamp,
                        revision=0,
                        review={},
                        attempt=uuid4().hex,
                        page_numbers=[],
                        completed_numbers=[],
                    )
                    root = review.directory(job)
                    root.mkdir(parents=True, exist_ok=False)
                    directories.append(root)
                    shutil.copyfile(path, review.source_path(job))
                    db.add(job)
                    jobs.append(record_info(job, batch))
                result = {
                    "batch_id": batch.id,
                    "created_at": stamp,
                    "expires_at": batch.expires_at,
                    "jobs": jobs,
                    "total": len(jobs),
                }
        except Exception:
            for root in directories:
                shutil.rmtree(root, ignore_errors=True)
            raise
        self.start()
        self._wake.set()
        return result

    def create_job(
        self,
        upload_path,
        original_filename,
        page_range=None,
        note=None,
        browser_id=None,
        options=None,
    ):
        return self.create_batch(
            [(upload_path, original_filename, page_range, options or {})],
            browser_id,
            note,
        )["jobs"][0]

    @staticmethod
    def _batch(db, batch_id, browser_id, *, shared=False):
        query = (
            select(OcrBatch).where(OcrBatch.id == batch_id).with_for_update(read=shared)
        )
        batch = db.scalar(query)
        if not batch or (
            batch.browser_key is not None
            and batch.browser_key != browser_key(browser_id)
        ):
            raise issue(404, "batch_not_found")
        if utc(batch.expires_at) < now() and not db.scalar(
            select(OcrJob.id)
            .where(
                OcrJob.batch_id == batch.id, OcrJob.status.in_(["queued", "running"])
            )
            .limit(1)
        ):
            raise issue(410, "ocr_expired")
        return batch

    @staticmethod
    def _import_legacy(db, job_id):
        # Pre-workbench outputs carry no owner or filename index. They can only be recovered by their original ID.
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            return None
        root = Path(settings.OCR_OUTPUT_DIR) / job_id
        if not (root / "result.md").is_file() or not (root / "result.json").is_file():
            return None
        source = next(iter(root.glob("source.*")), None)
        stamp = datetime.fromtimestamp((root / "result.json").stat().st_mtime, UTC)
        batch = OcrBatch(
            id=job_id,
            browser_key=None,
            created_at=stamp,
            expires_at=stamp + timedelta(hours=settings.OCR_RETENTION_HOURS),
        )
        if batch.expires_at <= now():
            raise issue(410, "ocr_expired")
        job = OcrJob(
            id=job_id,
            batch_id=job_id,
            upload_index=1,
            original_filename=source.name if source else "source",
            status="succeeded",
            options={},
            created_at=stamp,
            finished_at=stamp,
            attempt=".",
            page_numbers=[],
            completed_numbers=[],
            revision=0,
            review={},
        )
        data = review.read_json(root / "result.json")
        if isinstance(data, dict):
            for p in data.get("pages", []) or []:
                if (
                    isinstance(p, dict)
                    and isinstance(p.get("data"), dict)
                    and isinstance(p["data"].get("blocks"), list)
                    and p.get("page_number")
                ):
                    review.store_page(job, p, "", None)
                    job.page_numbers = [*job.page_numbers, p["page_number"]]
            job.completed_numbers = list(job.page_numbers)
        db.add(batch)
        db.flush()
        db.add(job)
        db.flush()
        return job

    def _job(self, db, job_id, browser_id, *, writing=False):
        job = db.get(OcrJob, job_id)
        if not job:
            try:
                with db.begin_nested():
                    job = self._import_legacy(db, job_id)
            except IntegrityError:
                # Two tabs can first reopen the same pre-workbench ID at once.
                job = db.get(OcrJob, job_id)
                if job is None:
                    raise
        if not job:
            raise issue(404, "job_not_found")
        batch = self._batch(db, job.batch_id, browser_id, shared=not writing)
        if writing:
            db.refresh(job)
        return job, batch

    def get_job(self, job_id, browser_id=None):
        with SessionLocal.begin() as db:
            job, batch = self._job(db, job_id, browser_id)
            info = record_info(job, batch)
            if job.status == "queued":
                info["queue_position"] = (
                    db.scalar(
                        select(func.count())
                        .select_from(OcrJob)
                        .where(
                            OcrJob.status == "queued",
                            or_(
                                OcrJob.created_at < job.created_at,
                                and_(
                                    OcrJob.created_at == job.created_at,
                                    OcrJob.batch_id == job.batch_id,
                                    OcrJob.upload_index < job.upload_index,
                                ),
                            ),
                        )
                    )
                    + 1
                )
            return info

    @staticmethod
    def _batch_info(batch, jobs):
        return {
            "batch_id": batch.id,
            "created_at": utc(batch.created_at),
            "expires_at": utc(batch.expires_at),
            "jobs": [record_info(job, batch) for job in jobs],
            "total": len(jobs),
        }

    def list_batches(self, browser_id):
        if not browser_id:
            return []
        active = (
            select(OcrJob.id)
            .where(
                OcrJob.batch_id == OcrBatch.id, OcrJob.status.in_(["queued", "running"])
            )
            .correlate(OcrBatch)
            .exists()
        )
        with SessionLocal() as db:
            rows = db.execute(
                select(OcrBatch, OcrJob)
                .join(OcrJob, OcrJob.batch_id == OcrBatch.id)
                .where(
                    OcrBatch.browser_key == browser_key(browser_id),
                    or_(OcrBatch.expires_at > now(), active),
                )
                .order_by(OcrBatch.created_at.desc(), OcrBatch.id, OcrJob.upload_index)
            )
            return [
                self._batch_info(batch, [job for _, job in owned])
                for batch, owned in groupby(rows, key=lambda row: row[0])
            ]

    def get_batch(self, batch_id, browser_id):
        with SessionLocal.begin() as db:
            batch = self._batch(db, batch_id, browser_id, shared=True)
            jobs = db.scalars(
                select(OcrJob)
                .where(OcrJob.batch_id == batch_id)
                .order_by(OcrJob.upload_index)
            ).all()
            return self._batch_info(batch, jobs)

    def get_result(self, job_id, browser_id=None, raw=False):
        with SessionLocal.begin() as db:
            job, _ = self._job(db, job_id, browser_id)
            return effective_result(job, raw)

    def page_image(self, job_id, number, space, browser_id):
        with SessionLocal.begin() as db:
            job, _ = self._job(db, job_id, browser_id)
            image, _ = review.render_page(job, number, space)
            with image, BytesIO() as output:
                image.save(output, "PNG")
                return output.getvalue()

    @staticmethod
    def _editable(job, expected):
        if job.status != "succeeded":
            raise issue(409, "job_not_completed")
        if expected != job.revision:
            raise issue(409, "edit_version_conflict", current_revision=job.revision)

    def _save(self, db, job, batch, expected, edits):
        revision = expected + 1
        changed = db.execute(
            update(OcrJob)
            .where(OcrJob.id == job.id, OcrJob.revision == expected)
            .values(review=edits, revision=revision)
        ).rowcount
        if changed != 1:
            db.refresh(job)
            raise issue(409, "edit_version_conflict", current_revision=job.revision)
        batch.expires_at = now() + timedelta(hours=settings.OCR_RETENTION_HOURS)
        return revision

    def save_page(self, job_id, number, browser_id, expected, blocks):
        with SessionLocal.begin() as db:
            job, batch = self._job(db, job_id, browser_id, writing=True)
            self._editable(job, expected)
            page = review.get_page(job, number)
            new_blocks = review.edited_blocks(page, blocks)
            edits = deepcopy(job.review)
            edits.setdefault("pages", {})[str(number)] = new_blocks
            live_ids = {b["id"] for b in new_blocks}
            for key in ("accepted_groups", "accepted_headings"):
                if key in edits:
                    edits[key] = [
                        v
                        for v in edits[key]
                        if all(
                            s["page_number"] != number or s["block_id"] in live_ids
                            for s in v.get("sources", [v])
                        )
                    ]
            revision = self._save(db, job, batch, expected, edits)
            page["data"]["blocks"] = new_blocks
            return {"revision": revision, "page": page}

    def save_structure(self, job_id, browser_id, expected, groups, headings):
        with SessionLocal.begin() as db:
            job, batch = self._job(db, job_id, browser_id, writing=True)
            self._editable(job, expected)
            _, data = raw_result(job)
            suggestions = (
                data.get("document_structure", {}) if isinstance(data, dict) else {}
            )
            suggestions = suggestions.get("suggestions", suggestions)
            by_id = {g["id"]: g for g in suggestions.get("groups", [])}
            blocks = {
                (n, b["id"]): b
                for n in job.completed_numbers
                for b in review.get_page(job, n)["data"]["blocks"]
            }
            accepted = []
            used = set()
            for group_id in groups:
                if group_id not in by_id:
                    raise issue(400, "invalid_group")
                group = by_id[group_id]
                sources = group.get("sources", [])
                pages = [s["page_number"] for s in sources]
                if len(pages) < 2 or pages != list(range(pages[0], pages[-1] + 1)):
                    raise issue(400, "invalid_group")
                for s in sources:
                    key = (s["page_number"], s["block_id"])
                    if key in used or blocks.get(key, {}).get("label") != "table":
                        raise issue(400, "invalid_group")
                    used.add(key)
                accepted.append(group)
            levels = []
            for h in headings:
                key = (h.get("page_number"), h.get("block_id"))
                if (
                    key in used
                    or key not in blocks
                    or type(h.get("level")) is not int
                    or not 1 <= h["level"] <= 9
                ):
                    raise issue(400, "invalid_heading")
                used.add(key)
                levels.append(
                    {"page_number": key[0], "block_id": key[1], "level": h["level"]}
                )
            edits = {
                **job.review,
                "accepted_groups": accepted,
                "accepted_headings": levels,
            }
            return {
                "revision": self._save(db, job, batch, expected, edits),
                "document_structure": {
                    "suggestions": suggestions,
                    "accepted_groups": accepted,
                    "accepted_headings": levels,
                },
            }

    def recognize_region(self, job_id, number, browser_id, expected, box, space, mode):
        if mode not in REGION_MODES:
            raise issue(400, "invalid_region_mode")
        with SessionLocal.begin() as db:
            job, _ = self._job(db, job_id, browser_id)
            self._editable(job, expected)
            page = review.get_page(job, number)
            data = page["data"]
            content, transform = review.region_image(
                job, page, box, space or data.get("coordinate_space", "original")
            )
        try:
            with requests.post(
                settings.OCR_SERVICE_URL.rstrip("/") + "/v1/ocr/region",
                files={"file": ("region.png", content, "image/png")},
                data={"mode": mode},
                timeout=settings.OCR_JOB_TIMEOUT_SECONDS,
            ) as res:
                if not res.ok:
                    code, message = _extract_upstream_error(res)
                    raise issue(res.status_code, code, message=message)
                candidate = res.json()
        except requests.RequestException as exc:
            raise issue(503, "ocr_service_unreachable") from exc
        with SessionLocal.begin() as db:
            job, _ = self._job(db, job_id, browser_id)
            self._editable(job, expected)
        candidate["bbox_2d"] = box
        if candidate.get("spotting"):
            candidate["spotting"] = review.map_spotting(
                candidate["spotting"], transform, (data["width"], data["height"])
            )
        return {"candidate": candidate, "revision": expected}

    def _claim(self):
        with SessionLocal.begin() as db:
            stamp = now()
            db.execute(
                update(OcrJob)
                .where(OcrJob.status == "running", OcrJob.lease_until < stamp)
                .values(
                    status="failed",
                    error_code="ocr_interrupted",
                    error_message="服务已中断，可重新识别",
                    finished_at=stamp,
                )
            )
            job = db.scalar(
                select(OcrJob)
                .where(OcrJob.status == "queued")
                .order_by(OcrJob.created_at, OcrJob.batch_id, OcrJob.upload_index)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            claimed = db.execute(
                update(OcrJob)
                .where(OcrJob.id == job.id, OcrJob.status == "queued")
                .values(
                    status="running",
                    started_at=stamp,
                    lease_until=stamp + timedelta(seconds=LEASE_SECONDS),
                )
            ).rowcount
            if not claimed:
                return None
            db.flush()
            db.expunge(job)
            return job

    def _worker_loop(self):
        while not self._stop.is_set():
            try:
                job = self._claim()
                if job:
                    self._run_job(job)
                    continue
            except Exception:
                logger.exception("Could not dispatch OCR job")
            self._wake.wait(2)
            self._wake.clear()

    @staticmethod
    def _progress(job, **fields):
        with SessionLocal.begin() as db:
            terminal = fields.get("status") in ("succeeded", "failed")
            batch = (
                db.scalar(
                    select(OcrBatch)
                    .where(OcrBatch.id == job.batch_id)
                    .with_for_update()
                )
                if terminal
                else None
            )
            changed = db.execute(
                update(OcrJob)
                .where(
                    OcrJob.id == job.id,
                    OcrJob.attempt == job.attempt,
                    OcrJob.status == "running",
                )
                .values(**fields)
            ).rowcount
            if changed and batch is not None:
                batch.expires_at = now() + timedelta(hours=settings.OCR_RETENTION_HOURS)
        if changed != 1:
            raise OcrJobError("ocr_interrupted", "任务已停止")

    @contextmanager
    def _lease(self, job):
        finished = Event()

        def refresh():
            while not finished.wait(10):
                try:
                    self._progress(
                        job, lease_until=now() + timedelta(seconds=LEASE_SECONDS)
                    )
                except (SQLAlchemyError, OcrJobError):
                    logger.warning("Could not renew lease for OCR job %s", job.id)
                    return

        thread = Thread(target=refresh, daemon=True, name="ocr-lease")
        thread.start()
        try:
            yield
        finally:
            finished.set()
            thread.join(timeout=1)

    def _events(self, job):
        data = {"output_format": "md_json", "options": json.dumps(job.options)}
        if job.page_range:
            data["page_range"] = job.page_range
        if job.note:
            data["note"] = job.note
        base = settings.OCR_SERVICE_URL.rstrip("/")
        with review.source_path(job).open("rb") as input_file:
            files = {"file": (job.original_filename, input_file)}
            with requests.post(
                base + "/v1/ocr/parse-stream",
                files=files,
                data=data,
                stream=True,
                timeout=settings.OCR_JOB_TIMEOUT_SECONDS,
            ) as response:
                if response.status_code not in (404, 405):
                    if not response.ok:
                        raise OcrJobError(*_extract_upstream_error(response))
                    for line in response.iter_lines(chunk_size=8192):
                        if line.strip():
                            yield json.loads(line)
                    return
            # A separately configured older adapter may only expose the original parse endpoint.
            if any(job.options.values()):
                raise OcrJobError(
                    "ocr_capability_unavailable", "当前适配服务只支持标准识别"
                )
            input_file.seek(0)
            with requests.post(
                base + "/v1/ocr/parse",
                files=files,
                data=data,
                timeout=settings.OCR_JOB_TIMEOUT_SECONDS,
            ) as response:
                if not response.ok:
                    raise OcrJobError(*_extract_upstream_error(response))
                yield {"event": "legacy", "payload": response.json()}

    def _run_job(self, job):
        try:
            with self._lease(job):
                markdown = []
                pages = []
                numbers = []
                completed = []
                structure = {}
                done = False
                legacy = None
                for event in self._events(job):
                    kind = event.get("event")
                    if kind == "start":
                        numbers = event["page_numbers"]
                        if (
                            not isinstance(numbers, list)
                            or not numbers
                            or any(type(v) is not int or v < 1 for v in numbers)
                            or len(set(numbers)) != len(numbers)
                        ):
                            raise ValueError("invalid OCR page list")
                        self._progress(job, page_numbers=numbers)
                    elif kind == "page":
                        page = event["page"]
                        if (
                            len(completed) >= len(numbers)
                            or page.get("page_number") != numbers[len(completed)]
                        ):
                            raise ValueError("unexpected OCR page")
                        page_md = event.get("markdown_text", "")
                        number = review.store_page(
                            job, page, page_md, event.get("corrected_image")
                        )
                        completed.append(number)
                        pages.append(page)
                        markdown.append(page_md)
                        self._progress(job, completed_numbers=list(completed))
                    elif kind == "error":
                        raise OcrJobError(
                            event.get("error_code", "ocr_inference_failed"),
                            event.get("message", "识别失败"),
                        )
                    elif kind == "legacy":
                        legacy = event["payload"]
                        raw = legacy.get("json_data", legacy.get("json", {}))
                        if isinstance(raw, dict) and isinstance(raw.get("pages"), list):
                            for page in raw["pages"]:
                                if isinstance(page.get("data"), dict) and isinstance(
                                    page["data"].get("blocks"), list
                                ):
                                    number = review.store_page(job, page, "", None)
                                    numbers.append(number)
                                    completed.append(number)
                        done = True
                    elif kind == "done":
                        structure = event.get("document_structure", {}) or {}
                        done = bool(numbers) and numbers == completed
                if not done:
                    raise OcrJobError("ocr_interrupted", "识别流提前结束，可重新识别")
                if legacy is not None:
                    text = legacy.get("markdown_text", legacy.get("markdown", ""))
                    output = legacy.get("json_data", legacy.get("json", {}))
                else:
                    text = "\n\n".join(part for part in markdown if part)
                    output = {"pages": pages, "document_structure": structure}
                root = review.run_directory(job)
                review.atomic_bytes(root / "result.md", str(text).encode())
                review.atomic_json(root / "result.json", output)
                self._progress(
                    job,
                    status="succeeded",
                    completed_numbers=completed,
                    page_numbers=numbers,
                    lease_until=None,
                    finished_at=now(),
                )
        except Exception as exc:
            if isinstance(exc, OcrJobError):
                code = exc.code
            elif isinstance(exc, requests.Timeout):
                code = "ocr_timeout"
            elif isinstance(exc, requests.RequestException):
                code = "ocr_service_unreachable"
            else:
                code = "ocr_inference_failed"
                logger.exception("OCR job %s failed", job.id)
            try:
                self._progress(
                    job,
                    status="failed",
                    error_code=code,
                    error_message=str(exc)[:1500],
                    lease_until=None,
                    finished_at=now(),
                )
            except OcrJobError:
                pass  # An interrupted attempt may finish after its replacement.

    def retry(self, job_id, browser_id):
        with SessionLocal.begin() as db:
            job, batch = self._job(db, job_id, browser_id)
            if job.status != "failed" or not review.source_path(job).is_file():
                raise issue(409, "job_not_retryable")
            result = db.execute(
                update(OcrJob)
                .where(OcrJob.id == job.id, OcrJob.status == "failed")
                .values(
                    status="queued",
                    attempt=uuid4().hex,
                    page_numbers=[],
                    completed_numbers=[],
                    review={},
                    started_at=None,
                    finished_at=None,
                    error_code=None,
                    error_message=None,
                    lease_until=None,
                )
            )
            if result.rowcount != 1:
                raise issue(409, "job_not_retryable")
            db.refresh(job)
            info = record_info(job, batch)
        self.start()
        self._wake.set()
        return info

    def export(self, kind, ids, browser_id=None, revisions=None, raw=False):
        from app.services.ocr_exports import write_export

        if not ids or len(set(ids)) != len(ids) or len(ids) > 100:
            raise issue(400, "empty_job_ids" if not ids else "invalid_job_ids")
        if kind not in ("md", "json", "xlsx", "docx"):
            raise issue(400, "invalid_artifact_kind")
        with SessionLocal.begin() as db:
            entries = []
            for job_id in ids:
                job, batch = self._job(db, job_id, browser_id)
                if job.status != "succeeded":
                    raise issue(409, "job_not_completed")
                if (
                    revisions
                    and job_id in revisions
                    and revisions[job_id] != job.revision
                ):
                    raise issue(
                        409, "edit_version_conflict", current_revision=job.revision
                    )
                meta = record_info(job, batch)
                meta["corrected_paths"] = review.corrected_paths(job)
                result = effective_result(job, raw)
                source = review.source_path(job)
                if job.attempt == "." and source.suffix.lower() == ".pdf":
                    # An old unindexed PDF could contain only the result of original page 3.
                    # Never guess a source page when its original selection is unknown.
                    data = result["json_data"]
                    pages = data.get("pages") if isinstance(data, dict) else None
                    if not pages or not all(
                        isinstance(p, dict) and p.get("page_number") for p in pages
                    ):
                        source = None
                entries.append((meta, result, source))
            return write_export(
                kind, entries, Path(settings.OCR_OUTPUT_DIR) / "_exports"
            )

    def export_jobs_docx(self, job_ids):
        return self.export("docx", job_ids)

    @staticmethod
    def _remove(db, batch):
        jobs = db.scalars(
            select(OcrJob).where(OcrJob.batch_id == batch.id).with_for_update()
        ).all()
        if any(job.status in ("queued", "running") for job in jobs):
            raise issue(409, "batch_busy")
        paths = [review.directory(job) for job in jobs]
        for job in jobs:
            db.delete(job)
        db.flush()
        db.delete(batch)
        return paths

    def delete_batch(self, batch_id, browser_id):
        with SessionLocal.begin() as db:
            batch = self._batch(db, batch_id, browser_id)
            paths = self._remove(db, batch)
        for path in paths:
            shutil.rmtree(path, ignore_errors=True)

    def cleanup_expired(self, retention_hours):
        paths = []
        with SessionLocal.begin() as db:
            batches = db.scalars(
                select(OcrBatch)
                .where(OcrBatch.expires_at <= now())
                .with_for_update(skip_locked=True)
            ).all()
            for batch in batches:
                if db.scalar(
                    select(OcrJob.id)
                    .where(
                        OcrJob.batch_id == batch.id,
                        OcrJob.status.in_(["queued", "running"]),
                    )
                    .limit(1)
                ):
                    continue
                paths.extend(self._remove(db, batch))
        for path in paths:
            shutil.rmtree(path, ignore_errors=True)
        root = Path(settings.OCR_OUTPUT_DIR)
        cutoff = (now() - timedelta(hours=retention_hours)).timestamp()
        # Exports are also removed after the HTTP response. Reap interrupted sends and pre-workbench directories.
        for output in (root / "_exports").glob("*"):
            if output.is_file() and output.stat().st_mtime < cutoff:
                output.unlink(missing_ok=True)
        with SessionLocal() as db:
            for output in root.glob("*/result.json"):
                job_id = output.parent.name
                if (
                    re.fullmatch("[0-9a-f]{32}", job_id)
                    and output.stat().st_mtime < cutoff
                    and db.get(OcrJob, job_id) is None
                ):
                    shutil.rmtree(output.parent, ignore_errors=True)
        return len(paths)


ocr_job_manager = OcrJobManager()


def cleanup_expired_ocr_jobs(retention_hours):
    return ocr_job_manager.cleanup_expired(retention_hours)
