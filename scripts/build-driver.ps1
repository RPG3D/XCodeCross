# Build the multi-call driver for Windows without installing it globally.
[CmdletBinding()]
param(
    [string]$BinDir = (Join-Path $PSScriptRoot '..\bin')
)

$ErrorActionPreference = 'Stop'
$driver = Join-Path $PSScriptRoot '..\tools\xcross-driver'
$manifest = Join-Path $driver 'Cargo.toml'
$targetDir = Join-Path $driver 'target'
cargo build --release --locked --manifest-path $manifest --target-dir $targetDir
if ($LASTEXITCODE -ne 0) {
    throw "Cargo failed with exit code $LASTEXITCODE"
}
$exe = Join-Path $targetDir 'release\xcross-driver.exe'
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
    throw "Missing $exe"
}
$destination = [System.IO.Directory]::CreateDirectory($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($BinDir))
$names = 'driver', 'cc', 'cxx', 'ld', 'libtool', 'ar', 'nm', 'strip', 'objdump', 'readobj', 'lipo'
foreach ($name in $names) {
    Copy-Item -LiteralPath $exe -Destination (Join-Path $destination.FullName "xcross-$name.exe") -Force
}
Write-Output "Built $($names.Count) driver entry points in $($destination.FullName)"
