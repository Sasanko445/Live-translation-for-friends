# -*- coding: utf-8 -*-
"""Версия приложения и репозиторий обновлений.

Версия лежит в version.json рядом с приложением: её читает и само
приложение, и сборщик установщика. Так номер версии правится в одном месте.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FALLBACK_VERSION = "1.0.0"


def _meta() -> dict:
    try:
        return json.loads((ROOT / "version.json").read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return {}


def current_version() -> str:
    return str(_meta().get("version") or FALLBACK_VERSION)


def default_repo() -> str:
    return str(_meta().get("repo") or "").strip()
