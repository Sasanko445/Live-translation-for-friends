# -*- coding: utf-8 -*-
"""Сборка релиза: установщик и крупные компоненты.

Что получается в dist/:
  LiveTranslator-Setup-<версия>.exe — установщик-обновление (единицы МБ);
  LiveTranslator-Full-<версия>.exe  — полный офлайн-установщик (среда + модели);
  runtime.zip                       — Python со всеми пакетами (~2 ГБ);
  models-whisper.zip                — модель распознавания;
  models-nllb.zip                   — модель офлайн-перевода.

Компоненты (runtime.zip и models-*.zip) загружаются в GitHub Release с
тегом ``components-v1`` один раз. В каждом обычном релизе достаточно
приложить маленький LiveTranslator-Setup — приложение обновляется им.

Примеры:
  python build/build_release.py              # установщик-обновление
  python build/build_release.py --full       # полный, с runtime и моделями
  python build/build_release.py --runtime    # пересобрать runtime.zip
  python build/build_release.py --models     # пересобрать архивы моделей
  python build/build_release.py --all        # всё сразу и полный установщик
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
PAYLOAD = DIST / "payload"
BUILD = ROOT / "build"
SHARED_MODELS = Path("D:/OpenCode/voice-input/models")
NLLB_SOURCE = ROOT / "models" / "nllb-1.3b-int8"

APP_ITEMS = ["app", "tools", "version.json", "README.md"]


def read_meta() -> dict:
    data = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))
    if not str(data.get("version") or "").strip():
        raise SystemExit("В version.json не указана версия.")
    return data


def stage_payload() -> None:
    if PAYLOAD.exists():
        shutil.rmtree(PAYLOAD)
    PAYLOAD.mkdir(parents=True)
    for name in APP_ITEMS:
        src = ROOT / name
        if not src.exists():
            raise SystemExit(f"Нет файла для установщика: {src}")
        dest = PAYLOAD / name
        if src.is_dir():
            shutil.copytree(
                src,
                dest,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "crash.log"),
            )
        else:
            shutil.copy2(src, dest)
    run_bat = ROOT / "run.bat"
    if run_bat.is_file():
        shutil.copy2(run_bat, PAYLOAD / "run.bat")
    launcher = BUILD / "LiveTranslator.bat"
    if launcher.is_file():
        (PAYLOAD / "build").mkdir(exist_ok=True)
        shutil.copy2(launcher, PAYLOAD / "build" / "LiveTranslator.bat")
    print(f"Payload готов: {PAYLOAD}")


def zip_dir(src: Path, out: Path, prefix: str) -> None:
    if not src.is_dir():
        raise SystemExit(f"Нет папки для архива: {src}")
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    files = [p for p in src.rglob("*") if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    print(f"{out.name}: {len(files)} файлов, {total / 1024 ** 3:.2f} ГБ")
    done = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for index, path in enumerate(files, 1):
            zf.write(path, f"{prefix}/{path.relative_to(src).as_posix()}")
            done += path.stat().st_size
            if index % 500 == 0 or index == len(files):
                print(f"  {index}/{len(files)} ({done / 1024 ** 3:.2f} ГБ)")
    print(f"Готово: {out} ({out.stat().st_size / 1024 ** 3:.2f} ГБ)")


def build_runtime() -> None:
    print("Собираю Python-среду…")
    subprocess.run(
        [sys.executable, str(BUILD / "make_runtime.py")], check=True, cwd=str(ROOT)
    )
    zip_dir(DIST / "runtime", DIST / "runtime.zip", "runtime")
    shutil.rmtree(DIST / "runtime", ignore_errors=True)


def build_models() -> None:
    zip_dir(SHARED_MODELS, DIST / "models-whisper.zip", "models/whisper")
    zip_dir(NLLB_SOURCE, DIST / "models-nllb.zip", "models/nllb-1.3b-int8")


def find_iscc() -> Path:
    candidates = [
        os.environ.get("INNO_ISCC"),
        str(Path(os.environ.get("LOCALAPPDATA", "")) / "InnoSetup6" / "ISCC.exe"),
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        r"C:\Program Files\Inno Setup 6\ISCC.exe",
    ]
    for item in candidates:
        if item and Path(item).is_file():
            return Path(item)
    raise SystemExit(
        "Не найден ISCC.exe (Inno Setup). Поставь Inno Setup 6 или задай "
        "переменную INNO_ISCC."
    )


def build_installer(meta: dict, full: bool) -> Path:
    iscc = find_iscc()
    version = str(meta["version"])
    name = f"LiveTranslator-{'Full' if full else 'Setup'}-{version}.exe"
    args = [
        str(iscc),
        f"/DAppVersion={version}",
        f"/DRepo={meta.get('repo') or ''}",
        f"/DPayloadDir={PAYLOAD}",
        f"/DSetupName={name[:-4]}",
    ]
    if full:
        for need in ("runtime.zip", "models-whisper.zip", "models-nllb.zip"):
            if not (DIST / need).is_file():
                raise SystemExit(
                    f"Нет {DIST / need}. Сначала: build/build_release.py --all"
                )
        args.append(f"/DComponentsDir={DIST}")
    args.append(str(BUILD / "installer.iss"))
    print(f"Компилирую {'полный' if full else 'маленький'} установщик…")
    result = subprocess.run(args, cwd=str(ROOT))
    if result.returncode != 0:
        raise SystemExit(f"ISCC завершился с кодом {result.returncode}")
    setup = DIST / name
    if not setup.is_file():
        raise SystemExit(f"Установщик не появился: {setup}")
    print(f"Готово: {setup} ({setup.stat().st_size / 1024 ** 2:.1f} МБ)")
    return setup


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true", help="полный офлайн-установщик")
    parser.add_argument("--runtime", action="store_true", help="пересобрать runtime.zip")
    parser.add_argument("--models", action="store_true", help="пересобрать архивы моделей")
    parser.add_argument("--all", action="store_true", help="всё: runtime + модели + полный")
    parser.add_argument("--no-installer", action="store_true")
    args = parser.parse_args()

    if args.all:
        args.runtime = args.models = args.full = True

    meta = read_meta()
    DIST.mkdir(exist_ok=True)
    stage_payload()

    if args.runtime:
        build_runtime()
    if args.models:
        build_models()
    if not args.no_installer:
        build_installer(meta, full=args.full)

    print(f"\nРелиз v{meta['version']} (репозиторий: {meta.get('repo') or '—'})")
    print("Загрузи в GitHub Releases:")
    print(f"  dist/LiveTranslator-Setup-{meta['version']}.exe → тег v{meta['version']}")
    if args.full:
        print(f"  dist/LiveTranslator-Full-{meta['version']}.exe  → тот же тег")
    for name in ("runtime.zip", "models-whisper.zip", "models-nllb.zip"):
        if (DIST / name).exists():
            print(f"  dist/{name} → тег components-v1 (загружается один раз)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
