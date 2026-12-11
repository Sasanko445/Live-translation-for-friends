# -*- coding: utf-8 -*-
"""Собирает переносимый Python runtime: базовый Python + пакеты из .venv.

Внутри установщика приложение запускается своим python.exe, поэтому на
компьютере пользователя не нужен установленный Python. Базовый интерпретатор
и пакеты копируются из рабочей копии проекта.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE_PY = Path(sys.base_prefix)
VENV = ROOT / ".venv"
RUNTIME = ROOT / "dist" / "runtime"

SKIP_TOP = {"Doc", "include", "tcl", "Scripts", "site-packages"}
SKIP_DIRS = {"__pycache__", "test", "tests", "idlelib", "tkinter", "ensurepip", "lib2to3"}
SKIP_PKGS = {
    "pip",
    "setuptools",
    "wheel",
    "pkg_resources",
    "_distutils_hack",
    "distutils-precedence.pth",
}


def ignore(_dir: str, names: list[str]) -> set[str]:
    out = set()
    for name in names:
        if name in SKIP_DIRS or name == "__pycache__" or name.endswith(".pyc"):
            out.add(name)
    return out


def copy_base() -> None:
    for item in BASE_PY.iterdir():
        if item.name in SKIP_TOP:
            continue
        dest = RUNTIME / item.name
        if item.is_dir():
            shutil.copytree(item, dest, ignore=ignore, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dest)
    # В базовом Python есть свой site-packages — он нам не нужен.
    base_site = RUNTIME / "Lib" / "site-packages"
    if base_site.exists():
        shutil.rmtree(base_site)


def copy_site_packages() -> None:
    src = VENV / "Lib" / "site-packages"
    if not src.is_dir():
        raise SystemExit(f"Не найден {src}. Сначала создай venv и поставь зависимости.")
    dest = RUNTIME / "Lib" / "site-packages"
    dest.mkdir(parents=True, exist_ok=True)

    def keep(_dir: str, names: list[str]) -> set[str]:
        skipped = set()
        for name in names:
            lower = name.lower()
            if name == "__pycache__" or lower.endswith(".pyc"):
                skipped.add(name)
                continue
            if lower.split("-")[0] in {p.lower() for p in SKIP_PKGS}:
                skipped.add(name)
        return skipped

    shutil.copytree(src, dest, ignore=keep, dirs_exist_ok=True)


def main() -> int:
    if not (VENV / "Scripts" / "python.exe").is_file():
        raise SystemExit("Нет .venv/Scripts/python.exe — собери окружение проекта.")
    if RUNTIME.exists():
        print(f"Удаляю старый {RUNTIME}")
        shutil.rmtree(RUNTIME)
    RUNTIME.mkdir(parents=True)
    print(f"Копирую Python из {BASE_PY}")
    copy_base()
    print("Копирую пакеты из .venv")
    copy_site_packages()
    size = sum(p.stat().st_size for p in RUNTIME.rglob("*") if p.is_file())
    print(f"Готово: {RUNTIME} ({size / 1024 ** 3:.2f} ГБ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
