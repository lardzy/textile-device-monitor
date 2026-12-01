"""Runs inside the existing area-infer container, controlled by cuda_check.py."""

import json
import math
import sys
import threading
import time
from urllib.request import Request, urlopen


def active_slots(url):
    with urlopen(url, timeout=3) as response:
        slots = json.load(response)
    if not isinstance(slots, list) or not slots or not all(isinstance(s.get("is_processing"), bool) for s in slots):
        raise ValueError("llama.cpp /slots must expose is_processing")
    return any(slot["is_processing"] for slot in slots)


def area_request(url, request_body):
    before = time.monotonic()
    request = Request(url, data=request_body, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=120) as response:
        result = json.load(response)
    after = time.monotonic()
    meta = result["engine_meta"]
    elapsed = float(meta["elapsed_ms"]) / 1000
    if not str(meta.get("effective_device", "")).startswith("cuda") or not result.get("overlay_png_b64"):
        raise RuntimeError(f"area result missing CUDA inference or its overlay: {meta}")
    if not math.isfinite(elapsed) or elapsed <= 0:
        raise ValueError("missing area service duration")
    return {"start": before, "end": after, "engine_seconds": elapsed,
            "seconds": after - before, "device": meta["effective_device"], "instances": len(result["instances"])}


def overlap_seconds(area, slots):
    # The exact start of server work lies between request send and response receive minus
    # reported server duration. Use the common interior of all possible server intervals.
    begin = max(area["start"], area["end"] - area["engine_seconds"])
    end = min(area["end"], area["start"] + area["engine_seconds"])
    return sum(stop - start for start, stop in slots if begin <= start <= stop <= end)


def main():
    config = json.loads(sys.stdin.readline())
    body = json.dumps(config.pop("area_payload")).encode()
    stop = threading.Event()

    def watch_stdin():
        sys.stdin.read()  # EOF signals completion, also when the controlling client exits.
        stop.set()

    threading.Thread(target=watch_stdin, daemon=True).start()
    active_slots(config["slots_url"])
    warmup = area_request(config["area_url"], body)
    print(json.dumps({"ready": True, "warmup": warmup}), flush=True)
    slots = []
    errors = []
    runs = []

    def sample_slots():
        try:
            while not stop.is_set():
                before = time.monotonic()
                if active_slots(config["slots_url"]):
                    slots.append((before, time.monotonic()))
                stop.wait(0.05)
        except Exception as exc:
            errors.append(str(exc))
            stop.set()

    sampler = threading.Thread(target=sample_slots)
    sampler.start()
    try:
        while not stop.is_set():
            runs.append(area_request(config["area_url"], body))
    except Exception as exc:
        errors.append(str(exc))
    finally:
        stop.set()
        sampler.join()
    for run in runs:
        run["observed_slot_seconds"] = overlap_seconds(run, slots)
    overlaps = sum(run["observed_slot_seconds"] > 0 for run in runs)
    print(json.dumps({"area_requests": runs, "active_slot_samples": len(slots),
                      "requests_overlapping_active_ocr": overlaps, "errors": errors}), flush=True)
    return 0 if overlaps and not errors else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), flush=True)
        sys.exit(1)
