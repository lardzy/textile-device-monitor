"""Check the geometry and full-size controls of both area preview galleries in Chromium.

From the frontend directory, with npm dependencies installed:
    npm run build
    python -m pip install "playwright>=1.48"
    python -m playwright install chromium
    python tests/browser/area_previews.py

Supply --dist PATH for a Vite build in another directory. HTTP, images and WebSockets
are intercepted locally, so the test needs no backend, sample files or network.
"""
import argparse
import re
import struct
import zlib
from pathlib import Path
from urllib.parse import unquote, urlsplit

from playwright.sync_api import expect, sync_playwright

ORIGIN = "http://preview.test"
SIZES = {
    "portrait.png": (120, 180), "landscape.png": (180, 120), "narrow.png": (60, 160),
    "tall.png": (60, 240), "wide.png": (240, 60), "square.png": (100, 100),
    "next.png": (72, 120),
}
FOLDERS = {"Sample-A": list(SIZES)[:6], "Sample-B": ["next.png"], "Empty": []}


def png(width, height):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    # Grayscale PNG with a non-interlaced, unfiltered scanline per row.
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    pixels = (b"\0" + b"\x70" * width) * height
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")


def respond(route, dist):
    path = unquote(urlsplit(route.request.url).path)
    if path.startswith("/assets/"):
        return route.fulfill(path=dist / path[1:])
    if path in ("/tools/area", "/tools/area/folders"):
        return route.fulfill(path=dist / "index.html")
    if path.endswith("/folders/recent"):
        items = [{"folder_name": name, "updated_at": "2026-01-01"} for name in FOLDERS]
    elif path.endswith(("/preview-images", "/images")):
        items = [{"name": name} for name in FOLDERS[path.split("/")[-2]]]
    elif "/image/" in path:
        size = SIZES[path.rsplit("/", 1)[1]]
        return route.fulfill(body=png(*size), content_type="image/png")
    elif path == "/api/area/config":
        return route.fulfill(json={"model_options": ["Model"]})
    elif path == "/api/area/status":
        return route.fulfill(json={"ok": True})
    else:
        return route.fulfill(status=404)
    route.fulfill(json={"items": items, "page": 1, "total": len(items)})


def check_gallery(page, selector, names, height, fit):
    images = page.locator(f"{selector} img")
    expect(images).to_have_count(len(names))
    for image in images.all():
        image.scroll_into_view_if_needed()
    page.wait_for_function("""s => [...document.querySelectorAll(s)].every(i => i.complete && i.naturalWidth)""",
                           arg=f"{selector} img")
    geometry = images.evaluate_all("""images => images.map(img => {
        const box = img.getBoundingClientRect();
        const frame = img.closest('.ant-image').getBoundingClientRect();
        const label = img.closest('.area-folder-image')?.querySelector('.ant-typography');
        const caption = label?.getBoundingClientRect();
        return {name: img.alt, natural: [img.naturalWidth, img.naturalHeight],
            width: box.width, height: box.height, top: box.top, bottom: box.bottom,
            frameError: Math.max(...['left', 'right', 'top', 'bottom'].map(k => Math.abs(frame[k] - box[k]))),
            fit: getComputedStyle(img).objectFit, caption: label?.innerText,
            captionTop: caption?.top, itemBottom: caption?.bottom ?? box.bottom};
    })""")
    assert [item["name"] for item in geometry] == names, geometry
    rows = {}
    for item in geometry:
        assert tuple(item["natural"]) == SIZES[item["name"]], item
        assert item["width"] > 0 and item["height"] == height and item["frameError"] <= 1, item
        assert item["fit"] == fit, item
        if fit == "contain":
            assert item["caption"] == item["name"] and item["captionTop"] >= item["bottom"], item
        rows.setdefault(round(item["top"], 1), []).append(item["itemBottom"])
    tops = sorted(rows)
    gaps = [top - max(rows[previous]) for previous, top in zip(tops, tops[1:])]
    assert all(gap >= (7.9 if fit == "cover" else 0) for gap in gaps), gaps
    return len(rows), [round(gap, 1) for gap in gaps]


def check_full_size(page, selector):
    page.locator(f"{selector} .ant-image").first.click()
    preview = page.locator(".ant-image-preview-img:visible")
    for index, name in enumerate(FOLDERS["Sample-A"][:2]):
        if index:
            page.locator(".ant-image-preview-switch-right:visible").click()
        expect(preview).to_be_visible()
        expect(preview).to_have_attribute("src", f"/api/area/folders/Sample-A/image/{name}")
    page.keyboard.press("Escape")
    expect(preview).not_to_be_visible()


def check_viewport(page, width, start_rows):
    start = ".area-start-preview-strip"
    page.goto(ORIGIN + "/tools/area")
    page.get_by_text("Sample-A", exact=True).click()
    rows, start_gaps = check_gallery(page, start, FOLDERS["Sample-A"], 84, "cover")
    assert rows == start_rows, (width, rows)
    check_full_size(page, start)
    page.get_by_text("Sample-B", exact=True).click()
    check_gallery(page, start, FOLDERS["Sample-B"], 84, "cover")
    page.get_by_text("Empty", exact=True).click()
    expect(page.get_by_text("暂无可预览图片", exact=True)).to_be_visible()

    drawer = ".area-folder-gallery"
    page.goto(ORIGIN + "/tools/area/folders")
    for name in ("Sample-A", "Sample-B"):
        row = page.get_by_role("row").filter(has_text=name)
        row.get_by_role("button", name=re.compile(r"预\s*览")).click()
        rows, gaps = check_gallery(page, drawer, FOLDERS[name], 128, "contain")
        if name == "Sample-A":
            assert rows >= 2, (width, rows)
            print(f"{width}px: start preview row gaps {start_gaps}; drawer row gaps {gaps}")
            check_full_size(page, drawer)
        page.locator(".ant-drawer-close").click()
        expect(page.locator(".ant-drawer-content")).not_to_be_visible()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=Path(__file__).resolve().parents[2] / "dist")
    dist = parser.parse_args().dist.resolve()
    if not (dist / "index.html").is_file():
        parser.error("Vite build missing. Run npm run build in the frontend directory.")
    with sync_playwright() as playwright:
        with playwright.chromium.launch() as browser:
            for width, start_rows in ((1440, 2), (820, 1), (390, 2)):
                with browser.new_context(viewport={"width": width, "height": 900}) as context:
                    context.route("**/*", lambda route: respond(route, dist))
                    context.route_web_socket("**/ws", lambda route: None)
                    check_viewport(context.new_page(), width, start_rows)


if __name__ == "__main__":
    main()
