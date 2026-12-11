# -*- coding: utf-8 -*-
# Публикация релиза на GitHub. Запускать так:
#
#   powershell -ExecutionPolicy Bypass -File build\publish.ps1
#
# Если вход в GitHub не выполнен, скрипт сам его предложит.

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$env:Path = 'C:\Program Files\Git\cmd;' + $env:Path
$env:PYTHONIOENCODING = 'utf-8'

# gh не всегда в PATH после установки — ищем в стандартных местах.
$ghExe = @('C:\Program Files\GitHub CLI\gh.exe',
           "$env:LOCALAPPDATA\Programs\GitHub CLI\gh.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if ($ghExe) { $env:Path = (Split-Path $ghExe) + ';' + $env:Path }

# gh и git пишут в stderr обычные отчёты («не авторизован», ход заливки).
# Это не сбой, поэтому ошибки разбираем вручную по коду возврата.
$ErrorActionPreference = 'Continue'

$meta = Get-Content (Join-Path $root 'version.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$version = $meta.version
$repo = $meta.repo
$tag = "v$version"
$setup = Join-Path $root "dist\LiveTranslator-Setup-$version.exe"

if (-not $repo) { throw 'В version.json не указан repo.' }
if (-not (Test-Path $setup)) {
    throw "Нет установщика: $setup. Сначала: .venv\Scripts\python.exe build\build_release.py"
}

# --- вход в GitHub ---
gh auth status *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host ''
    Write-Host 'Нужен вход в GitHub. Сейчас откроется браузер и покажет код — введи его на странице.'
    Write-Host ''
    gh auth login --web --git-protocol https
    gh auth status *> $null
    if ($LASTEXITCODE -ne 0) { throw 'Вход в GitHub не выполнен.' }
}

# --- код ---
gh repo view $repo *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Репозитория $repo ещё нет — создаю…"
    gh repo create $repo --public --source . --remote origin --push
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать репозиторий.' }
} else {
    if (-not (git remote)) { git remote add origin "https://github.com/$repo.git" }
    if (-not (git config user.email)) {
        git config user.name 'Sasanko445'
        git config user.email 'Sasanko445@users.noreply.github.com'
    }
    git add -A
    git commit -m "Версия $version" *> $null
    git push -u origin HEAD
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось залить код в репозиторий.' }
}

# --- релиз с установщиком ---
$notes = if ($meta.notes) { $meta.notes } else { "Версия $version" }
Write-Host "Создаю релиз $tag…"
gh release create $tag $setup --title $version --notes $notes --latest
if ($LASTEXITCODE -ne 0) { throw "Не удалось создать релиз $tag." }

# --- крупные компоненты, один раз ---
$components = @('runtime.zip', 'models-whisper.zip', 'models-nllb.zip') |
    ForEach-Object { Join-Path $root "dist\$_" } | Where-Object { Test-Path $_ }

if ($components) {
    gh release view components-v1 *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Заливаю компоненты (около 4 ГБ, это долго)…"
        gh release create components-v1 @components --title 'Компоненты' `
            --notes 'Среда Python и модели. Загружается один раз, обновления её не трогают.'
        if ($LASTEXITCODE -ne 0) { throw 'Не удалось залить компоненты.' }
    } else {
        $names = $components | ForEach-Object { Split-Path $_ -Leaf }
        Write-Host "Релиз components-v1 уже есть — обновляю файлы: $($names -join ', ')"
        gh release upload components-v1 @components --clobber
        if ($LASTEXITCODE -ne 0) { throw 'Не удалось обновить компоненты.' }
    }
}

Write-Host ''
Write-Host "Готово. Релиз: https://github.com/$repo/releases/tag/$tag"
Write-Host 'Проверка обновления: открой панель приложения, блок «Обновления».'
