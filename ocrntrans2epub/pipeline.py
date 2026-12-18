"""Pipeline orchestration with per-stage caching (content-addressed work dir)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import epub, extract, layout, ocr, outline, plates, probe
from .cache import file_id, parse_page_spec, read_json, work_dir, write_json
from .costs import estimate_cost, is_peak
from .translate import SYSTEM_PROMPT, MAX_CHUNK, Translator

CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
# Bump when block shaping/layout logic changes so stale stage caches are rebuilt.
STAGE_SCHEMA = 8


def is_chinese(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    cjk = sum(1 for c in letters if CJK_RE.match(c))
    return cjk / len(letters) > 0.5


def needs_text_translation(text: str) -> bool:
    text = text.strip()
    if len(text) < 2:
        return False
    return not is_chinese(text)


def block_texts(b: dict) -> list[tuple[str, str]]:
    """Return (field, text) pairs that need to be considered for translation."""
    kind = b.get("kind")
    out: list[tuple[str, str]] = []
    if kind in ("para", "heading", "footnote"):
        out.append(("text", b.get("text", "")))
    elif kind == "image" and b.get("caption"):
        out.append(("caption", b["caption"]))
    return out


def needs_translation(b: dict) -> bool:
    return any(needs_text_translation(t) for _, t in block_texts(b))


class Pipeline:
    def __init__(self, pdf_path: Path, force: bool = False, workers: int = 4,
                 langs: str = "en-US,zh-Hans"):
        self.pdf_path = pdf_path
        self.force = force
        self.workers = workers
        self.langs = langs
        self.workdir = work_dir(pdf_path)
        self.translations = self.workdir.parent.parent / "translations.json"
        self.last_usage: dict | None = None
        self.last_estimate: dict | None = None

    # ---------------------------------------------------------------- stages

    def stage_probe(self) -> dict:
        p = self.workdir / "probe.json"
        data = None if self.force else read_json(p)
        if not data or data.get("signature") != self._signature() or data.get("schema") != STAGE_SCHEMA:
            data = probe.probe_pdf(self.pdf_path)
            data["signature"] = self._signature()
            data["schema"] = STAGE_SCHEMA
            write_json(p, data)
        return data

    def _signature(self) -> dict:
        st = self.pdf_path.stat()
        return {"size": st.st_size, "mtime": int(st.st_mtime)}

    def selected_pages(self, probe_info: dict, pages_spec: str | None) -> list[int]:
        return parse_page_spec(pages_spec, probe_info["page_count"])

    def stage_extract(self, probe_info: dict, pages: list[int]) -> list[dict]:
        p = self.workdir / "extract.json"
        sig = {"pages": pages, "schema": STAGE_SCHEMA, **self._signature()}
        data = None if self.force else read_json(p)
        if data and data.get("sig") == sig:
            return data["blocks"]
        page_kinds = {pg["page"]: pg["kind"] for pg in probe_info["pages"]}
        blocks = extract.extract_pdf(self.pdf_path, ",".join(map(str, pages)),
                                     self.workdir, page_kinds=page_kinds)
        blocks = extract.dedupe(blocks)
        blocks = layout.merge_continuations(blocks)
        write_json(p, {"sig": sig, "blocks": blocks})
        return blocks

    def stage_ocr(self, probe_info: dict, pages: list[int]) -> list[dict]:
        p = self.workdir / "ocr_blocks.json"
        sig = {"pages": pages, "langs": self.langs, "schema": STAGE_SCHEMA, **self._signature()}
        data = None if self.force else read_json(p)
        if data and data.get("sig") == sig:
            return data["blocks"]
        page_kinds = {pg["page"]: pg["kind"] for pg in probe_info["pages"]}
        jsonl = self.workdir / "ocr.jsonl"
        ocr.ocr_pdf(self.pdf_path, ",".join(map(str, pages)), jsonl,
                    langs=self.langs, workers=self.workers,
                    page_kinds=page_kinds, force=self.force)
        repaired = self.workdir / "ocr_repaired.jsonl"
        stats = ocr.repair_ocr_jsonl(self.pdf_path, jsonl, repaired,
                                     langs=self.langs, force=self.force)
        blocks = layout.ocr_blocks(repaired if repaired.exists() else jsonl) if jsonl.exists() else []
        write_json(p, {"sig": sig, "blocks": blocks, "repair": stats})
        return blocks

    def stage_outline(self, probe_info: dict) -> list[dict]:
        """Build nested outline from PDF bookmarks + OCR running-head chapters."""
        bookmarks = outline.read_pdf_outline(self.pdf_path)
        jsonl = self.workdir / "ocr_repaired.jsonl"
        if not jsonl.exists():
            jsonl = self.workdir / "ocr.jsonl"
        chapters = outline.detect_ocr_chapters(jsonl) if jsonl.exists() else []
        return outline.build_outline(probe_info["page_count"], bookmarks, chapters)

    def stage_plates(self, probe_info: dict, pages: list[int]) -> list[dict]:
        """Render full-page plate pages (cover, maps, illustrated titles) to images."""
        jsonl = self.workdir / "ocr_repaired.jsonl"
        if not jsonl.exists():
            jsonl = self.workdir / "ocr.jsonl"
        if not jsonl.exists():
            return []
        page_kinds = {pg["page"]: pg["kind"] for pg in probe_info["pages"]}
        return plates.detect_plates(self.pdf_path, jsonl, pages, page_kinds,
                                    self.workdir / "images", force=self.force)

    def merge_blocks(self, text_blocks: list[dict], ocr_blocks: list[dict]) -> list[dict]:
        allb = [dict(b) for b in text_blocks] + [dict(b) for b in ocr_blocks]
        allb.sort(key=lambda b: b.get("page", 0))
        return allb

    def translate_blocks(self, blocks: list[dict], enabled: bool = True,
                         concurrency: int = 4, api_key: str | None = None,
                         base_url: str | None = None, model: str | None = None) -> list[dict]:
        if not enabled:
            return blocks
        texts: list[str] = []
        for b in blocks:
            for _, t in block_texts(b):
                if needs_text_translation(t):
                    texts.append(t)
        if not texts:
            return blocks
        tr = Translator(self.translations, api_key=api_key, concurrency=concurrency,
                        base_url=base_url, model=model)
        mapping = tr.translate_texts(texts)
        for b in blocks:
            for field, t in block_texts(b):
                if not needs_text_translation(t):
                    continue
                if t in mapping:
                    if field == "text":
                        b["tgt"] = mapping[t]
                    else:
                        b["caption_tgt"] = mapping[t]
        self.last_usage = tr.usage.to_dict()
        self.last_estimate = estimate_cost(tr.model, texts, SYSTEM_PROMPT, MAX_CHUNK)
        return blocks

    def estimate_blocks(self, blocks: list[dict], model: str | None = None) -> dict:
        from . import config as apiconfig
        from .translate import _key
        texts = [t for b in blocks for _, t in block_texts(b) if needs_text_translation(t)]
        unique = list(dict.fromkeys(texts))
        cache = read_json(self.translations, {}) or {}
        model_name = apiconfig.resolve_model(model)
        cached = sum(1 for t in unique if _key(t, model_name) in cache)
        pending = [t for t in unique if _key(t, model_name) not in cache]
        est = estimate_cost(model_name, pending, SYSTEM_PROMPT, MAX_CHUNK)
        est["blocks"] = len(unique)
        est["cached"] = cached
        est["to_translate"] = len(pending)
        return est

    # ---------------------------------------------------------------- run

    def run(self, pages_spec: str | None = None, translate: bool = True,
            title: str | None = None, out: Path | None = None,
            concurrency: int = 4, verbose: bool = True,
            api_key: str | None = None, base_url: str | None = None,
            model: str | None = None, estimate_only: bool = False) -> Path:
        probe_info = self.stage_probe()
        pages = self.selected_pages(probe_info, pages_spec)
        kinds = {pg["page"]: pg["kind"] for pg in probe_info["pages"]}
        text_pages = [p for p in pages if kinds.get(p) in ("text", "mixed")]
        scanned_pages = [p for p in pages if kinds.get(p) == "scanned"]

        if verbose:
            print(f"probe: {probe_info['mode']} pages={probe_info['page_count']} "
                  f"selected={len(pages)} text={len(text_pages)} scanned={len(scanned_pages)}",
                  flush=True)

        blocks: list[dict] = []
        if text_pages:
            text_blocks = self.stage_extract(probe_info, pages)
            blocks.extend(text_blocks)
        if scanned_pages:
            if verbose:
                print(f"ocr: {len(scanned_pages)} pages ...", flush=True)
            ocr_blocks = self.stage_ocr(probe_info, pages)
            plate_blocks = self.stage_plates(probe_info, pages)
            plate_pages = {b["page"] for b in plate_blocks}
            if plate_pages:
                ocr_blocks = [b for b in ocr_blocks if b.get("page") not in plate_pages]
            blocks.extend(ocr_blocks)
            blocks.extend(plate_blocks)
            if verbose and plate_blocks:
                print(f"plates: {len(plate_blocks)} pages -> {sorted(plate_pages)}", flush=True)

        blocks.sort(key=lambda b: b.get("page", 0))

        if estimate_only:
            est = self.estimate_blocks(blocks, model)
            print(f"estimate: blocks={est['blocks']} cached={est['cached']} "
                  f"to_translate={est['to_translate']} chunks={est['chunks']} "
                  f"in_tokens={est['in_tokens']} out_tokens={est['out_tokens']} "
                  f"cost_usd=${est['cost_usd']:.4f} "
                  f"range=${est['cost_low_usd']:.4f}-${est['cost_high_usd']:.4f} "
                  f"{'peak' if est['peak'] else 'off-peak'}", flush=True)
            return out or Path("")

        if translate:
            n = sum(1 for b in blocks if needs_translation(b))
            if verbose:
                print(f"translate: {n} blocks ...", flush=True)
            blocks = self.translate_blocks(blocks, True, concurrency,
                                           api_key=api_key, base_url=base_url, model=model)

        title = title or self.pdf_path.stem
        out = out or (self.workdir.parent.parent.parent / "output" / (self.pdf_path.stem + ".bilingual.epub"))
        tree = self.stage_outline(probe_info)
        if verbose and tree:
            print(f"outline: {len(outline.flatten_outline(tree))} nodes", flush=True)
        info = epub.build_epub(title, "zh-Hans", blocks, out, images_dir=self.workdir / "images",
                               outline_tree=tree or None)
        if verbose:
            print(f"done: chapters={info['chapters']} images={info['images']} "
                  f"blocks={info['blocks']} -> {out}", flush=True)
        return out
