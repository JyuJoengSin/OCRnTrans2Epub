from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from .pipeline import Pipeline


def validate_epub(path: Path) -> list[str]:
    errors: list[str] = []
    if not path.exists():
        return [f"missing output: {path}"]
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        if "mimetype" not in names:
            errors.append("missing mimetype")
        elif z.read("mimetype") != b"application/epub+zip":
            errors.append("bad mimetype content")
        if "META-INF/container.xml" not in names:
            errors.append("missing META-INF/container.xml")
        for n in names:
            if n.endswith((".xhtml", ".opf", ".xml")):
                try:
                    ET.fromstring(z.read(n))
                except ET.ParseError as exc:
                    errors.append(f"xml error in {n}: {exc}")
        # check image refs exist
        for n in names:
            if n.endswith(".xhtml"):
                data = z.read(n).decode("utf-8", "replace")
                import re
                for m in re.finditer(r'<img src="([^"]+)"', data):
                    if "OEBPS/" + m.group(1) not in names:
                        errors.append(f"missing image {m.group(1)} referenced by {n}")
    return errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ocrntrans2epub", description="PDF -> bilingual EPUB")
    ap.add_argument("pdf", help="input PDF path")
    ap.add_argument("--pages", help="page range, e.g. 0-2,10,20-25 (0-based)")
    ap.add_argument("--out", help="output EPUB path")
    ap.add_argument("--title", help="book title (default: file name)")
    ap.add_argument("--no-translate", action="store_true")
    ap.add_argument("--force", action="store_true", help="ignore cached stages")
    ap.add_argument("--workers", type=int, default=4, help="OCR workers")
    ap.add_argument("--concurrency", type=int, default=4, help="translation concurrency")
    ap.add_argument("--langs", default="en-US,zh-Hans", help="OCR languages")
    ap.add_argument("--estimate", action="store_true", help="estimate translation cost only")
    ap.add_argument("--api-key", default=None, help="DeepSeek API key for this run (or set in app)")
    ap.add_argument("--base-url", default=None, help="DeepSeek base URL override")
    ap.add_argument("--model", default=None, help="model name override (default deepseek-chat)")
    ap.add_argument("--validate", action="store_true", default=True)
    args = ap.parse_args(argv)

    pdf = Path(args.pdf).expanduser().resolve()
    if not pdf.exists():
        print(f"not found: {pdf}", file=sys.stderr)
        return 2
    out = Path(args.out).expanduser().resolve() if args.out else None
    pipe = Pipeline(pdf, force=args.force, workers=args.workers, langs=args.langs)
    result = pipe.run(pages_spec=args.pages, translate=not args.no_translate,
                      title=args.title, out=out, concurrency=args.concurrency,
                      api_key=args.api_key, base_url=args.base_url, model=args.model,
                      estimate_only=args.estimate)
    if args.estimate:
        return 0
    errs = validate_epub(result)
    if errs:
        print("validation errors:", file=sys.stderr)
        for e in errs:
            print("  -", e, file=sys.stderr)
        return 1
    print("validated:", result, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
