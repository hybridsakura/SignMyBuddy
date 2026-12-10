#Apply-Schedule.ps1 — SignMyBuddy 统一配置入口（Windows）
#
# 作用：把「签到 + 补签」的全部定时策略收敛到本脚本一处。
#       相对上游 workbuddy-auto-signin 的原始安装器，本脚本做了三件事：
#
#   1. 签到基点改到 07:30，并加 0~29 分钟随机偏移（不再是死的 00:05）
#   2. 补签从 23:30 往前倒推、每 3 小时一轮，共六轮；每轮同样带随机偏移
#   3. 所有随机窗口统一封顶 29 分钟，避免 23:30 那轮越过 0 点
#
# 为什么是 29 而不是 30：
#   23:30 + 30min = 00:00，会跨到第二天，当天反倒漏签。
#   29min 让最晚一次停在 23:59:59。
#
# 为什么需要随机：
#   固定整点签到容易被服务端识别为脚本行为；随机偏移让它落在
#   「某个时间之后的一小段时间内」，更接近真实用户。
#
# 用法（在仓库目录下运行）：
#   powershell -ExecutionPolicy Bypass -File .\Apply-Schedule.ps1
#
# 只想看会改成什么、不实际写入：
#   powershell -ExecutionPolicy Bypass -File .\Apply-Schedule.ps1 -DryRun
#
# 卸载：
#   powershell -ExecutionPolicy Bypass -File .\Uninstall-SignMyBuddy.ps1

[CmdletBinding()]
param(
    # 只打印计划，不修改任务计划程序
    [switch]$DryRun,

    # 签到基点（默认 07:30）
    [string]$SigninAt = "07:30",

    # 补签基点，从最晚往回倒推的顺序给出；默认 23:30 起每 3 小时一轮
    [string[]]$PollAt = @("08:30", "11:30", "14:30", "17:30", "20:30", "23:30"),

    # 随机窗口上限（分钟）。23:30 那轮必须 < 30，否则跨天。
    [ValidateRange(1, 29)]
    [int]$RandomMinutes = 29,

    # pythonw.exe 完整路径；留空自动探测
    [string]$PythonwPath = ""
)

$ErrorActionPreference = "Stop"

$TaskSignin = "WorkBuddyAutoSignin"
$TaskPoll   = "WorkBuddyGrowthPoll"

$repoRoot = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$signinPy = Join-Path $repoRoot "signin.py"
if (-not (Test-Path -LiteralPath $signinPy)) {
    Write-Host "找不到 signin.py：$signinPy" -ForegroundColor Red
    Write-Host "请在仓库根目录运行本脚本。" -ForegroundColor Yellow
    exit 1
}
$signinPy = (Resolve-Path -LiteralPath $signinPy).Path

# 跨天保护：最晚一个基点 + 随机窗口不能越过 24:00
foreach ($hhmm in $PollAt) {
    $parts = $hhmm.Split(":")
    $mins  = [int]$parts[0] * 60 + [int]$parts[1]
    if ($mins + $RandomMinutes -ge 1440) {
        Write-Host "$hhmm 加 $RandomMinutes 分钟会越过 0 点（$([math]::Floor(($mins + $RandomMinutes)/60)) 点后），当天会漏签。" -ForegroundColor Red
        Write-Host "请把随机窗口降到 $((1440 - $mins - 1)) 分钟以内。" -ForegroundColor Yellow
        exit 1
    }
}

function Find-Pythonw {
    param([string]$Manual)
    if ($Manual -and (Test-Path -LiteralPath $Manual)) { return $Manual }

    $c = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
    if ($c -and (Test-Path -LiteralPath $c)) { return $c }

    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    if ($py) {
        $cand = Join-Path (Split-Path $py) "pythonw.exe"
        if (Test-Path -LiteralPath $cand) { return $cand }
    }

    foreach ($pat in @(
        "C:\Python3*\pythonw.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python3*\pythonw.exe",
        "C:\Program Files\Python3*\pythonw.exe"
    )) {
        $hit = Get-ChildItem $pat -ErrorAction SilentlyContinue |
               Sort-Object FullName -Descending | Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }

    $launcher = Join-Path $env:SystemRoot "py.exe"
    if (Test-Path -LiteralPath $launcher) {
        try {
            $exe = (& $launcher -3 -c "import sys;print(sys.executable)" 2>$null | Select-Object -Last 1)
            if ($exe) {
                $cand = Join-Path (Split-Path $exe.Trim()) "pythonw.exe"
                if (Test-Path -LiteralPath $cand) { return $cand }
            }
        } catch { }
    }
    return $null
}

$pythonw = Find-Pythonw -Manual $PythonwPath
if (-not $pythonw) {
    Write-Host "没找到 pythonw.exe。请装 Python 3，或用 -PythonwPath 指定完整路径。" -ForegroundColor Red
    exit 1
}

$span = New-TimeSpan -Minutes $RandomMinutes

Write-Host ""
Write-Host "SignMyBuddy · 定时策略" -ForegroundColor Cyan
Write-Host ("-" * 52) -ForegroundColor DarkGray
Write-Host ("  仓库      $repoRoot")
Write-Host ("  pythonw   $pythonw")
Write-Host ("  签到      $SigninAt  + 0~$RandomMinutes 分钟")
Write-Host ("  补签      " + ($PollAt -join " / ") + "  各 +0~$RandomMinutes 分钟")
Write-Host ""

if ($DryRun) {
    Write-Host "[DryRun] 仅预览，不修改任何任务。" -ForegroundColor Yellow
    Write-Host ""
    Write-Host "将注册："
    Write-Host ("  {0,-20} 每天 {1}，随机 0~{2} 分钟" -f $TaskSignin, $SigninAt, $RandomMinutes)
    Write-Host ("  {0,-20} 每天 {1}，各随机 0~{2} 分钟" -f $TaskPoll, ($PollAt -join ","), $RandomMinutes)
    Write-Host ""
    exit 0
}

$userId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
if (-not $userId) { $userId = "$env:USERDOMAIN\$env:USERNAME" }
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive `
    -RunLevel Limited -ErrorAction Stop

$registered = @()
try {
    # --- 签到：一天一次 ---
    Write-Host "[1/2] 注册签到任务 ..." -NoNewline
    $actSignin = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$signinPy`" silent" -ErrorAction Stop
    $triSignin = New-ScheduledTaskTrigger -Daily -At $SigninAt -RandomDelay $span -ErrorAction Stop
    $setSignin = New-ScheduledTaskSettingsSet -StartWhenAvailable -Hidden `
        -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -ErrorAction Stop
    Register-ScheduledTask -TaskName $TaskSignin -TaskPath "\" `
        -Action $actSignin -Trigger $triSignin -Settings $setSignin -Principal $principal `
        -Description "SignMyBuddy daily signin (random window, silent)" -Force -ErrorAction Stop | Out-Null
    $registered += $TaskSignin
    Write-Host " 完成" -ForegroundColor Green

    # --- 补签：六轮，各带随机偏移 ---
    # 刻意用多个独立 Daily 触发器而不是「Daily + 每 N 小时重复」：
    # 后者的重复实例一旦因为关机/睡眠错过就永久跳过，StartWhenAvailable 不会补；
    # 独立触发器则每次错过都会在下次开机时补上。
    Write-Host "[2/2] 注册补签任务 ..." -NoNewline
    $triggers = @()
    foreach ($hhmm in $PollAt) {
        $triggers += New-ScheduledTaskTrigger -Daily -At $hhmm -RandomDelay $span -ErrorAction Stop
    }
    $actPoll = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$signinPy`" silent-poll" -ErrorAction Stop
    $setPoll = New-ScheduledTaskSettingsSet -StartWhenAvailable -Hidden `
        -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -ErrorAction Stop
    Register-ScheduledTask -TaskName $TaskPoll -TaskPath "\" `
        -Action $actPoll -Trigger $triggers -Settings $setPoll -Principal $principal `
        -Description "SignMyBuddy poll (catch-up signin + growth center)" -Force -ErrorAction Stop | Out-Null
    $registered += $TaskPoll
    Write-Host " 完成" -ForegroundColor Green
} catch {
    Write-Host " 失败" -ForegroundColor Red
    Write-Host ("错误：" + $_.Exception.Message) -ForegroundColor Red
    if ($registered.Count -gt 0) {
        Write-Host ("已注册：" + ($registered -join "、") + "（保留，排除问题后重跑可覆盖）") -ForegroundColor Yellow
    }
    if ($_.Exception.Message -match "0x80070005|拒绝访问") {
        Write-Host "提示：用同一 Windows 账号以管理员身份打开 PowerShell 后重跑。" -ForegroundColor Yellow
    }
    exit 1
}

# --- 回读校验：注册成功不等于写对了 ---
Write-Host ""
Write-Host "校验：读回任务定义" -ForegroundColor Cyan
Write-Host ("-" * 52) -ForegroundColor DarkGray

$fail = 0
foreach ($name in @($TaskSignin, $TaskPoll)) {
    $task = Get-ScheduledTask -TaskName $name -TaskPath "\" -ErrorAction SilentlyContinue
    if (-not $task) {
        Write-Host ("  {0,-20} 未找到！" -f $name) -ForegroundColor Red
        $fail++
        continue
    }
    $info  = Get-ScheduledTaskInfo -TaskName $name -TaskPath "\"
    $items = @()
    foreach ($tr in $task.Triggers) {
        $base = $tr.StartBoundary.Substring(11, 5)
        $rd   = if ($tr.RandomDelay) { $tr.RandomDelay } else { "PT0M" }
        $items += "$base(+$rd)"
    }
    Write-Host ("  {0,-20} {1}" -f $name, ($items -join "  "))
    Write-Host ("  {0,-20} 下次运行 {1}" -f "", $info.NextRunTime) -ForegroundColor DarkGray

    $expected = if ($name -eq $TaskSignin) { 1 } else { $PollAt.Count }
    if ($task.Triggers.Count -ne $expected) {
        Write-Host ("  {0,-20} 触发器数量不符：期望 {1}，实际 {2}" -f "", $expected, $task.Triggers.Count) -ForegroundColor Red
        $fail++
    }
}

Write-Host ""
if ($fail -eq 0) {
    Write-Host "完成：定时策略已生效。" -ForegroundColor Green
    Write-Host ""
    Write-Host ("日志：" + (Join-Path $repoRoot "signin.log")) -ForegroundColor DarkGray
    Write-Host "  日志只在真领到东西或出错时写，空跑不落盘属正常。" -ForegroundColor DarkGray
    Write-Host "手动验证：" -ForegroundColor DarkGray
    Write-Host '  Start-ScheduledTask -TaskName "WorkBuddyAutoSignin"' -ForegroundColor DarkGray
} else {
    Write-Host "有 $fail 项校验未通过，请检查上面的输出。" -ForegroundColor Red
    exit 1
}
Write-Host ""
