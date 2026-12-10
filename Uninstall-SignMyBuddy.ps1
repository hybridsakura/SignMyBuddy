#Uninstall-SignMyBuddy.ps1 — 移除 SignMyBuddy 的全部计划任务
#
# 只注销任务，不动仓库文件、不删日志。
# 每个任务删除后都会回读确认，确实不存在才报告成功。
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File .\Uninstall-SignMyBuddy.ps1

[CmdletBinding()]
param(
    # 只报告将要删除什么，不实际删除
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$tasks = @("WorkBuddyAutoSignin", "WorkBuddyGrowthPoll")

Write-Host ""
Write-Host "SignMyBuddy · 卸载" -ForegroundColor Cyan
Write-Host ("-" * 52) -ForegroundColor DarkGray
Write-Host ("  " + $env:COMPUTERNAME + " · PowerShell " + $PSVersionTable.PSVersion)
Write-Host ""

$removed = 0
$absent  = 0
$failed  = @()

foreach ($name in $tasks) {
    $task = Get-ScheduledTask -TaskName $name -TaskPath "\" -ErrorAction SilentlyContinue
    if (-not $task) {
        Write-Host ("  {0,-20} 本就未安装" -f $name) -ForegroundColor DarkGray
        $absent++
        continue
    }

    if ($DryRun) {
        Write-Host ("  {0,-20} 将删除（State={1}）" -f $name, $task.State) -ForegroundColor Yellow
        continue
    }

    Write-Host ("  {0,-20} 删除中 ..." -f $name) -NoNewline
    try {
        Unregister-ScheduledTask -TaskName $name -TaskPath "\" -Confirm:$false -ErrorAction Stop
        # 回读确认：没确认到不算成功
        $still = Get-ScheduledTask -TaskName $name -TaskPath "\" -ErrorAction SilentlyContinue
        if ($still) {
            throw "删除后仍能读到该任务"
        }
        Write-Host " 已删除" -ForegroundColor Green
        $removed++
    } catch {
        Write-Host " 失败" -ForegroundColor Red
        Write-Host ("        " + $_.Exception.Message) -ForegroundColor Red
        $failed += $name
    }
}

if ($DryRun) {
    Write-Host ""
    Write-Host "[DryRun] 未做任何修改。" -ForegroundColor Yellow
    Write-Host ""
    exit 0
}

Write-Host ""
if ($failed.Count -eq 0) {
    Write-Host ("完成：删除 {0} 个，本就未装 {1} 个。" -f $removed, $absent) -ForegroundColor Green
    Write-Host ""
    Write-Host "任务计划程序里应已没有残留；仓库文件和日志都原样保留。" -ForegroundColor DarkGray
} else {
    Write-Host ("有 {0} 个任务删除失败：{1}" -f $failed.Count, ($failed -join "、")) -ForegroundColor Red
    Write-Host "可试着手动删除：" -ForegroundColor Yellow
    foreach ($n in $failed) {
        Write-Host ('  Unregister-ScheduledTask -TaskName "' + $n + '" -Confirm:$false') -ForegroundColor Yellow
    }
    exit 1
}
Write-Host ""
