"""OCR driver: wraps the compiled Swift Vision tools."""
from __future__ import annotations

import difflib
import json
import re
import subprocess
import sys
from pathlib import Path
from statistics import median

from .cache import ROOT, parse_page_spec

BINARY = ROOT / "tools" / "ocrntrans2epub-ocr"
LINE_BINARY = ROOT / "tools" / "ocrntrans2epub-line-ocr"


def ensure_binary() -> Path:
    if not BINARY.exists():
        src = ROOT / "tools" / "ocr.swift"
        subprocess.run(
            ["swiftc", "-O", str(src), "-o", str(BINARY)],
            check=True,
        )
    return BINARY


def ensure_line_binary() -> Path:
    if not LINE_BINARY.exists():
        src = ROOT / "tools" / "line_ocr.swift"
        subprocess.run(
            ["swiftc", "-O", str(src), "-o", str(LINE_BINARY)],
            check=True,
        )
    return LINE_BINARY


def ocr_pdf(pdf_path: Path, pages_spec: str | None, out_jsonl: Path,
            langs: str = "en-US,zh-Hans", workers: int = 4,
            page_kinds: dict[int, str] | None = None, force: bool = False) -> Path:
    """Run Vision OCR on pages; writes JSONL and returns its path.

    If a cached JSONL exists with the same selected pages, it is reused.
    """
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(pdf_path))
    selected = parse_page_spec(pages_spec, len(pdf))
    if page_kinds is not None:
        selected = [p for p in selected if page_kinds.get(p) == "scanned"]

    meta_path = out_jsonl.with_suffix(".meta.json")
    if out_jsonl.exists() and meta_path.exists() and not force:
        meta = json.loads(meta_path.read_text())
        if meta.get("pages") == selected and meta.get("langs") == langs:
            return out_jsonl

    ensure_binary()
    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    if not selected:
        out_jsonl.write_text("")
        meta_path.write_text(json.dumps({"pages": [], "langs": langs}))
        return out_jsonl

    # Build compact page spec string from selected list
    ranges: list[str] = []
    start = prev = selected[0]
    for p in selected[1:]:
        if p == prev + 1:
            prev = p
        else:
            ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
            start = prev = p
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")

    cmd = [
        str(BINARY), str(pdf_path),
        "--pages", ",".join(ranges),
        "--langs", langs,
        "--workers", str(workers),
        "--out", str(out_jsonl),
    ]
    proc = subprocess.run(cmd, stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"OCR failed ({proc.returncode}): {proc.stderr[-500:]}")
    out_jsonl.with_suffix(".meta.json").write_text(json.dumps({"pages": selected, "langs": langs}))
    return out_jsonl


def _is_suspect_line(line: dict, page_median: float) -> bool:
    """A line much taller than the body text usually means two lines were merged."""
    h = line["y1"] - line["y0"]
    return h > page_median * 1.45 and h > 24


def _norm_text(s: str) -> str:
    return re.sub(r"[^a-z0-9\u3400-\u9fff]", "", s.lower())


def _similar(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, _norm_text(a), _norm_text(b)).ratio()


def repair_ocr_jsonl(pdf_path: Path, src_jsonl: Path, out_jsonl: Path,
                     langs: str = "en-US,zh-Hans", force: bool = False) -> dict:
    """Re-OCR suspicious merged lines (tall boxes) at higher resolution.

    Reads the raw OCR JSONL, finds lines whose height is far above the page
    median (Vision sometimes merges two visual lines into one box, producing
    garbled text), re-OCR those regions in one batch with the line-level tool,
    and writes a repaired JSONL. Returns repair statistics.
    """
    meta_path = out_jsonl.with_suffix(".meta.json")
    st = src_jsonl.stat()
    sig = {"src_size": st.st_size, "src_mtime": int(st.st_mtime), "langs": langs}
    if not force and out_jsonl.exists() and meta_path.exists():
        meta = json.loads(meta_path.read_text())
        if meta.get("sig") == sig:
            return meta.get("stats", {})

    pages = [json.loads(l) for l in src_jsonl.read_text(encoding="utf-8").splitlines() if l.strip()]
    suspects: list[tuple[int, int]] = []  # (page_index_in_pages, line_index)
    regions: list[dict] = []
    for pi, p in enumerate(pages):
        lines = p.get("lines") or []
        if len(lines) < 3:
            continue
        med = median(l["y1"] - l["y0"] for l in lines)
        for li, l in enumerate(lines):
            if _is_suspect_line(l, med):
                suspects.append((pi, li))
                regions.append({
                    "page": p["page"],
                    "x0": l["x0"], "y0": l["y0"],
                    "x1": l["x1"], "y1": l["y1"],
                })

    stats = {"suspects": len(suspects), "replaced": 0, "split": 0, "unchanged": 0}
    if suspects:
        ensure_line_binary()
        regions_path = out_jsonl.with_suffix(".regions.json")
        regions_path.write_text(json.dumps(regions))
        cmd = [
            str(LINE_BINARY), "--batch", str(regions_path), str(pdf_path),
            "--scale", "2.0", "--pad", "1", "--langs", langs,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"line OCR failed ({proc.returncode}): {proc.stderr[-300:]}")
        results = json.loads(proc.stdout or "[]")
        by_index = {r["index"]: r for r in results}

        # Build replacement plans per page: page_index -> {line_index: new_lines}
        repl: dict[int, dict[int, list[dict]]] = {}
        for ridx in range(len(suspects)):
            pi, li = suspects[ridx]
            p = pages[pi]
            lines = p["lines"]
            orig = lines[li]
            res = by_index.get(ridx)
            if not res or not res.get("lines"):
                stats["unchanged"] += 1
                continue
            new_lines = []
            for nl in res["lines"]:
                text = (nl.get("text") or "").strip()
                if not text:
                    continue
                cy = (nl["y0"] + nl["y1"]) / 2
                if not (orig["y0"] - 3 <= cy <= orig["y1"] + 3):
                    continue
                dup = False
                for other in (lines[li - 1] if li > 0 else None,
                              lines[li + 1] if li + 1 < len(lines) else None):
                    if other and _similar(text, other.get("text", "")) > 0.85:
                        dup = True
                        break
                if dup:
                    continue
                new_lines.append({
                    "text": text,
                    "x0": float(nl["x0"]), "y0": float(nl["y0"]),
                    "x1": float(nl["x1"]), "y1": float(nl["y1"]),
                    "conf": float(nl.get("conf", 0.0)),
                })
            if not new_lines:
                stats["unchanged"] += 1
                continue
            new_chars = sum(len(x["text"]) for x in new_lines)
            old_chars = len(orig.get("text", ""))
            if new_chars < old_chars * 0.6:
                stats["unchanged"] += 1
                continue
            repl.setdefault(pi, {})[li] = new_lines

        # Drop existing lines that geometrically overlap a replacement and
        # repeat its text (Vision sometimes emits the same text twice: once
        # inside the merged tall box, once as its own line).
        for pi, mapping in repl.items():
            lines = pages[pi]["lines"]
            new_all = [nl for nls in mapping.values() for nl in nls]
            drop: set[int] = set()
            for i, old in enumerate(lines):
                if i in mapping:
                    continue
                o_cy = (old["y0"] + old["y1"]) / 2
                for nl in new_all:
                    if not (nl["y0"] - 2 <= o_cy <= nl["y1"] + 2):
                        continue
                    x_overlap = min(old["x1"], nl["x1"]) - max(old["x0"], nl["x0"])
                    if x_overlap <= 0:
                        continue
                    a = _norm_text(old.get("text", ""))
                    b = _norm_text(nl["text"])
                    if not a or not b:
                        continue
                    if a in b or b in a or _similar(old.get("text", ""), nl["text"]) > 0.85:
                        drop.add(i)
                        break
            out_lines: list[dict] = []
            for i, old in enumerate(lines):
                if i in mapping:
                    out_lines.extend(mapping[i])
                elif i in drop:
                    stats["deduped"] = stats.get("deduped", 0) + 1
                else:
                    out_lines.append(old)
            pages[pi]["lines"] = out_lines
            for i in mapping:
                stats["replaced"] += 1
                if len(mapping[i]) > 1:
                    stats["split"] += 1

    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with out_jsonl.open("w", encoding="utf-8") as fh:
        for p in pages:
            fh.write(json.dumps(p, ensure_ascii=False) + "\n")
    meta_path.write_text(json.dumps({"sig": sig, "stats": stats}, ensure_ascii=False))
    return stats
