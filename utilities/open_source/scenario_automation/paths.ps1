function Get-HoblAutomationRepositoryRoot {
    $directory = $PSScriptRoot
    while ($directory) {
        if ((Test-Path -LiteralPath (Join-Path $directory 'hobl.cmd') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $directory 'core\hobl.py') -PathType Leaf)) {
            return $directory
        }
        $directory = Split-Path -Parent $directory
    }
    throw " ERROR - Cannot locate the HOBL repository from $PSScriptRoot."
}

function Get-HoblAutomationDefaultConfig {
    param(
        [ValidateSet('automation_v2', 'automation_v3')][string]$Version,
        [string]$FileName
    )
    $canonical = Join-Path (Join-Path $PSScriptRoot $Version) $FileName
    if (Test-Path -LiteralPath $canonical -PathType Leaf) { return $canonical }
    throw " ERROR - Configuration not found at $canonical. Supply an explicit config path."
}
