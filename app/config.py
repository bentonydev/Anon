"""Configurações globais, diretórios, perfis de velocidade e utilitários."""

import json
import os
import re
from pathlib import Path
from typing import Any, List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
ASSETS_DIR = BASE_DIR / "assets"

CONFIG_FILE = BASE_DIR / "thrudheim_config.json"
LEGACY_CONFIG_FILE = BASE_DIR / "bunker_config.json"
QUEUE_FILE = BASE_DIR / "thrudheim_queue.json"
LEGACY_QUEUE_FILE = BASE_DIR / "bunker_queue.json"
JOBS_STATE_DIR = BASE_DIR / "jobs_state"
CACHE_DIR = BASE_DIR / "cache_thrudheim"
CUSTOM_BG_FILE = BASE_DIR / "banner_custom.png"

JOBS_STATE_DIR.mkdir(exist_ok=True)
CACHE_DIR.mkdir(exist_ok=True)

DEFAULT_CONFIG = {
    "api_id": os.getenv("TELEGRAM_API_ID", ""),
    "api_hash": os.getenv("TELEGRAM_API_HASH", ""),
    "session_name": os.getenv("TELEGRAM_SESSION", "minha_sessao"),
}

WARMUP_CONFIG = {
    "enabled": True,
    "step_delay_min": 2.2,
    "step_delay_max": 3.8,
    "dialogs_preview_limit": 40,
    "final_cooldown": 4.0,
}

SPEED_PROFILES = {
    "conservador": {
        "label": "Conservador (Conta Nova)",
        "batch_size": 10,
        "ramp_start_batch": 5,
        "batch_delay": 2.6,
        "single_delay": 0.65,
        "pause_every": 250,
        "pause_seconds": 40,
        "topic_delay": 2.4,
        "scan_wait": 1.5,
        "max_mpm": 180,
        "job_cooldown": 18,
    },
    "turbo_seguro": {
        "label": "Turbo Seguro (Recomendado)",
        "batch_size": 20,
        "ramp_start_batch": 8,
        "batch_delay": 1.8,
        "single_delay": 0.40,
        "pause_every": 450,
        "pause_seconds": 35,
        "topic_delay": 1.8,
        "scan_wait": 1.2,
        "max_mpm": 380,
        "job_cooldown": 12,
    },
    "velocidade_maxima": {
        "label": "Velocidade Máxima (Conta Antiga)",
        "batch_size": 30,
        "ramp_start_batch": 10,
        "batch_delay": 1.35,
        "single_delay": 0.28,
        "pause_every": 650,
        "pause_seconds": 30,
        "topic_delay": 1.5,
        "scan_wait": 1.0,
        "max_mpm": 580,
        "job_cooldown": 10,
    },
}


def load_json(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def save_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    source = CONFIG_FILE if CONFIG_FILE.exists() else LEGACY_CONFIG_FILE
    saved = load_json(source, {})
    if "session_tele" in saved and "session_name" not in saved:
        saved["session_name"] = saved["session_tele"]
    cfg.update(saved)
    return cfg


def load_initial_queue() -> List[dict]:
    source = QUEUE_FILE if QUEUE_FILE.exists() else LEGACY_QUEUE_FILE
    data = load_json(source, [])
    return data if isinstance(data, list) else []


def list_local_sessions() -> List[str]:
    return [p.stem for p in sorted(BASE_DIR.glob("*.session"))]


def parse_chat_ref(raw: Any) -> Any:
    if isinstance(raw, int):
        return raw
    s = str(raw or "").strip()
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return s


def fmt_eta(seconds: float) -> str:
    if seconds <= 0 or seconds > 86400 * 30:
        return "--"
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m:02d}m"
    if m > 0:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"


def fmt_min_sec(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    m, sec = divmod(s, 60)
    if m > 0:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"


def detect_bg_image() -> Optional[Path]:
    candidates = [
        CUSTOM_BG_FILE,
        ASSETS_DIR / "banner.png",
        ASSETS_DIR / "banner.jpg",
        ASSETS_DIR / "banner.jpeg",
        ASSETS_DIR / "banner.webp",
        BASE_DIR / "banner.png",
        BASE_DIR / "banner.jpg",
        BASE_DIR / "banner.jpeg",
        BASE_DIR / "_ (9).jpeg",
        BASE_DIR / "_ (9).png",
        BASE_DIR / "bg.png",
        BASE_DIR / "bg.jpg",
    ]
    for p in candidates:
        if p.exists() and p.is_file():
            return p
    for folder in (ASSETS_DIR, BASE_DIR):
        if not folder.exists():
            continue
        for ext in ("*.png", "*.jpg", "*.jpeg", "*.webp"):
            found = list(folder.glob(ext))
            if found:
                return found[0]
    return None
