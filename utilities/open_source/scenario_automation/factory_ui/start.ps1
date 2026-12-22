param(
    [string]$PythonExe = "",
    [int]$Port = 0,
    [string]$DataDir = "",
    [switch]$Demo,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..\..")).Path
$server = Join-Path $PSScriptRoot "server.py"
if (-not $PythonExe) {
    $embedded = Join-Path $repo "downloads\python_embed\python.exe"
    if (Test-Path -LiteralPath $embedded -PathType Leaf) {
        $PythonExe = $embedded
    } elseif (Get-Command pyenv -ErrorAction SilentlyContinue) {
        $resolved = pyenv which python 2>$null
        if ($resolved) { $PythonExe = ($resolved | Select-Object -Last 1).Trim() }
    }
}
if (-not $PythonExe -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw " ERROR - Python was not found. Supply -PythonExe with the real python.exe path."
}
if (-not (Test-Path -LiteralPath $server -PathType Leaf)) {
    throw " ERROR - Factory server not found at $server"
}
Write-Host "Python: $PythonExe"
Write-Host "Repository: $repo"
$serverArgs = @($server, "--repo", $repo, "--port", "$Port")
if ($DataDir) { $serverArgs += @("--data-dir", $DataDir) }
if ($Demo) { $serverArgs += "--demo" }
if ($NoBrowser) { $serverArgs += "--no-browser" }
Push-Location $repo
try {
    & $PythonExe @serverArgs
    if ($LASTEXITCODE -ne 0) { throw " ERROR - Factory host exited with code $LASTEXITCODE." }
} finally {
    Pop-Location
}
