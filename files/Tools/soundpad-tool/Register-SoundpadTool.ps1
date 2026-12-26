# Registers the voice bot module "Голосовой бот (Discord / VB-Cable / Soundpad)" in Open WebUI:
#   - the tool server http://host.docker.internal:8089 (Bearer local), connection "Soundpad";
#   - the Pipe soundpad_voice_bot (soundpad_openwebui_pipe.py), if the file is present.
# Does nothing if Docker or the open-webui container is not running.
# Open WebUI reads tool server connections and functions at startup, so restart the container after changes.
param(
    [string]$Root = 'C:\AI',
    [switch]$RestartOpenWebUI
)

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$Root = $Root.TrimEnd('\')
$dir = Join-Path $Root 'Tools\soundpad-tool'
$reg = Join-Path $dir 'register_soundpad_tool.py'
if (-not (Test-Path -LiteralPath $reg)) { Write-Host "[!] register_soundpad_tool.py not found in $dir"; exit 1 }

$docker = Join-Path $Root 'Docker\resources\bin\docker.exe'
if (-not (Test-Path -LiteralPath $docker)) {
    $cmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($cmd) { $docker = $cmd.Source } else { Write-Host "[!] Docker not found"; exit 1 }
}
$running = & $docker ps --format '{{.Names}}' 2>$null
if ($LASTEXITCODE -ne 0 -or -not ($running -contains 'open-webui')) { Write-Host "[!] Open WebUI container is not running"; exit 1 }

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
& $docker exec open-webui sh -c "cp /app/backend/data/webui.db /app/backend/data/webui.db.bak-soundpad-$stamp" 2>$null | Out-Null

& $docker cp $reg 'open-webui:/tmp/register_soundpad_tool.py' 2>$null | Out-Null
$out = & $docker exec open-webui python /tmp/register_soundpad_tool.py 2>&1
$result = ("$out").Trim()
Write-Host "Voice bot tool registration: $result"
$changed = ($result -eq 'inserted')

$pipe = Join-Path $dir 'soundpad_openwebui_pipe.py'
$pipeReg = Join-Path $dir 'register_soundpad_pipe.py'
if ((Test-Path -LiteralPath $pipe) -and (Test-Path -LiteralPath $pipeReg)) {
    & $docker cp $pipe 'open-webui:/tmp/soundpad_openwebui_pipe.py' 2>$null | Out-Null
    & $docker cp $pipeReg 'open-webui:/tmp/register_soundpad_pipe.py' 2>$null | Out-Null
    $out = & $docker exec open-webui python /tmp/register_soundpad_pipe.py /tmp/soundpad_openwebui_pipe.py 2>&1
    $pipeResult = ("$out").Trim()
    Write-Host "Voice bot pipe registration: $pipeResult"
    if ($pipeResult -eq 'inserted' -or $pipeResult -eq 'updated') { $changed = $true }
}

if ($changed -and $RestartOpenWebUI) {
    & $docker restart open-webui | Out-Null
    Write-Host "Open WebUI restarted."
}
exit 0
