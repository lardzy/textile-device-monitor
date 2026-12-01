"""Exercise the monitor's OCR API, or score saved results without any network access.

Offline input: {"batch": {"inspection.png": <result>, ...}, "selected": <PDF page 3 result>}.
Each result may be a GET /result response or the downloaded JSON artifact.
"""
import argparse
import json
import math
import mimetypes
import time
import unicodedata
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZipFile

SAMPLES = Path(__file__).resolve().parent / "samples"
BATCH = ("inspection.png", "merged-table.png", "scan.pdf", "tilted-sign.jpg")
EXPECTED_TABLE = [
    ["试样测量记录"], ["试样编号", "长度", "温度"],
    ["A-01", "1.25 mm", "20.5 ℃"], ["B-02", "3.08 mm", "21.0 ℃"],
]


def normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def edit_distance(reference, actual):
    row = list(range(len(actual) + 1))
    for i, ref_char in enumerate(reference, 1):
        previous, row = row, [i]
        for j, char in enumerate(actual, 1):
            row.append(min(row[-1] + 1, previous[j] + 1, previous[j - 1] + (ref_char != char)))
    return row[-1]


class TableHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []
        self.rows = []
        self.spans = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.rows.append([])
            self.spans.append([])
        elif tag in ("td", "th") and self.rows:
            self.cell = []
            self.rows[-1].append(self.cell)
            self.spans[-1].append(dict(attrs).get("colspan", "1"))

    def handle_data(self, data):
        self.text.append(data)
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ("th", "td", "tr"):
            self.cell = None


def table_report(rows, spans):
    missing = []
    for y, expected_row in enumerate(EXPECTED_TABLE):
        for x, expected in enumerate(expected_row):
            actual = rows[y][x] if y < len(rows) and x < len(rows[y]) else ""
            if normalize(actual) != normalize(expected):
                missing.append({"row": y + 1, "column": x + 1, "expected": expected, "actual": actual})
    return {
        "rows": rows, "colspans": spans,
        "correct_shape": spans == [["3"], ["1", "1", "1"], ["1", "1", "1"], ["1", "1", "1"]],
        "cell_mismatches": missing,
    }


def score_results(batch, selected):
    """Score local JSON results. The page-range rerun is reported separately from the corpus."""
    truth = json.loads((SAMPLES / "truth.json").read_text(encoding="utf-8"))
    errors = []
    report = {
        "method": "CER = sum(Levenshtein edits) / sum(reference characters); Unicode NFKC, ignore whitespace, case-sensitive. HTML table cells in reading order.",
        "received_order": list(batch), "errors": errors,
    }
    for group, results in (("batch", [(f, batch.get(f), list(range(1, len(truth[f]) + 1))) for f in BATCH]),
                           ("selected", [("scan.pdf", selected, [3])])):
        scores = []
        for name, result, expected_numbers in results:
            result = result or {}
            pages = result.get("json_data", result).get("pages", [])
            numbers = [p.get("page_number") for p in pages]
            if numbers != expected_numbers:
                errors.append(f"{group}/{name}: expected pages {expected_numbers}, received {numbers}")
            for number in expected_numbers:
                reference = truth[name][number - 1]
                page = next((p for p in pages if p.get("page_number") == number), {})
                parts, tables = [], []
                for block in page.get("data", {}).get("blocks", []):
                    content = block.get("content") or ""
                    if block.get("label") == "table" or "<table" in content.lower():
                        parser = TableHTML()
                        parser.feed(content)
                        parser.close()
                        parts.extend(parser.text)
                        tables.append(table_report([["".join(c) for c in row] for row in parser.rows], parser.spans))
                    else:
                        parts.append(content)
                text = "".join(parts)
                actual, ref = normalize(text), normalize(reference["text"])
                fields = reference["fields"]
                hits = [f for f in fields if normalize(f) in actual]
                edits = edit_distance(ref, actual)
                seconds = page.get("processing_seconds")
                if page and (type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0):
                    errors.append(f"{group}/{name} page {number}: invalid processing_seconds")
                score = {
                    "file": name, "page_number": number, "name": reference["name"],
                    "processing_seconds": seconds, "recognized_text": text,
                    "reference_chars": len(ref), "edits": edits, "cer": edits / len(ref),
                    "field_hits": hits, "missing_fields": [f for f in fields if f not in hits],
                }
                if name == "merged-table.png":
                    score["tables"] = tables
                    if not any(t["correct_shape"] for t in tables):
                        errors.append(f"{group}/{name}: expected 4 rows and 3 columns with merged first row")
                scores.append(score)
        ref_chars = sum(s["reference_chars"] for s in scores)
        edits = sum(s["edits"] for s in scores)
        hits = sum(len(s["field_hits"]) for s in scores)
        fields = hits + sum(len(s["missing_fields"]) for s in scores)
        report[group] = {
            "page_scores": scores, "reference_chars": ref_chars, "edits": edits, "cer": edits / ref_chars,
            "field_hits": hits, "field_count": fields, "field_hit_rate": hits / fields,
        }
    return report


def inspect_docx(raw):
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with ZipFile(BytesIO(raw)) as document:
        xml = ET.fromstring(document.read("word/document.xml"))
        pictures = [name for name in document.namelist() if name.startswith("word/media/")]
    tables = []
    for table in xml.iter(ns + "tbl"):
        rows, spans = [], []
        for row in table.findall(ns + "tr"):
            cells = row.findall(ns + "tc")
            rows.append(["".join(t.text or "" for t in c.iter(ns + "t")) for c in cells])
            spans.append([span.get(ns + "val") if (span := c.find(f"{ns}tcPr/{ns}gridSpan")) is not None else "1" for c in cells])
        tables.append(table_report(rows, spans))
    return {"bytes": len(raw), "pictures": pictures, "tables": tables,
            "text": "".join(t.text or "" for t in xml.iter(ns + "t"))}


def upload_form(names, field, page_range=None):
    boundary = uuid4().hex
    parts = []
    for name in names:
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        parts.extend([f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{name}\"\r\nContent-Type: {mime}\r\n\r\n".encode(),
                      (SAMPLES / name).read_bytes(), b"\r\n"])
    if page_range:
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"page_range\"\r\n\r\n{page_range}\r\n".encode())
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), "multipart/form-data; boundary=" + boundary


def run_api(origin, timeout, artifact_dir):
    base = origin.rstrip("/") + "/api/ocr"

    def request(path, data=None, content_type=None):
        req = Request(base + path, data=data, headers={"Content-Type": content_type} if content_type else {})
        # Polling and artifact reads can resume across a gateway restart. An upload
        # may already have created a job even when its response connection closes.
        attempts = 5 if data is None else 1
        for attempt in range(1, attempts + 1):
            try:
                with urlopen(req, timeout=60) as response:
                    return response.read()
            except HTTPError as err:
                if err.code not in {502, 503, 504} or attempt == attempts:
                    raise RuntimeError(f"{path}: HTTP {err.code} {err.read().decode(errors='replace')[:300]}") from err
                err.close()
            except (URLError, ConnectionError, TimeoutError):
                if attempt == attempts:
                    raise
            time.sleep(attempt)

    errors, jobs, downloads, batch = [], [], {}, {}
    selected = None
    for group in ("batch", "selected"):
        output_dir = artifact_dir / group
        output_dir.mkdir(parents=True, exist_ok=True)
        try:
            if group == "batch":
                submitted = json.loads(request("/jobs/batch", *upload_form(BATCH, "files")))["jobs"]
                names = [job["original_filename"] for job in submitted]
                indices = [job["upload_index"] for job in submitted]
                if names != list(BATCH) or indices != list(range(1, len(BATCH) + 1)):
                    errors.append("batch: server returned unexpected upload order or indices")
            else:
                submitted = [json.loads(request("/jobs", *upload_form(["scan.pdf"], "file", "3")))]
        except Exception as exc:
            errors.append(f"{group} submission: {exc}")
            continue
        succeeded = []
        for job in submitted:
            name, job_id = job["original_filename"], job["job_id"]
            key = f"{group}/{name}"
            path = "/jobs/" + job_id
            status = dict(job, group=group)
            jobs.append(status)
            try:
                deadline = time.monotonic() + timeout
                while True:
                    status.update(json.loads(request(path)))
                    if status["status"] == "succeeded":
                        succeeded.append(job_id)
                        break
                    if status["status"] == "failed":
                        raise RuntimeError(f"{status.get('error_code')}: {status.get('error_message')}")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("timed out waiting for job")
                    time.sleep(1)
                result = json.loads(request(path + "/result"))
                if group == "batch":
                    batch[name] = result
                else:
                    selected = result
                md = request(path + "/artifacts/md")
                artifact = request(path + "/artifacts/json")
                stem = Path(name).name
                (output_dir / (stem + ".md")).write_bytes(md)
                (output_dir / (stem + ".json")).write_bytes(artifact)
                downloads[key] = {"md_bytes": len(md), "json_bytes": len(artifact)}
                if not md.strip() or md.decode("utf-8") != result["markdown_text"] or json.loads(artifact) != result["json_data"]:
                    errors.append(f"{key}: downloaded artifacts are empty or differ from job result")
            except Exception as exc:
                errors.append(f"{key} ({job_id}): {exc}")
        if succeeded and len(succeeded) == len(submitted):
            try:
                payload = json.dumps({"job_ids": succeeded}).encode()
                raw = request("/jobs/export/docx", payload, "application/json")
                (output_dir / "export.docx").write_bytes(raw)
                docx = inspect_docx(raw)
                downloads[group + ".docx"] = docx
                if not docx["text"].strip() or (group == "batch" and not any(t["correct_shape"] for t in docx["tables"])):
                    errors.append(f"{group}: empty DOCX or missing editable merged table")
            except Exception as exc:
                errors.append(f"{group} DOCX: {exc}")
    report = score_results(batch, selected)
    report["errors"].extend(errors)
    report.update(jobs=jobs, downloads=downloads, artifact_dir=str(artifact_dir))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--url", help="Web or backend origin, e.g. http://127.0.0.1:8000")
    mode.add_argument("--score-export", type=Path, help="Offline JSON with batch and selected results")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=3600, help="Per-job wait limit in seconds")
    args = parser.parse_args()
    try:
        if args.score_export:
            data = json.loads(args.score_export.read_text(encoding="utf-8"))
            report = score_results(data["batch"], data["selected"])
        else:
            artifact_dir = args.output.parent / (args.output.stem + "-artifacts")
            report = run_api(args.url, args.timeout, artifact_dir)
    except Exception as exc:
        report = {"errors": [str(exc)]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if "batch" in report:
        summary = report["batch"]
        print(f"Batch CER {summary['cer']:.2%}; fields {summary['field_hits']}/{summary['field_count']}.")
    print(f"Report: {args.output}; structural or API errors: {len(report['errors'])}")
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
