"""Turn OCR line boxes into reading-ordered paragraphs (column aware)."""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from .extract import HEADING_RE, is_cjk, join_lines

PAGE_NUM_RE = re.compile(r"^(\d{1,4}|[ivxlcdm]{1,6})$", re.I)
RUNNING_HEAD_RE = re.compile(
    r"^(?:\d{1,4}\s+)?[A-Z][A-Za-z'’&\s.-]{2,40}\s*:\s*\d+(?:\.\d+)?\s*[-–—]\s*\d+(?:\s+\d{1,4})?$"
)
ROMAN_HEAD_RE = re.compile(r"^(?:[ivxlcdm]{1,6}\s+\S{3,}|[A-Z][A-Za-z'’&\s.-]{2,60}\s+[ivxlcdm]{1,6})$", re.I)
SENT_END_RE = re.compile(r'[.!?。！？…]["\'”’)\]]*$')
QUOTE_START = '\"\'“‘(['


def load_ocr_jsonl(path: Path) -> list[dict]:
    pages: list[dict] = []
    if not path.exists():
        return pages
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            pages.append(json.loads(line))
    return pages


def _norm_furniture(text: str) -> str:
    return re.sub(r"\d+", "#", text.strip().lower())


def strip_page_furniture(pages: list[dict]) -> list[dict]:
    """Remove running headers/footers and page numbers in the page margins.

    A line is dropped when it sits in the top/bottom margin band and its
    digit-normalized text repeats across pages (a running head/foot), or when
    it is a bare page number.
    """
    edge_counter: Counter[str] = Counter()
    for p in pages:
        h = p.get("height") or 0
        if not h:
            continue
        for l in p.get("lines", []):
            if l["y1"] < 0.075 * h or l["y0"] > 0.925 * h:
                edge_counter[_norm_furniture(l["text"])] += 1
    furniture = {
        k for k, c in edge_counter.items()
        if c >= 3 and k and len(k) <= 60
    }

    out: list[dict] = []
    for p in pages:
        h = p.get("height") or 0
        kept = []
        for l in p.get("lines", []):
            t = l["text"].strip()
            in_edge = bool(h) and (l["y1"] < 0.075 * h or l["y0"] > 0.925 * h)
            if not in_edge:
                kept.append(l)
                continue
            if (PAGE_NUM_RE.fullmatch(t)
                    or _norm_furniture(t) in furniture
                    or (len(t) <= 50 and RUNNING_HEAD_RE.match(t))
                    or (len(t) <= 60 and ROMAN_HEAD_RE.match(t))):
                continue
            kept.append(l)
        q = dict(p)
        q["lines"] = kept
        out.append(q)
    return out


def _is_heading_text(text: str, height: float, body_h: float,
                     x0: float, x1: float, page_width: float) -> bool:
    s = text.rstrip()
    if len(s) > 70 or s.endswith("-"):
        return False
    if re.search(r"[.,;:!?]$", s):
        return False
    if s[:1] in QUOTE_START:
        return False
    if '"' in s or "“" in s or s.startswith("Chorus"):
        return False
    if height > body_h * 1.5 and len(s) <= 50:
        center = (x0 + x1) / 2
        if page_width and abs(center - page_width / 2) <= page_width * 0.12:
            return True
    if HEADING_RE.match(s) and len(s) <= 60:
        return True
    return False


def _split_columns(lines: list[dict], page_width: int) -> list[list[dict]]:
    """Detect two-column layouts by looking at the x0 distribution."""
    if len(lines) < 8:
        return [lines]
    mid = page_width * 0.45
    left = [l for l in lines if l["x0"] < mid and l["x1"] <= page_width * 0.55]
    right = [l for l in lines if l["x0"] >= mid]
    span = [l for l in lines if l not in left and l not in right]
    if len(left) >= 5 and len(right) >= 5:
        cols = [left, right]
        if span:
            cols.append(span)
        return cols
    return [lines]


def _group_rows(lines: list[dict]) -> list[list[dict]]:
    """Group OCR boxes that are pieces of the same visual row.

    Boxes must be vertically aligned AND horizontally adjacent; two boxes that
    overlap horizontally (e.g. a hanging quote under a line) are separate rows.
    """
    rows: list[list[dict]] = []
    for l in sorted(lines, key=lambda v: (v["y0"], v["x0"])):
        if rows:
            last = rows[-1]
            r_y0 = min(v["y0"] for v in last)
            r_y1 = max(v["y1"] for v in last)
            r_x0 = min(v["x0"] for v in last)
            r_x1 = max(v["x1"] for v in last)
            overlap = min(l["y1"], r_y1) - max(l["y0"], r_y0)
            min_h = max(min(l["y1"] - l["y0"], r_y1 - r_y0), 1.0)
            adjacent = l["x0"] >= r_x1 - 2 or l["x1"] <= r_x0 + 2
            if overlap > 0.6 * min_h and adjacent:
                rows[-1].append(l)
                continue
        rows.append([l])
    return rows


def _merge_column(lines: list[dict], body_h: float, page_width: int) -> list[dict]:
    """Merge OCR lines within one column into paragraph/heading blocks."""
    if not lines:
        return []
    rows = _group_rows(lines)
    row_texts: list[dict] = []
    for r in rows:
        r = sorted(r, key=lambda l: l["x0"])
        text = " ".join(l["text"].strip() for l in r if l["text"].strip())
        if not text:
            continue
        hs = sorted(l["y1"] - l["y0"] for l in r)
        row_h = hs[len(hs) // 2]
        row_texts.append({
            "text": text,
            "x0": min(l["x0"] for l in r),
            "x1": max(l["x1"] for l in r),
            "y0": min(l["y0"] for l in r),
            "y1": max(l["y1"] for l in r),
            "h": row_h,
        })
    if not row_texts:
        return []

    # baseline left edge = most common x0 bucket of long lines
    buckets = Counter(int(round(r["x0"] / 4.0)) * 4 for r in row_texts if len(r["text"]) >= 20)
    body_left = float(buckets.most_common(1)[0][0]) if buckets else row_texts[0]["x0"]

    blocks: list[dict] = []
    cur: dict | None = None
    prev: dict | None = None
    for r in row_texts:
        text = r["text"].strip()
        if PAGE_NUM_RE.fullmatch(text):
            prev = r
            continue
        if _is_heading_text(text, r["h"], body_h, r["x0"], r["x1"], page_width):
            if cur:
                blocks.append(cur)
                cur = None
            blocks.append({"kind": "heading", "text": text})
            prev = r
            continue
        indented = r["x0"] > body_left + max(2.0, body_h * 0.8)
        big_gap = prev is not None and (r["y0"] - prev["y1"]) > max(r["h"], body_h) * 1.5
        note_start = bool(re.match(r"^\d+(?:\.\d+)+[\s.]", text))
        if cur is None or indented or big_gap or (note_start and cur):
            if cur:
                blocks.append(cur)
            cur = {"kind": "para", "lines": [text], "first_indented": indented}
        else:
            cur["lines"].append(text)
        prev = r
    if cur:
        blocks.append(cur)

    out: list[dict] = []
    for b in blocks:
        if b["kind"] == "para":
            out.append({"kind": "para", "text": join_lines(b["lines"]),
                        "first_indented": bool(b.get("first_indented"))})
        else:
            out.append(b)
    return out


def ocr_page_to_blocks(page: dict) -> list[dict]:
    """Convert one OCR page object ({page,width,height,lines}) into blocks."""
    raw_lines = page.get("lines") or []
    lines = [
        l for l in raw_lines
        if l.get("text", "").strip()
    ]
    if not lines:
        return []
    lines = [l for l in lines if not (len(l["text"].strip()) <= 2 and l.get("conf", 1) < 0.3)]
    if not lines:
        return []
    heights = sorted(l["y1"] - l["y0"] for l in lines)
    body_h = heights[len(heights) // 2] or 16.0
    blocks: list[dict] = []
    for col in _split_columns(lines, page["width"]):
        blocks.extend(_merge_column(col, body_h, page["width"]))
    for b in blocks:
        b["page"] = page["page"]
    return blocks


def _ends_sentence(text: str) -> bool:
    t = text.rstrip()
    if not t:
        return True
    if t.endswith("-") or t.endswith("\ufffe"):
        return False
    return bool(SENT_END_RE.search(t))


def merge_continuations(blocks: list[dict]) -> list[dict]:
    """Merge paragraphs that continue across a column or page boundary.

    Footnotes sitting between the two halves (page-bottom notes) are kept and
    placed after the merged paragraph.
    """
    out: list[dict] = []
    i = 0
    n = len(blocks)
    while i < n:
        cur = blocks[i]
        pending: list[dict] = []
        while cur.get("kind") == "para":
            j = i + 1
            fns: list[dict] = []
            while j < n and blocks[j].get("kind") == "footnote":
                fns.append(blocks[j])
                j += 1
            if j >= n or blocks[j].get("kind") != "para":
                break
            nxt = blocks[j]
            p_page, b_page = cur.get("page"), nxt.get("page")
            near = p_page is not None and b_page is not None and b_page - p_page in (0, 1)
            if not (near and not nxt.get("first_indented", False)
                    and not _ends_sentence(cur.get("text", ""))):
                break
            nt = nxt.get("text", "").lstrip()
            pt = cur.get("text", "").rstrip()
            if not (nt and (nt[0].islower() or nt[0] in "-—" or is_cjk(nt[0]))):
                break
            cur = {**cur, "text": join_lines([pt, nt]), "page_end": b_page}
            pending.extend(fns)
            i = j
        out.append(cur)
        out.extend(pending)
        i += 1
    return out


def ocr_blocks(jsonl_path: Path) -> list[dict]:
    pages = strip_page_furniture(load_ocr_jsonl(jsonl_path))
    blocks: list[dict] = []
    for page in pages:
        blocks.extend(ocr_page_to_blocks(page))
    return merge_continuations(blocks)
