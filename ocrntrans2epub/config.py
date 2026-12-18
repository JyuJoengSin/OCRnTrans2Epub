"""User-level API settings for OCRnTrans2Epub.

Stored outside the project so the app can be moved to another Mac: the user
enters their own DeepSeek API key (and optionally base URL / model) in the
SwiftUI app or with `ocrntrans2epub --set-api-key`.

Config file: ~/Library/Application Support/OCRnTrans2Epub/config.json (0600)
Override with OCRnTRANS2EPUB_CONFIG=/path/to/config.json.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"  # server alias -> deepseek-flash
API_PATH = "/chat/completions"


def config_path() -> Path:
    env = os.environ.get("OCRnTRANS2EPUB_CONFIG")
    if env:
        return Path(env).expanduser()
    return Path.home() / "Library" / "Application Support" / "OCRnTrans2Epub" / "config.json"


def load_config() -> dict:
    p = config_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(data: dict) -> Path:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return p


def resolve_api_key(explicit: str | None = None) -> str:
    """Priority: explicit argument > DEEPSEEK_API_KEY env > config file > codewhale auth."""
    import subprocess

    if explicit and explicit.strip():
        return explicit.strip()
    env = os.environ.get("DEEPSEEK_API_KEY")
    if env and env.strip():
        return env.strip()
    cfg = load_config()
    if cfg.get("api_key"):
        return str(cfg["api_key"]).strip()
    try:
        out = subprocess.check_output(
            ["codewhale", "auth", "print-api-key", "--provider", "deepseek"],
            text=True, stderr=subprocess.DEVNULL,
        )
        if out.strip():
            return out.strip()
    except Exception:
        pass
    raise RuntimeError(
        "未配置 DeepSeek API key：请在“API 设置”中填写，或设置环境变量 DEEPSEEK_API_KEY"
    )


def resolve_base_url(explicit: str | None = None) -> str:
    url = (explicit or os.environ.get("DEEPSEEK_BASE_URL")
           or load_config().get("base_url") or DEFAULT_BASE_URL)
    url = str(url).strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    return url + API_PATH


def resolve_model(explicit: str | None = None) -> str:
    model = (explicit or os.environ.get("DEEPSEEK_MODEL")
             or load_config().get("model") or DEFAULT_MODEL)
    return str(model).strip()
