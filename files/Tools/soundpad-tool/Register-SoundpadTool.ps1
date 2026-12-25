# Registers the Soundpad tool server (http://host.docker.internal:8089, Bearer local) in Open WebUI.
# Does nothing if Docker or the open-webui container is not running.
# Open WebUI reads tool server connections at startup, so restart the container after "inserted".
param(
    [string]$Root = 'C:\AI',
    [switch]$RestartOpenWebUI
)

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$Root = $Root.TrimEnd('\')
$reg = Join-Path $Root 'Tools\soundpad-tool\register_soundpad_tool.py'
if (-not (Test-Path -LiteralPath $reg)) { Write-Host "[!] register_soundpad_tool.py not found in $Root\Tools\soundpad-tool"; exit 1 }

$docker = Join-Path $Root 'Docker\resources\bin\docker.exe'
if (-not (Test-Path -LiteralPath $docker)) {
    $cmd = Get-Command docker -ErrorAction SilentlyContinue
    if ($cmd) { $docker = $cmd.Source } else { Write-Host "[!] Docker not found"; exit 1 }
}
$running = & $docker ps --format '{{.Names}}' 2>$null
if ($LASTEXITCODE -ne 0 -or -not ($running -contains 'open-webui')) { Write-Host "[!] Open WebUI container is not running"; exit 1 }

& $docker cp $reg 'open-webui:/tmp/register_soundpad_tool.py' 2>$null | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
& $docker exec open-webui sh -c "cp /app/backend/data/webui.db /app/backend/data/webui.db.bak-soundpad-$stamp" 2>$null | Out-Null
$out = & $docker exec open-webui python /tmp/register_soundpad_tool.py 2>&1
$result = ("$out").Trim()
Write-Host "Soundpad registration: $result"
if ($result -eq 'inserted' -and $RestartOpenWebUI) {
    & $docker restart open-webui | Out-Null
    Write-Host "Open WebUI restarted."
}
exit 0
