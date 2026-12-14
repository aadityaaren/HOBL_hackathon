# Unattended registration helpers. Preparing a configuration has no side effects.
function New-HoblScheduleConfiguration {
    param(
        [string]$ConfigPath,
        [string]$RepoRoot,
        [string]$ProfilesDir,
        [string[]]$Profile = @(),
        [string]$Testplan,
        [int]$RunsPerDay = 1,
        [string]$Frequency,
        [string]$Time,
        [string]$DayOfWeek,
        [int]$DayOfMonth,
        [switch]$UpdateExistingJob,
        [switch]$AllowScheduleChange
    )

    if ($Frequency -notin @('Daily', 'Weekly', 'Monthly')) {
        throw " ERROR - Supply -Frequency Daily, Weekly or Monthly."
    }
    if ($Time -notmatch '^([01]\d|2[0-3]):[0-5]\d$') {
        throw " ERROR - Supply -Time in HH:MM format (00:00 - 23:59)."
    }
    $weekdays = @('Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday')
    if ($Frequency -eq 'Weekly' -and $DayOfWeek -notin $weekdays) {
        throw " ERROR - Weekly schedules require a valid -DayOfWeek."
    }
    if ($Frequency -eq 'Monthly' -and ($DayOfMonth -lt 1 -or $DayOfMonth -gt 28)) {
        throw " ERROR - Monthly schedules require -DayOfMonth between 1 and 28."
    }
    if (($Frequency -ne 'Weekly' -and $DayOfWeek) -or ($Frequency -ne 'Monthly' -and $DayOfMonth)) {
        throw " ERROR - DayOfWeek is only for Weekly; DayOfMonth is only for Monthly."
    }
    if ($RunsPerDay -lt 1) { throw " ERROR - RunsPerDay must be a positive integer." }
    if (($Profile.Count -gt 0) -ne (-not [string]::IsNullOrWhiteSpace($Testplan))) {
        throw " ERROR - Supply both -Profile and -Testplan to add jobs, or neither to retain jobs."
    }
    if ($Profile.Count -eq 0 -and ($UpdateExistingJob -or $RunsPerDay -ne 1)) {
        throw " ERROR - Job updates require -Profile and -Testplan."
    }
    if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
        throw " ERROR - Configuration not found: $ConfigPath"
    }
    $original = [System.IO.File]::ReadAllText($ConfigPath)
    try {
        $config = $original | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw " ERROR - Invalid JSON configuration at ${ConfigPath}: $($_.Exception.Message)"
    }
    if ($null -eq $config -or $config -is [array] -or $config -isnot [pscustomobject] -or
        $null -eq $config.jobs -or $config.jobs -isnot [array]) {
        throw " ERROR - Configuration must be a JSON object with a jobs array."
    }

    $jobs = @($config.jobs)
    $pairs = @{}
    $names = @{}
    foreach ($job in $jobs) {
        if ([string]::IsNullOrWhiteSpace($job.name) -or [string]::IsNullOrWhiteSpace($job.profile) -or
            [string]::IsNullOrWhiteSpace($job.testplan) -or $job.enabled -isnot [bool] -or
            "$($job.runsPerDay)" -notmatch '^[1-9]\d*$' -or [double]$job.runsPerDay -gt [int]::MaxValue) {
            throw " ERROR - Existing job is invalid; repair the configuration before registration."
        }
        $path = $job.testplan
        if (-not [System.IO.Path]::IsPathRooted($path)) { $path = Join-Path $RepoRoot $path }
        $key = "$($job.profile)|$([System.IO.Path]::GetFullPath($path))"
        if ($pairs.ContainsKey($key) -or $names.ContainsKey([string]$job.name)) {
            throw " ERROR - Duplicate job name or profile/testplan pair: $($job.name)"
        }
        $pairs[$key] = $job
        $names[[string]$job.name] = $true
    }

    $schedule = [pscustomobject]@{
        frequency = $Frequency
        time = $Time
        dayOfWeek = $(if ($Frequency -eq 'Weekly') { $DayOfWeek } else { 'Monday' })
        dayOfMonth = $(if ($Frequency -eq 'Monthly') { $DayOfMonth } else { 1 })
    }
    $old = $config.schedule
    $changed = -not $old -or $old.frequency -ne $Frequency -or $old.time -ne $Time -or
        ($Frequency -eq 'Weekly' -and $old.dayOfWeek -ne $DayOfWeek) -or
        ($Frequency -eq 'Monthly' -and $old.dayOfMonth -ne $DayOfMonth)
    if ($jobs.Count -gt 0 -and $changed -and -not $AllowScheduleChange) {
        throw " ERROR - This changes the shared schedule for existing jobs. Obtain approval and use -AllowScheduleChange, or use a separate config and task."
    }

    if ($Profile.Count -gt 0) {
        if (-not (Test-Path -LiteralPath $ProfilesDir -PathType Container)) {
            throw " ERROR - Profiles directory not found: $ProfilesDir"
        }
        $planPath = $Testplan
        if ($Testplan -notmatch '[\\/]' -and $Testplan -notlike '*.ps1') {
            $planPath = Join-Path $RepoRoot "testplans\$Testplan.ps1"
        } elseif (-not [System.IO.Path]::IsPathRooted($planPath)) {
            $planPath = Join-Path $RepoRoot $planPath
        }
        if (-not (Test-Path -LiteralPath $planPath -PathType Leaf) -or
            [System.IO.Path]::GetExtension($planPath) -ine '.ps1') {
            throw " ERROR - Testplan .ps1 not found: $planPath"
        }
        $planPath = (Resolve-Path -LiteralPath $planPath -ErrorAction Stop).ProviderPath
        $null = ConvertFrom-HoblTestplan -Path $planPath
        $rootPrefix = $RepoRoot.TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
        $storedPath = $planPath
        if ($planPath.StartsWith($rootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
            $storedPath = $planPath.Substring($rootPrefix.Length)
        }
        $requested = @{}
        foreach ($p in $Profile) {
            if ([string]::IsNullOrWhiteSpace($p) -or $p -ne $p.Trim() -or
                $p.IndexOfAny([System.IO.Path]::GetInvalidFileNameChars()) -ge 0 -or
                $p -in @('.', '..') -or $p.EndsWith('.ini', [StringComparison]::OrdinalIgnoreCase)) {
                throw " ERROR - Supply profile basenames without paths or .ini: '$p'"
            }
            if ($requested.ContainsKey($p)) { throw " ERROR - Duplicate requested profile: $p" }
            $requested[$p] = $true
            $profilePath = Join-Path $ProfilesDir "$p.ini"
            if (-not (Test-Path -LiteralPath $profilePath -PathType Leaf)) {
                throw " ERROR - Profile not found: $profilePath"
            }
            $key = "$p|$([System.IO.Path]::GetFullPath($planPath))"
            if ($pairs.ContainsKey($key)) {
                $job = $pairs[$key]
                if (-not $job.enabled -or $job.runsPerDay -ne $RunsPerDay) {
                    if (-not $UpdateExistingJob) {
                        throw " ERROR - Job '$($job.name)' exists with different settings. Obtain approval and use -UpdateExistingJob."
                    }
                    $job.enabled = $true
                    $job.runsPerDay = $RunsPerDay
                }
            } else {
                $name = "${p}_$([System.IO.Path]::GetFileNameWithoutExtension($planPath))"
                if ($names.ContainsKey($name)) { throw " ERROR - Job name collision: $name" }
                $job = [pscustomobject]@{
                    name = $name
                    enabled = $true
                    profile = $p
                    testplan = $storedPath
                    runsPerDay = $RunsPerDay
                }
                $jobs += $job
                $pairs[$key] = $job
                $names[$name] = $true
            }
        }
    }
    if (@($jobs | Where-Object { $_.enabled }).Count -eq 0) {
        throw " ERROR - Configuration has no enabled jobs."
    }
    $config.jobs = @($jobs)
    $config | Add-Member -NotePropertyName schedule -NotePropertyValue $schedule -Force
    return [pscustomobject]@{ Config = $config; Original = $original }
}

function Save-HoblScheduleConfiguration {
    param([string]$Path, [object]$Prepared)
    if ([System.IO.File]::ReadAllText($Path) -cne $Prepared.Original) {
        throw " ERROR - Configuration changed during registration. No config was overwritten; inspect the task and retry."
    }
    $temporary = "$Path.$([guid]::NewGuid().ToString('N')).tmp"
    $backup = "$Path.$([guid]::NewGuid().ToString('N')).bak"
    try {
        $json = $Prepared.Config | ConvertTo-Json -Depth 100
        [System.IO.File]::WriteAllText($temporary, $json, (New-Object System.Text.UTF8Encoding($false)))
        [System.IO.File]::Replace($temporary, $Path, $backup)
        Write-Host "Saved configuration: $Path"
        Write-Host "Previous configuration backup: $backup"
    } finally {
        if (Test-Path -LiteralPath $temporary -PathType Leaf) {
            Remove-Item -LiteralPath $temporary -ErrorAction Stop
        }
    }

}

function Assert-HoblScheduleTaskOwnership {
    param(
        [object[]]$Tasks,
        [string]$TaskName,
        [string]$TaskArguments,
        [string]$DailyRunPath,
        [bool]$IsDefaultConfig
    )
    $acceptedArguments = @($TaskArguments)
    if ($IsDefaultConfig) {
        $acceptedArguments += "-ExecutionPolicy Bypass -NoProfile -File `"$DailyRunPath`""
    }
    foreach ($task in $Tasks) {
        $actions = @($task.Actions)
        if ($task.TaskName -ne $TaskName) {
            foreach ($action in $actions) {
                if ($action.Arguments -cin $acceptedArguments) {
                    throw " ERROR - Configuration already belongs to task '$($task.TaskName)'. Reuse that task to avoid duplicate submissions."
                }
            }
            continue
        }
        if ($task.State -eq 'Disabled') {
            throw " ERROR - Task '$TaskName' is disabled. Obtain approval and enable it explicitly before re-registering."
        }
        if ($actions.Count -ne 1 -or
            [System.IO.Path]::GetFileName($actions[0].Execute) -ine 'powershell.exe' -or
            $actions[0].Arguments -cnotin $acceptedArguments) {
            throw " ERROR - Task '$TaskName' belongs to another action/configuration. Choose a different task name."
        }
    }
}
