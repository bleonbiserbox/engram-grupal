# Compila engram-cli para Windows y Linux (amd64) en cli\dist.
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    New-Item -ItemType Directory -Force dist | Out-Null
    foreach ($t in @(@('windows', 'engram-cli.exe'), @('linux', 'engram-cli-linux-amd64'))) {
        $env:GOOS = $t[0]; $env:GOARCH = 'amd64'; $env:CGO_ENABLED = '0'
        go build -trimpath -ldflags '-s -w' -o "dist\$($t[1])" .
        if ($LASTEXITCODE) { throw "falló la compilación para $($t[0])" }
    }
    Get-ChildItem dist | Select-Object Name, @{n = 'MB'; e = { [math]::Round($_.Length / 1MB, 1) } }
}
finally {
    Remove-Item Env:GOOS, Env:GOARCH, Env:CGO_ENABLED -ErrorAction SilentlyContinue
    Pop-Location
}
