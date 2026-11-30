# Apaga el hub de Couch Code encendido con couchcode-start.ps1.
$ErrorActionPreference = 'Stop'
$pidFile = Join-Path (Join-Path $env:APPDATA 'CouchCode') 'hub.pid'
$ids = @()
if (Test-Path $pidFile) { $ids += Get-Content $pidFile }
# Tambien el proceso que escucha en el puerto del hub (por si se encendio de otra forma)
$l = Get-NetTCPConnection -State Listen -LocalPort 8765 -LocalAddress 127.0.0.1 -ErrorAction SilentlyContinue | Select-Object -First 1
if ($l) { $ids += $l.OwningProcess }
$stopped = @()
foreach ($id in ($ids | Select-Object -Unique)) {
    $proc = Get-Process -Id $id -ErrorAction SilentlyContinue
    # Solo procesos python (evita matar un PID reciclado por otra app)
    if ($proc -and $proc.ProcessName -like 'python*') { Stop-Process -Id $id -Force; $stopped += $id }
}
Remove-Item $pidFile -ErrorAction SilentlyContinue
if ($stopped) { Write-Output "Couch Code apagado (PID $($stopped -join ', '))." } else { Write-Output "Couch Code no estaba encendido." }
