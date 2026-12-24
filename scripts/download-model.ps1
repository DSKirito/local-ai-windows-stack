<#
.SYNOPSIS
  Скачивает модель с Hugging Face в папку моделей локального ИИ (с докачкой).

.DESCRIPTION
  Файлы .basalt сохраняются в <Root>\Models\Basalt, файлы .gguf - в <Root>\Models\GGUF.
  Если есть aria2c, загрузка идёт в несколько потоков и умеет продолжаться после обрыва.
  Если aria2c нет, используется встроенный curl.exe (тоже с докачкой).
  После загрузки автоматически запускается Router\sync-models.ps1.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\download-model.ps1 -Repo da-z/Qwen4-35B-A3B-Uncensored-NVFP4-Basalt -File Qwen4-35B-A3B-Uncensored-NVFP4.basalt

.EXAMPLE
  # Прямая ссылка на файл (кнопка "download" на странице файла на Hugging Face):
  powershell -ExecutionPolicy Bypass -File .\scripts\download-model.ps1 -Url "https://huggingface.co/<автор>/<репозиторий>/resolve/main/<файл>.gguf"

.EXAMPLE
  # Модель, разбитая на части, или модель с mmproj - положить в отдельную подпапку:
  powershell -ExecutionPolicy Bypass -File .\scripts\download-model.ps1 -Repo автор/репо -File модель-00001-of-00002.gguf -SubDir МояМодель
#>
[CmdletBinding()]
param(
    [string]$Repo,
    [string]$File,
    [string]$Url,
    [string]$Revision = 'main',
    [string]$Root = 'C:\AI',
    [string]$SubDir = '',
    [ValidateSet('auto', 'basalt', 'gguf')]
    [string]$Type = 'auto'
)

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$Root = $Root.TrimEnd('\')

if (-not $Url) {
    if (-not $Repo -or -not $File) {
        Write-Host "Укажите -Repo и -File, либо -Url." -ForegroundColor Yellow
        Write-Host "Пример: .\download-model.ps1 -Repo da-z/Qwen4-35B-A3B-Uncensored-NVFP4-Basalt -File Qwen4-35B-A3B-Uncensored-NVFP4.basalt"
        exit 1
    }
    $Repo = $Repo.Trim('/')
    $encFile = ($File -split '/' | ForEach-Object { [uri]::EscapeDataString($_) }) -join '/'
    $Url = "https://huggingface.co/$Repo/resolve/$Revision/$encFile"
}
if (-not $File) {
    $File = [uri]::UnescapeDataString(([uri]$Url).Segments[-1])
}
$FileName = Split-Path -Leaf ($File -replace '/', '\')

$ext = [System.IO.Path]::GetExtension($FileName).ToLower()
if ($Type -eq 'auto') {
    if ($ext -eq '.basalt') { $Type = 'basalt' }
    elseif ($ext -eq '.gguf') { $Type = 'gguf' }
    else {
        Write-Host "Не могу определить тип файла '$FileName'. Укажите -Type basalt или -Type gguf." -ForegroundColor Yellow
        exit 1
    }
}
$destDir = if ($Type -eq 'basalt') { Join-Path $Root 'Models\Basalt' } else { Join-Path $Root 'Models\GGUF' }
if ($SubDir) { $destDir = Join-Path $destDir $SubDir }
New-Item -ItemType Directory -Force -Path $destDir | Out-Null
$destFile = Join-Path $destDir $FileName

Write-Host "Ссылка:  $Url"
Write-Host "Куда:    $destFile"

if ((Test-Path $destFile) -and -not (Test-Path "$destFile.aria2") -and ((Get-Item $destFile).Length -gt 0)) {
    Write-Host "Файл уже скачан." -ForegroundColor Green
} else {
    $drive = (Get-Item $destDir).PSDrive
    if ($drive) { Write-Host ("Свободно на диске {0}: {1:N1} ГБ" -f $drive.Name, ($drive.Free / 1GB)) }

    $aria = Get-ChildItem -Path (Join-Path $Root 'Tools\aria2') -Filter aria2c.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($aria) {
        Write-Host "Загрузка через aria2 (несколько потоков, с докачкой)..." -ForegroundColor Cyan
        & $aria.FullName --disable-ipv6=true --continue=true --max-connection-per-server=16 --split=16 --min-split-size=16M --file-allocation=none --auto-file-renaming=false --console-log-level=warn --summary-interval=10 --dir=$destDir --out=$FileName $Url
        if ($LASTEXITCODE -ne 0) {
            Write-Host "aria2 не смог скачать файл, пробую встроенный curl.exe..." -ForegroundColor Yellow
            & curl.exe -L --fail --retry 5 --retry-delay 3 -C - -o $destFile $Url
        }
        if ($LASTEXITCODE -ne 0) {
            Write-Host "Загрузка прервана. Запустите эту же команду ещё раз - она продолжится с места остановки." -ForegroundColor Yellow
            exit $LASTEXITCODE
        }
    } else {
        Write-Host "aria2c не найден, использую curl.exe (с докачкой)..." -ForegroundColor Cyan
        & curl.exe -L --fail --retry 5 --retry-delay 3 -C - -o $destFile $Url
        if ($LASTEXITCODE -ne 0) {
            Write-Host "Загрузка прервана. Запустите эту же команду ещё раз - она продолжится с места остановки." -ForegroundColor Yellow
            exit $LASTEXITCODE
        }
    }
    Write-Host ("Готово: {0:N2} ГБ" -f ((Get-Item $destFile).Length / 1GB)) -ForegroundColor Green
}

$sync = Join-Path $Root 'Router\sync-models.ps1'
if (Test-Path $sync) {
    Write-Host "Обновляю список моделей..." -ForegroundColor Cyan
    & powershell -NoProfile -ExecutionPolicy Bypass -File $sync
} else {
    Write-Host "Не найден $sync - запустите Refresh-Models.bat после установки." -ForegroundColor Yellow
}
Write-Host "Если llama-swap уже запущен, новая модель появится в списке моделей Open WebUI (обновите страницу)."
