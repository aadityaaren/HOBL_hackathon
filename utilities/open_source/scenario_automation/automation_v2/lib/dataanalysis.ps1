function Invoke-HoblDataAnalysisProcess {
    param(
        [string]$PythonPath,
        [string[]]$Arguments,
        [scriptblock]$Log
    )
    & $PythonPath -B @Arguments 2>&1 | ForEach-Object { & $Log "dataanalysis: $_" }
    return $LASTEXITCODE
}

function Test-HoblDataAnalysisConfiguration {
    param(
        $Analysis,
        [object[]]$Rows,
        [bool]$MonitorEnabled,
        [scriptblock]$Log
    )
    if ($null -eq $Analysis) { return $false }
    if ($Analysis.enabled -isnot [bool]) {
        throw ' ERROR - analysis.enabled must be a boolean.'
    }
    if (-not $Analysis.enabled) { return $false }
    $eligible = @($Rows | Where-Object { (Get-HoblWorkloadIterations -Parameters $_.Parameters) -gt 5 })
    if ($eligible.Count -eq 0) {
        & $Log 'dataanalysis: skipped; no workload row has more than 5 iterations.'
        return $false
    }
    if (-not $MonitorEnabled) {
        throw ' ERROR - Automatic dataanalysis requires monitor.enabled=true.'
    }
    $duplicates = @($Rows | Group-Object Scenario | Where-Object Count -gt 1)
    if ($duplicates.Count -gt 0) {
        throw ' ERROR - Automatic dataanalysis requires unambiguous scenario rows; split duplicate scenario names into separate plans.'
    }
    if (-not $Analysis.pythonPath -or
        -not [System.IO.Path]::IsPathRooted([string]$Analysis.pythonPath) -or
        -not (Test-Path -LiteralPath $Analysis.pythonPath -PathType Leaf)) {
        throw ' ERROR - analysis.pythonPath must be an existing absolute Python executable path accessible to the task identity.'
    }
    if ($Analysis.powerCalculationScript -and
        (-not [System.IO.Path]::IsPathRooted([string]$Analysis.powerCalculationScript) -or
         -not (Test-Path -LiteralPath $Analysis.powerCalculationScript -PathType Leaf))) {
        throw ' ERROR - analysis.powerCalculationScript must be an accessible absolute script path.'
    }
    $analyzer = Join-Path (Split-Path -Parent $PSScriptRoot) 'tools\analyze_workload.py'
    $code = Invoke-HoblDataAnalysisProcess -PythonPath $Analysis.pythonPath `
        -Arguments @($analyzer, '--check-dependencies') -Log $Log
    if ($code -ne 0) {
        throw " ERROR - Dataanalysis dependency check failed (exit $code). Install tools\requirements-analysis.txt in a dedicated analysis venv."
    }
    return $true
}

function Invoke-HoblDataAnalysis {
    param(
        [object[]]$Jobs,
        [string]$BaseUrl,
        [int]$TimeoutSec = 30,
        [scriptblock]$Log
    )
    $enabled = @($Jobs | Where-Object { $_.AnalysisEnabled })
    if ($enabled.Count -eq 0) { return 0 }
    $plans = @(Get-HoblPlans -BaseUrl $BaseUrl -TimeoutSec $TimeoutSec)
    $failures = 0
    $terminal = @('Complete', 'Completed', 'Errored', 'Error', 'Failed',
                  'Terminated', 'Cancelled', 'Canceled', 'Stopped', 'Aborted')
    $analyzer = Join-Path (Split-Path -Parent $PSScriptRoot) 'tools\analyze_workload.py'
    foreach ($job in $enabled) {
        $chain = @($plans | Where-Object {
            $_.Profile -eq $job.Profile -and $_.PlanName -eq $job.PlanName -and
            [int]$_.PlanID -ge $job.HeadPlanID -and [int]$_.PlanID -le $job.LastPlanID
        } | Sort-Object { [int]$_.PlanID })
        if ($chain.Count -eq 0 -or $chain.Count -gt $job.RunsPerDay) {
            & $Log " ERROR - dataanalysis: cannot verify the owned plan chain for '$($job.Name)'."
            $failures++
            continue
        }
        foreach ($plan in $chain) {
            if ($plan.State -notin $terminal) {
                & $Log " ERROR - dataanalysis: PlanID=$($plan.PlanID) is $($plan.State); analysis deferred until completion. Do not resubmit."
                $failures++
                continue
            }
            try {
                $results = @(Get-HoblScenariosData -BaseUrl $BaseUrl -PlanID $plan.PlanID -TimeoutSec $TimeoutSec)
            } catch {
                & $Log " ERROR - dataanalysis: cannot read PlanID=$($plan.PlanID) results: $($_.Exception.Message)"
                $failures++
                continue
            }
            foreach ($row in @($job.Rows | Where-Object { (Get-HoblWorkloadIterations -Parameters $_.Parameters) -gt 5 })) {
                $iterations = Get-HoblWorkloadIterations -Parameters $row.Parameters
                $matches = @($results | Where-Object { $_.Scenario -eq $row.Scenario })
                if ($matches.Count -ne 1 -or -not $matches[0].RunDir -or
                    [int]$matches[0].ScenarioID -lt 1) {
                    & $Log " ERROR - dataanalysis: missing or ambiguous result identity/RunDir for PlanID=$($plan.PlanID) scenario=$($row.Scenario)."
                    $failures++
                    continue
                }
                $result = $matches[0]
                $arguments = @(
                    $analyzer, '--result-dir', (Split-Path -Parent ([string]$result.RunDir)),
                    '--workload', [string]$row.Scenario,
                    '--profile', [string]$job.Profile,
                    '--plan-id', [string]$plan.PlanID,
                    '--scenario-id', [string]$result.ScenarioID,
                    '--iterations', [string]$iterations
                )
                if ($job.Analysis.powerCalculationScript) {
                    $arguments += @('--power-calculation-script', [string]$job.Analysis.powerCalculationScript)
                }
                if ($job.Analysis.deviceName) {
                    $arguments += @('--device-name', [string]$job.Analysis.deviceName)
                }
                try {
                    & $Log "dataanalysis: PlanID=$($plan.PlanID) scenario=$($row.Scenario) iterations=$iterations"
                    $code = Invoke-HoblDataAnalysisProcess -PythonPath $job.Analysis.pythonPath `
                        -Arguments $arguments -Log $Log
                    if ($code -ne 0) {
                        & $Log " ERROR - dataanalysis: PlanID=$($plan.PlanID) scenario=$($row.Scenario) exit=$code; workload status is unchanged. Recover analysis only; do not resubmit."
                        $failures++
                    }
                } catch {
                    & $Log " ERROR - dataanalysis: PlanID=$($plan.PlanID) scenario=$($row.Scenario): $($_.Exception.Message)"
                    $failures++
                }
            }
        }
    }
    return $failures
}
