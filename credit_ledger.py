"""积分账本：批次明细查询 + 到期预警 + 历史记录。

为什么单独成模块而不是塞进 signin.py：
signin.py 已有 3200+ 行，签到主流程的复杂度不该再被账本逻辑稀释；且本模块
只读、不参与签到决策，边界清晰。signin.py 里只留一个 thin wrapper 调用它。

数据来源（三个端点，都是 Desktop 客户端自己在用的）：
  /billing/meter/get-user-resource-summary         汇总总量，无到期信息
  /billing/meter/get-user-resource-free-packages   批次明细，**有到期时间**
  /billing/meter/get-user-resource-paid-packages   付费包（体验版为空）

到期时间的字段选择（实测 36 个批次唯一定论）：
  DeductionEndTime   36/36 有值，毫秒时间戳 —— 用它
  ExpiredTime         1/36 有值，且那一条是已失效的 —— 不可靠，不用
  CycleEndTime       36/36 有值，但它是「结算周期」结尾（如 7 天），
                     与积分有效期（30 天）不是一个概念 —— 会误导，不用

余额字段：优先 *Precise（字符串小数），回退到整数字段。
签到积分 100 分是整数，成长中心奖励可能是 5.32 这种小数，所以必须按浮点算。
"""

import datetime
import json
import os
import time

# 批次查询一次最多返回多少条；36 个批次实测够用，留足余量
PAGE_SIZE = 200

# 到期预警：剩余天数 <= 该值时标红提醒
EXPIRY_WARN_DAYS = 3

# 历史账本默认路径（放在脚本同目录，与 signin.log 并列）
DEFAULT_LEDGER = "credit-ledger.jsonl"


def _to_float(value):
    """把 '2274.32000001' / 2274 / None 统一成 float；失败返回 0.0。"""
    if value is None or value == "":
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _fmt_num(value):
    """整数值去掉小数点，小数值保留两位——和 signin.py 的展示口径一致。"""
    if abs(value - round(value)) < 1e-6:
        return int(round(value))
    return round(value, 2)


def _attr_map(account):
    """把 AccountAttributes 的 [{'Key','Value'}] 摊平成 dict。"""
    out = {}
    for item in account.get("AccountAttributes") or []:
        if isinstance(item, dict) and item.get("Key"):
            out[item["Key"]] = item.get("Value")
    return out


def _parse_ms(ms):
    """毫秒时间戳 -> 本地 datetime；无效返回 None。"""
    try:
        val = int(ms)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    try:
        return datetime.datetime.fromtimestamp(val / 1000.0)
    except (OverflowError, OSError, ValueError):
        return None


def normalize_batch(account):
    """把服务端单条批次记录整理成账本条目。

    字段名映射全部来自实测返回，不做猜测：余额取 CycleCapacityRemainPrecise
    优先（见模块 docstring 的字段选择说明）。
    """
    remain = _to_float(account.get("CycleCapacityRemainPrecise"))
    if remain == 0.0:
        remain = _to_float(account.get("CycleCapacityRemain"))
    if remain == 0.0:
        remain = _to_float(account.get("CapacityRemainPrecise"))
    if remain == 0.0:
        remain = _to_float(account.get("CapacityRemain"))

    size = _to_float(account.get("CycleCapacitySizePrecise"))
    if size == 0.0:
        size = _to_float(account.get("CycleCapacitySize"))

    attrs = _attr_map(account)
    expires = _parse_ms(account.get("DeductionEndTime"))

    return {
        "package_code": account.get("PackageCode"),
        "package_name": account.get("PackageName"),
        "remain": round(remain, 2),
        "size": round(size, 2),
        "used": round(max(0.0, size - remain), 2),
        "expires_at": expires.strftime("%Y-%m-%d %H:%M") if expires else None,
        "expires_ts": int(account.get("DeductionEndTime") or 0),
        "source": attrs.get("grantSource"),
        "reason": attrs.get("grantReason"),
    }


def fetch_batches(post, headers, endpoint):
    """拉取全部批次明细。

    post/headers/endpoint 由调用方注入，本模块不 import signin —— 避免循环依赖，
    也让这个函数可以在测试里用假 post 驱动。

    返回 (batches, error)。error 为 None 表示成功；失败时 batches 为 []。
    """
    code, body = post(endpoint + "/billing/meter/get-user-resource-summary", headers, {})
    if not (200 <= code < 300) or not isinstance(body, dict):
        return [], "余额汇总查询失败（HTTP %s）" % code
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    codes = [p.get("PackageCode") for p in data.get("Packages") or []
             if isinstance(p, dict) and p.get("PackageCode")]
    if not codes:
        # 没有 PackageCode 说明这个账号还没有任何积分包，不是错误
        return [], None

    payload = {"PackageCodes": codes, "PageNumber": 1, "PageSize": PAGE_SIZE}
    all_accounts = []
    for path in ("/billing/meter/get-user-resource-free-packages",
                 "/billing/meter/get-user-resource-paid-packages"):
        pcode, pbody = post(endpoint + path, headers, payload)
        if not (200 <= pcode < 300) or not isinstance(pbody, dict):
            # 付费包失败不影响免额包；两个都失败才算真失败
            continue
        pdata = pbody.get("data") if isinstance(pbody.get("data"), dict) else {}
        # 只收真正的批次记录；空 Accounts / 同步失败都不算
        for item in pdata.get("Accounts") or []:
            if isinstance(item, dict) and (item.get("PackageCode") or item.get("DeductionEndTime")):
                all_accounts.append(item)

    if not all_accounts:
        return [], "批次明细为空（免费包与付费包均未返回数据）"

    batches = [normalize_batch(a) for a in all_accounts if isinstance(a, dict)]
    return batches, None


def summarize(batches, warn_days=EXPIRY_WARN_DAYS, now=None):
    """汇总：总余额、按到期排序的批次、即将过期的份额。

    now 可注入，便于测试固定时钟。
    """
    now = now or datetime.datetime.now()
    live = [b for b in batches if b["remain"] > 0]
    live.sort(key=lambda b: b["expires_ts"] or 0)

    total = round(sum(b["remain"] for b in live), 2)
    expiring = []
    for b in live:
        if not b["expires_ts"]:
            continue
        days = (datetime.datetime.fromtimestamp(b["expires_ts"] / 1000.0) - now).days
        if days <= warn_days:
            item = dict(b)
            item["days_left"] = days
            expiring.append(item)

    soonest = live[0] if live else None
    return {
        "total_remaining": _fmt_num(total),
        "batch_count": len(live),
        "soonest": soonest,
        "expiring_soon": expiring,
        "expiring_total": _fmt_num(round(sum(b["remain"] for b in expiring), 2)),
    }


def group_by_expiry(batches):
    """按到期日聚合，用于「哪天会掉多少分」的直观展示。"""
    buckets = {}
    for b in batches:
        if b["remain"] <= 0:
            continue
        key = b["expires_at"] or "未标注到期"
        day = key.split(" ")[0] if b["expires_at"] else key
        slot = buckets.setdefault(day, {"date": day, "credits": 0.0, "count": 0})
        slot["credits"] = round(slot["credits"] + b["remain"], 2)
        slot["count"] += 1
    return sorted(buckets.values(), key=lambda x: x["date"])


def ledger_path(base_dir=None, override=None):
    """账本文件路径；环境变量 SIGNMYBUDDY_LEDGER 可覆盖。"""
    if override:
        return override
    env = os.environ.get("SIGNMYBUDDY_LEDGER")
    if env:
        return env
    base = base_dir or os.getcwd()
    return os.path.join(base, DEFAULT_LEDGER)


def append_ledger(path, record):
    """追加一条账本记录（JSONL）。失败不抛——记账不该影响签到主流程。"""
    try:
        line = json.dumps(record, ensure_ascii=False, sort_keys=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        return True
    except OSError:
        return False


def build_ledger_record(summary, batches, trigger="manual"):
    """构造一条可追加的账本记录：总量 + 当天到期分布 + 最近到期项。"""
    soonest = summary.get("soonest")
    return {
        "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "trigger": trigger,
        "total_remaining": summary["total_remaining"],
        "batch_count": summary["batch_count"],
        "expiring_soon_total": summary["expiring_total"],
        "soonest_expires_at": soonest["expires_at"] if soonest else None,
        "soonest_remain": soonest["remain"] if soonest else None,
        "by_date": group_by_expiry(batches),
    }


def format_report(summary, batches, warn_days=EXPIRY_WARN_DAYS):
    """把汇总渲染成人能读的多行文本（含即将过期提示）。"""
    lines = []
    lines.append("当前余额：%s 积分（共 %d 个批次）"
                 % (summary["total_remaining"], summary["batch_count"]))

    soonest = summary.get("soonest")
    if soonest:
        lines.append("最早到期：%s 积分于 %s 过期"
                     % (_fmt_num(soonest["remain"]), soonest["expires_at"] or "未知"))

    expiring = summary.get("expiring_soon") or []
    if expiring:
        lines.append("")
        lines.append("⚠ %d 天内到期（共 %s 积分）："
                     % (warn_days, summary["expiring_total"]))
        for b in expiring:
            lines.append("   %s 积分  到期 %s（剩 %d 天）  %s"
                         % (_fmt_num(b["remain"]), b["expires_at"],
                            b["days_left"], b.get("reason") or b.get("source") or ""))

    buckets = group_by_expiry(batches)
    if buckets:
        lines.append("")
        lines.append("按到期日分布：")
        for slot in buckets[:12]:
            lines.append("   %s  %s 积分（%d 笔）"
                         % (slot["date"], _fmt_num(slot["credits"]), slot["count"]))
        if len(buckets) > 12:
            lines.append("   ... 另有 %d 个到期日" % (len(buckets) - 12))
    return "\n".join(lines)
