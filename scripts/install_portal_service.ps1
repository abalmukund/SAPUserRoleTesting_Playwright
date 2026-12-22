<#
Registers the portal to start with Windows and restart if it stops.
Run once from an elevated PowerShell in the repo folder:

  .\scripts\install_portal_service.ps1 -HeaderName X-Forwarded-User -ProxyAddress 10.0.0.5

-ProxyAddress limits the firewall rule to the reverse proxy, which must be the
only way in. Without it no firewall rule is added.
#>
param(
  [string]$HeaderName = "X-Forwarded-User",
  [int]$Port = 8080,
  [string]$ProxyAddress = "",
  [string]$Python = (Get-Command python).Source
)
$repo = Split-Path -Parent $PSScriptRoot
$action = New-ScheduledTaskAction -Execute $Python -WorkingDirectory $repo `
  -Argument "scripts\serve_portal.py --auth header:$HeaderName --host 0.0.0.0 --port $Port"
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName "FioriRolePortal" -Action $action -Trigger $trigger `
  -Settings $settings -User $env:USERNAME -RunLevel Limited -Force `
  -Password (Read-Host "Windows password for $env:USERNAME (to run when logged off)" -AsSecureString |
             ForEach-Object { [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($_)) }) | Out-Null
if ($ProxyAddress) {
  New-NetFirewallRule -DisplayName "FioriRolePortal" -Direction Inbound -Protocol TCP -LocalPort $Port `
    -RemoteAddress $ProxyAddress -Action Allow | Out-Null
}
Write-Host "Registered. Start now with: Start-ScheduledTask -TaskName FioriRolePortal"
