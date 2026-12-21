# Instala engram-cli como comando (por defecto en ~\bin). Con Go lo compila; sin Go, o con -Descargar, baja el
# binario del último release de GitHub y verifica su checksum.
param([string]$Destino = (Join-Path $HOME 'bin'), [switch]$Descargar, [string]$Version = '',
      [string]$Repo = 'bleonbiserbox/engram-grupal', [string]$Base = '')
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force $Destino | Out-Null
if ($Descargar -or -not (Get-Command go -ErrorAction SilentlyContinue)) {
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'amd64' }
    $nombre = "engram-cli_windows_$arch.exe"
    if (-not $Base) { $Base = if ($Version) { "https://github.com/$Repo/releases/download/$Version" } else { "https://github.com/$Repo/releases/latest/download" } }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid())
    New-Item -ItemType Directory $tmp | Out-Null
    try {
        Invoke-WebRequest "$Base/$nombre" -OutFile (Join-Path $tmp $nombre) -UseBasicParsing
        Invoke-WebRequest "$Base/checksums.txt" -OutFile (Join-Path $tmp 'checksums.txt') -UseBasicParsing
        $linea = Get-Content (Join-Path $tmp 'checksums.txt') | Where-Object { $_ -match "[\s*]$([regex]::Escape($nombre))$" } | Select-Object -First 1
        if (-not $linea) { throw "checksums.txt no lista $nombre" }
        $esperado = ($linea -split '\s+')[0]
        $obtenido = (Get-FileHash (Join-Path $tmp $nombre) -Algorithm SHA256).Hash
        if ($obtenido -ne $esperado) { throw 'El checksum no coincide: no se instala.' }
        $origen = Join-Path $tmp $nombre
        try { Copy-Item $origen (Join-Path $Destino 'engram-cli.exe') -Force }
        catch { throw "No se pudo copiar a $Destino (¿hay un engram-cli en uso? ciérralo): $($_.Exception.Message)" }
    } finally { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }
} else {
    & "$PSScriptRoot\build.ps1" | Out-Null
    try { Copy-Item "$PSScriptRoot\dist\engram-cli.exe" $Destino -Force }
    catch { throw "No se pudo copiar a $Destino (¿hay un engram-cli en uso? ciérralo): $($_.Exception.Message)" }
}
Write-Host "Instalado: $(Join-Path $Destino 'engram-cli.exe')"
$enPath = ([Environment]::GetEnvironmentVariable('Path', 'User') -split ';') | Where-Object { $_.TrimEnd('\') -ieq $Destino.TrimEnd('\') }
if (-not $enPath) { Write-Warning "$Destino no está en el PATH de usuario: añádela para usar `engram-cli` desde cualquier carpeta." }
