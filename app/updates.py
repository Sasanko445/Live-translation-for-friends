# -*- coding: utf-8 -*-
"""Проверка и установка обновлений через GitHub Releases.

Релиз на GitHub имеет тег вида ``v1.2.3`` и прикреплённые файлы. Нас
интересует установщик ``LiveTranslator-Setup-<версия>.exe``: его имя
начинается с ``LiveTranslator-Setup``. Остальные файлы (runtime/models)
установщик скачивает сам при первой установке.

Если репозиторий не задан или GitHub недоступен, приложение просто
продолжает работать — обновления необязательны.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

API_URL = "https://api.github.com/repos/{repo}/releases/latest"
USER_AGENT = "LiveTranslator/1.0 (update check)"


class UpdateError(RuntimeError):
    """Проверка/скачивание обновления не удались."""


@dataclass
class UpdateInfo:
    version: str
    notes: str
    setup_url: str | None
    page_url: str | None

    def summary(self) -> str:
        text = f"Доступна версия {self.version}"
        if not self.setup_url:
            text += " (файл установщика в релизе не найден)"
        return text


def normalize_repo(text: str) -> str:
    """Приводит ссылку или имя к виду ``owner/repo``.

    Принимаем всё, что может попасть в настройки: ``a/b``,
    ``https://github.com/a/b``, ``git@github.com:a/b.git``.
    """
    value = (text or "").strip()
    if not value:
        return ""
    value = re.sub(r"^git@github\.com:", "", value)
    value = re.sub(r"^https?://(www\.)?github\.com/", "", value)
    value = re.sub(r"\.git$", "", value)
    value = value.strip("/")
    parts = [p for p in value.split("/") if p]
    if len(parts) < 2:
        return ""
    return f"{parts[0]}/{parts[1]}"


def parse_version(text: str) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", text or "")
    parts = [int(n) for n in numbers[:3]]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(latest: str, current: str) -> bool:
    return parse_version(latest) > parse_version(current)


def parse_release(data: dict, current: str) -> UpdateInfo | None:
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        return None
    version = tag.lstrip("vV")
    if not is_newer(version, current):
        return None
    setup_url = None
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "").lower()
        if name.startswith("livetranslator-setup") and name.endswith(".exe"):
            setup_url = str(asset.get("browser_download_url") or "") or None
            break
    return UpdateInfo(
        version=version,
        notes=str(data.get("body") or "").strip(),
        setup_url=setup_url,
        page_url=str(data.get("html_url") or "") or None,
    )


def latest_release(repo: str, current: str, timeout: float = 10.0) -> UpdateInfo | None:
    repo = normalize_repo(repo)
    if not repo:
        raise UpdateError("не задан репозиторий обновлений")
    request = urllib.request.Request(
        API_URL.format(repo=repo),
        headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("в репозитории пока нет релизов") from exc
        raise UpdateError(f"GitHub ответил {exc.code}") from exc
    except Exception as exc:  # noqa: BLE001
        raise UpdateError(f"нет связи с GitHub: {exc}") from exc
    return parse_release(data, current)


def download(url: str, dest: Path, progress=None, timeout: float = 30.0) -> Path:
    """Скачивает файл, сообщая процент через ``progress``."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        with dest.open("wb") as handle:
            while True:
                chunk = response.read(262144)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                if progress is not None:
                    percent = int(done * 100 / total) if total else 0
                    progress(percent, done, total)
    return dest


def download_setup(url: str, version: str, progress=None) -> Path:
    name = f"LiveTranslator-Setup-{version}.exe"
    dest = Path(tempfile.gettempdir()) / "LiveTranslator" / name
    if dest.is_file() and dest.stat().st_size > 1024 * 1024:
        return dest
    return download(url, dest, progress=progress)


def start_installer(path: Path) -> None:
    subprocess.Popen(
        [str(path), "/SILENT", "/SUPPRESSMSGBOXES", "/CLOSEAPPLICATIONS", "/NORESTART"],
        close_fds=True,
    )
