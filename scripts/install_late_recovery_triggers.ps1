[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory=$true)][string]$BackupDirectory,
    [string]$TaskName = 'Quant_Auto_Update'
)
$ErrorActionPreference = 'Stop'
$taskCurrent = Get-ScheduledTask -TaskName $TaskName
$taskActions = @($taskCurrent.Actions)
if ($taskActions.Count -ne 1 -or $taskActions[0].Execute -ne 'wsl.exe' -or
    $taskActions[0].Arguments -ne '/home/xin_1001/workspace/stock_data/entry_point.sh') {
    throw 'Task action does not match the stock_data entry; no changes applied.'
}
$taskBackup = (Resolve-Path -LiteralPath $BackupDirectory).ProviderPath
if (-not (Test-Path -LiteralPath $taskBackup -PathType Container)) {
    throw 'Backup directory must already exist.'
}
$taskXmlBefore = Export-ScheduledTask -TaskName $TaskName -TaskPath $taskCurrent.TaskPath
$taskNonce = [guid]::NewGuid().ToString('N')
[System.IO.File]::WriteAllText(
    (Join-Path $taskBackup ("task_before_" + $taskNonce + ".xml")),
    $taskXmlBefore, [System.Text.Encoding]::Unicode)

$taskOriginalTriggers = @($taskCurrent.Triggers)
$taskCombined = @($taskOriginalTriggers)
$taskTimes = @('22:40', '23:10', '23:40')
$taskAdded = @()
foreach ($taskTime in $taskTimes) {
    $taskMatching = @($taskCombined | Where-Object {
        if ($_.CimClass.CimClassName -ne 'MSFT_TaskDailyTrigger' -or
            -not $_.Enabled -or $_.DaysInterval -ne 1 -or -not $_.StartBoundary) {
            return $false
        }
        ([DateTimeOffset]$_.StartBoundary).ToOffset(
            [TimeSpan]::FromHours(8)).ToString('HH:mm') -eq $taskTime
    })
    if ($taskMatching.Count -gt 0) { continue }
    $taskNew = New-ScheduledTaskTrigger -Daily -At ([datetime]("2026-10-25T" + $taskTime + ':00'))
    $taskNew.StartBoundary = '2026-10-25T' + $taskTime + ':00+08:00'
    $taskNew.Id = 'stock_late_' + $taskTime.Replace(':','')
    $taskCombined += $taskNew
    $taskAdded += $taskTime
}
if ($taskAdded.Count -eq 0) {
    [pscustomobject]@{ Status='already_installed'; Task=$TaskName; Added=@() }
    return
}
if (-not $PSCmdlet.ShouldProcess($TaskName, ('Add only late source checks: ' + ($taskAdded -join ', ')))) {
    [pscustomobject]@{ Status='proposed'; Task=$TaskName; Added=$taskAdded }
    return
}
# Do not create/register another task or change action, principal or settings.
Set-ScheduledTask -TaskName $TaskName -TaskPath $taskCurrent.TaskPath -Trigger $taskCombined | Out-Null
$taskXmlAfter = Export-ScheduledTask -TaskName $TaskName -TaskPath $taskCurrent.TaskPath
[System.IO.File]::WriteAllText(
    (Join-Path $taskBackup ("task_after_" + $taskNonce + ".xml")),
    $taskXmlAfter, [System.Text.Encoding]::Unicode)
[xml]$taskBeforeDocument = $taskXmlBefore
[xml]$taskAfterDocument = $taskXmlAfter
foreach ($taskSection in @('Actions','Principals','Settings')) {
    $taskPath = "/*[local-name()='Task']/*[local-name()='" + $taskSection + "']"
    if ($taskBeforeDocument.SelectSingleNode($taskPath).OuterXml -ne
        $taskAfterDocument.SelectSingleNode($taskPath).OuterXml) {
        throw ("Unexpected change in " + $taskSection + '; original XML backup retained.')
    }
}
$taskAfter = Get-ScheduledTask -TaskName $TaskName
if ($taskAfter.Triggers.Count -ne $taskOriginalTriggers.Count + $taskAdded.Count) {
    throw 'Unexpected trigger count; inspect saved XML before further changes.'
}
[pscustomobject]@{ Status='installed'; Task=$TaskName; Added=$taskAdded; Backup=$taskBackup }
