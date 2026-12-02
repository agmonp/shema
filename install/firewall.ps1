# Shema - the firewall rules that let the phone reach this PC. Needs admin: install.ps1 and update.ps1 run it with
# -Verb RunAs (one Windows prompt). Safe to run again: it replaces the Shema rules.
#   - TCP (the phone's requests) and UDP (the phone finding the PC on the home network) on the server's port
#   - only from the local network (LocalSubnet), on every network profile: a home Wi-Fi that Windows marked "Public"
#     no longer blocks the phone, and nothing outside the local network gets in
#   - Tailscale: TCP from 100.64.0.0/10 only, always (1.0.23): Tailscale installed after Shema then works without
#     running the setup again; without Tailscale nothing on that range reaches this PC. -Tailscale is kept for old callers.
#   - removes "block" rules Windows made for the server's Python when its "allow access?" window was dismissed
#     (a block rule wins over every allow rule)
param(
    [Parameter(Mandatory = $true)][int]$Port,
    [string]$Pyw = "",
    [switch]$Tailscale
)
$ErrorActionPreference = "Continue"
Remove-NetFirewallRule -Group 'Shema' -ErrorAction SilentlyContinue
$common = @{ Group = 'Shema'; Direction = 'Inbound'; Profile = 'Any'; Action = 'Allow' }
New-NetFirewallRule -DisplayName 'Shema (home network)' @common -Protocol TCP -LocalPort $Port -RemoteAddress LocalSubnet | Out-Null
New-NetFirewallRule -DisplayName 'Shema (find the PC)' @common -Protocol UDP -LocalPort $Port -RemoteAddress LocalSubnet | Out-Null
New-NetFirewallRule -DisplayName 'Shema (Tailscale)' @common -Protocol TCP -LocalPort $Port -RemoteAddress 100.64.0.0/10 | Out-Null
if ($Pyw -and (Test-Path $Pyw)) {
    foreach ($exe in @($Pyw, (Join-Path (Split-Path $Pyw) "python.exe"))) {
        Get-NetFirewallApplicationFilter -Program $exe -ErrorAction SilentlyContinue | Get-NetFirewallRule -ErrorAction SilentlyContinue |
            Where-Object { $_.Action -eq 'Block' -and $_.Direction -eq 'Inbound' } | Remove-NetFirewallRule -ErrorAction SilentlyContinue
    }
    New-NetFirewallRule -DisplayName 'Shema server (home network)' @common -Program $Pyw -Protocol TCP -LocalPort $Port -RemoteAddress LocalSubnet | Out-Null
    New-NetFirewallRule -DisplayName 'Shema server (find the PC)' @common -Program $Pyw -Protocol UDP -LocalPort $Port -RemoteAddress LocalSubnet | Out-Null
    New-NetFirewallRule -DisplayName 'Shema server (Tailscale)' @common -Program $Pyw -Protocol TCP -LocalPort $Port -RemoteAddress 100.64.0.0/10 | Out-Null
}
