#!/usr/bin/env pwsh
# install.ps1 — PowerShell wrapper that delegates to install.js (Node).
# Uses a sibling install.js when running from a checkout or installed package;
# otherwise acquires the published package explicitly through npx. Piped-to-iex
# runs have no script path, so they take the npx route.

$ErrorActionPreference = "Stop"

# Find Node — try PATH, then standard install paths, then common aliases
$Node = $null
if (Get-Command node -ErrorAction SilentlyContinue) { $Node = "node" }
elseif (Get-Command node18 -ErrorAction SilentlyContinue) { $Node = "node18" }
elseif (Get-Command nodejs -ErrorAction SilentlyContinue) { $Node = "nodejs" }
elseif (Test-Path "/c/Program Files/nodejs/node.exe") { $Node = "/c/Program Files/nodejs/node.exe" }
elseif (Test-Path "/usr/local/bin/node") { $Node = "/usr/local/bin/node" }

if (-not $Node) {
    Write-Host "Node.js 22.14+ is required. Install from https://nodejs.org/" -ForegroundColor Red
    exit 1
}

& $Node -e 'const [a, b] = process.versions.node.split(''.'').map(Number); process.exit(a > 22 || (a === 22 && b >= 14) ? 0 : 1)'
if ($LASTEXITCODE -ne 0) {
    Write-Host "Node.js 22.14+ is required. Install from https://nodejs.org/" -ForegroundColor Red
    exit 1
}

$ScriptDir = $PSScriptRoot
if (-not $ScriptDir) {
    $Definition = $MyInvocation.MyCommand.Definition
    if ($Definition -and (Test-Path $Definition)) { $ScriptDir = Split-Path -Parent $Definition }
}
$InstallJs = if ($ScriptDir) { Join-Path $ScriptDir "install.js" } else { $null }

if ($InstallJs -and (Test-Path $InstallJs)) {
    & $Node $InstallJs @args
    exit $LASTEXITCODE
}

if (-not (Get-Command npx -ErrorAction SilentlyContinue)) {
    Write-Host "npx not found. Install Node.js 22.14+ (includes npm and npx) from https://nodejs.org/" -ForegroundColor Red
    exit 1
}
& npx --yes --package @youcisla/agent-foundry agent-foundry-install @args
exit $LASTEXITCODE
