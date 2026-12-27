<#
.SYNOPSIS
  Скачивает модель с Hugging Face в папку моделей локального ИИ (с докачкой).

.DESCRIPTION
  Файлы .basalt сохраняются в <Root>\Models\Basalt, файлы .gguf - в <Root>\Models\GGUF.
  Если есть aria2c, загрузка идёт в несколько потоков и умеет продолжаться после обрыва.
  Если aria2c нет, используется встроенный curl.exe (тоже с докачкой).
  После загрузки автоматически запускается Router\sync-models.ps1.

  В скрипт встроен список проверенных моделей. Показать его: -List
  Скачать модель из списка по короткому имени: -Model <имя>

.EXAMPLE
  # Показать список моделей с короткими именами, размерами и командами:
  powershell -ExecutionPolicy Bypass -File .\scripts\download-model.ps1 -List

.EXAMPLE
  # Скачать модель из списка по короткому имени:
  powershell -ExecutionPolicy Bypass -File .\scripts\download-model.ps1 -Model qwen4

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
    [string]$Type = 'auto',
    [string]$Model = '',
    [switch]$List
)

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$Root = $Root.TrimEnd('\')
$MmprojFile = ''
$ExtraFiles = @()

# ---- Каталог проверенных моделей (репозитории и файлы сверены с Hugging Face) ----
# SizeGb - размер файла в ГБ, как его показывает Windows (ГиБ).
$Catalog = @(
    [pscustomobject]@{ Name = 'qwen4';             Group = 'Basalt (NVIDIA RTX 50xx)'; Vram = '16 ГБ'; SizeGb = 32.0; Repo = 'jesdga/Qwen4-35B-A3B-Basalt';                    File = 'Qwen4-35B-A3B-NVFP4.basalt';                    About = 'Рекомендуемая основная: быстрая MoE, умная, понимает фото и видео' }
    [pscustomobject]@{ Name = 'qwen4-uncensored';  Group = 'Basalt (NVIDIA RTX 50xx)'; Vram = '16 ГБ'; SizeGb = 32.0; Repo = 'da-z/Qwen4-35B-A3B-Uncensored-NVFP4-Basalt';     File = 'Qwen4-35B-A3B-Uncensored-NVFP4.basalt';         About = 'Та же Qwen4, но без фильтров отказа: отвечает свободнее' }
    [pscustomobject]@{ Name = 'qwen4-abliterated'; Group = 'Basalt (NVIDIA RTX 50xx)'; Vram = '16 ГБ'; SizeGb = 32.0; Repo = 'SC117/Qwen4-35B-A3B-abliterated-Basalt';         File = 'Qwen4-35B-A3B-abliterated-NVFP4.basalt';        About = 'Qwen4 с убранными отказами другим способом (abliterated)' }
    [pscustomobject]@{ Name = 'qwen4-gguf';         Group = 'Qwen4 в формате GGUF (RTX 30/40, AMD/Intel через Vulkan, ноутбуки с 32+ ГБ RAM)'; Vram = '24+ ГБ или RAM'; SizeGb = 32.8; Repo = 'omko-ai/Qwen4-35B-A3B-llama_cpp-GGUF'; File = 'Qwen4-35B-A3B-llama_cpp-Q4_K_M-35.2GB.gguf'; SubDir = 'Qwen4-35B-A3B-Q4_K_M'; Mmproj = 'mmproj-Qwen4-35B-A3B-llama_cpp-F16-0.9GB.gguf'; About = 'Qwen4 через llama-server, высокое качество (Q4_K_M), понимает картинки' }
    [pscustomobject]@{ Name = 'qwen4-gguf-compact'; Group = 'Qwen4 в формате GGUF (RTX 30/40, AMD/Intel через Vulkan, ноутбуки с 32+ ГБ RAM)'; Vram = '16 ГБ'; SizeGb = 22.8; Repo = 'omko-ai/Qwen4-35B-A3B-llama_cpp-GGUF'; File = 'Qwen4-35B-A3B-llama_cpp-IQ2_XS-24.5GB.gguf'; SubDir = 'Qwen4-35B-A3B-IQ2_XS'; Mmproj = 'mmproj-Qwen4-35B-A3B-llama_cpp-F16-0.9GB.gguf'; About = 'Компактная Qwen4 (IQ2_XS): помещается в 16 ГБ видеопамяти, понимает картинки' }
    [pscustomobject]@{ Name = 'qwen4-gguf-abliterated'; Group = 'Qwen4 в формате GGUF (RTX 30/40, AMD/Intel через Vulkan, ноутбуки с 32+ ГБ RAM)'; Vram = '24+ ГБ или RAM'; SizeGb = 29.8; Repo = 'huihui-ai/Huihui-Qwen4-35B-A3B-abliterated-GGUF'; File = 'unsloth/UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf'; ExtraFiles = @('unsloth/UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf'); SubDir = 'Huihui-Qwen4-35B-A3B-abliterated-UD-IQ4_XS'; Mmproj = 'unsloth/mmproj-BF16.gguf'; About = 'Huihui Qwen4 abliterated (Unsloth UD-IQ4_XS, 2 части + mmproj): без отказов, понимает картинки' }
    [pscustomobject]@{ Name = 'qwen4-gguf-abliterated-compact'; Group = 'Qwen4 в формате GGUF (RTX 30/40, AMD/Intel через Vulkan, ноутбуки с 32+ ГБ RAM)'; Vram = '16 ГБ'; SizeGb = 22.8; Repo = 'huihui-ai/Huihui-Qwen4-35B-A3B-abliterated-GGUF'; File = 'unsloth/UD-IQ2_XS/Qwen4-35B-A3B-UD-IQ2_XS-00001-of-00002.gguf'; ExtraFiles = @('unsloth/UD-IQ2_XS/Qwen4-35B-A3B-UD-IQ2_XS-00002-of-00002.gguf'); SubDir = 'Huihui-Qwen4-35B-A3B-abliterated-UD-IQ2_XS'; Mmproj = 'unsloth/mmproj-BF16.gguf'; About = 'Компактная Huihui Qwen4 abliterated (Unsloth UD-IQ2_XS, 2 части + mmproj): для 16 ГБ VRAM' }
    [pscustomobject]@{ Name = 'qwen3-8b';          Group = 'GGUF, 8 ГБ видеопамяти';   Vram = '8 ГБ';  SizeGb = 4.7;  Repo = 'unsloth/Qwen3-8B-GGUF';                          File = 'Qwen3-8B-Q4_K_M.gguf';                          About = 'Компактная модель на каждый день, хорошо знает русский' }
    [pscustomobject]@{ Name = 'llama31-8b';        Group = 'GGUF, 8 ГБ видеопамяти';   Vram = '8 ГБ';  SizeGb = 4.6;  Repo = 'bartowski/Meta-Llama-3.1-8B-Instruct-GGUF';      File = 'Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf';        About = 'Лёгкий чат, лучше всего на английском' }
    [pscustomobject]@{ Name = 'gemma3-12b';        Group = 'GGUF, 12 ГБ видеопамяти';  Vram = '12 ГБ'; SizeGb = 6.8;  Repo = 'unsloth/gemma-3-12b-it-GGUF';                    File = 'gemma-3-12b-it-Q4_K_M.gguf';                    About = 'Аккуратные тексты и пересказы от Google' }
    [pscustomobject]@{ Name = 'qwen3-14b';         Group = 'GGUF, 12 ГБ видеопамяти';  Vram = '12 ГБ'; SizeGb = 8.4;  Repo = 'unsloth/Qwen3-14B-GGUF';                         File = 'Qwen3-14B-Q4_K_M.gguf';                         About = 'Заметно умнее 8B, хороший баланс качества и размера' }
    [pscustomobject]@{ Name = 'qwen3-14b-abliterated'; Group = 'GGUF, 12 ГБ видеопамяти'; Vram = '12 ГБ'; SizeGb = 8.4; Repo = 'bartowski/huihui-ai_Qwen3-14B-abliterated-GGUF'; File = 'huihui-ai_Qwen3-14B-abliterated-Q4_K_M.gguf'; About = 'Qwen3 14B без фильтров отказа (GGUF)' }
    [pscustomobject]@{ Name = 'mistral-small-24b'; Group = 'GGUF, 16 ГБ видеопамяти';  Vram = '16 ГБ'; SizeGb = 13.3; Repo = 'unsloth/Mistral-Small-24B-Instruct-2501-GGUF';   File = 'Mistral-Small-24B-Instruct-2501-Q4_K_M.gguf';   About = 'Крупная модель для текстов и диалогов' }
    [pscustomobject]@{ Name = 'qwen3-30b-a3b';     Group = 'GGUF, 16 ГБ видеопамяти';  Vram = '16 ГБ'; SizeGb = 17.3; Repo = 'unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF';       File = 'Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf';       About = 'Быстрая MoE для тех, у кого нет RTX 50xx (часть может уйти в RAM)' }
    [pscustomobject]@{ Name = 'qwen3-30b-a3b-q3';  Group = 'GGUF, 16 ГБ видеопамяти';  Vram = '16 ГБ'; SizeGb = 13.7; Repo = 'unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF';       File = 'Qwen3-30B-A3B-Instruct-2507-Q3_K_M.gguf';       About = 'Та же MoE, но сильнее сжата: легче помещается в 16 ГБ' }
    [pscustomobject]@{ Name = 'qwen3-coder-30b';   Group = 'GGUF, 16-24 ГБ';           Vram = '16-24 ГБ'; SizeGb = 17.3; Repo = 'unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF';  File = 'Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf';      About = 'Быстрая MoE для программирования' }
    [pscustomobject]@{ Name = 'qwen3-32b';         Group = 'GGUF, 24 ГБ видеопамяти';  Vram = '24 ГБ'; SizeGb = 18.4; Repo = 'unsloth/Qwen3-32B-GGUF';                         File = 'Qwen3-32B-Q4_K_M.gguf';                         About = 'Крупная плотная модель: качественные рассуждения и тексты' }
    [pscustomobject]@{ Name = 'qwen25-coder-32b';  Group = 'GGUF, 24 ГБ видеопамяти';  Vram = '24 ГБ'; SizeGb = 18.5; Repo = 'bartowski/Qwen2.5-Coder-32B-Instruct-GGUF';      File = 'Qwen2.5-Coder-32B-Instruct-Q4_K_M.gguf';        About = 'Сильный программист, хорошо пишет код' }
)

function Show-Catalog {
    Write-Host ""
    Write-Host "Проверенные модели. Скачать: .\scripts\download-model.ps1 -Model <имя>" -ForegroundColor Cyan
    $group = ''
    foreach ($m in $Catalog) {
        if ($m.Group -ne $group) {
            $group = $m.Group
            Write-Host ""
            Write-Host "  $group" -ForegroundColor Yellow
        }
        Write-Host ("    {0,-24} {1,6:N1} ГБ   {2}" -f $m.Name, $m.SizeGb, $m.About)
    }
    Write-Host ""
    Write-Host "Пример: powershell -ExecutionPolicy Bypass -File .\scripts\download-model.ps1 -Model qwen4"
    Write-Host "Модели Basalt работают только на NVIDIA RTX 50xx. Модели GGUF работают и на других видеокартах."
    Write-Host ""
}

if ($List) { Show-Catalog; exit 0 }

if ($Model) {
    $pick = $Catalog | Where-Object { $_.Name -eq $Model.Trim().ToLower() } | Select-Object -First 1
    if (-not $pick) {
        Write-Host "Модель '$Model' не найдена в списке." -ForegroundColor Yellow
        Show-Catalog
        exit 1
    }
    $Repo = $pick.Repo
    $File = $pick.File
    $Url = ''
    if (-not $SubDir -and $pick.PSObject.Properties['SubDir'] -and $pick.SubDir) { $SubDir = $pick.SubDir }
    $MmprojFile = if ($pick.PSObject.Properties['Mmproj']) { [string]$pick.Mmproj } else { '' }
    $ExtraFiles = if ($pick.PSObject.Properties['ExtraFiles'] -and $pick.ExtraFiles) { @($pick.ExtraFiles) } else { @() }
    Write-Host ("Выбрана модель: {0} - {1}" -f $pick.Name, $pick.About) -ForegroundColor Cyan
}

if (-not $Url) {
    if (-not $Repo -or -not $File) {
        Write-Host "Укажите -Model <имя>, либо -Repo и -File, либо -Url." -ForegroundColor Yellow
        Show-Catalog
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

# Многочастные GGUF: скачиваем остальные части в ту же подпапку
foreach ($extra in $ExtraFiles) {
    $encExtra = ($extra -split '/' | ForEach-Object { [uri]::EscapeDataString($_) }) -join '/'
    $extraUrl = "https://huggingface.co/$($pick.Repo)/resolve/$Revision/$encExtra"
    Write-Host ""
    Write-Host "Дополнительная часть модели: $extra" -ForegroundColor Cyan
    & $PSCommandPath -Url $extraUrl -SubDir $SubDir -Root $Root -Type $Type
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

# Модель со зрением: скачиваем mmproj в ту же подпапку (sync-models.ps1 сам подключит его через --mmproj)
if ($MmprojFile) {
    $encMm = ($MmprojFile -split '/' | ForEach-Object { [uri]::EscapeDataString($_) }) -join '/'
    $mmUrl = "https://huggingface.co/$($pick.Repo)/resolve/$Revision/$encMm"
    Write-Host ""
    Write-Host "Файл зрения (mmproj): $MmprojFile" -ForegroundColor Cyan
    & $PSCommandPath -Url $mmUrl -SubDir $SubDir -Root $Root -Type gguf
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Не удалось скачать mmproj. Модель будет работать, но без понимания картинок. Запустите эту же команду ещё раз." -ForegroundColor Yellow
    }
}

$sync = Join-Path $Root 'Router\sync-models.ps1'
if (Test-Path $sync) {
    Write-Host "Обновляю список моделей..." -ForegroundColor Cyan
    & powershell -NoProfile -ExecutionPolicy Bypass -File $sync
} else {
    Write-Host "Не найден $sync - запустите Refresh-Models.bat после установки." -ForegroundColor Yellow
}
Write-Host "Если llama-swap уже запущен, новая модель появится в списке моделей llama-swap (http://localhost:8085/ui/) и в Goose."
