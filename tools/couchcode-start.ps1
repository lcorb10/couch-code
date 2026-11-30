# Enciende el hub de Couch Code en segundo plano, oculto e independiente de cualquier terminal.
# Uso: powershell -NoProfile -ExecutionPolicy Bypass -File tools\couchcode-start.ps1
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$hub  = Join-Path $repo 'hub'
$pyw  = Join-Path $hub '.venv\Scripts\pythonw.exe'
$data = Join-Path $env:APPDATA 'CouchCode'
$pidFile = Join-Path $data 'hub.pid'
$log  = Join-Path $data 'logs\hub-stdout.log'
$err  = Join-Path $data 'logs\hub-stderr.log'

$listening = Get-NetTCPConnection -State Listen -LocalPort 8765 -LocalAddress 127.0.0.1 -ErrorAction SilentlyContinue | Select-Object -First 1
if ($listening) {
    Write-Output "Couch Code ya estaba encendido (PID $($listening.OwningProcess))."
    exit 0
}
if (-not (Test-Path $pyw)) { Write-Error "No existe $pyw. Crea el entorno del hub primero (ver README)."; exit 1 }
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null

$p = Start-Process -FilePath $pyw -ArgumentList '-m', 'couchcode_hub', 'serve' -WorkingDirectory $hub `
        -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError $err -PassThru
# Espera a que escuche (hasta 15 s). El pythonw del venv es un lanzador: el que escucha es su hijo.
$ok = $false; $owner = $null
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 500
    $c = Get-NetTCPConnection -State Listen -LocalPort 8765 -LocalAddress 127.0.0.1 -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) { $owner = $c.OwningProcess; $ok = $true; break }
    if ($p.HasExited) { break }
}
# Se guardan el lanzador y el proceso que escucha
Set-Content -Path $pidFile -Value (@($p.Id, $owner) | Where-Object { $_ } | Select-Object -Unique)
if ($ok) { Write-Output "Couch Code encendido (PID $owner)." }
else { Write-Output "Couch Code NO arranco. Revisa $err"; exit 1 }
