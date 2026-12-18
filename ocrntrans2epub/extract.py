"""Text-type PDF extraction with geometry: paragraphs, headings, embedded images."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pypdfium2 as pdfium

from .cache import parse_page_spec

CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
HEADING_RE = re.compile(
    r"^(第[0-9一二三四五六七八九十百千零两]+[章节卷篇部回]|附录\s*[A-Z0-9一二三四五六七八九十]+)"
)
RUNNING_RE = re.compile(r"^(\d{1,4}\s*第.+[章节]\s*\S*|第.+[章节]\s*\d{1,4})$")
SECTION_RE = re.compile(r"^\d+\.\d+(?:\.\d+)*\s+\S")
INLINE_PUNCT_RE = re.compile(r"[，。；、,;]")
PAGE_NUM_RE = re.compile(r"^\d{1,4}$")
ROMAN_PAGE_RE = re.compile(r"^[ivxlcdm]{1,6}$", re.I)
FOOTNOTE_START_RE = re.compile(r"^(\d{1,3}|[*†‡§])\s*\S")
CAPTION_RE = re.compile(r"^(图|Figure|Fig\.?)\s*[\dIVXivx]")
TOC_RE = re.compile(r"(?:(?:\s*\.){3,}|…{2,}|-{3,})\s*\d+\s*$")
TOC_TITLE_RE = re.compile(r"^(目录|目\s*录|CONTENTS|Contents|Table of Contents)$")


def _is_heading_line(l: dict, body_h: float) -> bool:
    text = l["text"].strip()
    if len(text) > 60 or TOC_RE.search(text):
        return False
    if text[:1] in '\"\'“‘([':
        return False
    if re.search(r"[.,;:!?。,、；：]$", text) or INLINE_PUNCT_RE.search(text):
        return False
    if l["h"] > body_h * 1.35 and len(text) <= 50:
        return True
    if HEADING_RE.match(text) and len(text) <= 40:
        return True
    if SECTION_RE.match(text) and len(text) <= 50:
        return True
    return False


def _ends_sentence(text: str) -> bool:
    t = text.rstrip()
    if not t:
        return True
    if t.endswith("-") or t.endswith("\ufffe"):
        return False
    return bool(re.search(r'[.。!！?？…]["\'”’)\]]*$', t))


def is_cjk(ch: str) -> bool:
    return bool(CJK_RE.match(ch))


def join_lines(lines: list[str]) -> str:
    out = ""
    for nxt in lines:
        nxt = nxt.strip()
        if not nxt:
            continue
        if not out:
            out = nxt
        elif out.endswith("\ufffe"):
            out = out[:-1] + nxt
        elif out.endswith("-") and len(out) > 1 and out[-2].isalpha() and nxt[:1].islower():
            out = out[:-1] + nxt
        elif is_cjk(out[-1]) or is_cjk(nxt[0]):
            out += nxt
        else:
            out += " " + nxt
    return out.replace("\ufffe", "")


def _page_lines(page) -> list[dict]:
    tp = page.get_textpage()
    text = tp.get_text_range()
    lines: list[dict] = []
    buf: list[tuple[str, tuple[float, float, float, float]]] = []

    def flush() -> None:
        nonlocal buf
        if not buf:
            return
        s = "".join(c for c, _ in buf)
        if s.strip():
            boxes = [b for _, b in buf]
            lines.append({
                "text": s,
                "x0": min(b[0] for b in boxes),
                "x1": max(b[2] for b in boxes),
                "y0": min(b[1] for b in boxes),
                "y1": max(b[3] for b in boxes),
                "h": sum(b[3] - b[1] for b in boxes) / len(boxes),
            })
        buf = []

    for i, ch in enumerate(text):
        if ch in "\r\n":
            flush()
        else:
            try:
                box = tp.get_charbox(i)
            except Exception:
                box = (0.0, 0.0, 0.0, 0.0)
            buf.append((ch, box))
    flush()
    return lines


def _extract_page_images(page, page_idx: int, workdir: Path, min_frac: float = 0.02) -> list[dict]:
    """Save embedded illustrations; skip full-page scans and tiny decorations."""
    pw, ph = page.get_size()
    if pw <= 0 or ph <= 0:
        return []
    out: list[dict] = []
    n = 0
    for o in page.get_objects():
        if getattr(o, "type", None) != 3:
            continue
        try:
            b = o.get_bounds()
            w, h = b[2] - b[0], b[3] - b[1]
            frac = w * h / (pw * ph)
            if w <= 0 or h <= 0 or frac > 0.6 or frac < min_frac:
                continue
            bmp = o.get_bitmap()
            if bmp.width < 48 or bmp.height < 48:
                continue
            pil = bmp.to_pil().convert("RGB")
        except Exception:
            continue
        img_dir = workdir / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        name = f"p{page_idx:04d}_{n}.png"
        pil.save(img_dir / name)
        out.append({
            "kind": "image",
            "src": name,
            "page": page_idx,
            "bbox": [round(v, 2) for v in b],
            "top_y": round(b[3], 2),
            "width": pil.width,
            "height": pil.height,
        })
        n += 1
    return out


def extract_page(page, page_idx: int, workdir: Path) -> list[dict]:
    page_w, page_h = page.get_size()
    raw_lines = _page_lines(page)
    heights = sorted(l["h"] for l in raw_lines)
    body_h = heights[len(heights) // 2] if heights else 10.0

    lines = []
    for l in raw_lines:
        s = l["text"].strip()
        if not s:
            continue
        if PAGE_NUM_RE.fullmatch(s):
            continue
        if ROMAN_PAGE_RE.fullmatch(s) and page_h and l["y0"] < page_h * 0.1:
            continue
        if RUNNING_RE.match(s):
            continue
        if page_h and l["y1"] > page_h * 0.94 and l["h"] <= body_h * 0.9:
            continue  # running header
        if page_h and l["y0"] < page_h * 0.05:
            continue  # footer band
        lines.append(l)
    images = _extract_page_images(page, page_idx, workdir)
    if not lines:
        return images

    toc_hits = sum(1 for l in lines if TOC_RE.search(l["text"].strip()))
    toc_title = any(
        TOC_TITLE_RE.match(l["text"].strip()) and page_h and l["y1"] > page_h * 0.7
        for l in lines
    )
    if toc_hits >= 3 or toc_title:
        # Table of contents page: keep each entry as a plain paragraph.
        out: list[dict] = []
        for l in lines:
            out.append({"kind": "para", "text": l["text"].strip(),
                        "page": page_idx, "top_y": l["y1"], "first_indented": False})
        out.extend(images)
        out.sort(key=lambda b: -b.get("top_y", 0))
        for b in out:
            b.pop("top_y", None)
        return out

    heights = sorted(l["h"] for l in lines)
    body_h = heights[len(heights) // 2] or 10.0

    # Footnotes live below the body in the bottom band. Take the band from the
    # first marker-started line downward (all continuation lines included,
    # regardless of small font quirks).
    bottom = sorted(
        [l for l in lines if page_h and l["y1"] < page_h * 0.3],
        key=lambda l: -l["y1"],
    )
    footnote_lines: list[dict] = []
    if bottom:
        start = next((i for i, l in enumerate(bottom)
                      if FOOTNOTE_START_RE.match(l["text"].strip())), None)
        if start is not None:
            footnote_lines = bottom[start:]
    if footnote_lines:
        fids = {id(l) for l in footnote_lines}
        body_lines = [l for l in lines if id(l) not in fids]
    else:
        body_lines = lines
    lines = body_lines
    if not lines:
        out = []
        if footnote_lines:
            out.append({"kind": "footnote", "text": join_lines([l["text"] for l in footnote_lines]),
                        "page": page_idx, "top_y": min(l["y1"] for l in footnote_lines)})
        out.extend(images)
        out.sort(key=lambda b: -b.get("top_y", 0))
        for b in out:
            b.pop("top_y", None)
        return out

    body_lines.sort(key=lambda l: -l["y1"])
    lefts = Counter(round(l["x0"]) for l in body_lines if len(l["text"].strip()) >= 4)
    body_left = float(lefts.most_common(1)[0][0]) if lefts else min(l["x0"] for l in body_lines)

    img_spans = [(im["bbox"][1], im["bbox"][3]) for im in images]

    def image_between(upper_y0: float, lower_y1: float) -> bool:
        for y0, y1 in img_spans:
            if y1 <= upper_y0 + 1 and y0 >= lower_y1 - 1:
                return True
        return False

    raw_blocks: list[dict] = []
    cur: dict | None = None
    prev_line: dict | None = None
    for l in body_lines:
        text = l["text"].strip()
        top = l["y1"]
        is_heading = _is_heading_line(l, body_h)
        indented = l["x0"] > body_left + max(1.5, body_h * 0.9)
        gap = prev_line is not None and image_between(prev_line["y0"], l["y1"])
        if is_heading:
            if cur:
                raw_blocks.append(cur)
            raw_blocks.append({"kind": "heading", "text": text.replace("\ufffe", ""),
                               "top_y": top, "page": page_idx})
            cur = None
        elif cur is None or gap or (indented and cur["lines"] and not cur.get("first_indented") and len(cur["lines"]) > 1):
            if cur:
                raw_blocks.append(cur)
            cur = {"kind": "para", "lines": [text], "top_y": top, "page": page_idx,
                   "first_indented": indented}
        else:
            cur["lines"].append(text)
        prev_line = l
    if cur:
        raw_blocks.append(cur)

    blocks: list[dict] = []
    for b in raw_blocks:
        if b["kind"] == "para":
            b = {"kind": "para", "text": join_lines(b["lines"]), "top_y": b["top_y"],
                 "page": b["page"], "first_indented": bool(b.get("first_indented"))}
        blocks.append(b)

    # footnotes: split on marker starts (PDF y grows upward -> sort descending)
    if footnote_lines:
        fs_sorted = sorted(footnote_lines, key=lambda l: -l["y1"])
        groups: list[list[dict]] = []
        for l in fs_sorted:
            if groups and not FOOTNOTE_START_RE.match(l["text"].strip()):
                groups[-1].append(l)
            else:
                groups.append([l])
        for g in groups:
            blocks.append({"kind": "footnote", "text": join_lines([l["text"] for l in g]),
                           "top_y": min(l["y1"] for l in g), "page": page_idx})

    blocks.extend(images)
    # reading order: top of page first (PDF y grows upward)
    blocks.sort(key=lambda b: -b.get("top_y", 0))
    for b in blocks:
        b.pop("top_y", None)

    # attach captions: a caption paragraph immediately after an image
    out_blocks: list[dict] = []
    i = 0
    while i < len(blocks):
        b = blocks[i]
        if (b.get("kind") == "image" and i + 1 < len(blocks)
                and blocks[i + 1].get("kind") == "para"
                and CAPTION_RE.match(blocks[i + 1].get("text", ""))
                and len(blocks[i + 1].get("text", "")) < 200):
            b = dict(b)
            b["caption"] = blocks[i + 1]["text"]
            out_blocks.append(b)
            i += 2
            continue
        out_blocks.append(b)
        i += 1
    return out_blocks


def extract_pdf(path: Path, pages_spec: str | None, workdir: Path, page_kinds: dict[int, str] | None = None) -> list[dict]:
    pdf = pdfium.PdfDocument(str(path))
    total = len(pdf)
    pages = parse_page_spec(pages_spec, total)
    if page_kinds is not None:
        pages = [p for p in pages if page_kinds.get(p) != "scanned"]
    blocks: list[dict] = []
    for pi in pages:
        blocks.extend(extract_page(pdf[pi], pi, workdir))
    return blocks


def dedupe(blocks: list[dict]) -> list[dict]:
    out: list[dict] = []
    for b in blocks:
        if out and out[-1].get("kind") == b.get("kind") == "para" and out[-1].get("text") == b.get("text"):
            continue
        out.append(b)
    return out
