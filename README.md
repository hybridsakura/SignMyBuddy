# SignMyBuddy

WorkBuddy 每日自动签到，带**随机时刻**与**多轮补签兜底**。

本仓库整合自 88lin/workbuddy-auto-signin（v1.8.8，MIT），
在其之上做了一层定制的定时策略。签到逻辑本身仍是上游代码，未作改动。

---

## 相对上游做了什么

上游默认是「每天 00:05 签到 + 六轮整点补签」，时刻固定、可被预测。
本仓库把它改成 **固定基点 + 随机偏移**：

| 任务 | 上游默认 | 本仓库 |
|---|---|---|
| 签到 | 每天 00:05 固定 | 每天 **07:30** + 0~29 分钟随机 |
| 补签 | 01:00 / 05:00 / 09:00 / 13:00 / 17:00 / 21:00 固定 | **08:30 / 11:30 / 14:30 / 17:30 / 20:30 / 23:30**，各 +0~29 分钟随机 |

补签时刻从 23:30 往前倒推、每 3 小时一轮；签到基点 07:30 是唯一不在这个网格上的时刻。

### 为什么随机窗口是 29 分钟而不是 30

`23:30 + 30 分钟 = 00:00`，会跨到第二天，当天反而漏签。封顶 29 分钟，
让最晚一次停在 `23:59:59`，无论哪一轮都不会越过午夜。

`Apply-Schedule.ps1` 里对这个边界做了硬校验：若你传入的基点时刻 + 随机窗口
会越过 24:00，脚本直接报错退出，不会装出一个会漏签的任务。

### 为什么补签要排在签到窗口之后

补签任务的逻辑是「未签才签」。如果补签排在签到基点之前（上游的 01:00、05:00 就是这样），
它会在当天一开头就把签签掉，随机签到窗口形同虚设。所以最早一轮 08:30
必须晚于签到窗口上界 07:59。

### 为什么用多个独立触发器而不是「每 N 小时重复」

Windows 计划任务的「重复间隔」实例一旦因为关机或睡眠错过，就永久跳过，
`StartWhenAvailable` 不会为它补跑。而多个独立的 Daily 触发器每次错过都会在
下次开机时补上——这是保连续签到天数的关键。

---

## 安装

### 前置条件

- Windows 8 及以上（`Apply-Schedule.ps1` 依赖系统自带的 `ScheduledTasks` 模块）
- Python 3（任意版本，无需第三方包）
- 已登录 WorkBuddy 桌面端（登录后会写出凭据文件；CodeBuddy CLI 的凭据也能被自动识别）

### 步骤

```powershell
git clone https://github.com/hybridsakura/SignMyBuddy.git
cd SignMyBuddy

# 先自检凭据与运行时能力（离线，不联网、不领取）
python signin.py doctor

# 预览将要注册的任务，不实际写入
powershell -ExecutionPolicy Bypass -File .\Apply-Schedule.ps1 -DryRun

# 正式注册
powershell -ExecutionPolicy Bypass -File .\Apply-Schedule.ps1
```

脚本会在注册后回读任务定义，确认触发器数量、随机窗口、下次运行时间都写对了才报完成。
任一步失败都会列出已注册的任务并保留，排除问题后重跑即可覆盖同名任务。

### 自定义时刻

```powershell
# 签到改到 08:00，补签改到每小时段的 15 分，随机窗口 20 分钟
powershell -ExecutionPolicy Bypass -File .\Apply-Schedule.ps1 `
    -SigninAt "08:00" `
    -PollAt @("09:15","12:15","15:15","18:15","21:15") `
    -RandomMinutes 20
```

`-RandomMinutes` 上限为 29（`ValidateRange` 强制），这是跨天保护的硬约束。

---

## 卸载

```powershell
# 先看会删什么
powershell -ExecutionPolicy Bypass -File .\Uninstall-SignMyBuddy.ps1 -DryRun

# 真删
powershell -ExecutionPolicy Bypass -File .\Uninstall-SignMyBuddy.ps1
```

只注销 `WorkBuddyAutoSignin` 和 `WorkBuddyGrowthPoll` 两个任务，
不动仓库文件、不删日志。每个任务删除后都会回读确认。

---

## 日常使用

```bash
python signin.py status      # 只查签到状态，不领取
python signin.py auto        # 签到 + 成长中心（幂等）
python signin.py doctor      # 离线检查凭据，不联网
```

日志在仓库根目录 `signin.log`，每行一条 JSON：

```
[2026-12-10 07:42:15] {"result": "CLAIMED", "report": "成功领取 100 积分（连续 51 天...）", ...}
```

**日志只在真领到东西或出错时才写**。「已签过」「今日名额已用完」这类空跑不落盘，
所以看不到新行通常是正常的，不必当成故障。

```powershell
Get-Content signin.log -Tail 5
```

---

## 安全边界

`.gitignore` 已经挡住这些不该进仓库的东西：

| 路径 | 内容 |
|---|---|
| `accounts/` | 多账号凭据快照（本机登录态副本） |
| `signin.log` / `qoder_signin.log` | 运行日志，含积分与账号信息 |
| `.workbuddy/` | 客户端工作区数据 |

本仓库不含任何凭据。脚本只读取本机对应客户端的登录态，不上传、不外发。

---

## 许可

上游 `workbuddy-auto-signin` 为 MIT 协议，本仓库同样沿用 MIT，见 LICENSE。

签到与 Credits 接口均系从桌面端行为推导，服务端改一版就可能失效。
使用风险自负，请遵守相应服务的条款。
