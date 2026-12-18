"""Detect full-page plate pages (covers, maps, illustrated title pages) in
scanned PDFs and render them as images for the EPUB.

Scanned books are page-images from end to end; normal body pages are turned
into text via OCR. Some pages, however, are artwork (cover, maps, frontispiece)
whose OCR output is just sparse labels. Those pages are detected by their low
OCR text volume plus ink coverage, rendered to JPEG and inserted as image
blocks at their original position.
"""
from __future__ import annotations

import json
from pathlib import Path

import pypdfium2 as pdfium

from .cache import read_json, write_json

PLATE_SCHEMA = 1

# A page is a plate candidate when its OCR text is sparse compared to body
# text and its visual ink covers the page like an illustration/map.
MAX_PLATE_CHARS = 450
MAX_PLATE_AVG_LINE = 25.0
MIN_DARK_RATIO = 0.035
MIN_COL_COVER = 0.5
RENDER_SCALE = 2.0
JPEG_QUALITY = 85


def _ocr_stats(jsonl_path: Path) -> dict[int, tuple[int, float]]:
    """page -> (chars, avg line length) from the OCR JSONL."""
    stats: dict[int, tuple[int, float]] = {}
    if not jsonl_path or not jsonl_path.exists():
        return stats
    for line in jsonl_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            p = json.loads(line)
        except Exception:
            continue
        lines = [l.get("text", "").strip() for l in p.get("lines", []) if l.get("text", "").strip()]
        chars = sum(len(x) for x in lines)
        avg = chars / len(lines) if lines else 0.0
        stats[int(p["page"])] = (chars, avg)
    return stats


def _page_ink(page) -> tuple[float, float]:
    """Return (dark_ratio, column_cover) of the rendered page."""
    im = page.render(scale=0.4).to_pil().convert("L")
    w, h = im.size
    raw = im.tobytes()
    if not raw:
        return 0.0, 0.0
    dark = sum(1 for v in raw if v < 200) / len(raw)
    # fraction of columns that contain at least one inked pixel
    inked_cols = 0
    for x in range(w):
        for y in range(0, h, 4):
            if raw[y * w + x] < 200:
                inked_cols += 1
                break
    return dark, inked_cols / max(1, w)


def detect_plates(pdf_path: Path, jsonl_path: Path, pages: list[int],
                  page_kinds: dict[int, str], images_dir: Path,
                  force: bool = False) -> list[dict]:
    """Find plate pages among the selected scanned pages and render them.

    Returns image blocks: {kind: image, src, page, width, height, plate: True}.
    Files are saved into images_dir as plate_pNNNN.jpg.
    """
    stats = _ocr_stats(jsonl_path)
    pdf = pdfium.PdfDocument(str(pdf_path))
    total = len(pdf)
    blocks: list[dict] = []
    images_dir.mkdir(parents=True, exist_ok=True)

    for pi in pages:
        if pi < 0 or pi >= total:
            continue
        if page_kinds.get(pi) != "scanned":
            continue
        chars, avg = stats.get(pi, (0, 0.0))
        if chars > MAX_PLATE_CHARS:
            continue
        if avg > MAX_PLATE_AVG_LINE:
            continue
        if chars == 0:
            continue
        page = pdf[pi]
        try:
            dark, col_cover = _page_ink(page)
        except Exception:
            continue
        if dark < MIN_DARK_RATIO or col_cover < MIN_COL_COVER:
            continue
        name = f"plate_p{pi:04d}.jpg"
        out_path = images_dir / name
        if force or not out_path.exists():
            try:
                im = page.render(scale=RENDER_SCALE).to_pil().convert("RGB")
                im.save(out_path, "JPEG", quality=JPEG_QUALITY, optimize=True)
            except Exception:
                continue
        try:
            from PIL import Image

            with Image.open(out_path) as im:
                w, h = im.size
        except Exception:
            w = h = 0
        blocks.append({
            "kind": "image",
            "src": name,
            "page": pi,
            "width": w,
            "height": h,
            "plate": True,
        })
    blocks.sort(key=lambda b: b["page"])
    return blocks
