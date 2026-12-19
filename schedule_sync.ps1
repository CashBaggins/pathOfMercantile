[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet("check","install","status","disable")][string]$Mode,
    [Parameter(Mandatory)][string]$Python
)
$ErrorActionPreference = "Stop"
$taskName = "PathOfMercantile-ArchiveSync"
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$scriptFile = Join-Path $PSScriptRoot "automation.py"
$arguments = '-B "' + $scriptFile + '" sync'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw "Missing pythonw.exe" }
$existing = Get-ScheduledTask -TaskPath "\" | Where-Object { $_.TaskName -eq $taskName }
if ($existing -and ($existing.Actions.Count -ne 1 -or $existing.Actions[0].Arguments -ne $arguments)) {
    throw "Task name is already used by a different checkout or action"
}
switch ($Mode) {
    { $_ -in "check","install" } {
        $action = New-ScheduledTaskAction -Execute $Python -Argument $arguments -WorkingDirectory $PSScriptRoot
        $principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
        $triggers = @(
            New-ScheduledTaskTrigger -AtLogOn -User $identity
            New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5)
        )
        $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 4)
        $registration = @{
            TaskPath = "\"; TaskName = $taskName; Action = $action; Trigger = $triggers
            Principal = $principal; Settings = $settings
            Description = "Synchronize the Mercantile archive while signed in"
        }
        if ($Mode -eq "check") {
            Write-Output "Desktop scheduler available for $identity"
        } else {
            Register-ScheduledTask @registration -Force | Select-Object TaskName,State
        }
    }
    "disable" {
        if ($existing) { Disable-ScheduledTask -InputObject $existing | Select-Object TaskName,State }
    }
    "status" {
        if ($existing) {
            $existing | Select-Object TaskName,State | Format-Table
            Get-ScheduledTaskInfo -InputObject $existing | Select-Object LastRunTime,LastTaskResult,NextRunTime | Format-Table
        } else { Write-Output "Desktop sync task is not registered" }
    }
}
