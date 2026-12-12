# -*- coding: utf-8 -*-
"""Загрузка и слияние настроек из settings.json."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from . import paths

ROOT = Path(__file__).resolve().parent.parent

# Порядок: среда Python внутри установленной копии, затем общие модели на D:,
# затем папка models рядом с приложением.
DEFAULT_MODEL_DIR = ROOT / "models"
if (ROOT / "models" / "whisper").is_dir():
    DEFAULT_MODEL_DIR = ROOT / "models" / "whisper"
_shared = Path("D:/OpenCode/voice-input/models")
if not (DEFAULT_MODEL_DIR / "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo").is_dir() and (
    _shared / "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo"
).is_dir():
    DEFAULT_MODEL_DIR = _shared


def _default_nllb() -> str:
    for name in ("nllb-1.3b-int8", "nllb-600m-int8"):
        candidate = ROOT / "models" / name
        if candidate.is_dir():
            return str(candidate)
    return str(ROOT / "models" / "nllb-1.3b-int8")


DEFAULT_NLLB = _default_nllb()

DEFAULTS = {
    "asr": {
        "model": "large-v3-turbo",
        "model_dir": str(DEFAULT_MODEL_DIR),
        "device": "auto",
        "compute_type": "int8_float16",
        "language": None,
        "allowed_languages": ["ru", "uk", "en", "fr"],
        "partial_every": 1.2,
        "max_seconds": 7.0,
        "silence_ms": 650,
        "min_seconds": 0.35,
        "energy_multiplier": 3.0,
        "min_energy": 0.0035,
        # Ники, названия игр, термины — подсказка для точного распознавания.
        "hotwords": "",
        # Глубина поиска на финальном проходе: больше — точнее, но медленнее.
        "final_beam": 5,
        # Насколько уверенно модель должна определить язык, чтобы зафиксировать его.
        "language_lock": 0.75,
        # Раз в сколько фраз перепроверять определённый язык (0 — никогда).
        "language_recheck": 5,
    },
    "capture": {
        "mode": "all",
        "device": None,
        "process": None,
    },
    "translate": {
        "mode": "online",
        "target": "ru",
        "local_model": DEFAULT_NLLB,
        "device": "auto",
    },
    "overlay": {
        "opacity": 0.72,
        "width": 760,
        "history": 2,
        "position": "top-left",
        "margin_x": 24,
        "margin_y": 24,
        "x": None,
        "y": None,
    },
    "reply": {
        "enabled": True,
        "my_language": "ru",
        "friend_language": "auto",
        "device": None,
        "output_device": None,
        "monitor": False,
        "passthrough": False,
        "fallback_language": "en",
        "min_seconds": 0.4,
        "max_seconds": 20,
    },
    "tts": {
        "engine": "edge",
        "volume": 1.0,
        "voices": {
            "ru": "ru-RU-DmitryNeural",
            "uk": "uk-UA-OstapNeural",
            "en": "en-US-GuyNeural",
            "fr": "fr-FR-HenriNeural",
        },
    },
    "hotkeys": {
        "reply_hold": "x1",
        "toggle_listen": "x2",
    },
    "updates": {
        "repo": "",
        "check_on_start": True,
    },
}


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load(path: Path | None = None) -> dict:
    path = path or paths.settings_path()
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            data = {}
    return _merge(DEFAULTS, data)


def save(cfg: dict, path: Path | None = None) -> None:
    path = path or paths.settings_path()
    path.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
