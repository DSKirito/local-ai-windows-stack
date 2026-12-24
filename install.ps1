<#
.SYNOPSIS
  Автоматический установщик локального ИИ в C:\AI (Windows 11).

.DESCRIPTION
  Создаёт структуру папок, копирует готовые настройки и скрипты запуска,
  скачивает llama-swap, aria2, Basalt и llama.cpp (CUDA), настраивает сервер
  инструментов для Open WebUI и создаёт config.yaml для моделей.
  Скрипт можно запускать повторно: уже установленное он не скачивает заново,
  а ваши модели и данные не трогает.

.PARAMETER Root
  Куда ставить. По умолчанию C:\AI.

.PARAMETER SkipDownloads
  Не скачивать движки (только папки, файлы и настройки).

.PARAMETER InstallOfficeLibs
  Ставить библиотеки Python для .exe, презентаций, Word, Excel, PDF и графиков.
  По умолчанию $true. Чтобы пропустить: -InstallOfficeLibs:$false
#>
[CmdletBinding()]
param(
    [string]$Root = 'C:\AI',
    [switch]$SkipDownloads,
    [bool]$InstallOfficeLibs = $true
)

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$RepoDir  = $PSScriptRoot
$FilesDir = Join-Path $RepoDir 'files'
$Root     = $Root.TrimEnd('\')

function Step([string]$t) { Write-Host ""; Write-Host "==> $t" -ForegroundColor Cyan }
function Ok([string]$t)   { Write-Host "    [OK] $t" -ForegroundColor Green }
function Info([string]$t) { Write-Host "    $t" }
function Warn([string]$t) { Write-Host "    [!] $t" -ForegroundColor Yellow }

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host " Установка локального ИИ в $Root" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

if (-not (Test-Path $FilesDir)) {
    throw "Не найдена папка 'files' рядом с install.ps1. Скачайте репозиторий целиком (кнопка Code -> Download ZIP) и распакуйте его."
}

# ---------------------------------------------------------------- 1. Папки
Step "Создаю структуру папок"
$dirs = @(
    $Root,
    "$Root\Docker-Data",
    "$Root\Engines\Basalt",
    "$Root\Engines\llama-server",
    "$Root\Models\Basalt",
    "$Root\Models\GGUF",
    "$Root\Open-WebUI\searxng",
    "$Root\Router",
    "$Root\Tools\aria2",
    "$Root\Tools\build-mcp",
    "$Root\Projects"
)
foreach ($d in $dirs) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
Ok "Папки готовы"

# ---------------------------------------------------------------- 2. Файлы
Step "Копирую скрипты запуска и настройки"
foreach ($f in 'Start-AI.bat', 'Stop-AI.bat', 'Refresh-Models.bat') {
    Copy-Item -LiteralPath (Join-Path $FilesDir $f) -Destination (Join-Path $Root $f) -Force
    Ok "$Root\$f"
}
Copy-Item -LiteralPath "$FilesDir\Router\sync-models.ps1" -Destination "$Root\Router\sync-models.ps1" -Force
Ok "$Root\Router\sync-models.ps1"

$composeDst = "$Root\Open-WebUI\docker-compose.yml"
if (Test-Path $composeDst) { Copy-Item $composeDst "$composeDst.bak" -Force }
Copy-Item -LiteralPath "$FilesDir\Open-WebUI\docker-compose.yml" -Destination $composeDst -Force
Ok "$composeDst"

# SearXNG: не затираем существующий секретный ключ
$searxSrc = "$FilesDir\Open-WebUI\searxng\settings.yml"
$searxDst = "$Root\Open-WebUI\searxng\settings.yml"
if (-not (Test-Path $searxDst)) {
    $bytes = New-Object byte[] 16
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $secret = -join ($bytes | ForEach-Object { $_.ToString('x2') })
    $text = [System.IO.File]::ReadAllText($searxSrc).Replace('CHANGE_ME_RANDOM_SECRET', $secret)
    [System.IO.File]::WriteAllText($searxDst, $text, (New-Object System.Text.UTF8Encoding($false)))
    Ok "$searxDst (создан случайный secret_key)"
} else {
    Ok "$searxDst уже есть - оставляю как есть"
}

foreach ($f in 'server.py', 'requirements.txt') {
    Copy-Item -LiteralPath "$FilesDir\Tools\build-mcp\$f" -Destination "$Root\Tools\build-mcp\$f" -Force
}
Ok "$Root\Tools\build-mcp\server.py"

# ---------------------------------------------------------------- 3. Проверки
Step "Проверяю программы, которые должны быть установлены заранее"
$dockerOk = (Test-Path "$Root\Docker\resources\bin\docker.exe") -or (Test-Path "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe") -or [bool](Get-Command docker -ErrorAction SilentlyContinue)
if ($dockerOk) { Ok "Docker найден" } else { Warn "Docker Desktop не найден. Установите его (см. README, Шаг 1) - без него не запустятся Open WebUI и SearXNG." }

$pyExe = $null
foreach ($c in 'py', 'python', 'python3') {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    try {
        if ($c -eq 'py') { $v = & py -3 -c "import sys; print('%d.%d' % sys.version_info[:2]); print(sys.executable)" 2>$null }
        else { $v = & $c -c "import sys; print('%d.%d' % sys.version_info[:2]); print(sys.executable)" 2>$null }
        if ($v -and $v.Count -ge 2) {
            $ver = [version]$v[0]
            if ($ver -ge [version]'3.10' -and $v[1] -notmatch 'WindowsApps') { $pyExe = $v[1].Trim(); break }
        }
    } catch { }
}
if ($pyExe) { Ok "Python: $pyExe" } else { Warn "Python 3.10+ не найден. Сервер инструментов и библиотеки для документов не будут установлены. Установите Python (README, Шаг 1) и запустите install.ps1 снова." }

if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    try { Ok ("Видеокарта: " + ((& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader) -join '; ')) } catch { }
} else {
    Warn "nvidia-smi не найден. Нужна видеокарта NVIDIA с установленным драйвером."
}

# ---------------------------------------------------------------- 4. Загрузки
$dlDir = Join-Path $Root 'Tools\_downloads'
New-Item -ItemType Directory -Force -Path $dlDir | Out-Null

function Get-File([string]$Url, [string]$OutFile) {
    Info "Скачиваю: $Url"
    & curl.exe -L --fail --retry 3 --retry-delay 3 -sS -o $OutFile $Url
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $OutFile)) { throw "Не удалось скачать $Url" }
}

function Get-ReleaseAssets([string]$Repo, [switch]$AnyRelease) {
    $headers = @{ 'User-Agent' = 'local-ai-installer'; 'Accept' = 'application/vnd.github+json' }
    if (-not $AnyRelease) {
        return (Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/releases/latest" -Headers $headers)
    }
    $list = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/releases?per_page=30" -Headers $headers
    foreach ($r in $list) { if (@($r.assets | Where-Object { $_.name -match '^llama-.*-bin-win-cuda-.*-x64\.zip$' }).Count -gt 0) { return $r } }
    throw "В релизах $Repo не найдено zip-файлов"
}

function Expand-To([string]$Zip, [string]$Dest) {
    $tmp = Join-Path $dlDir ([guid]::NewGuid().ToString('N'))
    Expand-Archive -LiteralPath $Zip -DestinationPath $tmp -Force
    # если внутри архива одна верхняя папка - берём её содержимое
    $items = @(Get-ChildItem -LiteralPath $tmp -Force)
    $src = $tmp
    if ($items.Count -eq 1 -and $items[0].PSIsContainer) { $src = $items[0].FullName }
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    Get-ChildItem -LiteralPath $src -Force | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $Dest -Recurse -Force }
    Remove-Item -LiteralPath $tmp -Recurse -Force
}

if ($SkipDownloads) {
    Step "Загрузка движков пропущена (-SkipDownloads)"
} else {
    # --- llama-swap ---
    Step "llama-swap (диспетчер моделей)"
    if (Test-Path "$Root\Router\llama-swap.exe") { Ok "Уже установлен" }
    else {
        try {
            $rel = Get-ReleaseAssets 'mostlygeek/llama-swap'
            $a = $rel.assets | Where-Object { $_.name -like '*windows_amd64.zip' } | Select-Object -First 1
            if (-not $a) { throw "нет windows_amd64.zip в релизе $($rel.tag_name)" }
            $zip = Join-Path $dlDir $a.name
            Get-File $a.browser_download_url $zip
            Expand-To $zip "$Root\Router"
            if (Test-Path "$Root\Router\llama-swap.exe") { Ok "llama-swap $($rel.tag_name) установлен" } else { throw "llama-swap.exe не найден после распаковки" }
        } catch {
            Warn "Не удалось установить llama-swap автоматически: $($_.Exception.Message)"
            Warn "Скачайте вручную '*windows_amd64.zip' со страницы https://github.com/mostlygeek/llama-swap/releases и распакуйте llama-swap.exe в $Root\Router"
        }
    }

    # --- aria2 ---
    Step "aria2 (быстрая загрузка моделей)"
    $aria = Get-ChildItem -Path "$Root\Tools\aria2" -Filter aria2c.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($aria) { Ok "Уже установлен: $($aria.FullName)" }
    else {
        try {
            $rel = Get-ReleaseAssets 'aria2/aria2'
            $a = $rel.assets | Where-Object { $_.name -like '*win-64bit*.zip' } | Select-Object -First 1
            if (-not $a) { throw "нет win-64bit zip в релизе $($rel.tag_name)" }
            $zip = Join-Path $dlDir $a.name
            Get-File $a.browser_download_url $zip
            Expand-Archive -LiteralPath $zip -DestinationPath "$Root\Tools\aria2" -Force
            $aria = Get-ChildItem -Path "$Root\Tools\aria2" -Filter aria2c.exe -Recurse | Select-Object -First 1
            if ($aria) { Ok "aria2 $($rel.tag_name) установлен" } else { throw "aria2c.exe не найден после распаковки" }
        } catch {
            Warn "Не удалось установить aria2 автоматически: $($_.Exception.Message)"
            Warn "Скачайте вручную 'aria2-*-win-64bit-*.zip' со страницы https://github.com/aria2/aria2/releases и распакуйте в $Root\Tools\aria2 (не страшно: скрипт скачивания моделей умеет работать и без aria2)."
        }
    }

    # --- Basalt ---
    Step "Basalt (движок для моделей .basalt)"
    if (Test-Path "$Root\Engines\Basalt\bin\basalt.exe") { Ok "Уже установлен" }
    else {
        try {
            $rel = Get-ReleaseAssets 'jesdga95/basalt'
            $a = $rel.assets | Where-Object { $_.name -like '*windows-x64.zip' } | Select-Object -First 1
            if (-not $a) { throw "нет windows-x64.zip в релизе $($rel.tag_name)" }
            $zip = Join-Path $dlDir $a.name
            Get-File $a.browser_download_url $zip
            Expand-To $zip "$Root\Engines\Basalt"
            if (-not (Test-Path "$Root\Engines\Basalt\bin\basalt.exe")) {
                $found = Get-ChildItem -Path "$Root\Engines\Basalt" -Filter basalt.exe -Recurse | Select-Object -First 1
                if ($found) { Warn "basalt.exe лежит в $($found.DirectoryName), ожидалась папка bin" }
                else { throw "basalt.exe не найден после распаковки" }
            }
            Ok "Basalt $($rel.tag_name) установлен"
        } catch {
            Warn "Не удалось установить Basalt автоматически: $($_.Exception.Message)"
            Warn "Скачайте вручную '*windows-x64.zip' со страницы https://github.com/jesdga95/basalt/releases и распакуйте содержимое в $Root\Engines\Basalt (должен появиться файл $Root\Engines\Basalt\bin\basalt.exe)."
        }
    }

    # --- llama.cpp ---
    Step "llama.cpp / llama-server (движок для моделей .gguf)"
    if (Test-Path "$Root\Engines\llama-server\llama-server.exe") { Ok "Уже установлен" }
    else {
        try {
            $rel = Get-ReleaseAssets 'ggml-org/llama.cpp' -AnyRelease
            $bins = @($rel.assets | Where-Object { $_.name -match '^llama-.*-bin-win-cuda-(\d+(\.\d+)?)-x64\.zip$' })
            # предпочитаем CUDA 13.x (новые видеокарты), иначе самую новую CUDA-сборку
            $a = $bins | Where-Object { $_.name -match 'cuda-13' } | Select-Object -First 1
            if (-not $a) { $a = $bins | Select-Object -First 1 }
            if (-not $a) { throw "нет сборки win-cuda x64 в релизе $($rel.tag_name)" }
            $zip = Join-Path $dlDir $a.name
            Get-File $a.browser_download_url $zip
            Expand-To $zip "$Root\Engines\llama-server"
            # библиотеки CUDA runtime лежат в отдельном архиве cudart-llama-bin-win-cuda-<ver>-x64.zip
            if ($a.name -match 'cuda-(\d+(\.\d+)?)-x64\.zip$') {
                $cudaVer = $Matches[1]
                $c = $rel.assets | Where-Object { $_.name -eq "cudart-llama-bin-win-cuda-$cudaVer-x64.zip" } | Select-Object -First 1
                if ($c) {
                    $czip = Join-Path $dlDir $c.name
                    Get-File $c.browser_download_url $czip
                    Expand-To $czip "$Root\Engines\llama-server"
                }
            }
            if (Test-Path "$Root\Engines\llama-server\llama-server.exe") { Ok "llama.cpp $($rel.tag_name) ($($a.name)) установлен" } else { throw "llama-server.exe не найден после распаковки" }
        } catch {
            Warn "Не удалось установить llama.cpp автоматически: $($_.Exception.Message)"
            Warn "Скачайте вручную 'llama-*-bin-win-cuda-13.*-x64.zip' и 'cudart-llama-bin-win-cuda-13.*-x64.zip' со страницы https://github.com/ggml-org/llama.cpp/releases и распакуйте оба архива в $Root\Engines\llama-server. (Basalt-модели будут работать и без llama.cpp.)"
        }
    }
}

    # --- Basalt: библиотеки NVIDIA cuBLAS 13 и Python-окружение (.venv через uv) ---
    if (Test-Path "$Root\Engines\Basalt\bin\basalt.exe") {
        Step "Basalt: библиотеки NVIDIA cuBLAS 13"
        $basaltBin = "$Root\Engines\Basalt\bin"
        if ((Test-Path "$basaltBin\cublasLt64_13.dll") -and (Test-Path "$basaltBin\cublas64_13.dll")) { Ok "Уже есть" }
        else {
            try {
                $manifest = Invoke-RestMethod -Uri 'https://developer.download.nvidia.com/compute/cuda/redist/redistrib_13.3.0.json'
                $relPath = $manifest.libcublas.'windows-x86_64'.relative_path
                if (-not $relPath) { throw "в списке NVIDIA нет libcublas для windows-x86_64" }
                $zip = Join-Path $dlDir 'libcublas-windows-x86_64.zip'
                Get-File ("https://developer.download.nvidia.com/compute/cuda/redist/" + $relPath) $zip
                $tmp = Join-Path $dlDir 'libcublas'
                if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
                Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
                foreach ($dll in 'cublas64_13.dll', 'cublasLt64_13.dll') {
                    $src = Get-ChildItem -Path $tmp -Filter $dll -Recurse | Select-Object -First 1
                    if (-not $src) { throw "в архиве NVIDIA нет $dll" }
                    Copy-Item -LiteralPath $src.FullName -Destination $basaltBin -Force
                }
                Remove-Item $tmp -Recurse -Force
                Ok "cuBLAS 13 скопирован в $basaltBin"
            } catch {
                Warn "Не удалось скачать cuBLAS автоматически: $($_.Exception.Message)"
                Warn "Скачайте zip 'libcublas-windows-x86_64-...' со страницы https://developer.download.nvidia.com/compute/cuda/redist/libcublas/windows-x86_64/ и скопируйте bin\x64\cublas64_13.dll и bin\x64\cublasLt64_13.dll в $basaltBin"
            }
        }

        Step "Basalt: Python-окружение (uv sync)"
        if (Test-Path "$Root\Engines\Basalt\.venv\Scripts\python.exe") { Ok "Уже создано" }
        else {
            if (Test-Path "$Root\Engines\Basalt\.venv") { Remove-Item "$Root\Engines\Basalt\.venv" -Recurse -Force }  # недосозданное окружение
            try {
                $uv = $null
                $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
                if ($uvCmd) { $uv = $uvCmd.Source }
                elseif (Test-Path "$env:USERPROFILE\.local\bin\uv.exe") { $uv = "$env:USERPROFILE\.local\bin\uv.exe" }
                elseif (Test-Path "$Root\Tools\uv\uv.exe") { $uv = "$Root\Tools\uv\uv.exe" }
                if (-not $uv) {
                    $rel = Get-ReleaseAssets 'astral-sh/uv'
                    $a = $rel.assets | Where-Object { $_.name -eq 'uv-x86_64-pc-windows-msvc.zip' } | Select-Object -First 1
                    if (-not $a) { throw "нет uv-x86_64-pc-windows-msvc.zip в релизе uv" }
                    $zip = Join-Path $dlDir $a.name
                    Get-File $a.browser_download_url $zip
                    Expand-Archive -LiteralPath $zip -DestinationPath "$Root\Tools\uv" -Force
                    $found = Get-ChildItem -Path "$Root\Tools\uv" -Filter uv.exe -Recurse | Select-Object -First 1
                    if (-not $found) { throw "uv.exe не найден после распаковки" }
                    $uv = $found.FullName
                    Ok "uv $($rel.tag_name) скачан в $Root\Tools\uv"
                }
                Info "Создаю окружение Basalt (uv сам скачает подходящий Python, если нужно)..."
                Push-Location "$Root\Engines\Basalt"
                try { $prevEap = $ErrorActionPreference; $ErrorActionPreference = "Continue"; & $uv sync 2>&1 | ForEach-Object { Info "$_" } } finally { $ErrorActionPreference = $prevEap; Pop-Location }
                if (Test-Path "$Root\Engines\Basalt\.venv\Scripts\python.exe") { Ok "Окружение Basalt готово" } else { throw "uv sync не создал .venv" }
            } catch {
                Warn "Не удалось подготовить Python-окружение Basalt: $($_.Exception.Message)"
                Warn "Сделайте вручную: установите uv (https://docs.astral.sh/uv/getting-started/installation/), откройте PowerShell в $Root\Engines\Basalt и выполните: uv sync"
            }
        }
    }

# ---------------------------------------------------------------- 5. Сервер инструментов
Step "Сервер инструментов для Open WebUI (сборка .exe, сайты, документы)"
if (-not $pyExe) {
    Warn "Пропускаю: Python не найден."
} else {
    try {
        $venvPy = "$Root\Tools\build-mcp\.venv\Scripts\python.exe"
        if (-not (Test-Path $venvPy)) {
            Info "Создаю отдельное окружение Python (.venv)..."
            & $pyExe -m venv "$Root\Tools\build-mcp\.venv"
            if ($LASTEXITCODE -ne 0) { throw "не удалось создать .venv" }
        }
        & $venvPy -m pip install --upgrade pip --quiet --disable-pip-version-check
        & $venvPy -m pip install -r "$Root\Tools\build-mcp\requirements.txt" --quiet --disable-pip-version-check
        if ($LASTEXITCODE -ne 0) { throw "pip install завершился с ошибкой" }
        Ok "Сервер инструментов готов ($venvPy)"
    } catch {
        Warn "Не удалось настроить сервер инструментов: $($_.Exception.Message)"
    }

    if ($InstallOfficeLibs) {
        Step "Библиотеки Python для .exe, презентаций, Word, Excel, PDF и графиков"
        try {
            & $pyExe -m pip install --disable-pip-version-check pyinstaller python-pptx python-docx openpyxl reportlab pillow matplotlib
            if ($LASTEXITCODE -ne 0) { throw "pip install завершился с ошибкой" }
            Ok "Библиотеки установлены"
        } catch {
            Warn "Не удалось поставить библиотеки: $($_.Exception.Message)"
            Warn "Попробуйте вручную: python -m pip install pyinstaller python-pptx python-docx openpyxl reportlab pillow matplotlib"
        }
    }
}

# ---------------------------------------------------------------- 6. Конфиг моделей
Step "Обновляю список моделей (config.yaml)"
try {
    & powershell -NoProfile -ExecutionPolicy Bypass -File "$Root\Router\sync-models.ps1"
} catch {
    Warn "sync-models.ps1 завершился с ошибкой: $($_.Exception.Message)"
}

# ---------------------------------------------------------------- Итог
Write-Host ""
Write-Host "==================================================" -ForegroundColor Green
Write-Host " Установка завершена." -ForegroundColor Green
Write-Host "==================================================" -ForegroundColor Green
Write-Host ""
Write-Host "Что дальше:"
Write-Host "  1. Скачайте модель, например:"
Write-Host "     powershell -ExecutionPolicy Bypass -File .\scripts\download-model.ps1 -Repo da-z/Qwen4-35B-A3B-Uncensored-NVFP4-Basalt -File Qwen4-35B-A3B-Uncensored-NVFP4.basalt"
Write-Host "  2. Запустите $Root\Start-AI.bat - откроется чат http://localhost:3000"
Write-Host "  3. Один раз настройте Open WebUI в браузере (README, Шаг 4)."
Write-Host "  Проекты, сайты, документы и .exe, созданные моделью, будут лежать в $Root\Projects"
