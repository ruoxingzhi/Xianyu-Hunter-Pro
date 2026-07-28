param(
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $Root

if (-not $Version) {
    $Version = (Get-Content -Raw -Encoding UTF8 (Join-Path $Root "VERSION")).Trim()
}

python .\build_release.py --version $Version
