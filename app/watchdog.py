# -*- coding: utf-8 -*-
"""Сторож процесса: перезапускает переводчик, если он неожиданно закрылся.

Обычный выход (код 0) сторож не трогает. Если приложение падает с ошибкой,
он поднимает его заново. После нескольких падений подряд (меньше чем через
2 минуты работы) автоперезапуск останавливается, чтобы не крутить цикл
бесконечно — подробности остаются в logs/crash.log.
"""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import paths  # noqa: E402

LOGS = paths.logs_dir()
LOG_PATH = LOGS / "watchdog.log"

FAST_CRASH_SECONDS = 120
MAX_FAST_CRASHES = 5
RESTART_DELAY = 3


def log(message: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {message}"
    print(line, flush=True)
    try:
        LOGS.mkdir(exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    # В установленной копии app/ лежит в подпапке; в некоторых сборках — рядом.
    app_dir = ROOT / "app"
    if not (app_dir / "main.py").is_file() and (ROOT.parent / "app" / "main.py").is_file():
        app_dir = ROOT.parent / "app"
    app_root = app_dir.parent
    command = [sys.executable, str(app_dir / "main.py"), *sys.argv[1:]]
    fast_crashes = 0
    log("Сторож запущен.")
    while True:
        started = time.time()
        try:
            code = subprocess.call(command, cwd=str(app_root))
        except KeyboardInterrupt:
            log("Остановлено пользователем.")
            return 0
        except Exception as exc:  # noqa: BLE001
            log(f"Не удалось запустить приложение: {exc}")
            return 1

        lived = time.time() - started
        if code == 0:
            log(f"Приложение закрыто штатно через {lived:.0f} с.")
            return 0

        log(f"Приложение завершилось с кодом {code} через {lived:.0f} с.")
        fast_crashes = fast_crashes + 1 if lived < FAST_CRASH_SECONDS else 0
        if fast_crashes >= MAX_FAST_CRASHES:
            log(
                "Слишком много падений подряд — автоперезапуск остановлен. "
                "Смотри logs/crash.log и logs/translator.log."
            )
            return code
        log(f"Перезапускаю через {RESTART_DELAY} с…")
        try:
            time.sleep(RESTART_DELAY)
        except KeyboardInterrupt:
            log("Остановлено пользователем.")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
