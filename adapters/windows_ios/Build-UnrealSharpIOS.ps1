# Optional wrapper for the UnrealSharp Mono runtime layout. Regular C++ games use ue59.py.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Engine,
    [Parameter(Mandatory)][string]$Project,
    [string]$Target,
    [ValidateSet('Development','Shipping')][string]$Configuration = 'Development',
    [string]$MonoIOS,
    [string]$Profile,
    [switch]$RebuildTool
)
$ErrorActionPreference = 'Stop'
$projectFile = (Resolve-Path -LiteralPath $Project).Path
$dir = Split-Path $projectFile -Parent
$slot = Join-Path $dir 'Plugins/UnrealSharp/Source/ThirdParty/DotNetRuntimeSDK/Mono/IOS'
$glue = Join-Path $dir 'Intermediate/UnrealSharp/UHT/Game'
$marker = Join-Path $glue 'LastBuildTarget.txt'
$module = [IO.Path]::GetFileNameWithoutExtension($projectFile)
$binding = Join-Path $glue "$module/$module.csproj"
$key = "IOS-arm64-$Configuration"
$params = @('-B', "$PSScriptRoot/ue59.py", '--engine', $Engine, '--project', $projectFile, '--configuration', $Configuration, '--verify-mono')
if ($Target) { $params += @('--target', $Target) }
if ($Profile) { $params += @('--profile', $Profile) }
if ($RebuildTool) { $params += '--rebuild-tool' }
if (!(Test-Path -LiteralPath $binding) -or !(Test-Path -LiteralPath $marker) -or
    (Get-Content -LiteralPath $marker -First 1) -ne $key) {
    $params += '--force-headers'
}

# Never replace an existing SDK or copy mobile libraries into tracked source.
$temporary = $null
try {
    if (!(Test-Path -LiteralPath $slot)) {
        if (!$MonoIOS) { throw 'Missing Mono/IOS. Pass -MonoIOS pointing to the directory containing arm64.' }
        $cache = (Resolve-Path -LiteralPath $MonoIOS).Path
        foreach ($lib in 'System.Private.CoreLib.dll.a','libmonosgen-2.0.a','Mono.embeddedframework.zip') {
            if (!(Test-Path -LiteralPath "$cache/arm64/lib/$lib" -PathType Leaf)) { throw "Missing $lib" }
        }
        $temporary = New-Item -ItemType Junction -Path $slot -Target $cache
    }
    & python @params
    if ($LASTEXITCODE) { throw "UnrealSharp iOS native build failed ($LASTEXITCODE)" }
    if (!(Test-Path -LiteralPath $binding)) { throw "Missing generated bindings: $binding" }
    if ($params -contains '--force-headers') {
        Set-Content -LiteralPath $marker -Value $key -Encoding ascii
    }
} finally {
    if ($temporary) {
        $current = Get-Item -LiteralPath $slot -Force
        if ($current.LinkType -ne 'Junction' -or $current.Target -ne $cache -or
            $current.FullName -ne $temporary.FullName) {
            throw "Unexpected SDK mapping, left unchanged: $slot"
        }
        [IO.Directory]::Delete($current.FullName, $false)
    }
}
