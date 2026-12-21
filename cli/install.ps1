# Compila engram-cli y lo instala como comando (por defecto en ~\bin, que ya está en el PATH).
param([string]$Destino = (Join-Path $HOME 'bin'))
$ErrorActionPreference = 'Stop'
& "$PSScriptRoot\build.ps1" | Out-Null
New-Item -ItemType Directory -Force $Destino | Out-Null
try { Copy-Item "$PSScriptRoot\dist\engram-cli.exe" $Destino -Force }
catch { throw "No se pudo copiar a $Destino (¿hay un engram-cli en uso? ciérralo): $($_.Exception.Message)" }
Write-Host "Instalado: $(Join-Path $Destino 'engram-cli.exe')"
$enPath = ([Environment]::GetEnvironmentVariable('Path', 'User') -split ';') | Where-Object { $_.TrimEnd('\') -ieq $Destino.TrimEnd('\') }
if (-not $enPath) { Write-Warning "$Destino no está en el PATH de usuario: añádela para usar `engram-cli` desde cualquier carpeta." }
