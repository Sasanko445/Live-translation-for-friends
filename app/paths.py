# -*- coding: utf-8 -*-
"""Где лежат данные приложения: настройки и журналы.

В переносимой копии всё лежит рядом с приложением. Установленная в
Program Files программа не может писать в свою папку, поэтому настройки
и журналы уходят в %APPDATA%\\LiveTranslator.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_APP_DIR: Path | None = None


def _can_write(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:  # noqa: BLE001
        return False


def data_dir() -> Path:
    global _APP_DIR
    if _APP_DIR is not None:
        return _APP_DIR
    override = os.environ.get("LIVE_TRANSLATOR_DATA")
    if override:
        path = Path(override)
    elif _can_write(ROOT):
        path = ROOT
    else:
        base = os.environ.get("APPDATA") or str(Path.home())
        path = Path(base) / "LiveTranslator"
    path.mkdir(parents=True, exist_ok=True)
    _APP_DIR = path
    return path


def settings_path() -> Path:
    return data_dir() / "settings.json"


def logs_dir() -> Path:
    path = data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path
