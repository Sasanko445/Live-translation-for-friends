# Как выпускать обновление

Коротко: **поправили версию → собрали → залили в GitHub Release**. Приложение
само увидит новый релиз и предложит обновиться кнопкой в панели.

## 1. Поднять версию

Открой `version.json` и увеличь номер:

```json
{
  "version": "1.0.1",
  "repo": "Sasanko445/Live-translation-for-friends",
  "notes": "Что изменилось — этот текст увидит пользователь."
}
```

Правило простое: `1.0.0 → 1.0.1` для правок и `1.1.0` для новых возможностей.
Сравнение числовое, поэтому `1.0.10` больше `1.0.9`.

## 2. Собрать установщик-обновление

```powershell
cd D:\OpenCode\live-translator
.venv\Scripts\python.exe build\build_release.py
```

Получится `dist\LiveTranslator-Setup-<версия>.exe` — обычно 2–3 МБ, только код
приложения. Python-среда и модели у пользователя уже стоят, их не трогаем.

## 3. Залить на GitHub

Нужен один раз установленный [GitHub CLI](https://cli.github.com) и вход:

```powershell
gh auth login
```

Дальше на каждый релиз:

```powershell
cd D:\OpenCode\live-translator
git add -A
git commit -m "Версия 1.0.1"
git push
gh release create v1.0.1 "dist\LiveTranslator-Setup-1.0.1.exe" --title "1.0.1" --notes "Что изменилось"
```

Тег обязан совпадать с версией в `version.json` (с точностью до `v`), а файл —
начинаться с `LiveTranslator-Setup`. По этим двум признакам приложение находит
обновление.

## 4. Проверить

Запусти приложение из установленной копии (не из папки проекта) — при старте оно
само проверит обновления и напишет в журнал `Доступно обновление …`. В панели,
блок «Обновления», появится кнопка «Скачать и установить».

## Компоненты (один раз)

Среда Python и модели весят гигабайты, поэтому лежат отдельным релизом с тегом
`components-v1`. Собираются командой:

```powershell
.venv\Scripts\python.exe build\build_release.py --all --no-installer
```

Файлы `runtime.zip`, `models-whisper.zip`, `models-nllb.zip` заливаются в релиз
`components-v1` один раз:

```powershell
gh release create components-v1 dist\runtime.zip dist\models-whisper.zip dist\models-nllb.zip --title "Компоненты"
```

Пересобирать их нужно только если поменялись зависимости (новый пакет в
`requirements.txt`) или модель распознавания.

## Полный офлайн-установщик

Для нового человека, у которого нет интернета при установке:

```powershell
.venv\Scripts\python.exe build\build_release.py --full
```

`dist\LiveTranslator-Full-<версия>.exe` уже содержит среду и модели. Заливать его
можно в тот же релиз — приложение его игнорирует, обновляется маленьким файлом.

## Если что-то сломалось

- **`Не найден ISCC.exe`** — поставь Inno Setup 6 или задай переменную
  `INNO_ISCC` с путём к `ISCC.exe`.
- **`Не удалось скачать компоненты`** у пользователя — проверь, что релиз
  `components-v1` существует и файлы в нём названы точно так же.
- **Версия не видна** — убедись, что тег в GitHub выглядит как `v1.0.1`, а не
  `release-1.0.1`.
