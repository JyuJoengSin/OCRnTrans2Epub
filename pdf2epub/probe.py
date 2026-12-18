"""Per-page probing: text layer size vs embedded image coverage."""
from __future__ import annotations

from pathlib import Path

import pypdfium2 as pdfium


def readable_ratio(text: str) -> float:
    """Fraction of characters that look like real text rather than mojibake."""
    s = "".join(text.split())
    if not s:
        return 0.0
    good = 0
    for c in s:
        o = ord(c)
        if c.isascii():
            good += 1 if (c.isalnum() or c in ".,;:!?\'\"()[]{}-—–…/") else 0
        elif 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
            try:
                c.encode("gb2312")
                good += 1
            except UnicodeEncodeError:
                pass
        elif 0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFFEF:
            good += 1
    return round(good / len(s), 3)


def probe_page(page) -> dict:
    pw, ph = page.get_size()
    tp = page.get_textpage()
    raw = tp.get_text_range()
    chars = len(raw.strip())
    ratio = readable_ratio(raw)
    imgs = []
    for o in page.get_objects():
        if getattr(o, "type", None) != 3:
            continue
        try:
            b = o.get_bounds()
        except Exception:
            continue
        w, h = b[2] - b[0], b[3] - b[1]
        if w <= 0 or h <= 0:
            continue
        imgs.append({
            "bbox": [round(b[0], 2), round(b[1], 2), round(b[2], 2), round(b[3], 2)],
            "frac": round(w * h / (pw * ph), 4) if pw and ph else 0,
        })
    max_frac = max((i["frac"] for i in imgs), default=0)
    has_scan_image = max_frac > 0.6
    garbled = chars >= 30 and ratio < 0.65
    if (chars < 30 and has_scan_image) or garbled:
        kind = "scanned"
    elif chars < 30:
        kind = "empty"
    elif has_scan_image:
        kind = "mixed"
    else:
        kind = "text"
    return {
        "width": round(pw, 2),
        "height": round(ph, 2),
        "chars": chars,
        "readable_ratio": ratio,
        "images": len(imgs),
        "max_image_frac": max_frac,
        "kind": kind,
    }


def probe_pdf(path: Path) -> dict:
    pdf = pdfium.PdfDocument(str(path))
    pages = []
    for i in range(len(pdf)):
        info = probe_page(pdf[i])
        info["page"] = i
        pages.append(info)
    kinds = [p["kind"] for p in pages]
    if all(k in ("text", "empty") for k in kinds):
        mode = "text"
    elif all(k in ("scanned", "empty") for k in kinds):
        mode = "scanned"
    else:
        mode = "mixed"
    return {"path": str(path), "page_count": len(pdf), "mode": mode, "pages": pages}
