<#
.SYNOPSIS
  Модульный установщик локального ИИ в C:\AI (Windows 11) с выборочной установкой и автонастройкой Open WebUI.

.DESCRIPTION
  Всегда ставит базу: структуру папок C:\AI, llama-swap, Basalt, llama.cpp (llama-server),
  Open WebUI + SearXNG, aria2 и файлы Start-AI.bat / Stop-AI.bat / Refresh-Models.bat.
  Дополнительно можно выбрать модули:
    1. Build Tools  (build-mcp, порт 8086)  - файлы в Projects, сборка .exe, сайты, документы
    2. Браузер и медиа                     - Playwright/Chromium, ffmpeg, yt-dlp, faster-whisper (включает модуль 1)
    3. Локальный голос (порт 8087)         - Piper (dmitri, irina) + faster-whisper
    4. ComfyUI + Flux.1 Schnell            - генерация картинок (~20-25 ГБ, рекомендуется 16 ГБ VRAM)
    5. КОМПАС-3D (kompas-mcp, порт 8088)   - экспериментально, выключен по умолчанию, нужен установленный КОМПАС-3D
    6. Гибрид: облако + локальная модель    - Pipe для Open WebUI (меньше 1 МБ), выключен по умолчанию
    7. Голосовой бот (Discord / VB-Cable / Soundpad) (soundpad-tool, порт 8089) - голосовой бот для Discord и игр, выключен по умолчанию
    8. Голосовое управление ПК (pc-voice-control, порт 8090) - команды компьютеру голосом, выключен по умолчанию

  База сама включает зрение Basalt: модели .basalt (например, Qwen4-35B-A3B-NVFP4) запускаются
  с --vision dynamic, а в <Root>\Engines\Basalt\bin кладутся общие библиотеки FFmpeg 9.1.
  Поэтому основная модель сама понимает фото и видео, и отдельная vision-модель не нужна.
  Параметр -WithVisionModel оставлен только для совместимости и ничего не устанавливает.

  Без параметров установщик показывает меню на русском. Для автоматической установки
  используйте -Preset или флаги модулей (тогда меню не показывается).
  Скрипт можно запускать повторно, например чтобы позже добавить голос или ComfyUI:
  уже установленное не скачивается заново, модели и настройки не удаляются, а уже
  установленные ранее модули остаются включёнными в автонастройке Open WebUI.

.PARAMETER Root
  Куда ставить. По умолчанию C:\AI. Можно писать и -InstallRoot.

.PARAMETER Preset
  Base        - только база.
  Recommended - база + модули 1-4 (без ComfyUI).
  Full        - база + все модули, включая ComfyUI.

.PARAMETER NonInteractive
  Не задавать вопросов (если модули не указаны, используется Recommended).

.PARAMETER SkipDownloads
  Не скачивать движки базы (llama-swap, aria2, Basalt, llama.cpp).

.PARAMETER SkipModelDownload
  Не скачивать большой файл модуля ComfyUI: Flux.1 Schnell.

.PARAMETER InstallOfficeLibs
  Ставить библиотеки Python для .exe, презентаций, Word, Excel, PDF и графиков (вместе с модулем Build Tools).
  По умолчанию $true. Чтобы пропустить: -InstallOfficeLibs:$false

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install.ps1

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -Preset Recommended

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -Preset Full -NonInteractive

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithBuildTools -WithVoice -NonInteractive

.EXAMPLE
  # позже добавить только ComfyUI
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithComfyUI -NonInteractive

.EXAMPLE
  # добавить экспериментальный модуль КОМПАС-3D (kompas-mcp)
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithKompas -NonInteractive
  # добавить гибридный Pipe (облако + локальная модель)
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithHybridPipe -NonInteractive
  # добавить модуль «Голосовой бот (Discord / VB-Cable / Soundpad)» (старое имя флага -WithSoundpad тоже работает)
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithVoiceBot -NonInteractive
  # добавить модуль «Голосовое управление ПК»
  powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithPCVoiceControl -NonInteractive
#>
[CmdletBinding()]
param(
    [Alias('InstallRoot')]
    [string]$Root = 'C:\AI',
    [ValidateSet('Base', 'Recommended', 'Full')]
    [string]$Preset,
    [switch]$WithBuildTools,
    [switch]$WithBrowserMedia,
    [switch]$WithVoice,
    [switch]$WithVisionModel,   # устарел: зрение уже встроено в Basalt (--vision dynamic); параметр ничего не делает
    [switch]$WithComfyUI,
    [switch]$WithKompas,        # экспериментальный модуль КОМПАС-3D (kompas-mcp, порт 8088), выключен по умолчанию
    [switch]$WithHybridPipe,    # модуль 6: гибридный Pipe «облако + локальная модель» для Open WebUI, выключен по умолчанию
    [Alias('WithSoundpad')]
    [switch]$WithVoiceBot,      # модуль 7: Голосовой бот (Discord / VB-Cable / Soundpad) (soundpad-tool, порт 8089), выключен по умолчанию. -WithSoundpad оставлен как псевдоним
    [switch]$WithPCVoiceControl, # модуль 8: голосовое управление ПК (pc-voice-control, порт 8090), выключен по умолчанию
    [switch]$NonInteractive,
    [switch]$SkipDownloads,
    [switch]$SkipModelDownload,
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

# ================================================================ Выбор модулей
$sel = [ordered]@{ Build = $false; Browser = $false; Voice = $false; Comfy = $false; Kompas = $false; Hybrid = $false; Soundpad = $false; PCVoice = $false }

function Read-YesNo([string]$Question, [bool]$Default) {
    $hint = if ($Default) { '[Y/n]' } else { '[y/N]' }
    while ($true) {
        $a = (Read-Host "    $Question $hint").Trim().ToLower()
        if ($a -eq '') { return $Default }
        if (@('y', 'yes', 'д', 'да', '1') -contains $a) { return $true }
        if (@('n', 'no', 'н', 'нет', '0') -contains $a) { return $false }
        Write-Host "    Введите Y (да) или N (нет)." -ForegroundColor Yellow
    }
}

function Set-Preset([string]$p) {
    switch ($p) {
        'Base'        { $sel.Build = $false; $sel.Browser = $false; $sel.Voice = $false; $sel.Comfy = $false; $sel.Kompas = $false; $sel.Hybrid = $false; $sel.Soundpad = $false; PCVoice = $false }
        'Recommended' { $sel.Build = $true;  $sel.Browser = $true;  $sel.Voice = $true;  $sel.Comfy = $false; $sel.Kompas = $false; $sel.Hybrid = $false; $sel.Soundpad = $false; PCVoice = $false }
        'Full'        { $sel.Build = $true;  $sel.Browser = $true;  $sel.Voice = $true;  $sel.Comfy = $true; $sel.Kompas = $false; $sel.Hybrid = $false; $sel.Soundpad = $false; PCVoice = $false }
    }
}

function Show-ModuleMenu {
    Write-Host ""
    Write-Host "Что установить? База ставится всегда: папки $Root, llama-swap, Basalt, llama-server," -ForegroundColor Cyan
    Write-Host "Open WebUI + SearXNG (чат и поиск в интернете), aria2, Start-AI.bat / Stop-AI.bat." -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  1. База            - только чат с моделями и поиск в интернете"
    Write-Host "  2. Рекомендуемая   - база + инструменты, браузер и медиа, голос (БЕЗ ComfyUI)"
    Write-Host "  3. Полная          - всё, включая ComfyUI для генерации картинок (+20-25 ГБ)"
    Write-Host "  4. Выбрать модули вручную"
    Write-Host ""
    $choice = ''
    while (@('1', '2', '3', '4') -notcontains $choice) {
        $choice = (Read-Host "  Ваш выбор [1-4, Enter = 2]").Trim()
        if ($choice -eq '') { $choice = '2' }
    }
    switch ($choice) {
        '1' { Set-Preset 'Base' }
        '2' { Set-Preset 'Recommended' }
        '3' { Set-Preset 'Full' }
        '4' {
            $script:manualModules = $true
            Write-Host ""
            Write-Host "  Отвечайте Y (да) или N (нет). Enter - ответ по умолчанию."
            $sel.Build   = Read-YesNo "Модуль 1 - Build Tools: файлы в Projects, сборка .exe, сайты, презентации/Word/Excel/PDF (порт 8086, ~0,3 ГБ)?" $true
            $sel.Browser = Read-YesNo "Модуль 2 - Браузер и медиа: открывать сайты, скриншоты, ffmpeg, yt-dlp, расшифровка аудио/видео (~1,5 ГБ; включает модуль 1)?" $true
            $sel.Voice   = Read-YesNo "Модуль 3 - Локальный голос: озвучка на русском (Piper: dmitri, irina) и распознавание речи (порт 8087, ~1 ГБ, работает на процессоре)?" $true
            $sel.Comfy   = Read-YesNo "Модуль 4 - ComfyUI + Flux.1 Schnell: генерация картинок из чата (~20-25 ГБ, рекомендуется 16 ГБ видеопамяти)?" $false
            $sel.Kompas  = Read-YesNo "Модуль 5 - КОМПАС-3D (kompas-mcp, ЭКСПЕРИМЕНТАЛЬНО): управление КОМПАС-3D из чата (порт 8088, нужен установленный КОМПАС-3D)?" $false
            $sel.Hybrid  = Read-YesNo "Модуль 6 - Гибрид: облако + локальная модель (Pipe для Open WebUI, меньше 1 МБ, нужен облачный API-ключ)?" $false
            $sel.Soundpad = Read-YesNo "Модуль 7 - Голосовой бот (Discord / VB-Cable / Soundpad): голосовой собеседник для Discord и игр, отвечает голосом Silero (~1,5 ГБ с PyTorch и моделью Silero)?" $false
            $sel.PCVoice = Read-YesNo "Модуль 8 - Голосовое управление ПК: открывать программы, менять громкость, смотреть экран по голосовой команде (порт 8090, ~1,5 ГБ, своё окружение Python)?" $false
        }
    }
}

$anyFlag = $WithBuildTools -or $WithBrowserMedia -or $WithVoice -or $WithComfyUI -or $WithKompas -or $WithHybridPipe -or $WithVoiceBot -or $WithPCVoiceControl
if ($Preset) {
    Set-Preset $Preset
    if ($anyFlag) {
        if ($WithBuildTools)   { $sel.Build = $true }
        if ($WithBrowserMedia) { $sel.Browser = $true }
        if ($WithVoice)        { $sel.Voice = $true }
        if ($WithComfyUI)      { $sel.Comfy = $true }
    }
} elseif ($anyFlag) {
    if ($WithBuildTools)   { $sel.Build = $true }
    if ($WithBrowserMedia) { $sel.Browser = $true }
    if ($WithVoice)        { $sel.Voice = $true }
    if ($WithComfyUI)      { $sel.Comfy = $true }
} elseif ($NonInteractive) {
    Set-Preset 'Recommended'
} else {
    $interactive = $true
    try { if ([Console]::IsInputRedirected) { $interactive = $false } } catch { }
    if ($interactive) { Show-ModuleMenu } else { Set-Preset 'Recommended' }
}
# КОМПАС-3D ставится только по явному выбору: флаг -WithKompas или ответ «да» в меню.
# Ни один готовый набор (Base, Recommended, Full) его не включает.
if ($WithKompas) { $sel.Kompas = $true }
$menuShown = $false
try { if ($interactive) { $menuShown = $true } } catch { }
if ($menuShown -and -not $script:manualModules -and -not $WithKompas -and -not $NonInteractive) {
    Write-Host ""
    $sel.Kompas = Read-YesNo "Дополнительно: модуль 5 - КОМПАС-3D (kompas-mcp, ЭКСПЕРИМЕНТАЛЬНО, порт 8088, нужен установленный КОМПАС-3D)?" $false
}
# Гибридный Pipe, как и КОМПАС-3D, ставится только по явному выбору.
if ($WithHybridPipe) { $sel.Hybrid = $true }
if ($menuShown -and -not $script:manualModules -and -not $WithHybridPipe -and -not $NonInteractive) {
    $sel.Hybrid = Read-YesNo "Дополнительно: модуль 6 - Гибрид: облако + локальная модель (Pipe для Open WebUI, меньше 1 МБ, нужен облачный API-ключ)?" $false
}
# Голосовой бот, как КОМПАС-3D и гибридный Pipe, ставится только по явному выбору.
# -WithSoundpad - старое имя того же флага (псевдоним -WithVoiceBot).
if ($WithVoiceBot) { $sel.Soundpad = $true }
if ($menuShown -and -not $script:manualModules -and -not $WithVoiceBot -and -not $NonInteractive) {
    $sel.Soundpad = Read-YesNo "Дополнительно: модуль 7 - Голосовой бот (Discord / VB-Cable / Soundpad): голосовой собеседник для Discord и игр, отвечает голосом Silero (~1,5 ГБ с PyTorch и моделью Silero)?" $false
}
# Голосовое управление ПК тоже ставится только по явному выбору.
if ($WithPCVoiceControl) { $sel.PCVoice = $true }
if ($menuShown -and -not $script:manualModules -and -not $WithPCVoiceControl -and -not $NonInteractive) {
    $sel.PCVoice = Read-YesNo "Дополнительно: модуль 8 - Голосовое управление ПК: открывать программы, менять громкость, смотреть экран по голосовой команде (порт 8090, ~1,5 ГБ, своё окружение Python)?" $false
}
if ($sel.Browser) { $sel.Build = $true }   # браузер и медиа - это дополнительные инструменты build-mcp

# Модули, установленные раньше, не отключаем при повторном запуске
$prev = [ordered]@{
    Build   = (Test-Path "$Root\Tools\build-mcp\.venv\Scripts\python.exe")
    Browser = (Test-Path "$Root\Tools\build-mcp\.browser-media")
    Voice   = (Test-Path "$Root\Tools\voice-server\.venv\Scripts\python.exe")
    Comfy   = ((Test-Path "$Root\Tools\ComfyUI\.venv\Scripts\python.exe") -and (Test-Path "$Root\Tools\ComfyUI\main.py"))
    Kompas  = ((Test-Path "$Root\Tools\kompas-mcp\.venv\Scripts\mcpo.exe") -and (Test-Path "$Root\Tools\kompas-mcp\server.py"))
    Hybrid  = (Test-Path "$Root\Tools\hybrid-pipe\hybrid_cloud_local_pipe.py")
    Soundpad = (Test-Path "$Root\Tools\soundpad-tool\server.py")
    PCVoice  = (Test-Path "$Root\Tools\pc-voice-control\server.py")
}
$eff = [ordered]@{}
foreach ($k in @($sel.Keys)) { $eff[$k] = [bool]($sel[$k] -or $prev[$k]) }
if ($eff.Browser) { $eff.Build = $true }

function YesNo([bool]$b) { if ($b) { 'да' } else { 'нет' } }
Write-Host ""
Write-Host "Будет установлено:" -ForegroundColor Cyan
Write-Host "  База (всегда)                     да"
Write-Host ("  1. Build Tools (порт 8086)        " + (YesNo $sel.Build))
Write-Host ("  2. Браузер и медиа                " + (YesNo $sel.Browser))
Write-Host ("  3. Локальный голос (порт 8087)    " + (YesNo $sel.Voice))
Write-Host ("  4. ComfyUI + Flux.1 Schnell       " + (YesNo $sel.Comfy))
Write-Host ("  5. КОМПАС-3D (экспериментально)   " + (YesNo $sel.Kompas))
Write-Host ("  6. Гибрид: облако + локальная     " + (YesNo $sel.Hybrid))
Write-Host ("  7. Голосовой бот (Discord / VB-Cable / Soundpad) (порт 8089) " + (YesNo $sel.Soundpad))
Write-Host ("  8. Голосовое управление ПК (порт 8090) " + (YesNo $sel.PCVoice))
if ($WithVisionModel) { Info "-WithVisionModel больше не нужен: основная модель .basalt на Basalt уже понимает фото и видео (--vision dynamic). Отдельная vision-модель не скачивается." }
$kept = @($sel.Keys | Where-Object { $prev[$_] -and -not $sel[$_] })
if ($kept.Count -gt 0) { Info ("Ранее установленные модули сохраняются: " + ($kept -join ', ')) }

# ---------------------------------------------------------------- Проверка перед установкой
Step "Проверка перед установкой (Docker, WSL 2, видеокарта, место на диске)"
$canAsk = -not $NonInteractive
try { if ([Console]::IsInputRedirected) { $canAsk = $false } } catch { }

# --- Docker ---
$dockerExe = $null
foreach ($c in @("$Root\Docker\resources\bin\docker.exe", "$env:ProgramFiles\Docker\Docker\resources\bin\docker.exe")) {
    if ($c -and (Test-Path -LiteralPath $c)) { $dockerExe = $c; break }
}
if (-not $dockerExe) {
    $dc = Get-Command docker.exe -ErrorAction SilentlyContinue
    if (-not $dc) { $dc = Get-Command docker -ErrorAction SilentlyContinue }
    if ($dc) { $dockerExe = $dc.Source }
}
$dockerReady = $false
if ($dockerExe) {
    $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $dockerExe info --format '{{.ServerVersion}}' 2>$null | Out-Null; $dockerReady = ($LASTEXITCODE -eq 0) } catch { $dockerReady = $false }
    $ErrorActionPreference = $prevEap
    if ($dockerReady) {
        Ok "Docker найден и запущен: $dockerExe"
    } else {
        Warn "Docker Desktop установлен, но сейчас не запущен: $dockerExe"
        Info "Это не мешает установке. Запустите Docker Desktop из меню Пуск или просто запустите Start-AI.bat - он запустит Docker сам."
    }
} else {
    Warn "Docker Desktop не найден. Без него не запустятся Open WebUI (чат в браузере) и SearXNG (поиск в интернете)."
    Info "Docker Desktop работает через WSL 2. Остальную часть $Root можно установить уже сейчас, а Docker поставить позже."
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    $installedDocker = $false
    if ($winget -and $canAsk) {
        if (Read-YesNo "Установить Docker Desktop автоматически через winget (в стандартную папку Program Files)?" $true) {
            Info "Устанавливаю Docker Desktop. Windows может попросить разрешение администратора - согласитесь."
            $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
            try {
                & winget install -e --id Docker.DockerDesktop --accept-package-agreements --accept-source-agreements
                if ($LASTEXITCODE -eq 0) { $installedDocker = $true; Ok "Docker Desktop установлен" }
                else { Warn "winget завершился с кодом $LASTEXITCODE. Docker можно поставить вручную (см. ниже)." }
            } catch { Warn "Не удалось запустить winget: $($_.Exception.Message)" }
            $ErrorActionPreference = $prevEap
            if ($installedDocker) {
                Warn "Если WSL 2 ещё не был включён, перезагрузите компьютер после установки."
                Info "После перезагрузки запустите Docker Desktop из меню Пуск и примите условия."
            }
        } else {
            Info "Хорошо, Docker можно поставить позже."
        }
    }
    if (-not $installedDocker) {
        Info "Скачать Docker Desktop: https://www.docker.com/products/docker-desktop/"
        Info "Или командой: winget install -e --id Docker.DockerDesktop --accept-package-agreements --accept-source-agreements"
        Info "Чтобы поставить Docker в $Root\Docker, запустите установщик так: `"Docker Desktop Installer.exe`" install --installation-dir=$Root\Docker"
        Info "Если WSL 2 ещё не был включён, после установки Docker перезагрузите компьютер."
    }
}

# --- WSL 2 ---
$wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
if (-not $wsl) {
    Warn "WSL не найден. Docker Desktop нужен WSL 2: выполните в PowerShell от имени администратора команду wsl --install и перезагрузите компьютер."
} else {
    $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $ws = (& wsl.exe --status 2>&1 | Out-String) -replace "`0", ""
        $wslCode = $LASTEXITCODE
    } catch { $ws = ''; $wslCode = 1 }
    $ErrorActionPreference = $prevEap
    if ($wslCode -eq 0) { Ok "WSL установлен (нужен для Docker Desktop)" }
    else { Warn "WSL 2, похоже, не включён. Для Docker Desktop выполните в PowerShell от имени администратора: wsl --install  и перезагрузите компьютер." }
}

# --- Видеокарта ---
$gpuName = ''
$gpuCap = ''
$nvsmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if (-not $nvsmi -and (Test-Path "$env:ProgramFiles\NVIDIA Corporation\NVSMI\nvidia-smi.exe")) { $nvsmi = Get-Item "$env:ProgramFiles\NVIDIA Corporation\NVSMI\nvidia-smi.exe" }
if (-not $nvsmi -and (Test-Path "$env:SystemRoot\System32\nvidia-smi.exe")) { $nvsmi = Get-Item "$env:SystemRoot\System32\nvidia-smi.exe" }
$gpuShown = $false
if ($nvsmi) {
    $nvsmiPath = if ($nvsmi.Source) { $nvsmi.Source } else { $nvsmi.FullName }
    $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $g = (& $nvsmiPath --query-gpu=name,memory.total,compute_cap --format=csv,noheader 2>$null) | Select-Object -First 1
        if ($LASTEXITCODE -eq 0 -and $g) {
            $parts = $g -split ','
            $gpuName = $parts[0].Trim()
            $mem = if ($parts.Count -ge 2) { $parts[1].Trim() } else { '' }
            if ($parts.Count -ge 3) { $gpuCap = $parts[2].Trim() }
            Ok ("Видеокарта: $gpuName, видеопамять: $mem")
            $gpuShown = $true
            if ($gpuCap -and ([version]$gpuCap -lt [version]'12.0')) {
                Info "Это не RTX 50-й серии: модели .basalt (Basalt) на ней не запустятся. Используйте модели .gguf (см. README, шаг 3)."
            }
        }
    } catch { }
    $ErrorActionPreference = $prevEap
}
if (-not $gpuShown) {
    Warn "Видеокарта NVIDIA не обнаружена (nvidia-smi не найден или не ответил)."
    Info "Если у вас AMD Radeon: Basalt не работает, а модели .gguf можно запускать на видеокарте через Vulkan - см. раздел README «Что будет, если у вас видеокарта AMD?»."
    Info "Basalt (модели .basalt) работает только на NVIDIA RTX 50-й серии."
}

# --- Место на диске ---
try {
    $driveRoot = [System.IO.Path]::GetPathRoot([System.IO.Path]::GetFullPath($Root + '\'))
    $drv = New-Object System.IO.DriveInfo($driveRoot)
    $freeGb = $drv.AvailableFreeSpace / 1GB
    Info ("Свободно на диске {0} {1:N1} ГБ" -f $drv.Name, $freeGb)
    $needGb = 10
    if ($eff.Build)   { $needGb += 1 }
    if ($eff.Browser) { $needGb += 2 }
    if ($eff.Voice)   { $needGb += 1 }
    if ($eff.Comfy -and -not $prev.Comfy) { $needGb += 25 }
    $haveModel = $false
    foreach ($d in @("$Root\Models\Basalt", "$Root\Models\GGUF")) {
        if (Test-Path $d) {
            $mf = @(Get-ChildItem -LiteralPath $d -File -Recurse -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in '.basalt', '.gguf' -and $_.Length -gt 100MB })
            if ($mf.Count -gt 0) { $haveModel = $true }
        }
    }
    if (-not $haveModel) { $needGb += 32 }
    $what = "движки (~10 ГБ)"
    if ($eff.Comfy -and -not $prev.Comfy) { $what += " + ComfyUI (~25 ГБ)" }
    if (-not $haveModel) { $what += " + модель, например Qwen4 (~32 ГБ)" }
    if ($freeGb -lt $needGb) {
        Warn ("Места может не хватить: для выбранных модулей желательно около $needGb ГБ ($what), а свободно {0:N1} ГБ." -f $freeGb)
        Info "Освободите место или поставьте сборку на другой диск: Install.bat -Root D:\AI"
    } else {
        Ok ("Места достаточно: желательно около $needGb ГБ ($what)")
    }
} catch {
    Info "Не удалось проверить свободное место на диске: $($_.Exception.Message)"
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
    "$Root\Projects"
)
if ($eff.Build)   { $dirs += "$Root\Tools\build-mcp" }
if ($eff.Browser) { $dirs += "$Root\Tools\media" }
if ($eff.Voice)   { $dirs += "$Root\Tools\voice-server\voices" }
if ($eff.Comfy)   { $dirs += "$Root\Tools\ComfyUI" }
if ($eff.Kompas)  { $dirs += "$Root\Tools\kompas-mcp" }
if ($eff.Hybrid)  { $dirs += "$Root\Tools\hybrid-pipe" }
if ($eff.Soundpad) { $dirs += "$Root\Tools\soundpad-tool" }
if ($eff.PCVoice) { $dirs += "$Root\Tools\pc-voice-control" }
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

if ($eff.Build) {
    New-Item -ItemType Directory -Force -Path "$Root\Tools\build-mcp" | Out-Null
    foreach ($f in 'server.py', 'requirements.txt', 'requirements-browser-media.txt') {
        Copy-Item -LiteralPath "$FilesDir\Tools\build-mcp\$f" -Destination "$Root\Tools\build-mcp\$f" -Force
    }
    Ok "$Root\Tools\build-mcp\server.py"
}
if ($eff.Voice) {
    foreach ($f in 'server.py', 'requirements.txt') {
        Copy-Item -LiteralPath "$FilesDir\Tools\voice-server\$f" -Destination "$Root\Tools\voice-server\$f" -Force
    }
    Ok "$Root\Tools\voice-server\server.py"
}

# ---------------------------------------------------------------- 3. Проверки
Step "Проверяю программы, которые должны быть установлены заранее"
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
if ($pyExe) { Ok "Python: $pyExe" } else { Warn "Python 3.10+ не найден. Модули на Python (инструменты, голос) не будут установлены. Установите Python (README, Шаг 1) и запустите install.ps1 снова." }

# ---------------------------------------------------------------- 4. Загрузки
$dlDir = Join-Path $Root 'Tools\_downloads'
New-Item -ItemType Directory -Force -Path $dlDir | Out-Null

function Get-File([string]$Url, [string]$OutFile) {
    Info "Скачиваю: $Url"
    & curl.exe -L --fail --retry 3 --retry-delay 3 -sS -o $OutFile $Url
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $OutFile)) { throw "Не удалось скачать $Url" }
}

# большой файл: aria2c (несколько потоков, докачка), иначе curl.exe с докачкой
function Get-BigFile([string]$Url, [string]$DestDir, [string]$FileName, [long]$MinBytes = 1) {
    $destFile = Join-Path $DestDir $FileName
    if ((Test-Path $destFile) -and ((Get-Item $destFile).Length -ge $MinBytes)) { Ok "Уже скачан: $FileName"; return $true }
    New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
    $aria = Get-ChildItem -Path "$Root\Tools\aria2" -Filter aria2c.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    Info "Скачиваю $FileName (если загрузка оборвётся, запустите установщик ещё раз - она продолжится)"
    if ($aria) {
        & $aria.FullName --disable-ipv6=true --continue=true --max-connection-per-server=16 --split=16 --min-split-size=16M --file-allocation=none --auto-file-renaming=false --console-log-level=warn --summary-interval=10 --dir=$DestDir --out=$FileName $Url
    }
    if (-not $aria -or $LASTEXITCODE -ne 0) {
        if ($aria) { Warn "aria2 не смог скачать файл, пробую встроенный curl.exe..." }
        & curl.exe -L --fail --retry 5 --retry-delay 3 -C - -o $destFile $Url
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $destFile)) { Warn "Не удалось скачать $FileName"; return $false }
    Ok ("Скачан {0}: {1:N2} ГБ" -f $FileName, ((Get-Item $destFile).Length / 1GB))
    return $true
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

function Get-Uv {
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($uvCmd) { return $uvCmd.Source }
    if (Test-Path "$env:USERPROFILE\.local\bin\uv.exe") { return "$env:USERPROFILE\.local\bin\uv.exe" }
    $found = Get-ChildItem -Path "$Root\Tools\uv" -Filter uv.exe -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.FullName }
    $rel = Get-ReleaseAssets 'astral-sh/uv'
    $a = $rel.assets | Where-Object { $_.name -eq 'uv-x86_64-pc-windows-msvc.zip' } | Select-Object -First 1
    if (-not $a) { throw "нет uv-x86_64-pc-windows-msvc.zip в релизе uv" }
    $zip = Join-Path $dlDir $a.name
    Get-File $a.browser_download_url $zip
    Expand-Archive -LiteralPath $zip -DestinationPath "$Root\Tools\uv" -Force
    $found = Get-ChildItem -Path "$Root\Tools\uv" -Filter uv.exe -Recurse | Select-Object -First 1
    if (-not $found) { throw "uv.exe не найден после распаковки" }
    Ok "uv $($rel.tag_name) скачан в $Root\Tools\uv"
    return $found.FullName
}

function Invoke-Native([string]$Exe, [string[]]$Arguments) {
    $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & $Exe @Arguments 2>&1 | ForEach-Object { Info "$_" } } finally { $ErrorActionPreference = $prevEap }
    return $LASTEXITCODE
}

# отдельное окружение Python 3.11: через uv (сам скачает Python 3.11), иначе через системный Python
function New-PyVenv([string]$Dir) {
    $venvPy = Join-Path $Dir '.venv\Scripts\python.exe'
    if (Test-Path $venvPy) { return $venvPy }
    if (Test-Path "$Dir\.venv") { Remove-Item "$Dir\.venv" -Recurse -Force }
    $uv = $null
    try { $uv = Get-Uv } catch { Warn "uv недоступен: $($_.Exception.Message)" }
    if ($uv) {
        [void](Invoke-Native $uv @('venv', '--python', '3.11', (Join-Path $Dir '.venv')))
    }
    if (-not (Test-Path $venvPy) -and $pyExe) {
        & $pyExe -m venv (Join-Path $Dir '.venv')
    }
    if (-not (Test-Path $venvPy)) { throw "не удалось создать .venv в $Dir (нужен Python 3.10+ или uv)" }
    return $venvPy
}

function Install-PyPackages([string]$VenvPy, [string[]]$Packages) {
    $uv = $null
    try { $uv = Get-Uv } catch { }
    if ($uv) {
        $code = Invoke-Native $uv (@('pip', 'install', '--python', $VenvPy) + $Packages)
        if ($code -eq 0) { return }
        Warn "uv pip не справился, пробую pip..."
    }
    & $VenvPy -m pip install --upgrade pip --quiet --disable-pip-version-check 2>$null
    & $VenvPy -m pip install --disable-pip-version-check @Packages
    if ($LASTEXITCODE -ne 0) { throw "pip install завершился с ошибкой" }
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

    Step "Basalt: общие библиотеки FFmpeg 9.1 для зрения (фото и видео, --vision dynamic)"
    $ffDllPatterns = @('avformat-*.dll', 'avcodec-*.dll', 'avutil-*.dll', 'swscale-*.dll', 'swresample-*.dll', 'avfilter-*.dll', 'avdevice-*.dll')
    $ffMissing = @($ffDllPatterns | Where-Object { -not (Get-ChildItem -Path $basaltBin -Filter $_ -File -ErrorAction SilentlyContinue | Select-Object -First 1) })
    if ($ffMissing.Count -eq 0) { Ok "Уже есть" }
    elseif ($SkipDownloads) { Warn "Пропущено (-SkipDownloads). Без этих DLL Basalt не сможет понимать фото и видео." }
    else {
        try {
            $zip = Join-Path $dlDir 'ffmpeg-shared.zip'
            $urls = @(
                'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n9.1-latest-win64-gpl-shared-9.1.zip',
                'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl-shared.zip'
            )
            $got = $false
            foreach ($u in $urls) {
                try { Get-File $u $zip; $got = $true; break } catch { Warn "Не удалось скачать $u" }
            }
            if (-not $got) { throw "не удалось скачать общую (shared) сборку FFmpeg" }
            $tmp = Join-Path $dlDir 'ffmpeg-shared'
            if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
            Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
            $copied = @()
            foreach ($pat in $ffDllPatterns) {
                $src = Get-ChildItem -Path $tmp -Filter $pat -File -Recurse | Where-Object { $_.DirectoryName -match '\\bin$' } | Select-Object -First 1
                if (-not $src) { $src = Get-ChildItem -Path $tmp -Filter $pat -File -Recurse | Select-Object -First 1 }
                if ($src) { Copy-Item -LiteralPath $src.FullName -Destination $basaltBin -Force; $copied += $src.Name }
            }
            Remove-Item $tmp -Recurse -Force
            $ffMissing = @($ffDllPatterns | Where-Object { -not (Get-ChildItem -Path $basaltBin -Filter $_ -File -ErrorAction SilentlyContinue | Select-Object -First 1) })
            if ($ffMissing.Count -gt 0) { throw ("в архиве не найдены: " + ($ffMissing -join ', ')) }
            Ok ("Скопированы в " + $basaltBin + ": " + ($copied -join ', '))
        } catch {
            Warn "Не удалось установить библиотеки FFmpeg для зрения Basalt: $($_.Exception.Message)"
            Warn "Скачайте 'ffmpeg-n9.1-latest-win64-gpl-shared-9.1.zip' со страницы https://github.com/BtbN/FFmpeg-Builds/releases и скопируйте из его папки bin файлы avformat-*.dll, avcodec-*.dll, avutil-*.dll, swscale-*.dll, swresample-*.dll, avfilter-*.dll, avdevice-*.dll в $basaltBin"
        }
    }

    Step "Basalt: Python-окружение (uv sync)"
    if (Test-Path "$Root\Engines\Basalt\.venv\Scripts\python.exe") { Ok "Уже создано" }
    else {
        if (Test-Path "$Root\Engines\Basalt\.venv") { Remove-Item "$Root\Engines\Basalt\.venv" -Recurse -Force }  # недосозданное окружение
        try {
            $uv = Get-Uv
            Info "Создаю окружение Basalt (uv сам скачает подходящий Python, если нужно)..."
            Push-Location "$Root\Engines\Basalt"
            try { [void](Invoke-Native $uv @('sync')) } finally { Pop-Location }
            if (Test-Path "$Root\Engines\Basalt\.venv\Scripts\python.exe") { Ok "Окружение Basalt готово" } else { throw "uv sync не создал .venv" }
        } catch {
            Warn "Не удалось подготовить Python-окружение Basalt: $($_.Exception.Message)"
            Warn "Сделайте вручную: установите uv (https://docs.astral.sh/uv/getting-started/installation/), откройте PowerShell в $Root\Engines\Basalt и выполните: uv sync"
        }
    }
}

# ---------------------------------------------------------------- 5. Модуль 1: Build Tools
if ($sel.Build -or ($prev.Build -and -not (Test-Path "$Root\Tools\build-mcp\server.py"))) {
    Step "Модуль 1 - Build Tools: сервер инструментов для Open WebUI (порт 8086)"
    try {
        $venvPy = New-PyVenv "$Root\Tools\build-mcp"
        Install-PyPackages $venvPy @('-r', "$Root\Tools\build-mcp\requirements.txt")
        Ok "Сервер инструментов готов ($venvPy)"
    } catch {
        Warn "Не удалось настроить сервер инструментов: $($_.Exception.Message)"
    }

    if ($InstallOfficeLibs -and $pyExe) {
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
} elseif ($prev.Build) {
    Step "Модуль 1 - Build Tools: уже установлен, оставляю как есть"
}

# ---------------------------------------------------------------- 6. Модуль 2: браузер и медиа
function Install-MediaTools {
    $mediaDir = "$Root\Tools\media"
    New-Item -ItemType Directory -Force -Path $mediaDir | Out-Null
    if (Test-Path "$mediaDir\ffmpeg.exe") { Ok "ffmpeg уже есть" }
    else {
        try {
            $zip = Join-Path $dlDir 'ffmpeg-win64-gpl.zip'
            Get-File 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n9.1-latest-win64-gpl-9.1.zip' $zip
            $tmp = Join-Path $dlDir 'ffmpeg'
            if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
            Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
            foreach ($exe in 'ffmpeg.exe', 'ffprobe.exe', 'ffplay.exe') {
                $src = Get-ChildItem -Path $tmp -Filter $exe -Recurse | Select-Object -First 1
                if ($src) { Copy-Item -LiteralPath $src.FullName -Destination $mediaDir -Force }
            }
            Remove-Item $tmp -Recurse -Force
            if (Test-Path "$mediaDir\ffmpeg.exe") { Ok "ffmpeg установлен в $mediaDir" } else { throw "ffmpeg.exe не найден в архиве" }
        } catch {
            Warn "Не удалось установить ffmpeg: $($_.Exception.Message)"
            Warn "Скачайте Windows-сборку ffmpeg (например, https://github.com/BtbN/FFmpeg-Builds/releases) и положите ffmpeg.exe и ffprobe.exe в $mediaDir"
        }
    }
    if (Test-Path "$mediaDir\yt-dlp.exe") { Ok "yt-dlp уже есть" }
    else {
        try {
            Get-File 'https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe' "$mediaDir\yt-dlp.exe"
            Ok "yt-dlp установлен в $mediaDir"
        } catch {
            Warn "Не удалось скачать yt-dlp: $($_.Exception.Message)"
            Warn "Скачайте yt-dlp.exe со страницы https://github.com/yt-dlp/yt-dlp/releases и положите в $mediaDir"
        }
    }
}

if ($sel.Browser) {
    Step "Модуль 2 - Браузер и медиа: ffmpeg, yt-dlp, Playwright (Chromium), faster-whisper"
    Install-MediaTools
    try {
        $venvPy = New-PyVenv "$Root\Tools\build-mcp"
        Install-PyPackages $venvPy @('-r', "$Root\Tools\build-mcp\requirements.txt")
        Install-PyPackages $venvPy @('-r', "$Root\Tools\build-mcp\requirements-browser-media.txt")
        Info "Скачиваю браузер Chromium для Playwright..."
        & $venvPy -m playwright install chromium
        if ($LASTEXITCODE -ne 0) { throw "playwright install chromium завершился с ошибкой" }
        Set-Content -Path "$Root\Tools\build-mcp\.browser-media" -Value 'installed' -Encoding ASCII
        Ok "Браузер и медиа готовы (инструменты browse_url, screenshot_url, transcribe_media)"
    } catch {
        Warn "Не удалось настроить браузер/расшифровку: $($_.Exception.Message)"
    }
} elseif ($prev.Browser) {
    Step "Модуль 2 - Браузер и медиа: уже установлен, оставляю как есть"
}

# ---------------------------------------------------------------- 7. Модуль 3: голос
if ($sel.Voice) {
    Step "Модуль 3 - Локальный голос (порт 8087): Piper + faster-whisper"
    if (-not (Test-Path "$Root\Tools\media\ffmpeg.exe")) { Install-MediaTools }
    try {
        $venvPy = New-PyVenv "$Root\Tools\voice-server"
        Install-PyPackages $venvPy @('-r', "$Root\Tools\voice-server\requirements.txt")
        $voices = "$Root\Tools\voice-server\voices"
        New-Item -ItemType Directory -Force -Path $voices | Out-Null
        foreach ($v in 'dmitri', 'irina') {
            $base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/$v/medium/ru_RU-$v-medium.onnx"
            [void](Get-BigFile $base $voices "ru_RU-$v-medium.onnx" 1000000)
            [void](Get-BigFile "$base.json" $voices "ru_RU-$v-medium.onnx.json" 100)
        }
        Ok "Голосовой сервер готов ($venvPy). Модель распознавания речи скачается при первом использовании."
    } catch {
        Warn "Не удалось настроить голосовой сервер: $($_.Exception.Message)"
    }
} elseif ($prev.Voice) {
    Step "Модуль 3 - Локальный голос: уже установлен, оставляю как есть"
}

# ---------------------------------------------------------------- 8. Модуль 4: ComfyUI
if ($sel.Comfy) {
    Step "Модуль 4 - ComfyUI + Flux.1 Schnell (генерация картинок, порт 8188)"
    $comfy = "$Root\Tools\ComfyUI"
    try {
        if (Test-Path "$comfy\main.py") { Ok "ComfyUI уже скачан" }
        else {
            $zip = Join-Path $dlDir 'ComfyUI-master.zip'
            Get-File 'https://github.com/comfyanonymous/ComfyUI/archive/refs/heads/master.zip' $zip
            Expand-To $zip $comfy
            if (-not (Test-Path "$comfy\main.py")) { throw "main.py не найден после распаковки ComfyUI" }
            Ok "ComfyUI скачан в $comfy"
        }
        foreach ($f in 'Start-ComfyUI.bat', 'Stop-ComfyUI.bat', 'flux1-schnell-openwebui-workflow.json') {
            Copy-Item -LiteralPath "$FilesDir\Tools\ComfyUI\$f" -Destination "$comfy\$f" -Force
        }
        Ok "Start-ComfyUI.bat, Stop-ComfyUI.bat и workflow для Open WebUI скопированы"

        $comfyPy = New-PyVenv $comfy
        # выбор сборки PyTorch с CUDA: для RTX 50xx (compute capability 12.x) нужна CUDA 12.8+
        $torchIndex = 'cu128'
        $capNum = 0.0
        if ($gpuCap -and [double]::TryParse($gpuCap, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$capNum)) {
            if ($capNum -lt 12.0) { $torchIndex = 'cu126' }
        } elseif ($gpuName -and $gpuName -notmatch 'RTX 50\d\d') {
            $torchIndex = 'cu126'
        }
        Info "PyTorch с CUDA ($torchIndex) для видеокарты: $(if ($gpuName) { $gpuName } else { 'не определена' })"
        $torchOk = $false
        try {
            $chk = & $comfyPy -c "import torch; print(torch.version.cuda or '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $chk) { $torchOk = $true; Ok "PyTorch уже установлен (CUDA $chk)" }
        } catch { }
        if (-not $torchOk) {
            Install-PyPackages $comfyPy @('torch', 'torchvision', 'torchaudio', '--index-url', "https://download.pytorch.org/whl/$torchIndex")
        }
        Install-PyPackages $comfyPy @('-r', "$comfy\requirements.txt")
        $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        $t = & $comfyPy -c "import torch; print('torch', torch.__version__, 'cuda_available', torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else '')" 2>&1
        $ErrorActionPreference = $prevEap
        if ($LASTEXITCODE -eq 0) { Ok "$t" } else { Warn "Проверка PyTorch не прошла: $t" }
    } catch {
        Warn "Не удалось установить ComfyUI: $($_.Exception.Message)"
    }

    if ($SkipModelDownload) {
        Info "Скачивание Flux.1 Schnell пропущено (-SkipModelDownload)."
        Info "Положите flux1-schnell-fp8.safetensors в $comfy\models\checkpoints\"
    } else {
        $ckpt = "$comfy\models\checkpoints"
        [void](Get-BigFile 'https://huggingface.co/Comfy-Org/flux1-schnell/resolve/main/flux1-schnell-fp8.safetensors' $ckpt 'flux1-schnell-fp8.safetensors' 17000000000)
    }
} elseif ($prev.Comfy) {
    Step "Модуль 4 - ComfyUI: уже установлен, обновляю только файлы запуска"
    foreach ($f in 'Start-ComfyUI.bat', 'Stop-ComfyUI.bat', 'flux1-schnell-openwebui-workflow.json') {
        Copy-Item -LiteralPath "$FilesDir\Tools\ComfyUI\$f" -Destination "$Root\Tools\ComfyUI\$f" -Force
    }
}

# ---------------------------------------------------------------- 9. Модуль 5: КОМПАС-3D (kompas-mcp, экспериментально)
function Find-KompasPython {
    # возвращает @{ Kind = 'uv'|'exe'; Value = ... } для Python 3.13, 3.12 или 3.11
    $uv = $null
    try { $uv = Get-Uv } catch { }
    foreach ($v in '3.13', '3.12', '3.11') {
        if ($uv) {
            $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
            try { $found = & $uv python find $v 2>$null } catch { $found = $null }
            $ErrorActionPreference = $prevEap
            if ($LASTEXITCODE -eq 0 -and $found) { return @{ Kind = 'uv'; Value = $v; Uv = $uv } }
        }
        if (Get-Command py -ErrorAction SilentlyContinue) {
            $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
            try { $exe = & py "-$v" -c "import sys; print(sys.executable)" 2>$null } catch { $exe = $null }
            $ErrorActionPreference = $prevEap
            if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path $exe.Trim())) { return @{ Kind = 'exe'; Value = $exe.Trim() } }
        }
    }
    # Python 3.13 ещё нет: пусть uv сам его скачает
    if ($uv) { return @{ Kind = 'uv'; Value = '3.13'; Uv = $uv } }
    if ($pyExe) {
        $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
        try { $ver = & $pyExe -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null } catch { $ver = '' }
        $ErrorActionPreference = $prevEap
        if (@('3.11', '3.12', '3.13') -contains "$ver".Trim()) { return @{ Kind = 'exe'; Value = $pyExe } }
    }
    return $null
}

function Test-KompasInstalled {
    foreach ($p in 'C:\Program Files\ASCON', 'C:\Program Files (x86)\ASCON') {
        if (Test-Path $p) { if (@(Get-ChildItem -LiteralPath $p -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -match 'KOMPAS|КОМПАС' }).Count -gt 0) { return $true } }
    }
    if (Test-Path 'HKLM:\SOFTWARE\ASCON\KOMPAS-3D') { return $true }
    foreach ($id in 'Kompas.Application.7', 'Kompas.Application.5') {
        if (Test-Path "Registry::HKEY_CLASSES_ROOT\$id") { return $true }
    }
    return $false
}

if ($sel.Kompas -or $prev.Kompas) {
    $kd = "$Root\Tools\kompas-mcp"
    if ($sel.Kompas) { Step "Модуль 5 - КОМПАС-3D (kompas-mcp, экспериментально, порт 8088)" }
    else { Step "Модуль 5 - КОМПАС-3D (kompas-mcp): уже установлен, обновляю только файлы запуска" }
    try {
        New-Item -ItemType Directory -Force -Path $kd | Out-Null
        if ($sel.Kompas) {
            if (Test-KompasInstalled) { Ok "КОМПАС-3D найден на этом компьютере" }
            else { Warn "КОМПАС-3D не найден на этом компьютере. Модуль будет установлен, но заработает только после установки КОМПАС-3D." }
            if (Test-Path "$kd\server.py") { Ok "kompas-mcp уже скачан" }
            elseif ($SkipDownloads) { throw "kompas-mcp не скачан, а загрузка пропущена (-SkipDownloads)" }
            else {
                $zip = Join-Path $dlDir 'kompas-mcp-main.zip'
                Get-File 'https://github.com/noki1928/kompas-mcp/archive/refs/heads/main.zip' $zip
                Expand-To $zip $kd
                if (-not (Test-Path "$kd\server.py")) { throw "server.py не найден после распаковки kompas-mcp" }
                Ok "kompas-mcp (noki1928/kompas-mcp) скачан в $kd"
            }
        }
        foreach ($f in 'Start-Kompas-MCP.bat', 'Stop-Kompas-MCP.bat') {
            Copy-Item -LiteralPath "$FilesDir\Tools\kompas-mcp\$f" -Destination "$kd\$f" -Force
        }
        Ok "Start-Kompas-MCP.bat и Stop-Kompas-MCP.bat скопированы"

        if ($sel.Kompas -and (Test-Path "$kd\server.py")) {
            $kpy = "$kd\.venv\Scripts\python.exe"
            if (-not (Test-Path $kpy)) {
                $kp = Find-KompasPython
                if (-not $kp) { throw "не найден Python 3.11-3.13 и нет uv, чтобы его скачать" }
                if ($kp.Kind -eq 'uv') {
                    Info "Создаю .venv на Python $($kp.Value) (через uv)..."
                    [void](Invoke-Native $kp.Uv @('venv', '--python', $kp.Value, (Join-Path $kd '.venv')))
                } else {
                    Info "Создаю .venv из $($kp.Value)..."
                    & $kp.Value -m venv (Join-Path $kd '.venv')
                }
                if (-not (Test-Path $kpy)) { throw "не удалось создать $kd\.venv" }
            }
            Ok ("Python окружения: " + (& $kpy --version 2>&1))
            Install-PyPackages $kpy @('-r', "$kd\requirements.txt", 'mcpo')
            if (Test-Path "$kd\.venv\Scripts\mcpo.exe") { Ok "mcp, pywin32, Pillow и mcpo установлены" } else { Warn "mcpo.exe не найден в $kd\.venv\Scripts" }
            Info "KOMPAS_ALLOW_SCRIPTS не задаётся: выполнение произвольных Python-скриптов в КОМПАС остаётся выключенным."
            Info "Запуск вручную, когда нужен: $kd\Start-Kompas-MCP.bat (остановка: Stop-Kompas-MCP.bat)."
        }
    } catch {
        Warn "Не удалось установить модуль КОМПАС-3D: $($_.Exception.Message)"
    }
}


# ---------------------------------------------------------------- 9a. Модуль 6: гибридный Pipe (облако + локальная модель)
if ($sel.Hybrid -or $prev.Hybrid) {
    $hd = "$Root\Tools\hybrid-pipe"
    if ($sel.Hybrid) { Step "Модуль 6 - Гибрид: облако + локальная модель (Pipe для Open WebUI)" }
    else { Step "Модуль 6 - Гибрид: облако + локальная модель: уже установлен, обновляю файлы" }
    try {
        New-Item -ItemType Directory -Force -Path $hd | Out-Null
        foreach ($f in 'hybrid_cloud_local_pipe.py', 'register_hybrid_pipe.py', 'Register-HybridPipe.ps1') {
            $src = Join-Path $FilesDir "Tools\hybrid-pipe\$f"
            if (-not (Test-Path -LiteralPath $src)) { throw "в репозитории нет files\Tools\hybrid-pipe\$f" }
            Copy-Item -LiteralPath $src -Destination (Join-Path $hd $f) -Force
        }
        Ok "Скопировано в $hd"
        Info "Pipe регистрируется в Open WebUI автоматически при запуске Start-AI.bat."
        Info "Облачный ключ задаётся в Open WebUI: Панель администратора -> Функции -> Valves."
    } catch {
        Warn "Не удалось установить гибридный Pipe: $($_.Exception.Message)"
    }
}

# ---------------------------------------------------------------- общие функции голосовых модулей (7 и 8)
# PyTorch для процессора: Silero работает на CPU, версия с CUDA не нужна и весит в несколько раз больше.
function Install-CpuTorch([string]$VenvPy) {
    & $VenvPy -c "import torch" 2>$null
    if ($LASTEXITCODE -eq 0) { Ok "PyTorch уже установлен"; return }
    Info "Ставлю PyTorch для процессора (нужен для голоса Silero, около 200 МБ)..."
    $uv = $null
    try { $uv = Get-Uv } catch { }
    if ($uv) {
        $code = Invoke-Native $uv @('pip', 'install', '--python', $VenvPy, 'torch', '--index-url', 'https://download.pytorch.org/whl/cpu')
        if ($code -eq 0) { Ok "PyTorch установлен"; return }
        Warn "uv pip не справился, пробую pip..."
    }
    & $VenvPy -m pip install --disable-pip-version-check torch --index-url https://download.pytorch.org/whl/cpu
    if ($LASTEXITCODE -ne 0) { throw "не удалось установить PyTorch" }
    Ok "PyTorch установлен"
}

# Русский нейроголос Silero v5 (~139 МБ) в <папка модуля>\models\v5_ru.pt
function Get-SileroModel([string]$Dir) {
    $models = Join-Path $Dir 'models'
    New-Item -ItemType Directory -Force -Path $models | Out-Null
    $dst = Join-Path $models 'v5_ru.pt'
    if ((Test-Path -LiteralPath $dst) -and ((Get-Item -LiteralPath $dst).Length -gt 100MB)) {
        Ok "Голос Silero v5_ru.pt уже скачан"
        return
    }
    $url = 'https://models.silero.ai/models/tts/ru/v5_ru.pt'
    $tmp = "$dst.part"
    Info "Скачиваю голос Silero v5_ru.pt (~139 МБ)..."
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    for ($try = 1; $try -le 3; $try++) {
        try {
            if ($curl) {
                & $curl.Source -L --fail --retry 3 -sS -o $tmp $url
                if ($LASTEXITCODE -ne 0) { throw "curl завершился с кодом $LASTEXITCODE" }
            } else {
                $prevProgress = $ProgressPreference; $ProgressPreference = 'SilentlyContinue'
                try { Invoke-WebRequest -Uri $url -OutFile $tmp -UseBasicParsing } finally { $ProgressPreference = $prevProgress }
            }
            if (-not (Test-Path -LiteralPath $tmp) -or (Get-Item -LiteralPath $tmp).Length -lt 100MB) { throw "файл скачался не полностью" }
            Move-Item -LiteralPath $tmp -Destination $dst -Force
            Ok "Голос Silero v5_ru.pt скачан в $models"
            return
        } catch {
            Warn "Попытка $try из 3: не удалось скачать Silero: $($_.Exception.Message)"
            Start-Sleep -Seconds 3
        }
    }
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
    Warn "Голос Silero не скачан. Скачайте $url и положите файл в $models под именем v5_ru.pt"
}

# ---------------------------------------------------------------- 9b. Модуль 7: Голосовой бот (Discord / VB-Cable / Soundpad) (soundpad-tool, порт 8089)
if ($sel.Soundpad -or $prev.Soundpad) {
    $sd = "$Root\Tools\soundpad-tool"
    if ($sel.Soundpad) { Step "Модуль 7 - Голосовой бот (Discord / VB-Cable / Soundpad) (soundpad-tool, порт 8089)" }
    else { Step "Модуль 7 - Голосовой бот (Discord / VB-Cable / Soundpad): уже установлен, обновляю файлы" }
    try {
        New-Item -ItemType Directory -Force -Path $sd | Out-Null
        $sdFiles = 'server.py', 'soundpad_client.py', 'audio_mixer.py', 'ears.py', 'pa_lock.py', 'chat_ui.html',
                   'soundpad_openwebui_pipe.py', 'register_soundpad_pipe.py', 'register_soundpad_tool.py',
                   'requirements.txt', 'Start-Soundpad-Tool.bat', 'Start-Voice-Bot.bat', 'Stop-Soundpad-Tool.bat', 'Register-SoundpadTool.ps1'
        foreach ($f in $sdFiles) {
            $src = Join-Path $FilesDir "Tools\soundpad-tool\$f"
            if (-not (Test-Path -LiteralPath $src)) { throw "в репозитории нет files\Tools\soundpad-tool\$f" }
            Copy-Item -LiteralPath $src -Destination (Join-Path $sd $f) -Force
        }
        Ok "Скопировано в $sd"

        # Своё окружение Python 3.11: боту нужны PyTorch, faster-whisper и PyAudioWPatch, в окружении модуля «Голос» их нет.
        $ownPy = New-PyVenv $sd
        & $ownPy -c "import fastapi, uvicorn, httpx, pydantic, numpy, scipy, pyaudiowpatch, faster_whisper, edge_tts, num2words" 2>$null
        if ($LASTEXITCODE -ne 0) {
            Info "Ставлю пакеты Python для голосового бота..."
            Install-PyPackages $ownPy @('-r', "$sd\requirements.txt")
        }
        Install-CpuTorch $ownPy
        Ok "Python голосового бота: $ownPy"
        Get-SileroModel $sd

        Info "Запуск сервера: $sd\Start-Soundpad-Tool.bat, голосовой режим: $sd\Start-Voice-Bot.bat (остановка: Stop-Soundpad-Tool.bat)."
        Info "Панель бота: http://127.0.0.1:8089/ . Для Discord через VB-Cable нужен установленный VB-Audio Virtual Cable."
        Info "Soundpad не обязателен: он нужен только для режима вывода через Soundpad (полная версия с включённым Remote Control)."
    } catch {
        Warn "Не удалось установить голосовой бот: $($_.Exception.Message)"
    }
}

# ---------------------------------------------------------------- 9c. Модуль 8: Голосовое управление ПК (pc-voice-control, порт 8090)
if ($sel.PCVoice -or $prev.PCVoice) {
    $pv = "$Root\Tools\pc-voice-control"
    if ($sel.PCVoice) { Step "Модуль 8 - Голосовое управление ПК (pc-voice-control, порт 8090)" }
    else { Step "Модуль 8 - Голосовое управление ПК (pc-voice-control): уже установлен, обновляю файлы" }
    try {
        New-Item -ItemType Directory -Force -Path $pv | Out-Null
        $pvFiles = 'agent.py', 'audio_lock.py', 'config.py', 'listener.py', 'server.py', 'tools.py', 'tts.py', 'ui.html',
                   'requirements.txt', 'Start-PC-Voice-Control.bat', 'Stop-PC-Voice-Control.bat'
        foreach ($f in $pvFiles) {
            $src = Join-Path $FilesDir "Tools\pc-voice-control\$f"
            if (-not (Test-Path -LiteralPath $src)) { throw "в репозитории нет files\Tools\pc-voice-control\$f" }
            Copy-Item -LiteralPath $src -Destination (Join-Path $pv $f) -Force
        }
        Ok "Скопировано в $pv"

        # Отдельное окружение Python 3.11, не зависит от голосового бота и модуля «Голос».
        # config.json не трогаем: там имя ассистента и настройки пользователя.
        $pvPy = New-PyVenv $pv
        & $pvPy -c "import fastapi, uvicorn, httpx, pydantic, numpy, sounddevice, faster_whisper, PIL, mss, psutil, pycaw, comtypes, send2trash" 2>$null
        if ($LASTEXITCODE -ne 0) {
            Info "Ставлю пакеты Python для голосового управления ПК..."
            Install-PyPackages $pvPy @('-r', "$pv\requirements.txt")
        }
        Install-CpuTorch $pvPy
        Ok "Python модуля: $pvPy"
        Get-SileroModel $pv

        Info "Запуск: $pv\Start-PC-Voice-Control.bat (откроется панель http://127.0.0.1:8090/), остановка: Stop-PC-Voice-Control.bat."
        Info "Имя по умолчанию «Джарвис»: скажите «Джарвис, ...» или нажмите Ctrl+Alt+Space. Имя меняется в панели или голосом."
    } catch {
        Warn "Не удалось установить голосовое управление ПК: $($_.Exception.Message)"
    }
}

# пересчитываем, что реально установлено (могло не установиться из-за ошибки)
$eff.Build   = (Test-Path "$Root\Tools\build-mcp\.venv\Scripts\python.exe")
$eff.Browser = ($eff.Build -and (Test-Path "$Root\Tools\build-mcp\.browser-media"))
$eff.Voice   = (Test-Path "$Root\Tools\voice-server\.venv\Scripts\python.exe")
$eff.Comfy   = ((Test-Path "$Root\Tools\ComfyUI\.venv\Scripts\python.exe") -and (Test-Path "$Root\Tools\ComfyUI\main.py"))
$eff.Kompas  = ((Test-Path "$Root\Tools\kompas-mcp\.venv\Scripts\mcpo.exe") -and (Test-Path "$Root\Tools\kompas-mcp\server.py"))
$eff.Hybrid  = (Test-Path "$Root\Tools\hybrid-pipe\hybrid_cloud_local_pipe.py")
$eff.Soundpad = (Test-Path "$Root\Tools\soundpad-tool\server.py")
$eff.PCVoice = ((Test-Path "$Root\Tools\pc-voice-control\server.py") -and (Test-Path "$Root\Tools\pc-voice-control\.venv\Scripts\python.exe"))

# ---------------------------------------------------------------- 10. Автонастройка Open WebUI (docker-compose.yml)
Step "Автонастройка Open WebUI (Open-WebUI\docker-compose.yml)"

function ConvertTo-YamlSingleQuoted([string]$s) {
    $oneLine = ($s -replace "\r", '' -replace "\n", '')
    return "'" + ($oneLine -replace "'", "''") + "'"
}

$envLines = New-Object System.Collections.ArrayList
# формат "ключ: значение" (а не "- KEY=value"): в списочном формате docker compose оставляет кавычки внутри значения
function Add-Env([string]$Name, [string]$Value) { [void]$envLines.Add("      " + $Name + ": " + $Value) }

Add-Env 'ENABLE_OLLAMA_API' 'false'
Add-Env 'ENABLE_OPENAI_API' 'true'
Add-Env 'OPENAI_API_BASE_URLS' 'http://host.docker.internal:8085/v1'
Add-Env 'OPENAI_API_KEYS' 'local'
Add-Env 'ENABLE_WEB_SEARCH' 'true'
Add-Env 'WEB_SEARCH_ENGINE' 'searxng'
Add-Env 'SEARXNG_QUERY_URL' 'http://searxng:8080/search'
Add-Env 'WEB_SEARCH_RESULT_COUNT' '5'
Add-Env 'WEB_SEARCH_CONCURRENT_REQUESTS' '5'

$toolList = @()
if ($eff.Build) {
    $toolList += '{"type":"openapi","url":"http://host.docker.internal:8086","path":"openapi.json","auth_type":"none","key":"","config":{"enable":true,"access_grants":[{"principal_type":"user","principal_id":"*","permission":"read"}]},"info":{"id":"windows-build","name":"Windows Build"}}'
}
if ($eff.Kompas) {
    # mcpo запущен с --api-key local, поэтому вызовы инструментов требуют ключ (Bearer local).
    # Выключен по умолчанию (enable:false): 80+ схем инструментов не должны тратить контекст в обычных чатах.
    $toolList += '{"type":"openapi","url":"http://host.docker.internal:8088","path":"openapi.json","auth_type":"bearer","key":"local","config":{"enable":false,"access_grants":[{"principal_type":"user","principal_id":"*","permission":"read"}]},"info":{"id":"kompas-3d","name":"KOMPAS-3D MCP"}}'
}
if ($toolList.Count -gt 0) {
    $toolConn = '[' + ($toolList -join ',') + ']'
    # $$ - экранирование для docker compose (иначе он попытается подставить переменную)
    Add-Env 'TOOL_SERVER_CONNECTIONS' ((ConvertTo-YamlSingleQuoted $toolConn) -replace '\$', '$$$$')
}
if ($eff.Voice) {
    Add-Env 'AUDIO_STT_ENGINE' 'openai'
    Add-Env 'AUDIO_STT_OPENAI_API_BASE_URL' 'http://host.docker.internal:8087/v1'
    Add-Env 'AUDIO_STT_OPENAI_API_KEY' 'local'
    Add-Env 'AUDIO_STT_MODEL' 'whisper-1'
    Add-Env 'AUDIO_TTS_ENGINE' 'openai'
    Add-Env 'AUDIO_TTS_OPENAI_API_BASE_URL' 'http://host.docker.internal:8087/v1'
    Add-Env 'AUDIO_TTS_OPENAI_API_KEY' 'local'
    Add-Env 'AUDIO_TTS_MODEL' 'tts-1'
    Add-Env 'AUDIO_TTS_VOICE' 'dmitri'
}
if ($eff.Comfy) {
    $wfPath = "$FilesDir\Tools\ComfyUI\flux1-schnell-openwebui-workflow.json"
    $wfObj = Get-Content -LiteralPath $wfPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $wfJson = $wfObj | ConvertTo-Json -Depth 20 -Compress
    $nodesJson = '[{"type":"prompt","key":"text","node_ids":["6"]},{"type":"model","key":"ckpt_name","node_ids":["4"]},{"type":"width","key":"width","node_ids":["5"]},{"type":"height","key":"height","node_ids":["5"]},{"type":"steps","key":"steps","node_ids":["3"]},{"type":"seed","key":"seed","node_ids":["3"]}]'
    Add-Env 'ENABLE_IMAGE_GENERATION' 'true'
    Add-Env 'IMAGE_GENERATION_ENGINE' 'comfyui'
    Add-Env 'COMFYUI_BASE_URL' 'http://host.docker.internal:8188'
    Add-Env 'IMAGE_GENERATION_MODEL' 'flux1-schnell-fp8.safetensors'
    Add-Env 'IMAGE_SIZE' '1024x1024'
    Add-Env 'IMAGE_STEPS' '4'
    Add-Env 'COMFYUI_WORKFLOW' ((ConvertTo-YamlSingleQuoted $wfJson) -replace '\$', '$$$$')
    Add-Env 'COMFYUI_WORKFLOW_NODES' ((ConvertTo-YamlSingleQuoted $nodesJson) -replace '\$', '$$$$')
}

$composeLines = @(
    '# Создан автоматически установщиком install.ps1. При повторном запуске установщика файл',
    '# пересоздаётся (предыдущая версия сохраняется рядом как docker-compose.yml.bak).',
    'services:',
    '  searxng:',
    '    image: docker.io/searxng/searxng:latest',
    '    container_name: searxng',
    '    restart: unless-stopped',
    '    ports:',
    '      - "127.0.0.1:8080:8080"',
    '    volumes:',
    '      - ./searxng:/etc/searxng:rw',
    '',
    '  open-webui:',
    '    image: ghcr.io/open-webui/open-webui:main',
    '    container_name: open-webui',
    '    restart: unless-stopped',
    '    ports:',
    '      - "3000:8080"',
    '    extra_hosts:',
    '      - "host.docker.internal:host-gateway"',
    '    environment:'
) + @($envLines) + @(
    '    volumes:',
    '      - open-webui:/app/backend/data',
    '',
    'volumes:',
    '  open-webui:',
    '    name: local-ai_open-webui',
    ''
)
$compose = ($composeLines -join [char]10)

$composeDst = "$Root\Open-WebUI\docker-compose.yml"
$composeChanged = $true
if (Test-Path $composeDst) {
    $oldCompose = [System.IO.File]::ReadAllText($composeDst) -replace "\r\n", "\n"
    if ($oldCompose -eq $compose) { $composeChanged = $false }
    else { Copy-Item $composeDst "$composeDst.bak" -Force }
}
if ($composeChanged) {
    [System.IO.File]::WriteAllText($composeDst, $compose, (New-Object System.Text.UTF8Encoding($false)))
    Ok "$composeDst записан"
} else {
    Ok "$composeDst уже актуален"
}

# Был ли Open WebUI уже запущен/настроен раньше? Тогда настройки хранятся в его базе,
# и переменные окружения применяются только к тем настройкам, которых там ещё нет.
$owuiExisted = $false
$dockerExe = "$Root\Docker\resources\bin\docker.exe"
if (-not (Test-Path $dockerExe)) { $dc = Get-Command docker -ErrorAction SilentlyContinue; if ($dc) { $dockerExe = $dc.Source } else { $dockerExe = $null } }
if ($dockerExe) {
    $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $vols = & $dockerExe volume ls --format '{{.Name}}' 2>$null
        if ($LASTEXITCODE -eq 0 -and ($vols -contains 'local-ai_open-webui')) { $owuiExisted = $true }
        if ($composeChanged -and $owuiExisted) {
            $running = & $dockerExe ps --format '{{.Names}}' 2>$null
            if ($running -contains 'open-webui') {
                Info "Пересоздаю контейнер Open WebUI с новыми настройками..."
                Push-Location "$Root\Open-WebUI"
                try { & $dockerExe compose up -d 2>&1 | ForEach-Object { Info "$_" } } finally { Pop-Location }
            }
        }
    } catch { }
    $ErrorActionPreference = $prevEap
}


# Гибридный Pipe: если файл модуля есть, записываем его в таблицу function базы Open WebUI.
if ($eff.Hybrid -and (Test-Path "$Root\Tools\hybrid-pipe\Register-HybridPipe.ps1")) {
    Step "Регистрирую гибридный Pipe в Open WebUI"
    try { & "$Root\Tools\hybrid-pipe\Register-HybridPipe.ps1" -Root $Root } catch { Warn "Регистрация гибридного Pipe: $($_.Exception.Message)" }
}

# Soundpad: если модуль есть и Open WebUI уже работает, добавляем подключение "Soundpad" в его базу.
# Если Open WebUI не запущен, это сделает Start-AI.bat.
if ($eff.Soundpad -and (Test-Path "$Root\Tools\soundpad-tool\Register-SoundpadTool.ps1")) {
    Step "Регистрирую «Голосовой бот (Discord / VB-Cable / Soundpad)» в Open WebUI"
    try { & "$Root\Tools\soundpad-tool\Register-SoundpadTool.ps1" -Root $Root -RestartOpenWebUI } catch { Warn "Регистрация Soundpad: $($_.Exception.Message)" }
}

# ---------------------------------------------------------------- 11. Конфиг моделей
Step "Обновляю список моделей (config.yaml)"
try {
    & powershell -NoProfile -ExecutionPolicy Bypass -File "$Root\Router\sync-models.ps1"
} catch {
    Warn "sync-models.ps1 завершился с ошибкой: $($_.Exception.Message)"
}

# запоминаем выбранные модули (только для справки)
try {
    $state = [ordered]@{ updated = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'); selected = $sel; installed = $eff }
    [System.IO.File]::WriteAllText("$Root\install-modules.json", ($state | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding($false)))
} catch { }

# ---------------------------------------------------------------- Скачивание модели (по желанию)
$dlScript = Join-Path $PSScriptRoot 'scripts\download-model.ps1'
if ($canAsk -and -not $SkipModelDownload -and -not $SkipDownloads -and (Test-Path -LiteralPath $dlScript)) {
    $existing = @()
    foreach ($d in @("$Root\Models\Basalt", "$Root\Models\GGUF")) {
        if (Test-Path $d) {
            $existing += @(Get-ChildItem -LiteralPath $d -File -Recurse -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in '.basalt', '.gguf' -and $_.Name -notmatch '(?i)mmproj' -and $_.Length -gt 100MB })
        }
    }
    Step "Модель для чата"
    if ($existing.Count -gt 0) {
        Info ("Уже скачаны модели: " + (($existing | ForEach-Object { $_.Name }) -join ', '))
        Info "Можно скачать ещё одну или пропустить."
    } else {
        Info "Моделей пока нет. Без модели чат работать не будет."
    }
    Write-Host ""
    Write-Host "  Скачать модель прямо сейчас?" -ForegroundColor Cyan
    Write-Host "    1. Qwen4-35B-A3B-Uncensored-NVFP4  (Basalt, ~32 ГБ - без цензуры, фото + видео, для RTX 50)"
    Write-Host "    2. Qwen4-35B-A3B-NVFP4             (Basalt, ~32 ГБ - стандартная, фото + видео, для RTX 50)"
    Write-Host "    3. Qwen4-35B-A3B GGUF Q4_K_M       (llama-server, ~35 ГБ - высокое качество, картинки, для RTX 30/40, AMD и ноутбуков с 32+ ГБ RAM)"
    Write-Host "    4. Qwen4-35B-A3B GGUF IQ2_XS       (llama-server, ~24,5 ГБ - компактная Qwen4, картинки, для видеокарт с 16 ГБ без RTX 50)"
    Write-Host "    5. Показать весь список из 16 моделей и ввести короткое имя"
    Write-Host "    6. Пропустить (скачаю позже)"
    $rtx50 = $false
    if ($gpuCap) { try { $rtx50 = ([version]$gpuCap -ge [version]'12.0') } catch { } }
    elseif ($gpuName -match 'RTX 50\d\d') { $rtx50 = $true }
    if ($existing.Count -gt 0) { $defaultChoice = '6' }
    elseif ($rtx50) { $defaultChoice = '1' }
    else {
        $defaultChoice = '4'
        Info "Видеокарта не RTX 50-й серии: модели Basalt (пункты 1-2) на ней не запустятся. Подойдут варианты 3-4 (Qwen4 в формате GGUF)."
    }
    $mc = ''
    while (@('1', '2', '3', '4', '5', '6') -notcontains $mc) {
        $mc = (Read-Host "  Ваш выбор [1-6, Enter = $defaultChoice]").Trim()
        if ($mc -eq '') { $mc = $defaultChoice }
    }
    $modelName = ''
    switch ($mc) {
        '1' { $modelName = 'qwen4-uncensored' }
        '2' { $modelName = 'qwen4' }
        '3' { $modelName = 'qwen4-gguf' }
        '4' { $modelName = 'qwen4-gguf-compact' }
        '5' {
            & $dlScript -List
            $modelName = (Read-Host "  Введите короткое имя модели из списка (или Enter, чтобы пропустить)").Trim().ToLower()
        }
    }
    if ($modelName) {
        if ($gpuShown -eq $false -and $modelName -like 'qwen4*' -and $modelName -notlike 'qwen4-gguf*') {
            Warn "Модели .basalt работают только на NVIDIA RTX 50-й серии, а видеокарта NVIDIA не обнаружена."
        }
        Write-Host ""
        Info "Если загрузка оборвётся, запустите установщик ещё раз или выполните ту же команду скачивания - она продолжится с места остановки."
        try {
            & $dlScript -Model $modelName -Root $Root
            if ($LASTEXITCODE -ne 0) { Warn "Модель не скачана. Её можно скачать позже: scripts\download-model.ps1 -List" }
        } catch {
            Warn "Не удалось скачать модель: $($_.Exception.Message)"
        }
    } else {
        Info "Модель можно скачать позже: scripts\download-model.ps1 -List покажет список."
    }
}

# ---------------------------------------------------------------- Итог
Write-Host ""
Write-Host "==================================================" -ForegroundColor Green
Write-Host " Установка завершена." -ForegroundColor Green
Write-Host "==================================================" -ForegroundColor Green
Write-Host ""
Write-Host "Установленные модули:" -ForegroundColor Cyan
Write-Host "  База: Open WebUI + SearXNG, llama-swap, Basalt, llama-server"
if ($eff.Build)   { Write-Host "  1. Build Tools (порт 8086)" }
if ($eff.Browser) { Write-Host "  2. Браузер и медиа (Playwright, ffmpeg, yt-dlp, faster-whisper)" }
if ($eff.Voice)   { Write-Host "  3. Локальный голос (порт 8087)" }
if ($eff.Comfy)   { Write-Host "  4. ComfyUI + Flux.1 Schnell (порт 8188)" }
if ($eff.Kompas)  { Write-Host "  5. КОМПАС-3D (kompas-mcp, экспериментально, порт 8088)" }
if ($eff.Hybrid)  { Write-Host "  6. Гибрид: облако + локальная модель (Pipe в Open WebUI)" }
if ($eff.Soundpad) { Write-Host "  7. Голосовой бот (Discord / VB-Cable / Soundpad) (soundpad-tool, порт 8089)" }
if ($eff.PCVoice) { Write-Host "  8. Голосовое управление ПК (pc-voice-control, порт 8090)" }
Write-Host ""
Write-Host "Автонастройка Open WebUI (через docker-compose.yml):" -ForegroundColor Cyan
Write-Host "  [авто] Подключение к моделям: http://host.docker.internal:8085/v1, ключ local; Ollama выключена"
Write-Host "  [авто] Поиск в интернете через SearXNG"
if ($eff.Build) { Write-Host "  [авто] Коннектор инструментов Windows Build: http://host.docker.internal:8086" }
if ($eff.Voice) { Write-Host "  [авто] Голос: распознавание и озвучка через http://host.docker.internal:8087/v1 (голос dmitri)" }
if ($eff.Comfy) { Write-Host "  [авто] Картинки: ComfyUI http://host.docker.internal:8188, Flux.1 Schnell, 1024x1024, 4 шага, workflow и ID узлов" }
if ($eff.Kompas) { Write-Host "  [авто] КОМПАС-3D MCP: http://host.docker.internal:8088, ключ local (Bearer). Коннектор добавлен выключенным - включайте его только в CAD-чатах" }
if ($eff.Hybrid) { Write-Host "  [авто] Гибридный Pipe добавляется в Функции Open WebUI при запуске Start-AI.bat. Облачный ключ: Панель администратора -> Функции -> Valves" }
if ($eff.Soundpad) { Write-Host "  [авто] Голосовой бот (Discord / VB-Cable / Soundpad): инструмент http://host.docker.internal:8089 (ключ local, подключение выключено, включайте в нужном чате) и Pipe soundpad_voice_bot в списке моделей" }
if ($owuiExisted) {
    Write-Host ""
    Warn "Open WebUI уже запускался на этом компьютере раньше, поэтому часть настроек могла сохраниться в его базе."
    Warn "Если что-то из списка выше не появилось, проверьте вручную (README, раздел «Автонастройка Open WebUI»):"
    Warn "  Подключения: URL http://host.docker.internal:8085/v1, ключ local; Ollama API выключить."
    if ($eff.Build) { Warn "  Интеграции -> Коннекторы: OpenAPI, URL http://host.docker.internal:8086, вход «Нет»." }
    if ($eff.Voice) { Warn "  Аудио: STT и TTS - движок OpenAI, URL http://host.docker.internal:8087/v1, ключ local, модели whisper-1 и tts-1, голос dmitri." }
    if ($eff.Comfy) { Warn "  Изображения: включить генерацию; подключение ComfyUI http://host.docker.internal:8188; workflow $Root\Tools\ComfyUI\flux1-schnell-openwebui-workflow.json; узлы 6/4/5/5/3/3." }
} else {
    Write-Host "  При первом запуске эти настройки применятся сами. Останется только создать учётную запись администратора."
}
Write-Host ""
Write-Host "Что дальше:"
Write-Host "  1. Если модели ещё нет, скачайте её, например:"
Write-Host "     powershell -ExecutionPolicy Bypass -File .\scripts\download-model.ps1 -Model qwen4 -Root `"$Root`""
Write-Host "     (список моделей: .\scripts\download-model.ps1 -List)"
Write-Host "  2. Запустите $Root\Start-AI.bat - откроется чат http://localhost:3000"
if ($eff.Comfy) { Write-Host "  3. Для картинок запустите $Root\Tools\ComfyUI\Start-ComfyUI.bat" }
if ($eff.Kompas) { Write-Host "  Для КОМПАС-3D запустите $Root\Tools\kompas-mcp\Start-Kompas-MCP.bat" }
if ($eff.Soundpad) { Write-Host "  Голосовой бот (Discord / VB-Cable / Soundpad): запустите $Root\Tools\soundpad-tool\Start-Voice-Bot.bat" }
if ($eff.PCVoice) { Write-Host "  Голосовое управление ПК: запустите $Root\Tools\pc-voice-control\Start-PC-Voice-Control.bat" }
Write-Host "  Чтобы позже добавить модуль, запустите Install.bat ещё раз (или .\install.ps1 -WithComfyUI)"
Write-Host "  Проекты, сайты, документы и .exe, созданные моделью, будут лежать в $Root\Projects"
