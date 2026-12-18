"""Book outline: PDF bookmarks + OCR running-head chapter detection."""
from __future__ import annotations

import difflib
import json
import re
from collections import Counter
from pathlib import Path


def read_pdf_outline(pdf_path: Path) -> list[dict]:
    """Return top-level bookmark entries [{title, page}] (0-based page index)."""
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(str(pdf_path))
        entries = []
        for b in pdf.get_toc():
            title = (b.get_title() or "").strip()
            try:
                page = b.get_dest().get_index()
            except Exception:
                continue
            if title and page is not None:
                entries.append({"title": title, "page": page, "level": getattr(b, "level", 0)})
        return entries
    except Exception:
        return []


def _norm(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower())


def _header_lines(page: dict) -> list[str]:
    h = page.get("height") or 0
    if not h:
        return []
    return [l["text"].strip() for l in page.get("lines", [])
            if l.get("y1", h) < 0.075 * h]


HEAD_NAME_RE = re.compile(r"^(?:\d{1,4}\s+)?([A-Za-z][A-Za-z'’\- ]{2,40}?)\s*:\s*\d")


def detect_ocr_chapters(jsonl_path: Path) -> list[dict]:
    """Detect chapter boundaries from OCR running heads ("Name: line-range").

    Canonical names are the ones that repeat on many pages; per-page heads are
    fuzzy-matched to them, which tolerates occasional OCR misreads.
    """
    if not jsonl_path.exists():
        return []
    pages = [json.loads(l) for l in jsonl_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    raw_heads: list[tuple[int, str]] = []
    for p in pages:
        for text in _header_lines(p):
            m = HEAD_NAME_RE.match(text)
            if m:
                raw_heads.append((p["page"], m.group(1).strip()))
    if not raw_heads:
        return []

    counts = Counter(_norm(name) for _, name in raw_heads)
    canonical = [(n, c) for n, c in counts.most_common() if c >= 3 and len(n) >= 4]
    if not canonical:
        return []

    def match(name: str) -> str | None:
        n = _norm(name)
        if not n:
            return None
        for cn, _ in canonical:
            if n == cn:
                return cn
        best, score = None, 0.0
        for cn, _ in canonical:
            r = difflib.SequenceMatcher(None, n, cn).ratio()
            if r > score:
                best, score = cn, r
        if score >= 0.82:
            return best
        return None

    # display name = most frequent original spelling for each canonical key
    display: dict[str, str] = {}
    for _, name in raw_heads:
        k = _norm(name)
        if k not in display:
            display[k] = name

    chapters: list[dict] = []
    prev = None
    for page_no, name in raw_heads:
        k = match(name)
        if k is None or k == prev:
            continue
        # ignore quick flicker (same chapter re-appearing after a page with no head)
        if any(c["key"] == k for c in chapters):
            continue
        chapters.append({"title": display.get(k, name), "page": page_no, "key": k})
        prev = k
    for c in chapters:
        c.pop("key", None)
    chapters.sort(key=lambda c: c["page"])
    return chapters


def build_outline(page_count: int, bookmarks: list[dict],
                  chapters: list[dict]) -> list[dict]:
    """Build a nested outline tree from PDF bookmarks plus OCR chapters.

    Each node: {title, start, end, level, children, blocks}.
    Bookmarks keep their PDF levels; OCR chapters are attached one level below
    the most recent preceding bookmark. Page ranges follow preorder: a node runs
    from its start page to just before the next node in preorder.
    """
    bookmark_items: list[dict] = []
    for b in bookmarks:
        if 0 <= b["page"] < page_count:
            bookmark_items.append({"title": b["title"], "page": b["page"],
                                  "level": int(b.get("level") or 0)})
    items: list[dict] = list(bookmark_items)
    if chapters:
        # OCR chapters are siblings: each sits one level below the nearest
        # preceding *bookmark* (never below another OCR chapter).
        bookmark_items.sort(key=lambda x: x["page"])
        for c in chapters:
            if not (0 <= c["page"] < page_count):
                continue
            prev = None
            for b in bookmark_items:
                if b["page"] <= c["page"]:
                    prev = b
            lvl = (prev["level"] + 1) if prev else 0
            items.append({"title": c["title"], "page": c["page"], "level": lvl})
    if not items:
        return []
    items.sort(key=lambda x: x["page"])

    root: dict = {"title": "", "start": 0, "level": -1, "children": [], "blocks": []}
    stack = [root]
    for it in items:
        node = {"title": it["title"], "start": it["page"], "end": it["page"],
                "level": it["level"], "children": [], "blocks": []}
        while stack and stack[-1]["level"] >= node["level"]:
            stack.pop()
        stack[-1]["children"].append(node)
        stack.append(node)

    children = root["children"]
    if children and children[0]["start"] > 0:
        children.insert(0, {"title": "前置内容", "start": 0, "end": children[0]["start"] - 1,
                            "level": children[0]["level"], "children": [], "blocks": []})

    pre: list[dict] = []

    def walk(nodes: list[dict]) -> None:
        for n in nodes:
            pre.append(n)
            walk(n["children"])

    walk(children)
    for i, n in enumerate(pre):
        nxt = pre[i + 1]["start"] if i + 1 < len(pre) else page_count
        n["end"] = max(n["start"] - 1, nxt - 1)
    return children


def flatten_outline(tree: list[dict]) -> list[dict]:
    out: list[dict] = []

    def walk(nodes: list[dict]) -> None:
        for n in nodes:
            out.append(n)
            walk(n.get("children") or [])

    walk(tree)
    return out


def assign_blocks(tree: list[dict], blocks: list[dict]) -> None:
    """Place each block into the outline node covering its page (deepest)."""
    import bisect

    pre = flatten_outline(tree)
    for n in pre:
        n["blocks"] = []
    if not pre:
        return
    starts = [n["start"] for n in pre]
    for b in blocks:
        page = b.get("page")
        if page is None:
            target = pre[0]
        else:
            idx = bisect.bisect_right(starts, page) - 1
            target = None
            for j in range(idx, -1, -1):
                n = pre[j]
                if n["start"] <= page <= n["end"]:
                    target = n
                    break
            if target is None:
                target = pre[max(idx, 0)]
        target["blocks"].append(b)
