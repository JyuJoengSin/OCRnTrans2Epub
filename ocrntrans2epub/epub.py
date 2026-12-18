"""EPUB3 builder: bilingual alternating paragraphs, headings, images, chapters."""
from __future__ import annotations

import html
import uuid
import zipfile
from pathlib import Path

CSS = """
html, body { margin: 0; padding: 0; }
body { font-family: "Songti SC", "Noto Serif CJK SC", serif; line-height: 1.75;
       margin: 0 auto; padding: 1.2em 1.1em; max-width: 40em; color: #1d1d1f; }
h1, h2, h3 { font-family: "PingFang SC", "Heiti SC", sans-serif; line-height: 1.35;
             margin: 1.4em 0 0.6em; font-size: 1.2em; }
/* Bilingual pairs always use the same font size; only colour distinguishes
   the source text from the translation. */
h2.src, h2.tgt { font-size: 1em; margin: 0.6em 0 0.2em; }
h2.src { color: #6f6f74; font-weight: 500; }
h2.tgt { color: #1d1d1f; font-weight: 600; }
.pair { margin: 0 0 1.1em; }
.src, .tgt { font-size: 1em; }
.src { margin: 0 0 0.25em; color: #6f6f74; }
.tgt { margin: 0; color: #1d1d1f; }
figure { margin: 1.2em 0; text-align: center; }
figure img { max-width: 100%; height: auto; }
figure.plate { margin: 0.6em 0 1.2em; }
figure.plate img { max-height: 85vh; width: auto; }
figcaption { font-size: 0.9em; color: #6f6f74; margin-top: 0.4em; }
figcaption .src, figcaption .tgt { display: block; font-size: 1em; }
figcaption .tgt { color: #1d1d1f; }
aside.footnote { font-size: 0.88em; margin: 1em 0 1.1em; padding-left: 0.8em;
                 border-left: 2px solid #d0d0d5; }
aside.footnote .src, aside.footnote .tgt { font-size: 1em; }
"""


def esc(s: str) -> str:
    return html.escape(s, quote=True)


def render_block(b: dict) -> str:
    kind = b.get("kind", "para")
    if kind == "heading":
        src = b.get("text", "")
        tgt = b.get("tgt") or ""
        out = f'<h2 class="src">{esc(src)}</h2>'
        if tgt:
            out += f'<h2 class="tgt">{esc(tgt)}</h2>'
        return out
    if kind == "image":
        caption = b.get("caption") or ""
        caption_tgt = b.get("caption_tgt") or ""
        cls = ' class="plate"' if b.get("plate") else ""
        out = f'<figure{cls}><img src="images/{esc(b["src"])}" alt=""/>'
        if caption:
            out += f'<figcaption><span class="src">{esc(caption)}</span>'
            if caption_tgt:
                out += f'<span class="tgt">{esc(caption_tgt)}</span>'
            out += "</figcaption>"
        out += "</figure>"
        return out
    if kind == "footnote":
        src = b.get("text", "")
        tgt = b.get("tgt") or ""
        out = f'<aside class="footnote"><p class="src">{esc(src)}</p>'
        if tgt:
            out += f'<p class="tgt">{esc(tgt)}</p>'
        out += "</aside>"
        return out
    src = b.get("text", "")
    tgt = b.get("tgt") or ""
    out = f'<div class="pair"><p class="src">{esc(src)}</p>'
    if tgt:
        out += f'<p class="tgt">{esc(tgt)}</p>'
    out += "</div>"
    return out


def split_chapters(blocks: list[dict], max_blocks: int = 80) -> list[dict]:
    """Group blocks into chapters.

    Trust headings only when there are few of them (a normal book outline).
    OCR output tends to produce many false headings, so fall back to fixed-size
    numbered parts instead of producing dozens of junk chapters.
    """
    heading_count = sum(1 for b in blocks if b.get("kind") == "heading")
    use_headings = 0 < heading_count <= 40
    chapters: list[dict] = []
    if use_headings:
        cur: dict = {"title": "正文", "blocks": []}
        for b in blocks:
            if b.get("kind") == "heading" and cur["blocks"]:
                chapters.append(cur)
                cur = {"title": b.get("text", "正文")[:60], "blocks": []}
            cur["blocks"].append(b)
            if len(cur["blocks"]) >= max_blocks:
                chapters.append(cur)
                cur = {"title": "续", "blocks": []}
        if cur["blocks"]:
            chapters.append(cur)
    else:
        for i in range(0, len(blocks), max_blocks):
            chunk = blocks[i:i + max_blocks]
            chapters.append({"title": f"第 {i // max_blocks + 1} 部分", "blocks": chunk})
    if not chapters:
        chapters = [{"title": "正文", "blocks": []}]
    return chapters


def _outline_chapters(tree: list[dict], blocks: list[dict]) -> list[dict]:
    """Assign blocks to outline nodes in preorder.

    Each chapter gets the blocks starting on its page up to the page before
    the next preorder node. Returns nested nodes with a `file` id when they
    own content.
    """
    import bisect
    from .outline import flatten_outline

    pre = flatten_outline(tree)
    for n in pre:
        n["blocks"] = []
    if not pre:
        return []
    starts = [n["start"] for n in pre]
    for b in blocks:
        page = b.get("page")
        if page is None:
            idx = 0
        else:
            idx = bisect.bisect_right(starts, page) - 1
            if idx < 0:
                idx = 0
        pre[idx]["blocks"].append(b)

    counter = [0]

    def build(n: dict) -> dict:
        node = {"title": n.get("title", ""), "blocks": n.get("blocks") or [],
                "children": [], "file": None}
        if node["blocks"]:
            counter[0] += 1
            node["file"] = f"chapter{counter[0]}"
        node["children"] = [build(c) for c in n.get("children") or []]
        return node

    return [build(n) for n in tree]


def _collect_chapters(nodes: list[dict]) -> list[dict]:
    out: list[dict] = []
    for n in nodes:
        if n.get("file"):
            out.append(n)
        out.extend(_collect_chapters(n.get("children") or []))
    return out


def _nav_tree(nodes: list[dict]) -> str:
    items: list[str] = []
    for n in nodes:
        link = (f'<a href="{n["file"]}.xhtml">{esc(n["title"])}</a>'
                if n.get("file") else f'<span>{esc(n["title"])}</span>')
        children = n.get("children") or []
        if children:
            inner = _nav_tree(children)
            if inner:
                items.append(f'<li>{link}<ol>{inner}</ol></li>')
            elif n.get("file"):
                items.append(f'<li>{link}</li>')
        elif n.get("file"):
            items.append(f'<li>{link}</li>')
    return "\n".join(items)


def build_epub(title: str, language: str, blocks: list[dict], out_path: Path,
               images_dir: Path | None = None,
               outline_tree: list[dict] | None = None) -> dict:
    if outline_tree:
        tree = _outline_chapters(outline_tree, blocks)
        chapters = _collect_chapters(tree)
        nav_body = _nav_tree(tree)
        if not chapters:
            chapters = split_chapters(blocks)
            nav_body = "\n".join(
                f'<li><a href="chapter{i}.xhtml">{esc(c["title"])}</a></li>'
                for i, c in enumerate(chapters, 1))
    else:
        chapters = split_chapters(blocks)
        nav_body = "\n".join(
            f'<li><a href="chapter{i}.xhtml">{esc(c["title"])}</a></li>'
            for i, c in enumerate(chapters, 1))
    out_path.parent.mkdir(parents=True, exist_ok=True)

    manifest = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '<item id="css" href="style.css" media-type="text/css"/>',
    ]
    spine = []
    toc_items = []
    files: dict[str, bytes] = {}

    for idx, ch in enumerate(chapters, 1):
        cid = ch.get("file") or f"chapter{idx}"
        body = "\n".join(render_block(b) for b in ch["blocks"])
        xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" lang="{language}" xml:lang="{language}">
<head><title>{esc(ch["title"])}</title><link rel="stylesheet" type="text/css" href="style.css"/></head>
<body>
{body}
</body>
</html>
"""
        files[f"OEBPS/{cid}.xhtml"] = xhtml.encode("utf-8")
        manifest.append(f'<item id="{cid}" href="{cid}.xhtml" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="{cid}"/>')
        toc_items.append(f'<li><a href="{cid}.xhtml">{esc(ch["title"])}</a></li>')

    # images
    used_images: set[str] = set()
    if images_dir and images_dir.exists():
        for b in blocks:
            if b.get("kind") == "image" and b.get("src"):
                used_images.add(b["src"])
        for ii, name in enumerate(sorted(used_images), 1):
            p = images_dir / name
            if not p.exists():
                continue
            files[f"OEBPS/images/{name}"] = p.read_bytes()
            media = "image/jpeg" if name.lower().endswith((".jpg", ".jpeg")) else "image/png"
            manifest.append(f'<item id="img{ii}" href="images/{esc(name)}" media-type="{media}"/>')

    nav_body = nav_body or "\n".join(toc_items)
    nav = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="{language}" xml:lang="{language}">
<head><title>{esc(title)}</title></head>
<body>
<nav epub:type="toc" id="toc"><h1>目录</h1><ol>
{nav_body}
</ol></nav>
</body>
</html>
"""
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="{language}">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="bookid">urn:uuid:{uuid.uuid4()}</dc:identifier>
<dc:title>{esc(title)}</dc:title>
<dc:language>{language}</dc:language>
<meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>
</metadata>
<manifest>
{chr(10).join(manifest)}
</manifest>
<spine>
{chr(10).join(spine)}
</spine>
</package>
"""
    container = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""
    with zipfile.ZipFile(out_path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/style.css", CSS.strip(), compress_type=zipfile.ZIP_DEFLATED)
        for path, data in files.items():
            z.writestr(path, data, compress_type=zipfile.ZIP_DEFLATED)
    return {"chapters": len(chapters), "images": len(used_images), "blocks": len(blocks)}
