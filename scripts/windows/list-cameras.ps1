param([string]$Device)

. (Join-Path $PSScriptRoot 'common.ps1')

$ffmpeg = Assert-Command -Name 'ffmpeg'
# The DirectShow listing commands write normal results to stderr and may exit nonzero.
$ErrorActionPreference = 'Continue'
$PSNativeCommandUseErrorActionPreference = $false
if ($Device) {
    # FFmpeg lists capabilities to stderr and then exits without opening a stream.
    $modes = & $ffmpeg -hide_banner -f dshow -list_options true -i "video=$Device" 2>&1
    $modes | ForEach-Object { "$_" }
    return
}

Write-Host 'DirectShow video devices:' -ForegroundColor Cyan

$output = & $ffmpeg -hide_banner -list_devices true -f dshow -i dummy 2>&1
$output | Where-Object { $_ -match '".+" \(video\)' -or $_ -match 'Alternative name' }

Write-Host "`nKnown Windows camera devices:" -ForegroundColor Cyan
Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
    Where-Object { $_.Class -eq 'Camera' } |
    Select-Object FriendlyName, Status, InstanceId |
    Format-Table -AutoSize

