# -*- coding: utf-8 -*-
# Публикация релиза на GitHub. Запускать ПОСЛЕ gh auth login.
#
#   powershell -ExecutionPolicy Bypass -File build\publish.ps1
#
# Что делает:
#   1. проверяет, что gh авторизован;
#   2. заводит репозиторий (если его ещё нет) и заливает код;
#   3. создаёт релиз v<версия> с маленьким установщиком;
#   4. один раз заливает components-v1 с runtime.zip и моделями.

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$env:Path = 'C:\Program Files\Git\cmd;' + $env:Path
$env:PYTHONIOENCODING = 'utf-8'

$meta = Get-Content (Join-Path $root 'version.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$version = $meta.version
$repo = $meta.repo
$tag = "v$version"
$setup = Join-Path $root "dist\LiveTranslator-Setup-$version.exe"

if (-not $repo) { throw 'В version.json не указан repo.' }
if (-not (Test-Path $setup)) {
    throw "Нет установщика: $setup. Сначала: .venv\Scripts\python.exe build\build_release.py"
}

gh auth status 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Нужно войти в GitHub: gh auth login' }

# --- код ---
gh repo view $repo --json name 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Репозитория $repo ещё нет — создаю…"
    gh repo create $repo --private --source . --remote origin --push
} else {
    if (-not (git remote)) { git remote add origin "https://github.com/$repo.git" }
    if (-not (git config user.email)) {
        git config user.name 'Sasanko445'
        git config user.email 'Sasanko445@users.noreply.github.com'
    }
    git add -A
    git commit -m "Версия $version" 2>$null
    git push -u origin HEAD
}

# --- релиз с установщиком ---
$notes = if ($meta.notes) { $meta.notes } else { "Версия $version" }
Write-Host "Создаю релиз $tag…"
gh release create $tag $setup --title $version --notes $notes --latest

# --- крупные компоненты, один раз ---
$components = @('runtime.zip', 'models-whisper.zip', 'models-nllb.zip') |
    ForEach-Object { Join-Path $root "dist\$_" } | Where-Object { Test-Path $_ }

if ($components) {
    $existing = gh release view components-v1 --json tagName 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Заливаю компоненты (это долго, ~4 ГБ)…"
        gh release create components-v1 @components --title 'Компоненты' `
            --notes 'Среда Python и модели. Загружается один раз, обновления её не трогают.'
    } else {
        $names = $components | ForEach-Object { Split-Path $_ -Leaf }
        Write-Host "Релиз components-v1 уже есть — обновляю файлы: $($names -join ', ')"
        gh release upload components-v1 @components --clobber
    }
}

Write-Host ""
Write-Host "Готово. Релиз: https://github.com/$repo/releases/tag/$tag"
Write-Host "Проверка обновления из приложения: открой панель → блок «Обновления»."
