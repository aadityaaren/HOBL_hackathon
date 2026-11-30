---
name: AnalyseData
description: Query HOBL Kusto metrics, retrieve the latest 100 measurements, and compare branches or tiers.
---

# Analyse Data

Use read-only Kusto queries to analyse existing HOBL measurements in:

- Cluster: `https://fungateprd.centralus.kusto.windows.net`
- Database: `FungatesDataStore`
- Table: `Hobl_RawMetrics`

Accept the user's query requirements directly or through Harness. Existing
database measurements can be queried even when Execute is a placeholder, but
must never be attributed to the newly generated workload. Scenario JSON, CSV
specifications, and upstream execution statuses are not measurements.

## Inputs and sampling

Collect `TestName`, `MetricType`, one or more exact `Name` values, and the mode:
single configuration, compare `RootBranchName`, or compare `TierDisplayName`.
For single configuration, require exactly one branch and one tier. For branch
comparisons, accept a branch list or all matching branches; for tier comparisons,
accept a tier list or all matching tiers. Ask for essential missing inputs.
Use the other dimension as a fixed filter when supplied; otherwise keep it
separate in the results and disclose that it was not controlled.

Use `RunDate`, not ingestion time or build date, to define "last". Single
configuration returns the latest 100 rows total across the requested names.
Comparisons select up to 100 rows independently for each metric/configuration
series, so one busy branch, tier, or metric cannot consume another's allowance.
Each series is identified by `MetricType`, `Name`, `RootBranchName`,
`TierDisplayName`, `Unit`, and `SmallerIsBetter`. Never combine different units
or metric directions. Disclose that fewer than 100 rows may exist and that
independent latest-100 windows may cover different date ranges. Timestamp ties
are ordered by `TestResultId` and `Iteration`; remaining ties have no guaranteed
order. Do not add a time window, deduplicate rows, or filter spoiled/unofficial
runs unless requested; disclose their presence using the returned flags.

## Connection and execution

Discover an available read-only Kusto tool and inspect its schema before using
it. Otherwise discover Azure CLI with `Get-Command az`, verify sign-in using
`az account show`, and acquire a token in memory using
`az account get-access-token --resource https://kusto.kusto.windows.net`.
Do not print, persist, or include the token in artifacts or command arguments.
If authentication is unavailable, report `blocked`; do not initiate sign-in,
install tools, invent credentials, or substitute another cluster.

With Azure CLI, read `accessToken` into a variable and send the request using
PowerShell `Invoke-RestMethod`, with the token in the Authorization bearer header,
JSON Content-Type, and a JSON body containing `db`, `csl`, and optionally
`properties`. POST query requests to the cluster's `/v1/rest/query` endpoint.
For parameterized queries, `properties` is a JSON-encoded object containing a
`Parameters` dictionary. Bind user values there; list parameters below are
strings containing JSON arrays, parsed with `parse_json` inside KQL. Validate
that each list contains only strings before submitting it. Never interpolate
user text into KQL or executable shell code.

First inspect `Hobl_RawMetrics | getschema` and verify the columns/types used
below. Execute the selected query, not just a syntax check. Check HTTP failures,
top-level Kusto errors/exceptions, and the QueryStatus table identified through
the response's table-of-contents `Kind`. Reject error status, partial failures,
timeouts, and truncated results before computing statistics. Use tables marked
`QueryResult`, not QueryStatus/QueryProperties tables, as measurements. Zero rows
is `no_data`, not proof that a metric or configuration does not exist.

## Query templates

Combine the common block with exactly one mode block. The defaults reproduce
the user's Excel, Outlook, Snipping Tool, Word, and PowerPoint launch filters;
replace them through bound parameters for other requests. Empty branch/tier
arrays mean all matching values only in comparison/discovery modes. Validate
the required single-configuration inputs before submitting that mode.

### Common parameters and filters

```kusto
declare query_parameters(
    p_MetricType:string = "PerfMetrics",
    p_Names:string = '["Perftrack_ExcelLaunch_Office_XL_Boot_v2_1","Perftrack_OutlookLaunch_Office_Outlook_Boot_v2_1","Perftrack_SnippingToolLaunch_Snipping_Tool_Overlay_Launch_Performance_1","Perftrack_WordLaunch_Office_Word_Boot_v2_1","Perftrack_PowerPointLaunch_Office_PPT_Boot_v2_1"]',
    p_TestName:string = "consumer_multitasker",
    p_RootBranchNames:string = '[]',
    p_TierDisplayNames:string = '["ITL-PTL-MAA-07_32_consumer_multitasker"]'
);
let Names = parse_json(p_Names);
let RootBranchNames = parse_json(p_RootBranchNames);
let TierDisplayNames = parse_json(p_TierDisplayNames);
let Filtered = Hobl_RawMetrics
| where MetricType == p_MetricType
| where Name in (Names)
| where TestName == p_TestName
| where array_length(RootBranchNames) == 0 or RootBranchName in (RootBranchNames)
| where array_length(TierDisplayNames) == 0 or TierDisplayName in (TierDisplayNames);
```

### Single configuration: latest 100 rows

```kusto
Filtered
| sort by RunDate desc, TestResultId asc, Iteration asc
| take 100
```

### Compare branches: latest 100 per series

Use multiple `p_RootBranchNames`, or an empty array for all matching branches.
Keep the tier filter fixed for a like-for-like branch comparison.

```kusto
let Latest = materialize(
    Filtered
    | extend SeriesKey = tostring(pack_array(MetricType, Name, RootBranchName, TierDisplayName, Unit, SmallerIsBetter))
    | partition hint.strategy=native by SeriesKey (
        sort by RunDate desc, TestResultId asc, Iteration asc
        | take 100
    )
    | project-away SeriesKey
);
Latest
| sort by Name asc, TierDisplayName asc, RootBranchName asc, RunDate desc, TestResultId asc, Iteration asc;
Latest
| summarize Samples=count(), ValidValues=countif(isfinite(Value)),
    OldestRun=min(RunDate), NewestRun=max(RunDate),
    Mean=avgif(Value, isfinite(Value)),
    Median=percentile(iff(isfinite(Value), Value, real(null)), 50),
    P95=percentile(iff(isfinite(Value), Value, real(null)), 95),
    StdDev=stdev(iff(isfinite(Value), Value, real(null))),
    Minimum=min(iff(isfinite(Value), Value, real(null))),
    Maximum=max(iff(isfinite(Value), Value, real(null))),
    SpoiledSamples=countif(IsSpoiled == true),
    OfficialSamples=countif(IsOfficial == true)
  by TestName, MetricType, Name, TierDisplayName, RootBranchName, Unit, SmallerIsBetter
| sort by Name asc, TierDisplayName asc, RootBranchName asc
```

### Compare tiers: latest 100 per series

Use multiple `p_TierDisplayNames`, or an empty array for all matching tiers.
Keep the branch filter fixed for a like-for-like tier comparison.

```kusto
let Latest = materialize(
    Filtered
    | extend SeriesKey = tostring(pack_array(MetricType, Name, RootBranchName, TierDisplayName, Unit, SmallerIsBetter))
    | partition hint.strategy=native by SeriesKey (
        sort by RunDate desc, TestResultId asc, Iteration asc
        | take 100
    )
    | project-away SeriesKey
);
Latest
| sort by Name asc, RootBranchName asc, TierDisplayName asc, RunDate desc, TestResultId asc, Iteration asc;
Latest
| summarize Samples=count(), ValidValues=countif(isfinite(Value)),
    OldestRun=min(RunDate), NewestRun=max(RunDate),
    Mean=avgif(Value, isfinite(Value)),
    Median=percentile(iff(isfinite(Value), Value, real(null)), 50),
    P95=percentile(iff(isfinite(Value), Value, real(null)), 95),
    StdDev=stdev(iff(isfinite(Value), Value, real(null))),
    Minimum=min(iff(isfinite(Value), Value, real(null))),
    Maximum=max(iff(isfinite(Value), Value, real(null))),
    SpoiledSamples=countif(IsSpoiled == true),
    OfficialSamples=countif(IsOfficial == true)
  by TestName, MetricType, Name, RootBranchName, TierDisplayName, Unit, SmallerIsBetter
| sort by Name asc, RootBranchName asc, TierDisplayName asc
```

If the user asks for all branches/tiers, discover matching configurations first
using the common block followed by
`Filtered | summarize AvailableRows=count() by RootBranchName, TierDisplayName`.
For large comparisons, batch discovered configurations explicitly and preserve
per-series sampling; never silently truncate the list. Report requested
configurations that have no rows. A comparison needs at least two populated
values of the requested dimension within otherwise matching series; report
insufficient comparison data when this condition is not met.

## Analysis and output

Show the effective filters, exact executed KQL, sampling rule, row counts,
UTC date ranges, units, metric direction, and a concise comparison table.
Use the returned `Value` data, excluding nonfinite/null values from statistics
but not replacing them with zero or silently backfilling older rows. Report
excluded-value counts and groups with no valid values. For single configuration,
compute the same per-series statistics from its returned rows.

If a baseline is specified, compare only otherwise matching series and report
absolute mean delta and `100 * (candidate_mean - baseline_mean) / baseline_mean`.
A zero baseline makes percentage delta undefined. Negative deltas are better
only when `SmallerIsBetter` is true; unknown direction is not a regression claim.
Report standard deviation as undefined with fewer than two valid values.
Do not assert statistical significance or causal effects from descriptive
statistics. Outlier/stretch analysis beyond these summaries requires an explicit
user-defined method; it is not automatically implemented by these queries.

Do not modify repository files or export raw measurements unless requested.
Report database/tool errors plainly, using ` ERROR - ` in PowerShell logs.
When invoked without a Kusto analysis request or actual measurement inputs
(for example after dummy Execute), return `no_data` with a clear explanation;
do not infer database filters from generated scenario files.

End with exactly one final, unindented orchestration receipt after the report:

`HOBL_RESULT={"status":"completed","summary":"<actual query and analysis outcome>","artifacts":[]}`

Use `no_data` for an empty result or absent analysis inputs, `blocked` for missing
required inputs/authentication/tools, and `failed` for query/processing errors.
An insufficient comparison can return `no_data` with the actual populated
groups explained. Only list artifacts actually written at the user's request.
