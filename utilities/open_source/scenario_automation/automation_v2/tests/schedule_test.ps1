# Isolated tests: no real tasks, network calls, profiles, or DUTs are changed.
$ErrorActionPreference = 'Stop'
$automation = Split-Path -Parent $PSScriptRoot
. (Join-Path $automation 'lib\testplan.ps1')
. (Join-Path $automation 'lib\schedule.ps1')
. (Join-Path $automation 'lib\submit.ps1')

function Assert-True {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw " ERROR - $Message" }
}
function Assert-Rejected {
    param([scriptblock]$Action, [string]$Pattern)
    try { & $Action } catch {
        if ($_.Exception.Message -like $Pattern) { return }
        throw
    }
    throw " ERROR - Expected rejection matching '$Pattern'."
}

$temporary = Join-Path ([System.IO.Path]::GetTempPath()) ("hobl-schedule-test-" + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $temporary
try {
    $profiles = Join-Path $temporary 'profiles'
    $plans = Join-Path $temporary 'testplans'
    $null = New-Item -ItemType Directory -Path $profiles, $plans
    Set-Content -LiteralPath (Join-Path $profiles 'DUT One.ini') -Value '[global]'
    Set-Content -LiteralPath (Join-Path $profiles 'DUT Two.ini') -Value '[global]'
    $plan = Join-Path $plans 'new_workload.ps1'
    Set-Content -LiteralPath $plan -Value '.\hobl.cmd -p $ARGS[0] -s new_workload global:iterations=2 global:run_type=Perf global:tools="display perf_utc"'
    $config = Join-Path $temporary 'schedule.config.json'
    $initial = @'
{
  "hoblwebBaseUrl": "http://localhost",
  "extension": {"retain": ["first", {"nested": true}]},
  "email": {"enabled": false},
  "jobs": [
    {"name": "unrelated", "enabled": false, "profile": "other", "testplan": "testplans\\old.ps1", "runsPerDay": 3, "custom": "keep", "analysis": {"enabled": true, "deviceName": "Heracles"}}
  ],
  "schedule": {"frequency": "Daily", "time": "22:00", "dayOfWeek": "Monday", "dayOfMonth": 1}
}
'@
    [System.IO.File]::WriteAllText($config, $initial)
    $options = @{
        ConfigPath = $config
        RepoRoot = $temporary
        ProfilesDir = $profiles
        Profile = @('DUT One')
        Testplan = 'new_workload'
        RunsPerDay = 2
        Frequency = 'Daily'
        Time = '22:00'
    }
    $prepared = New-HoblScheduleConfiguration @options
    Assert-True ($prepared.Config.jobs.Count -eq 2) 'Append should preserve unrelated jobs.'
    Assert-True ($prepared.Config.jobs[0].custom -eq 'keep' -and -not $prepared.Config.jobs[0].enabled) 'Existing metadata and disabled status changed.'
    Assert-True ($prepared.Config.jobs[1].profile -eq 'DUT One' -and $prepared.Config.jobs[1].runsPerDay -eq 2) 'New job settings are incorrect.'
    Assert-True ($prepared.Config.jobs[1].testplan -eq 'testplans\new_workload.ps1') 'Plan path must be portable and relative.'
    Assert-True ([System.IO.File]::ReadAllText($config) -ceq $initial) 'Preparation wrote configuration.'

    $parsed = ConvertFrom-HoblTestplan -Path $plan
    Assert-True ($parsed.Rows[0].Iterations -ceq '1' -and $parsed.StudyType -eq 'Perf') 'The dashboard must invoke each workload row once.'
    Assert-True ((Get-HoblWorkloadIterations -Parameters $parsed.Rows[0].Parameters) -eq 2) 'Core iteration parameters did not round-trip.'
    Assert-True ($parsed.Rows[0].Parameters -like '*global:tools="display perf_utc"*') 'Quoted tools did not round-trip.'

    $iterationPlan = Join-Path $plans 'ten_iterations.ps1'
    Set-Content -LiteralPath $iterationPlan -Value '.\hobl.cmd -p $ARGS[0] -s sample global:iterations=10 global:run_type=Perf global:tools="+perf_utc run_report power_light"'
    $ten = ConvertFrom-HoblTestplan -Path $iterationPlan
    function Invoke-WebRequest {
        param($Uri, $Method, [switch]$UseBasicParsing, $TimeoutSec, $ContentType, $Body)
        $script:submittedBody = $Body | ConvertFrom-Json
        return [pscustomobject]@{ Content = '{"redirectToUrl":"/plan/Plans"}' }
    }
    $null = Submit-HoblPlan -BaseUrl 'http://unused' -Profile 'DUT One' -PlanName $ten.PlanName `
        -PlanRows @($ten.Rows) -StudyType $ten.StudyType
    $submittedRows = @($script:submittedBody.planRows)
    Assert-True ($submittedRows.Count -eq 1 -and $submittedRows[0].Iterations -ceq '1') 'Submission must not expand ten core iterations into ten dashboard records.'
    $coreIterations = Get-HoblWorkloadIterations -Parameters $submittedRows[0].Parameters
    Assert-True ($coreIterations -eq 10 -and ([int]$submittedRows[0].Iterations * $coreIterations) -eq 10) 'Submitted dashboard and core counts must produce exactly ten attempts.'
    Set-Content -LiteralPath $iterationPlan -Value '.\hobl.cmd -p $ARGS[0] -s sample global:run_type=Perf'
    $single = ConvertFrom-HoblTestplan -Path $iterationPlan
    Assert-True ($single.Rows[0].Iterations -ceq '1' -and (Get-HoblWorkloadIterations -Parameters $single.Rows[0].Parameters) -eq 1) 'Omitted iteration override must retain one execution.'
    foreach ($invalidCount in @('0', '-1', 'invalid', '2147483648')) {
        Set-Content -LiteralPath $iterationPlan -Value ".\hobl.cmd -p DUT -s sample global:iterations=$invalidCount"
        Assert-Rejected { ConvertFrom-HoblTestplan -Path $iterationPlan } '*global:iterations must be a positive integer*'
    }

    Save-HoblScheduleConfiguration -Path $config -Prepared $prepared
    $saved = Get-Content -LiteralPath $config -Raw | ConvertFrom-Json
    Assert-True ($saved.extension.retain[1].nested -and $saved.email.enabled -eq $false) 'Saving lost unrelated configuration.'
    Assert-True ($saved.jobs[0].analysis.enabled -and $saved.jobs[0].analysis.deviceName -eq 'Heracles') 'Registration lost per-job analysis settings.'
    Assert-True (@(Get-ChildItem -LiteralPath $temporary -Filter '*.bak').Count -eq 1) 'Saving must keep a backup.'
    $again = New-HoblScheduleConfiguration @options
    Assert-True ($again.Config.jobs.Count -eq 2) 'Identical registration duplicated a job.'
    $retain = $options.Clone()
    $retain.Remove('Profile')
    $retain.Remove('Testplan')
    $retain.Remove('RunsPerDay')
    $retained = New-HoblScheduleConfiguration @retain
    Assert-True ($retained.Config.jobs.Count -eq 2) 'Register-only mode lost existing jobs.'
    Assert-Rejected { New-HoblScheduleConfiguration @retain -UpdateExistingJob } '*Job updates require*'
    $options.RunsPerDay = 4
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*-UpdateExistingJob*'
    $updated = New-HoblScheduleConfiguration @options -UpdateExistingJob
    Assert-True ($updated.Config.jobs[1].runsPerDay -eq 4 -and $updated.Config.jobs[0].runsPerDay -eq 3) 'Update affected another job.'
    $options.RunsPerDay = 2

    $options.Time = '23:00'
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*shared schedule*'
    $changed = New-HoblScheduleConfiguration @options -AllowScheduleChange
    Assert-True ($changed.Config.schedule.time -eq '23:00') 'Approved schedule change failed.'
    $options.Time = '24:00'
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*HH:MM*'
    $options.Time = ''
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*HH:MM*'
    $options.Time = '22:00'
    $options.Frequency = 'Weekly'
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*DayOfWeek*'
    $weekly = New-HoblScheduleConfiguration @options -DayOfWeek Friday -AllowScheduleChange
    Assert-True ($weekly.Config.schedule.dayOfWeek -eq 'Friday') 'Weekly schedule is incorrect.'
    $options.Frequency = 'Monthly'
    Assert-Rejected { New-HoblScheduleConfiguration @options -DayOfMonth 29 } '*between 1 and 28*'
    $monthly = New-HoblScheduleConfiguration @options -DayOfMonth 28 -AllowScheduleChange
    Assert-True ($monthly.Config.schedule.dayOfMonth -eq 28) 'Monthly schedule is incorrect.'
    $options.Frequency = 'Daily'
    Assert-Rejected { New-HoblScheduleConfiguration @options -DayOfWeek Monday } '*only for Weekly*'
    $options.RunsPerDay = 0
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*positive integer*'
    $options.RunsPerDay = 2

    $options.Profile = @('missing')
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*Profile not found*'
    $options.Profile = @('..\DUT One')
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*profile basenames*'
    $options.Profile = @('DUT One.ini')
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*profile basenames*'
    $options.Profile = @('DUT One', 'dut one')
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*Duplicate requested profile*'
    $options.Profile = @('DUT One', 'DUT Two')
    $multiple = New-HoblScheduleConfiguration @options
    Assert-True ($multiple.Config.jobs.Count -eq 3) 'Multiple profiles did not share the testplan.'
    $options.Profile = @('DUT One')
    $options.Testplan = 'missing'
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*Testplan .ps1 not found*'
    $options.Testplan = 'new_workload'

    function Read-Host { throw ' ERROR - Unexpected interactive prompt.' }
    function Get-ScheduledTask { throw ' ERROR - WhatIf must not access Task Scheduler.' }
    $before = [System.IO.File]::ReadAllText($config)
    & (Join-Path $automation 'register_schedule.ps1') -NonInteractive -ConfigPath $config `
        -ProfilesDir $profiles -Profile 'DUT Two' -Testplan $plan -RunsPerDay 1 `
        -Frequency Daily -Time '22:00' -WhatIf
    Assert-True ([System.IO.File]::ReadAllText($config) -ceq $before) 'WhatIf changed configuration.'

    $runner = Join-Path $automation 'daily_run.ps1'
    $arguments = "-ExecutionPolicy Bypass -NoProfile -File `"$runner`" -configPath `"$config`""
    $ownership = @{
        TaskName = 'HOBL Workload test'
        TaskArguments = $arguments
        DailyRunPath = $runner
        IsDefaultConfig = $false
    }
    $task = [pscustomobject]@{
        TaskName = 'HOBL Workload test'
        State = 'Ready'
        Actions = @([pscustomobject]@{ Execute = 'powershell.exe'; Arguments = $arguments })
    }
    Assert-HoblScheduleTaskOwnership @ownership -Tasks @()
    Assert-HoblScheduleTaskOwnership @ownership -Tasks @($task)
    $task.State = 'Disabled'
    Assert-Rejected { Assert-HoblScheduleTaskOwnership @ownership -Tasks @($task) } '*is disabled*'
    $task.State = 'Ready'
    $task.TaskName = 'different task'
    Assert-Rejected { Assert-HoblScheduleTaskOwnership @ownership -Tasks @($task) } '*already belongs*'
    $task.TaskName = 'HOBL Workload test'
    $task.Actions[0].Arguments = '-File other.ps1'
    Assert-Rejected { Assert-HoblScheduleTaskOwnership @ownership -Tasks @($task) } '*another action/configuration*'
    $task.Actions[0].Arguments = "-ExecutionPolicy Bypass -NoProfile -File `"$runner`""
    Assert-Rejected { Assert-HoblScheduleTaskOwnership @ownership -Tasks @($task) } '*another action/configuration*'
    $ownership.IsDefaultConfig = $true
    Assert-HoblScheduleTaskOwnership @ownership -Tasks @($task)
    $task.Actions[0].Execute = 'cmd.exe'
    Assert-Rejected { Assert-HoblScheduleTaskOwnership @ownership -Tasks @($task) } '*another action/configuration*'

    $saved.jobs[1].enabled = $false
    $saved | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $config
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*-UpdateExistingJob*'
    $reenabled = New-HoblScheduleConfiguration @options -UpdateExistingJob
    Assert-True ($reenabled.Config.jobs[1].enabled) 'Explicit re-enable failed.'
    $saved.jobs += $saved.jobs[1]
    $saved | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $config
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*Duplicate job*'

    [System.IO.File]::WriteAllText($config, '{"jobs":[]}')
    Assert-Rejected { New-HoblScheduleConfiguration @retain } '*no enabled jobs*'
    $empty = New-HoblScheduleConfiguration @options
    Assert-True ($empty.Config.jobs.Count -eq 1) 'First job should not require shared-schedule override.'
    Add-Content -LiteralPath $config -Value ' '
    Assert-Rejected { Save-HoblScheduleConfiguration -Path $config -Prepared $empty } '*changed during registration*'
    [System.IO.File]::WriteAllText($config, '{"jobs":[{}]}')
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*Existing job is invalid*'
    [System.IO.File]::WriteAllText($config, '{"jobs":{}}')
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*jobs array*'
    [System.IO.File]::WriteAllText($config, 'not json')
    Assert-Rejected { New-HoblScheduleConfiguration @options } '*Invalid JSON configuration*'
    Write-Host 'Schedule tests passed.'
} finally {
    # Remove only this test's explicitly created directory.
    Remove-Item -LiteralPath $temporary -Recurse -Force -ErrorAction Stop
}
