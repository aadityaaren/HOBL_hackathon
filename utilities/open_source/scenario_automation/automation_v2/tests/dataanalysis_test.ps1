$ErrorActionPreference = 'Stop'
$automation = Split-Path -Parent $PSScriptRoot
. (Join-Path $automation 'lib\testplan.ps1')
. (Join-Path $automation 'lib\dataanalysis.ps1')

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

$script:calls = [System.Collections.Generic.List[object]]::new()
$script:messages = [System.Collections.Generic.List[string]]::new()
$script:processCode = 0
function Invoke-HoblDataAnalysisProcess {
    param([string]$PythonPath, [string[]]$Arguments, [scriptblock]$Log)
    $script:calls.Add(@{ Python = $PythonPath; Arguments = $Arguments })
    return $script:processCode
}
$logger = { param($message) $script:messages.Add($message) }
$analysis = [pscustomobject]@{
    enabled = $true
    pythonPath = (Get-Process -Id $PID).Path
    deviceName = 'Heracles'
}
$rows = @([pscustomobject]@{ Scenario = 'sample'; Iterations = '1'; Parameters = 'global:iterations=6' })
Assert-True (Test-HoblDataAnalysisConfiguration -Analysis $analysis -Rows $rows -MonitorEnabled $true -Log $logger) 'Six iterations should enable analysis.'
Assert-True ($script:calls.Count -eq 1 -and $script:calls[0].Arguments[-1] -eq '--check-dependencies') 'Dependencies must be verified before submission.'
$script:calls.Clear()
Assert-True (-not (Test-HoblDataAnalysisConfiguration -Analysis $null -Rows $rows -MonitorEnabled $false -Log $logger)) 'Unconfigured jobs must retain their behavior.'
Assert-Rejected { Test-HoblDataAnalysisConfiguration -Analysis $analysis -Rows $rows -MonitorEnabled $false -Log $logger } '*monitor.enabled=true*'
$rows[0].Parameters = 'global:iterations=5'
Assert-True (-not (Test-HoblDataAnalysisConfiguration -Analysis $analysis -Rows $rows -MonitorEnabled $true -Log $logger)) 'Five iterations must not trigger analysis.'
Assert-True ($script:calls.Count -eq 0) 'Ineligible rows must not execute a helper.'
$rows[0].Parameters = 'global:iterations=10'
$job = [pscustomobject]@{
    Name = 'test'
    Profile = 'DUT'
    PlanName = 'sample_plan'
    HeadPlanID = 41
    LastPlanID = 42
    RunsPerDay = 2
    Rows = $rows
    Analysis = $analysis
    AnalysisEnabled = $true
}
function Get-HoblPlans {
    @(
        [pscustomobject]@{ Profile = 'DUT'; PlanName = 'sample_plan'; PlanID = 40; State = 'Complete' },
        [pscustomobject]@{ Profile = 'DUT'; PlanName = 'sample_plan'; PlanID = 41; State = 'Complete' },
        [pscustomobject]@{ Profile = 'DUT'; PlanName = 'sample_plan'; PlanID = 42; State = $script:planState },
        [pscustomobject]@{ Profile = 'other'; PlanName = 'sample_plan'; PlanID = 42; State = 'Complete' }
    )
}
function Get-HoblScenariosData {
    param($BaseUrl, $PlanID, $TimeoutSec)
    @([pscustomobject]@{
        Scenario = 'sample'
        ScenarioID = 50 + $PlanID
        RunDir = Join-Path $automation "results with spaces\cycle$PlanID\sample_005"
    })
}
$script:planState = 'Complete'
$failures = Invoke-HoblDataAnalysis -Jobs @($job) -BaseUrl 'http://unused' -Log $logger
Assert-True ($failures -eq 0 -and $script:calls.Count -eq 2) 'Each owned terminal cycle should be analyzed separately.'
Assert-True ($script:calls[0].Arguments -contains '41' -and $script:calls[1].Arguments -contains '42') 'Cycles must not be pooled.'
$iterationArgument = [array]::IndexOf($script:calls[0].Arguments, '--iterations')
Assert-True ($iterationArgument -ge 0 -and $script:calls[0].Arguments[$iterationArgument + 1] -eq '10') 'Analysis must receive all ten core iterations, not the dashboard count of one.'
$profileArgument = [array]::IndexOf($script:calls[0].Arguments, '--profile')
Assert-True ($profileArgument -ge 0 -and $script:calls[0].Arguments[$profileArgument + 1] -eq 'DUT') 'Analysis provenance must receive the selected profile.'
Assert-True ($script:calls[0].Arguments -contains (Join-Path $automation 'results with spaces\cycle41')) 'Result path with spaces must remain one argument.'
$script:calls.Clear()
$script:planState = 'Active'
$failures = Invoke-HoblDataAnalysis -Jobs @($job) -BaseUrl 'http://unused' -Log $logger
Assert-True ($failures -eq 1 -and $script:calls.Count -eq 1) 'Active cycles must defer analysis without executing the helper.'
$script:calls.Clear()
$script:planState = 'Complete'
$script:processCode = 2
$failures = Invoke-HoblDataAnalysis -Jobs @($job) -BaseUrl 'http://unused' -Log $logger
Assert-True ($failures -eq 2) 'Partial analysis must not be reported as success.'
Assert-True (@($script:messages | Where-Object { $_ -like '* ERROR - *exit=2*' }).Count -eq 2) 'Analysis failures must be explicit.'
Write-Host 'Dataanalysis runner tests passed (no tasks, network, submissions, or DUTs used).'
