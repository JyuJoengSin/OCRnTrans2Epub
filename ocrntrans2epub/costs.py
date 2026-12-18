"""Pricing, peak/off-peak detection, token estimation and usage accounting.

Prices are USD per 1M tokens from DeepSeek's public pricing page
(https://api-docs.deepseek.com/quick_start/pricing, fetched 2026-12-18).
DeepSeek's prices change; update PRICING_USD_PER_M when they do.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Iterable

# USD per 1M tokens
PRICING_USD_PER_M = {
    "deepseek-flash": {
        "hit":  {"peak": 0.006, "offpeak": 0.003},
        "miss": {"peak": 0.3,   "offpeak": 0.15},
        "out":  {"peak": 1.2,   "offpeak": 0.6},
    },
    "deepseek-v4-pro": {
        "hit":  {"peak": 0.044, "offpeak": 0.022},
        "miss": {"peak": 1.32,  "offpeak": 0.66},
        "out":  {"peak": 3.96,  "offpeak": 1.98},
    },
}

# Names DeepSeek accepts that map to a server-side model id
ALIASES = {
    "deepseek-chat": "deepseek-flash",
    "deepseek-reasoner": "deepseek-v4-pro",
}

# Fallback when the API does not report token usage (conservative estimate)
DEFAULT_MODEL_KEY = "deepseek-flash"


def is_peak(dt: datetime | None = None) -> bool:
    """DeepSeek peak hours: Mon-Fri 01:00-04:00 and 06:00-10:00 UTC.

    Chinese public holidays are excluded in the official rules; we do not model
    them, which only over-estimates cost on a few holiday weekdays.
    """
    dt = dt or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if dt.weekday() >= 5:
        return False
    h = dt.hour
    return (1 <= h < 4) or (6 <= h < 10)


def resolve_pricing(model: str) -> dict:
    m = (model or "").strip().lower()
    if m in PRICING_USD_PER_M:
        return PRICING_USD_PER_M[m]
    if m in ALIASES:
        return PRICING_USD_PER_M[ALIASES[m]]
    for key, table in PRICING_USD_PER_M.items():
        if m.startswith(key.replace("deepseek-", "")):
            return table
    return PRICING_USD_PER_M[DEFAULT_MODEL_KEY]


def price_per_m(model: str, kind: str, peak: bool) -> float:
    table = resolve_pricing(model)[kind]
    return table["peak"] if peak else table["offpeak"]


def compute_cost_usd(model: str, prompt_tokens: int, completion_tokens: int,
                     cache_hit_tokens: int, cache_miss_tokens: int,
                     peak: bool) -> float:
    """Cost in USD for one request (or an aggregated set of requests)."""
    hit = max(0, cache_hit_tokens)
    miss = max(0, cache_miss_tokens)
    # Some gateways omit cache breakdown; treat the remainder as cache misses.
    accounted = hit + miss
    if accounted < prompt_tokens:
        miss += prompt_tokens - accounted
    elif accounted > prompt_tokens and prompt_tokens > 0:
        # trust the breakdown proportions if totals disagree
        pass
    out = max(0, completion_tokens)
    return (hit * price_per_m(model, "hit", peak)
            + miss * price_per_m(model, "miss", peak)
            + out * price_per_m(model, "out", peak)) / 1_000_000.0


@dataclass
class Usage:
    """Accumulated API usage and cost for one run."""
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    cost_usd: float = 0.0
    failed: int = 0
    cached_blocks: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, model: str, usage: dict, peak: bool) -> None:
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        hit = usage.get("prompt_cache_hit_tokens")
        miss = usage.get("prompt_cache_miss_tokens")
        if hit is None:
            details = usage.get("prompt_tokens_details") or {}
            hit = details.get("cached_tokens")
        if hit is None:
            hit = 0
        if miss is None:
            miss = max(0, prompt - int(hit))
        hit = int(hit)
        miss = int(miss)
        self.requests += 1
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.cache_hit_tokens += hit
        self.cache_miss_tokens += miss
        self.cost_usd += compute_cost_usd(model, prompt, completion, hit, miss, peak)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["total_tokens"] = self.total_tokens
        d["cost_usd"] = round(self.cost_usd, 6)
        return d

    def summary_line(self) -> str:
        return (f"requests={self.requests} prompt_tokens={self.prompt_tokens} "
                f"completion_tokens={self.completion_tokens} "
                f"cache_hit_tokens={self.cache_hit_tokens} "
                f"cache_miss_tokens={self.cache_miss_tokens} "
                f"cost_usd=${self.cost_usd:.4f}")


# ---------------------------------------------------------------- estimation

def estimate_text_tokens(text: str) -> float:
    """Rough token count without a tokenizer (English ~4 chars/token,
    Chinese ~1 token/char, other scripts in between)."""
    ascii_n = 0
    cjk_n = 0
    other = 0
    for ch in text:
        o = ord(ch)
        if o < 128:
            ascii_n += 1
        elif 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF:
            cjk_n += 1
        else:
            other += 1
    return ascii_n / 3.8 + cjk_n * 1.05 + other * 0.75


def estimate_cost(model: str, texts: Iterable[str], system_prompt: str,
                  max_chunk: int = 3500, peak: bool | None = None) -> dict:
    """Estimate translation cost from the texts that need translating.

    Splits long texts the same way the translator does so the request count
    matches. Output tokens are estimated at 0.55-0.95x of input tokens for
    an English->Chinese task, giving a low/high range around the point value.
    """
    peak = is_peak() if peak is None else peak
    sys_tok = estimate_text_tokens(system_prompt)
    chunks = 0
    in_tok = 0.0
    for t in texts:
        if not t.strip():
            continue
        n = len(t)
        parts = max(1, -(-n // max_chunk))
        chunks += parts
        in_tok += estimate_text_tokens(t) + parts * sys_tok
    # Output: Chinese translation is typically shorter in tokens than English.
    out_low = in_tok * 0.55
    out_mid = in_tok * 0.75
    out_high = in_tok * 0.95
    # Input cache hits are likely for the repeated system prompt and shared
    # text; estimate mostly cache-miss for upper bound and a small hit share.
    hit_frac = 0.05
    def cost_at(out_tok: float, miss_frac: float) -> float:
        in_miss = in_tok * miss_frac
        in_hit = in_tok * (1 - miss_frac)
        return compute_cost_usd(model, int(in_tok), int(out_tok),
                                int(in_hit), int(in_miss), peak)
    low = cost_at(out_low, 0.85)
    mid = cost_at(out_mid, 1.0 - hit_frac)
    high = cost_at(out_high, 1.0)
    return {
        "chunks": chunks,
        "in_tokens": int(round(in_tok)),
        "out_tokens": int(round(out_mid)),
        "cost_usd": round(mid, 6),
        "cost_low_usd": round(low, 6),
        "cost_high_usd": round(high, 6),
        "peak": peak,
        "pricing": {
            "model": ALIASES.get(model.strip().lower(), model.strip().lower()),
            "miss_per_m": price_per_m(model, "miss", peak),
            "hit_per_m": price_per_m(model, "hit", peak),
            "out_per_m": price_per_m(model, "out", peak),
        },
    }
