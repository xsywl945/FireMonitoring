. (Join-Path $PSScriptRoot 'common.ps1')
Initialize-RuntimeDirectories

Get-ChildItem -LiteralPath $PidRoot -Filter '*.pid' | ForEach-Object {
    Stop-ManagedProcess -Name $_.BaseName
}
Write-Host '已停止由启动脚本拉起的进程。' -ForegroundColor Green

$fieldProfile = Join-Path $RuntimeRoot 'field-profile.json'
if (Test-Path -LiteralPath $fieldProfile) {
    $python = Join-Path $WorkspaceRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) { throw '找不到隔离环境的 Python，未关闭容器。' }
    & $python (Join-Path $PSScriptRoot 'field_profile.py') down
    if ($LASTEXITCODE -ne 0) { throw '未关闭隔离容器。' }
    Write-Host '仅停止本次联调容器，保留其独立数据卷。' -ForegroundColor Green
}
