# Registers files\Tools\hybrid-pipe\hybrid_cloud_local_pipe.py in Open WebUI (table "function").
# Called by install.ps1 and Start-AI.bat. Does nothing if the module is not installed,
# Docker or the open-webui container is not running, or no admin account exists yet.
param(
    [string]$Root = 'C:\AI'
)

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$Root = $Root.TrimEnd('\')
$dir = Join-Path $Root 'Tools\hybrid-pipe'
$pipe = Join-Path $dir 'hybrid_cloud_local_pipe.py'
$reg = Join-Path $dir 'register_hybrid_pipe.py'
if (-not (Test-Path -LiteralPath $pipe)) { exit 0 }
if (-not (Test-Path -LiteralPath $reg)) { Write-Host "    [!] register_hybrid_pipe.py not found in $dir"; exit 0 }

$docker = Join-Path $Root 'Docker\resources\bin\docker.exe'
if (-not (Test-Path -LiteralPath $docker)) {
    $cmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($cmd) { $docker = $cmd.Source } else { Write-Host "    Hybrid pipe: Docker not found, will register on next Start-AI.bat"; exit 0 }
}

$running = & $docker ps --format '{{.Names}}' 2>$null
if ($LASTEXITCODE -ne 0 -or -not ($running -contains 'open-webui')) {
    Write-Host "    Hybrid pipe: Open WebUI is not running, will register on next Start-AI.bat"
    exit 0
}

& $docker cp $pipe 'open-webui:/tmp/hybrid_cloud_local_pipe.py' 2>$null | Out-Null
& $docker cp $reg 'open-webui:/tmp/register_hybrid_pipe.py' 2>$null | Out-Null
$out = & $docker exec open-webui python /tmp/register_hybrid_pipe.py /tmp/hybrid_cloud_local_pipe.py 2>&1
$result = ("$out").Trim()
switch -Regex ($result) {
    '^inserted'  { Write-Host "    Hybrid pipe: added to Open WebUI (hybrid_cloud_local)" }
    '^updated'   { Write-Host "    Hybrid pipe: updated in Open WebUI" }
    '^unchanged' { Write-Host "    Hybrid pipe: already registered in Open WebUI" }
    '^skip: no admin' { Write-Host "    Hybrid pipe: create the admin account in Open WebUI, then run Start-AI.bat again" }
    '^skip'      { Write-Host "    Hybrid pipe: $result (will retry on next Start-AI.bat)" }
    default      { Write-Host "    [!] Hybrid pipe registration: $result" }
}
exit 0
