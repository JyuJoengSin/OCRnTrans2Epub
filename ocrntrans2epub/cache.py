from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _cache_dir() -> Path:
    override = os.environ.get("OCRNTRANS2EPUB_CACHE")
    if override:
        return Path(override).expanduser()
    return ROOT / "cache"


CACHE_DIR = _cache_dir()
WORK_DIR = CACHE_DIR / "work"


def _slug(name: str) -> str:
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "-", name).strip("-")
    return (s or "doc")[:40]


def file_id(path: Path) -> str:
    st = path.stat()
    h = hashlib.sha1(f"{path.resolve()}:{st.st_size}:{int(st.st_mtime)}".encode()).hexdigest()[:10]
    return f"{_slug(path.stem)}-{h}"


def work_dir(path: Path) -> Path:
    d = WORK_DIR / file_id(path)
    d.mkdir(parents=True, exist_ok=True)
    return d


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def parse_page_spec(spec: str | None, total: int) -> list[int]:
    if not spec:
        return list(range(total))
    pages: list[int] = []
    seen = set()
    for part in spec.split(","):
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


def spec_hash(pages: list[int]) -> str:
    return hashlib.sha1(",".join(map(str, pages)).encode()).hexdigest()[:10]
