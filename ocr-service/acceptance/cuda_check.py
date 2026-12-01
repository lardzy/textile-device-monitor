"""Measure the OCR benchmark alone and while real area-infer requests are running."""

import argparse
import base64
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import select
import subprocess
import sys
import threading
import time


HERE = Path(__file__).resolve().parent


def output(*argv):
    return subprocess.check_output(argv, text=True, timeout=15, stderr=subprocess.STDOUT).strip()


def gpu_sample():
    query = ["nvidia-smi", "--format=csv,noheader,nounits"]
    cards = list(csv.reader(output(*query, "--query-gpu=uuid,name,memory.total,memory.used,utilization.gpu").splitlines(),
                            skipinitialspace=True))
    if len(cards) != 1 or not 7500 <= int(cards[0][2]) <= 8300:
        raise ValueError(f"requires one NVIDIA card with approximately 8192 MiB, found {cards}")
    uuid, name, total, used, utilization = cards[0]
    compute = output(*query, "--query-compute-apps=gpu_uuid,pid,used_gpu_memory")
    pids = {}
    for process in csv.reader(compute.splitlines(), skipinitialspace=True):
        if process[0] == uuid:
            pids[int(process[1])] = int(process[2])
    return {"time": time.time(), "uuid": uuid, "name": name, "total_mib": int(total),
            "used_mib": int(used), "gpu_percent": int(utilization), "compute_mib": pids}


def container_pids(container):
    return {int(pid) for pid in output("docker", "top", container, "-eo", "pid").split() if pid.isdecimal()}


def gpu_evidence(samples, ocr_pids, area_pids=None):
    errors = []
    if not samples:
        return ["No NVIDIA samples"]
    for owner, pids in [("OCR", ocr_pids), ("area", area_pids)]:
        if pids is not None and not any(
            used > 0 for sample in samples for pid, used in sample["compute_mib"].items() if pid in pids
        ):
            errors.append(f"No GPU process with allocated memory mapped to {owner} container")
    if not any(sample["gpu_percent"] > 0 for sample in samples):
        errors.append("No active GPU utilization observed")
    if any(set(sample["compute_mib"]) - ocr_pids - (area_pids or set()) for sample in samples):
        errors.append("Other GPU compute processes were present during the scenario")
    return errors


def benchmark(args, name, ocr_pids, area_pids=None):
    report_path = args.output_dir / f"{name}-benchmark.json"
    started = time.time()
    samples = []
    failures = []
    stop = threading.Event()

    def sample():
        try:
            while not stop.is_set():
                snapshot = gpu_sample()
                # Router loads a separate inference process lazily on the first request.
                if set(snapshot["compute_mib"]) - ocr_pids - (area_pids or set()):
                    ocr_pids.update(container_pids(args.ocr_container))
                    if area_pids is not None:
                        area_pids.update(container_pids(args.area_container))
                samples.append(snapshot)
                stop.wait(args.interval)
        except Exception as exc:
            failures.append(f"GPU sampling failed: {exc}")

    monitor = threading.Thread(target=sample)
    monitor.start()
    try:
        with (args.output_dir / f"{name}.log").open("w") as log:
            run = subprocess.run([sys.executable, str(HERE / "benchmark.py"), "--url", args.url,
                                  "--output", str(report_path)], stdout=log, stderr=subprocess.STDOUT,
                                 timeout=args.timeout)
            code = run.returncode
    except subprocess.TimeoutExpired:
        code = 124
    finally:
        stop.set()
        monitor.join()
    if code:
        failures.append(f"benchmark exited {code}")
    try:
        report = json.loads(report_path.read_text())
        jobs = report.get("jobs", [])
        if report.get("errors") or not jobs or any(job.get("status") != "succeeded" for job in jobs):
            failures.append("OCR benchmark reported failures or missing successful jobs")
    except (OSError, ValueError) as exc:
        failures.append(f"invalid benchmark report: {exc}")
    failures.extend(gpu_evidence(samples, ocr_pids, area_pids))
    return {"benchmark_exit_code": code, "started_at": started, "seconds": round(time.time() - started, 3),
            "peak_sampled_mib": max((s["used_mib"] for s in samples), default=None),
            "ocr_pids": sorted(ocr_pids), "area_pids": sorted(area_pids or set()), "samples": samples, "errors": failures}


def concurrent(args, ocr_pids):
    payload = {"model_name": args.model_name, "model_file": args.model_file, "class_mapping_version": 1,
               "image_bytes_b64": base64.b64encode(args.area_image.read_bytes()).decode()}
    options = {"area_url": args.area_url, "slots_url": args.slots_url, "area_payload": payload}
    helper = (HERE / "cuda_area_probe.py").read_text()
    started = time.time()
    with (args.output_dir / "area-probe.log").open("w") as log, subprocess.Popen(
        ["docker", "exec", "-i", args.area_container, "python", "-u", "-c", helper],
        text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
    ) as worker:
        info = {"errors": []}
        try:
            worker.stdin.write(json.dumps(options) + "\n")
            worker.stdin.flush()
            if not select.select([worker.stdout], [], [], 150)[0]:
                raise TimeoutError("area warmup did not answer within 150 seconds")
            header = json.loads(worker.stdout.readline())
            if not header.get("ready"):
                raise RuntimeError(header.get("error", "area warmup failed"))
            info = benchmark(args, "concurrent", ocr_pids, container_pids(args.area_container))
            info["warmup"] = header["warmup"]
        except Exception as exc:
            info["errors"].append(str(exc))
        finally:
            try:
                remaining, _ = worker.communicate(timeout=140)  # closes stdin to finish the remote loop
            except subprocess.TimeoutExpired:
                worker.kill()
                remaining, _ = worker.communicate()
                info["errors"].append("area worker did not finish after stdin closed")
            info["area_probe_exit_code"] = worker.returncode
            info["scenario_seconds"] = round(time.time() - started, 3)
        if remaining.strip():
            try:
                info["area"] = json.loads(remaining)
            except ValueError:
                info["errors"].append("area worker returned an invalid final report")
        if worker.returncode or not info.get("area", {}).get("requests_overlapping_active_ocr", 0):
            info["errors"].append("No verified overlap of CUDA area requests and active OCR generation")
        return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="local web or backend origin used by benchmark.py")
    parser.add_argument("--area-image", required=True, type=Path)
    parser.add_argument("--model-name", required=True)
    parser.add_argument("--model-file", required=True, help="deployed area model filename")
    parser.add_argument("--area-container", default="textile-area-infer")
    parser.add_argument("--ocr-container", help="llama.cpp container, auto-detected via Compose service label")
    parser.add_argument("--area-url", default="http://127.0.0.1:9001/v1/infer", help="URL inside area container")
    parser.add_argument("--slots-url", default="http://ocr-inference:8080/slots?model=paddleocr-vl-1.6", help="URL inside area container")
    parser.add_argument("--output-dir", required=True, type=Path, help="new result directory on host")
    parser.add_argument("--interval", type=float, default=0.5, help="seconds between GPU samples")
    parser.add_argument("--timeout", type=int, default=1800, help="timeout per OCR benchmark in seconds")
    args = parser.parse_args()
    if args.interval <= 0 or args.timeout <= 0 or not args.area_image.is_file():
        parser.error("provide a readable area image and positive timing values")
    args.output_dir.mkdir(parents=True, exist_ok=False)
    result = {"date": datetime.now(timezone.utc).isoformat(), "url": args.url,
              "area_model": args.model_file, "area_image": args.area_image.name}
    try:
        result["initial_gpu"] = gpu_sample()
        if not args.ocr_container:
            ids = output("docker", "ps", "--filter", "label=com.docker.compose.service=ocr-inference",
                         "--format", "{{.ID}}").split()
            if len(ids) != 1:
                raise ValueError("pass --ocr-container to identify the running llama.cpp container")
            args.ocr_container = ids[0]
        ocr_pids = container_pids(args.ocr_container)
        result["solo"] = benchmark(args, "solo", ocr_pids)
        result["concurrent"] = concurrent(args, ocr_pids)
        result["passed"] = not result["solo"]["errors"] and not result["concurrent"]["errors"]
    except (OSError, ValueError, subprocess.SubprocessError, TimeoutError) as exc:
        result.update(passed=False, error=str(exc))
    finally:
        path = args.output_dir / "cuda-report.json"
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        print(path)
    return 0 if result.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
