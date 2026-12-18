"""Translation via DeepSeek API with paragraph-level cache, usage accounting
and thread-safe cache persistence."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import config as apiconfig
from .cache import write_json
from .costs import Usage, estimate_cost, is_peak

SYSTEM_PROMPT = (
    "You are a literary translator. Translate the user's text into natural, accurate "
    "Simplified Chinese. Preserve proper nouns and names. Output only the translation, "
    "with no explanations, no notes, and no source text."
)
MAX_CHUNK = 3500


def get_api_key() -> str:
    return apiconfig.resolve_api_key()


def _key(text: str, model: str) -> str:
    # The model name is part of the cache key; the prompt is constant.
    return hashlib.sha256((model + "\x00" + SYSTEM_PROMPT + "\x00" + text).encode()).hexdigest()


class Translator:
    def __init__(self, cache_path: Path, api_key: str | None = None,
                 concurrency: int = 4, temperature: float = 0.3,
                 base_url: str | None = None, model: str | None = None,
                 temperature_override: float | None = None):
        self.cache_path = cache_path
        self.cache: dict = json.loads(cache_path.read_text()) if cache_path.exists() else {}
        self.api_key = api_key
        self.concurrency = max(1, concurrency)
        self.temperature = temperature if temperature_override is None else temperature_override
        self.base_url = apiconfig.resolve_base_url(base_url)
        self.model = apiconfig.resolve_model(model)
        self.usage = Usage()
        self._lock = threading.Lock()
        self._dirty = 0
        self._last_save = time.monotonic()

    # ------------------------------------------------------------ persistence

    def _save(self, force: bool = True) -> None:
        """Atomic, thread-safe cache write.

        Concurrent writers each use a unique temp file in the same directory so
        no thread can rename another thread's temp file away.
        """
        with self._lock:
            if not force and self._dirty < 10 and time.monotonic() - self._last_save < 5.0:
                return
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            snapshot = dict(self.cache)
            tmp = self.cache_path.with_name(
                f".{self.cache_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            )
            try:
                tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=1),
                               encoding="utf-8")
                os.replace(tmp, self.cache_path)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            self._dirty = 0
            self._last_save = time.monotonic()

    def _put(self, k: str, value: str) -> None:
        with self._lock:
            self.cache[k] = value
            self._dirty += 1
        self._save(force=False)

    # ------------------------------------------------------------------- API

    def _api(self, text: str) -> str:
        import urllib.error
        import urllib.request

        if self.api_key is None:
            self.api_key = apiconfig.resolve_api_key()
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
            "temperature": self.temperature,
            "max_tokens": 4096,
        }
        data = json.dumps(payload).encode()
        last_err: Exception | None = None
        peak = is_peak()
        for attempt in range(4):
            req = urllib.request.Request(
                self.base_url,
                data=data,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=180) as resp:
                    body = json.load(resp)
                usage = body.get("usage") or {}
                with self._lock:
                    self.usage.add(self.model, usage, peak)
                return body["choices"][0]["message"]["content"].strip()
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", "replace")[:300]
                except Exception:
                    pass
                last_err = RuntimeError(f"HTTP {exc.code} {detail}")
                if exc.code in (400, 401, 402, 403):
                    break  # do not retry auth / balance / bad request errors
                time.sleep(2 * (attempt + 1))
            except Exception as exc:
                last_err = exc
                time.sleep(2 * (attempt + 1))
        with self._lock:
            self.usage.failed += 1
        raise RuntimeError(f"DeepSeek 翻译失败: {last_err}")

    # -------------------------------------------------------------- translate

    def translate_one(self, text: str) -> str:
        k = _key(text, self.model)
        with self._lock:
            if k in self.cache:
                return self.cache[k]
        if len(text) > MAX_CHUNK:
            parts = [text[i:i + MAX_CHUNK] for i in range(0, len(text), MAX_CHUNK)]
            out = "".join(self.translate_one(p) for p in parts)
            self._put(k, out)
            return out
        out = self._api(text)
        self._put(k, out)
        return out

    def translate_texts(self, texts: list[str], progress: bool = True) -> dict[str, str]:
        """Translate unique texts concurrently; returns text -> translation."""
        unique = list(dict.fromkeys(texts))
        with self._lock:
            missing = [t for t in unique if _key(t, self.model) not in self.cache]
            cached = len(unique) - len(missing)
        self.usage.cached_blocks += cached
        if missing:
            peak = is_peak()
            est = estimate_cost(self.model, missing, SYSTEM_PROMPT, MAX_CHUNK, peak)
            print(f"estimate: blocks={len(unique)} cached={cached} to_translate={len(missing)} "
                  f"chunks={est['chunks']} in_tokens={est['in_tokens']} "
                  f"out_tokens={est['out_tokens']} "
                  f"cost_usd=${est['cost_usd']:.4f} "
                  f"(range ${est['cost_low_usd']:.4f}-${est['cost_high_usd']:.4f}, "
                  f"{'peak' if peak else 'off-peak'})", flush=True)
            with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
                futs = {pool.submit(self.translate_one, t): t for t in missing}
                done = 0
                for fut in as_completed(futs):
                    t = futs[fut]
                    try:
                        fut.result()
                    except Exception as exc:
                        print(f"翻译失败: {t[:60]!r}: {exc}", file=sys.stderr, flush=True)
                    done += 1
                    if progress and (done % 10 == 0 or done == len(missing)):
                        print(f"translated {done}/{len(missing)} "
                              f"cost_usd=${self.usage.cost_usd:.4f}", flush=True)
            self._save(force=True)
        # Always guarantee the cache is flushed.
        with self._lock:
            dirty = self._dirty > 0
        if dirty or not missing:
            self._save(force=True)
        print(f"usage: {self.usage.summary_line()}", flush=True)
        return {t: self.cache[_key(t, self.model)] for t in unique
                if _key(t, self.model) in self.cache}
