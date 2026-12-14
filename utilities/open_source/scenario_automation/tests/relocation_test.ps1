# No task registration, HOBLweb requests, or DUT actions.
$ErrorActionPreference = 'Stop'
$automationRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $automationRoot 'paths.ps1')
$repoRoot = Get-HoblAutomationRepositoryRoot

function Assert-Relocation {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw " ERROR - $Message" }
}

$temporary = Join-Path ([System.IO.Path]::GetTempPath()) ('hobl-relocation-test-' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $temporary
try {
    foreach ($version in @('automation_v2', 'automation_v3')) {
        $canonicalRoot = Join-Path $automationRoot $version
        Assert-Relocation (-not (Test-Path -LiteralPath (Join-Path $repoRoot $version))) "Old folder still exists: $version"
        foreach ($script in @(Get-ChildItem -LiteralPath $canonicalRoot -Recurse -File -Filter '*.ps1')) {
            $tokens = $null
            $errors = $null
            [void][System.Management.Automation.Language.Parser]::ParseFile($script.FullName, [ref]$tokens, [ref]$errors)
            Assert-Relocation ($errors.Count -eq 0) "Invalid canonical script: $($script.FullName)"
        }
    }

    . (Join-Path $automationRoot 'automation_v3\lib\common.ps1')
    $config = Join-Path $temporary 'nested.config.json'
    [IO.File]::WriteAllText($config, '{"runtimeRoot":"relative-state","jobs":[]}')
    $context = Get-HoblV3Config -ConfigPath $config
    Assert-Relocation ($context.RepoRoot -eq $repoRoot) 'Nested V3 config changed the repository root.'
    Assert-Relocation ($context.RuntimeRoot -eq (Join-Path $temporary 'relative-state')) 'Relative V3 runtime is not config-relative.'
    Assert-Relocation ((Get-HoblV3Config).ConfigPath -eq (Join-Path $automationRoot 'automation_v3\automation.config.json')) 'Default V3 config was not migrated.'
    Assert-Relocation ((Get-HoblAutomationDefaultConfig -Version automation_v2 -FileName schedule.config.json) -eq (Join-Path $automationRoot 'automation_v2\schedule.config.json')) 'Default V2 config was not migrated.'
    . (Join-Path $automationRoot 'automation_v2\lib\testplan.ps1')
    $jobConfigs = @()
    $jobsRoot = Join-Path $automationRoot 'automation_v2\jobs'
    if (Test-Path -LiteralPath $jobsRoot -PathType Container) {
        $jobConfigs = @(Get-ChildItem -LiteralPath $jobsRoot -Recurse -File -Filter 'schedule.config.json')
    }
    foreach ($configFile in $jobConfigs) {
        $jobConfig = Get-Content -LiteralPath $configFile.FullName -Raw | ConvertFrom-Json
        Assert-Relocation (Test-Path -LiteralPath $jobConfig.report.dir -PathType Container) "Migrated report directory is missing: $($configFile.FullName)"
        Assert-Relocation ([IO.Path]::GetFullPath($jobConfig.report.dir).StartsWith($automationRoot + '\', [StringComparison]::OrdinalIgnoreCase)) 'Report config still depends on an old folder.'
        foreach ($job in @($jobConfig.jobs)) {
            $jobPlan = Join-Path $repoRoot $job.testplan
            Assert-Relocation (Test-Path -LiteralPath $jobPlan -PathType Leaf) 'Migrated job testplan is missing.'
            $parsed = ConvertFrom-HoblTestplan -Path $jobPlan
            Assert-Relocation (@($parsed.Rows).Count -gt 0) 'Migrated job testplan is empty.'
        }
    }

    $profiles = Join-Path $temporary 'profiles'
    $null = New-Item -ItemType Directory -Path $profiles
    Set-Content -LiteralPath (Join-Path $profiles 'relocation-dut.ini') -Value '[global]'
    $plan = Join-Path $temporary 'relocation.ps1'
    Set-Content -LiteralPath $plan -Value '.\hobl.cmd -p $ARGS[0] -s timer global:iterations=1 global:run_type=Perf'
    $v2Config = Join-Path $temporary 'schedule.config.json'
    $initial = '{"jobs":[]}'
    [IO.File]::WriteAllText($v2Config, $initial)
    $register = Join-Path $automationRoot 'automation_v2\register_schedule.ps1'
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $register `
        -NonInteractive -ConfigPath $v2Config -ProfilesDir $profiles `
        -Profile relocation-dut -Testplan $plan -Frequency Weekly -DayOfWeek Friday -Time '23:10' -WhatIf
    Assert-Relocation ($LASTEXITCODE -eq 0) 'Canonical registration validation failed.'
    Assert-Relocation ([IO.File]::ReadAllText($v2Config) -ceq $initial) 'Canonical WhatIf wrote configuration.'

    $previousPreference = $ErrorActionPreference
    try {
        # Windows PowerShell wraps expected child stderr in NativeCommandError.
        $ErrorActionPreference = 'Continue'
        & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $register `
            -NonInteractive -ConfigPath $v2Config -ProfilesDir $profiles `
            -Profile relocation-dut -Testplan $plan -Frequency Daily -Time '25:00' -WhatIf 2>&1 | Out-Null
        $failedExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    Assert-Relocation ($failedExitCode -ne 0) 'Canonical entry lost validation failure exit code.'
    Assert-Relocation ([IO.File]::ReadAllText($v2Config) -ceq $initial) 'Rejected request wrote configuration.'
    Write-Host 'Automation relocation tests passed.'
} finally {
    Remove-Item -LiteralPath $temporary -Recurse -Force -ErrorAction Stop
}
