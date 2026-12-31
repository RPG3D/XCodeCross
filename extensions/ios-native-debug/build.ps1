# Build from a checkout without copying the upstream bridge into the VSIX.
[CmdletBinding()]
param(
    [string]$Vsce = 'vsce',
    [switch]$Install
)
$ErrorActionPreference = 'Stop'
$root = (Get-Item -LiteralPath $PSScriptRoot).Parent.Parent.FullName
$out = Join-Path $root 'out/vscode'
$manifest = Get-Content -Raw -LiteralPath "$PSScriptRoot/package.json" | ConvertFrom-Json
$vsix = Join-Path $out "$($manifest.name)-$($manifest.version).vsix"
if ($Vsce -eq 'vsce' -and (Test-Path "$PSScriptRoot/node_modules/.bin/vsce.cmd")) {
    $Vsce = "$PSScriptRoot/node_modules/.bin/vsce.cmd"
}
$cli = (Get-Command $Vsce -ErrorAction Stop).Source
Push-Location -LiteralPath $PSScriptRoot
try {
    & npm.cmd test
    if ($LASTEXITCODE) { throw 'Extension tests failed' }
    [void][IO.Directory]::CreateDirectory($out)
    & $cli package --no-dependencies --allow-missing-repository -o $vsix
    if ($LASTEXITCODE -or !(Test-Path -LiteralPath $vsix)) { throw 'Packaging failed' }
    Get-FileHash -LiteralPath $vsix -Algorithm SHA256
    if ($Install) {
        & code.cmd --install-extension $vsix
        if ($LASTEXITCODE) { throw 'VS Code installation failed' }
        Write-Host "For this checkout set iosNative.xcrossRoot to $root"
    }
} finally {
    Pop-Location
}
