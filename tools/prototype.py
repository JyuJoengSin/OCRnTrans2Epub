#!/usr/bin/env python3
"""Phase 0 prototype: PDF -> bilingual EPUB.

Text-type PDFs are extracted with pypdfium2; scanned pages can be supplied via
an OCR text file for now (the OCR step lives in tools/ocr_probe.swift).
Chinese paragraphs are kept as-is, non-Chinese paragraphs are translated with
the DeepSeek API and placed directly under the original paragraph.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "cache"
TRANSLATION_CACHE = CACHE_DIR / "translations.json"
API_URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-chat"  # alias accepted by the server (resolves to deepseek-flash)

CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
HEADING_RE = re.compile(
    r"^(第[0-9一二三四五六七八九十百千零两]+[章节卷篇部回]|附录\s*[A-Z0-9一二三四五六七八九十]+|[A-Z][A-Za-z ]{0,40}$)"
)


# --------------------------------------------------------------------------- api

def get_api_key() -> str:
    env = os.environ.get("DEEPSEEK_API_KEY")
    if env:
        return env
    try:
        out = subprocess.check_output(
            ["codewhale", "auth", "print-api-key", "--provider", "deepseek"],
            text=True, stderr=subprocess.DEVNULL,
        )
        if out.strip():
            return out.strip()
    except Exception:
        pass
    sys.exit("无法获取 DeepSeek API key：请设置 DEEPSEEK_API_KEY 或配置 codewhale auth")


def load_cache() -> dict:
    if TRANSLATION_CACHE.exists():
        return json.loads(TRANSLATION_CACHE.read_text())
    return {}


def save_cache(cache: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    TRANSLATION_CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1))


def translate_paragraph(text: str, api_key: str, cache: dict) -> str:
    key = hashlib.sha256((MODEL + "\x00" + text).encode()).hexdigest()
    if key in cache:
        return cache[key]
    prompt = (
        "下面是一段外文图书正文。请把它翻译成自然、准确的简体中文，保留专有名词和人名，"
        "不要添加解释或原文。只输出译文：\n\n" + text
    )
    payload = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.3,
        "max_tokens": 4096,
    }
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.load(resp)
            out = data["choices"][0]["message"]["content"].strip()
            cache[key] = out
            save_cache(cache)
            return out
        except Exception as exc:  # network / rate limit
            last_err = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"DeepSeek 翻译失败: {last_err}")


# ---------------------------------------------------------------------- extract

def extract_pdf_text(path: str, page_spec: str | None) -> list[tuple[int, str]]:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(path)
    total = len(pdf)
    if page_spec:
        pages, seen = [], set()
        for part in page_spec.split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                a, b = part.split("-", 1)
                rng = range(int(a), int(b) + 1)
            else:
                rng = range(int(part), int(part) + 1)
            for p in rng:
                if 0 <= p < total and p not in seen:
                    seen.add(p)
                    pages.append(p)
    else:
        pages = list(range(total))
    return [(i, pdf[i].get_textpage().get_text_range()) for i in pages]


def _pdf_page_lines(page) -> list[dict]:
    """Split a PDF page's text into visual lines with geometry."""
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
            x0 = min(b[0] for _, b in buf)
            x1 = max(b[2] for _, b in buf)
            yb = sum(b[1] for _, b in buf) / len(buf)
            yt = sum(b[3] for _, b in buf) / len(buf)
            lines.append({"text": s, "x0": x0, "x1": x1, "y": yb, "h": yt - yb})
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


def _join_line_text(lines: list[str]) -> str:
    out = lines[0].strip()
    for nxt in lines[1:]:
        nxt = nxt.strip()
        if not nxt:
            continue
        if out.endswith("\ufffe"):
            out = out[:-1] + nxt
        elif out.endswith("-") and len(out) > 1 and out[-2].isalpha() and nxt[:1].islower():
            out = out[:-1] + nxt
        elif is_cjk(out[-1]) or is_cjk(nxt[0]):
            out += nxt
        else:
            out += " " + nxt
    return out.replace("\ufffe", "")


def extract_pdf_blocks(path: str, page_spec: str | None) -> list[dict]:
    """Extract blocks from a text-type PDF using indentation geometry."""
    import pypdfium2 as pdfium
    from collections import Counter

    pdf = pdfium.PdfDocument(path)
    total = len(pdf)
    pages = _parse_page_spec(page_spec, total)
    blocks: list[dict] = []
    for page_idx in pages:
        page = pdf[page_idx]
        lines = _pdf_page_lines(page)
        # drop page numbers and running headers/footers
        cleaned = []
        for l in lines:
            s = l["text"].strip()
            if re.fullmatch(r"\d{1,4}", s):
                continue
            if re.match(r"^\d{1,4}\s+第.+[章节]\s*\S*$", s) or re.match(r"^第.+[章节]\s+\d{1,4}$", s):
                continue
            cleaned.append(l)
        lines = cleaned
        if not lines:
            continue
        heights = sorted(l["h"] for l in lines)
        body_h = heights[len(heights) // 2] or 10.0
        lefts = Counter(round(l["x0"]) for l in lines if len(l["text"].strip()) >= 4)
        body_left = float(lefts.most_common(1)[0][0]) if lefts else min(l["x0"] for l in lines)

        cur: dict | None = None
        for l in lines:
            text = l["text"].strip()
            is_heading = (l["h"] > body_h * 1.35) or bool(HEADING_RE.match(text)) or bool(re.match(r"^\d+(?:\.\d+)*\s+\S", text))
            indented = l["x0"] > body_left + max(1.5, body_h * 0.9)
            if is_heading:
                if cur:
                    blocks.append(cur)
                blocks.append({"kind": "heading", "text": text})
                cur = None
                continue
            if cur is None or indented or cur["kind"] == "heading":
                if cur:
                    blocks.append(cur)
                cur = {"kind": "para", "lines": [text]}
            else:
                cur["lines"].append(text)
        if cur:
            blocks.append(cur)

    out: list[dict] = []
    for b in blocks:
        if b["kind"] == "heading":
            out.append({"kind": "heading", "text": b["text"].replace("\ufffe", "")})
        else:
            out.append({"kind": "para", "text": _join_line_text(b["lines"])})
    return out


def _parse_page_spec(page_spec: str | None, total: int) -> list[int]:
    if not page_spec:
        return list(range(total))
    pages, seen = [], set()
    for part in page_spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            rng = range(int(a), int(b) + 1)
        else:
            rng = range(int(part), int(part) + 1)
        for p in rng:
            if 0 <= p < total and p not in seen:
                seen.add(p)
                pages.append(p)
    return pages


# ---------------------------------------------------------------------- segment

def is_cjk(ch: str) -> bool:
    return bool(CJK_RE.match(ch))


def join_lines(lines: list[str]) -> str:
    out = lines[0]
    for nxt in lines[1:]:
        if not nxt:
            continue
        if out and (is_cjk(out[-1]) or is_cjk(nxt[0])):
            out += nxt
        else:
            out += " " + nxt
    return out


def looks_like_heading(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 60:
        return False
    if HEADING_RE.match(s):
        return True
    if len(s) <= 24 and not re.search(r"[。，、；：,.!?！？;:]$", s):
        return True
    return False


def segment_text(text: str) -> list[dict]:
    """Group lines into headings/paragraphs (simple line-joined heuristic)."""
    lines = [l.strip() for l in text.replace("\r", "\n").split("\n")]
    blocks: list[dict] = []
    buf: list[str] = []

    def flush() -> None:
        nonlocal buf
        if buf:
            blocks.append({"kind": "para", "text": join_lines(buf)})
            buf = []

    for line in lines:
        if not line:
            flush()
            continue
        if looks_like_heading(line):
            flush()
            blocks.append({"kind": "heading", "text": line})
            continue
        buf.append(line)
    flush()
    return blocks


def is_chinese(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    cjk = sum(1 for c in letters if is_cjk(c))
    return cjk / len(letters) > 0.5


# ------------------------------------------------------------------------ epub

CSS = """
html, body { margin: 0; padding: 0; }
body { font-family: "Songti SC", "Noto Serif CJK SC", serif; line-height: 1.75;
       margin: 0 auto; padding: 1.2em 1.1em; max-width: 40em; color: #1d1d1f; }
h1, h2, h3 { font-family: "PingFang SC", "Heiti SC", sans-serif; line-height: 1.35;
             margin: 1.4em 0 0.6em; }
h2 { font-size: 1.25em; border-left: 3px solid #888; padding-left: 0.5em; }
.pair { margin: 0 0 1.1em; }
.src { margin: 0 0 0.25em; color: #6f6f74; font-size: 0.94em; }
.tgt { margin: 0; color: #1d1d1f; }
.mono { margin: 0; }
"""

def esc(s: str) -> str:
    return html.escape(s, quote=True)


def render_block(b: dict) -> str:
    src, tgt = b["text"], b.get("tgt") or ""
    if b["kind"] == "heading":
        out = f'<h2 class="src">{esc(src)}</h2>'
        if tgt:
            out += f'<h2 class="tgt">{esc(tgt)}</h2>'
        return out
    out = f'<div class="pair"><p class="src">{esc(src)}</p>'
    if tgt:
        out += f'<p class="tgt">{esc(tgt)}</p>'
    out += "</div>"
    return out


def build_epub(title: str, language: str, blocks: list[dict], out_path: Path) -> None:
    body = "\n".join(render_block(b) for b in blocks)
    chapter = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" lang="{language}" xml:lang="{language}">
<head><title>{esc(title)}</title><link rel="stylesheet" type="text/css" href="style.css"/></head>
<body>
{body}
</body>
</html>
"""
    nav = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="{language}" xml:lang="{language}">
<head><title>{esc(title)}</title></head>
<body>
<nav epub:type="toc" id="toc"><h1>目录</h1><ol><li><a href="chapter1.xhtml">正文</a></li></ol></nav>
</body>
</html>
"""
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid"
         xml:lang="{language}">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="bookid">urn:uuid:{uuid.uuid4()}</dc:identifier>
<dc:title>{esc(title)}</dc:title>
<dc:language>{language}</dc:language>
<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>
</metadata>
<manifest>
<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="chapter1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>
<item id="css" href="style.css" media-type="text/css"/>
</manifest>
<spine><itemref idref="chapter1"/></spine>
</package>
"""
    container = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/chapter1.xhtml", chapter, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/style.css", CSS.strip(), compress_type=zipfile.ZIP_DEFLATED)


# ------------------------------------------------------------------------- cli

def main() -> None:
    ap = argparse.ArgumentParser(description="PDF -> bilingual EPUB prototype")
    ap.add_argument("input", nargs="?", help="PDF path, or txt path with --text")
    ap.add_argument("--text", action="store_true", help="treat input as pre-extracted text (e.g. OCR output)")
    ap.add_argument("--pages", help="page range, e.g. 0-2 or 6,7,40 (0-based)")
    ap.add_argument("--title", default=None)
    ap.add_argument("--out", default=None, help="output EPUB path")
    ap.add_argument("--no-translate", action="store_true", help="skip API translation (Chinese only)")
    ap.add_argument("--max-chars", type=int, default=None, help="limit input characters (debug)")
    args = ap.parse_args()

    if not args.input:
        ap.error("input required")
    src_path = Path(args.input)

    if args.text:
        raw = src_path.read_text(encoding="utf-8")
        pages = [(0, raw)]
        all_blocks: list[dict] = []
        for _, page_text in pages:
            if args.max_chars is not None:
                page_text = page_text[:args.max_chars]
            all_blocks.extend(segment_text(page_text))
    else:
        all_blocks = extract_pdf_blocks(str(src_path), args.pages)
        if args.max_chars is not None:
            kept, budget = [], args.max_chars
            for b in all_blocks:
                if budget <= 0:
                    break
                b = dict(b)
                if len(b["text"]) > budget:
                    b["text"] = b["text"][:budget]
                kept.append(b)
                budget -= len(b["text"])
            all_blocks = kept

    # dedupe consecutive identical paragraphs
    blocks: list[dict] = []
    for b in all_blocks:
        if blocks and blocks[-1]["text"] == b["text"]:
            continue
        blocks.append(b)

    translate_count = 0
    api_key = None
    cache = load_cache()
    for b in blocks:
        if args.no_translate or is_chinese(b["text"]):
            continue
        if api_key is None:
            api_key = get_api_key()
        b["tgt"] = translate_paragraph(b["text"], api_key, cache)
        translate_count += 1
        print(f"translated {translate_count}: {b['text'][:50]!r} -> {b['tgt'][:40]!r}", flush=True)

    title = args.title or src_path.stem
    out = Path(args.out) if args.out else ROOT / "output" / (src_path.stem + ".bilingual.epub")
    build_epub(title, "zh-Hans", blocks, out)
    print(f"blocks={len(blocks)} translated={translate_count} -> {out}")


if __name__ == "__main__":
    main()
