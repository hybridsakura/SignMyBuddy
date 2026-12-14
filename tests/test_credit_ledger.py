"""credit_ledger 的单元测试。

不联网：fetch_batches 通过注入假 post 驱动，验证字段映射与错误处理。
金额与时间断言用实测返回的真实字段形态（CycleCapacityRemainPrecise 等）。
"""

import datetime
import json
import os
import tempfile
import unittest

import credit_ledger as cl


def _sample_account(**over):
    """一条贴近服务端真实返回的批次记录。"""
    base = {
        "PackageCode": "TCACA_code_007_nzdH5h4Nl0",
        "PackageName": "Buddy AI个人国内运营裂变包",
        "CycleCapacitySizePrecise": "100",
        "CycleCapacityRemainPrecise": "100",
        "CycleCapacityUsedPrecise": "0",
        "CycleCapacitySize": 100,
        "CycleCapacityRemain": 100,
        "CapacityRemain": 0,
        "DeductionEndTime": 1797323918000,
        "ExpiredTime": "",
        "AccountAttributes": [
            {"Key": "grantSource", "Value": "daily_checkin", "Type": 3},
            {"Key": "grantReason", "Value": "Buddy 加油站签到", "Type": 0},
        ],
    }
    base.update(over)
    return base


def _summary_body(codes):
    return {"code": 0, "data": {"Packages": [{"PackageCode": c} for c in codes],
                                "TotalCredits": "100"}}


class NormalizeBatchTest(unittest.TestCase):
    def test_precise_field_wins_over_integer_field(self):
        """余额优先取 *Precise：整数位可能是 0 而精确位有小数值。"""
        batch = cl.normalize_batch(_sample_account(
            CycleCapacityRemainPrecise="2274.32000001",
            CycleCapacityRemain=0,
        ))
        self.assertEqual(batch["remain"], 2274.32)

    def test_falls_back_to_integer_when_precise_absent(self):
        batch = cl.normalize_batch(_sample_account(CycleCapacityRemainPrecise=""))
        self.assertEqual(batch["remain"], 100)

    def test_expiry_comes_from_deduction_end_not_cycle_end(self):
        """到期时间必须取 DeductionEndTime，不能取 CycleEndTime。

        CycleEndTime 是结算周期结尾（7 天），与积分有效期（30 天）不是一回事，
        用它会让用户以为积分几天后就过期。这里把两个字段设成不同值，断言取的是
        DeductionEndTime。
        """
        batch = cl.normalize_batch(_sample_account(
            DeductionEndTime=1797323918000,
            CycleEndTime="2026-12-15 16:38:38",
        ))
        expected = datetime.datetime.fromtimestamp(1797323918000 / 1000.0)
        self.assertEqual(batch["expires_at"], expected.strftime("%Y-%m-%d %H:%M"))
        # 换个明显不同的 CycleEndTime，确认它没被采信
        batch2 = cl.normalize_batch(_sample_account(
            DeductionEndTime=1797323918000,
            CycleEndTime="2026-12-08 00:00:00",
        ))
        self.assertEqual(batch2["expires_at"], expected.strftime("%Y-%m-%d %H:%M"))

    def test_empty_expired_time_is_ignored(self):
        """ExpiredTime 实测 36 个批次里只有 1 个有值，不可作为到期依据。"""
        batch = cl.normalize_batch(_sample_account(ExpiredTime="2026-12-14 08:51:05"))
        expected = datetime.datetime.fromtimestamp(1797323918000 / 1000.0)
        self.assertEqual(batch["expires_at"], expected.strftime("%Y-%m-%d %H:%M"))

    def test_grant_source_extracted(self):
        batch = cl.normalize_batch(_sample_account())
        self.assertEqual(batch["source"], "daily_checkin")
        self.assertEqual(batch["reason"], "Buddy 加油站签到")

    def test_missing_attributes_do_not_crash(self):
        batch = cl.normalize_batch(_sample_account(AccountAttributes=None))
        self.assertIsNone(batch["source"])
        self.assertIsNone(batch["reason"])


class FetchBatchesTest(unittest.TestCase):
    def _post_factory(self, summary_codes, free_accounts, paid_accounts=None,
                      summary_code=200, free_code=200):
        calls = []

        def fake_post(url, headers, payload=None, retry=False):
            calls.append(url)
            if url.endswith("/get-user-resource-summary"):
                return summary_code, _summary_body(summary_codes)
            if url.endswith("/get-user-resource-free-packages"):
                return free_code, {"code": 0, "data": {"Accounts": free_accounts}}
            if url.endswith("/get-user-resource-paid-packages"):
                return 200, {"code": 0, "data": {"Accounts": paid_accounts or []}}
            return 404, {}

        return fake_post, calls

    def test_happy_path_sends_package_codes_and_page_size(self):
        captured = {}

        def spy_post(url, headers, payload=None, retry=False):
            if url.endswith("/get-user-resource-summary"):
                return 200, _summary_body(["PKG1"])
            captured["payload"] = payload
            if url.endswith("free-packages"):
                return 200, {"code": 0, "data": {"Accounts": [_sample_account()]}}
            # 真实环境里体验版付费包是空的；这里照实模拟
            return 200, {"code": 0, "data": {"Accounts": []}}

        batches, err = cl.fetch_batches(spy_post, {}, "https://x")
        self.assertIsNone(err)
        self.assertEqual(len(batches), 1)
        self.assertEqual(captured["payload"]["PackageCodes"], ["PKG1"])
        self.assertGreaterEqual(captured["payload"]["PageSize"], 1)

    def test_no_packages_returns_empty_without_error(self):
        """账号还没有任何积分包时，是空而不是失败。"""
        post, _ = self._post_factory([], [])
        batches, err = cl.fetch_batches(post, {}, "https://x")
        self.assertEqual(batches, [])
        self.assertIsNone(err)

    def test_summary_failure_reports_error(self):
        post, _ = self._post_factory(["PKG1"], [], summary_code=500)
        batches, err = cl.fetch_batches(post, {}, "https://x")
        self.assertEqual(batches, [])
        self.assertIn("500", err)

    def test_paid_package_failure_does_not_kill_free_packages(self):
        """付费包失败（体验版常见）不能让整次查询失败。"""
        def post(url, headers, payload=None, retry=False):
            if url.endswith("summary"):
                return 200, _summary_body(["PKG1"])
            if url.endswith("free-packages"):
                return 200, {"code": 0, "data": {"Accounts": [_sample_account()]}}
            return 500, {}

        batches, err = cl.fetch_batches(post, {}, "https://x")
        self.assertIsNone(err)
        self.assertEqual(len(batches), 1)


class SummarizeTest(unittest.TestCase):
    def _batch(self, remain, ts):
        return {"remain": remain, "expires_ts": ts,
                "expires_at": datetime.datetime.fromtimestamp(ts / 1000.0).strftime("%Y-%m-%d %H:%M"),
                "reason": "test", "source": "test"}

    def test_total_excludes_spent_batches(self):
        now = datetime.datetime(2026, 1, 1, 12, 0)
        far = int(datetime.datetime(2026, 2, 1).timestamp() * 1000)
        batches = [self._batch(100, far), self._batch(0, far), self._batch(5.32, far)]
        s = cl.summarize(batches, now=now)
        self.assertEqual(s["total_remaining"], 105.32)
        self.assertEqual(s["batch_count"], 2)

    def test_soonest_is_earliest_expiry(self):
        now = datetime.datetime(2026, 1, 1, 12, 0)
        near = int(datetime.datetime(2026, 1, 3).timestamp() * 1000)
        far = int(datetime.datetime(2026, 2, 1).timestamp() * 1000)
        batches = [self._batch(50, far), self._batch(100, near)]
        s = cl.summarize(batches, now=now)
        self.assertEqual(s["soonest"]["remain"], 100)

    def test_expiring_soon_respects_warn_window(self):
        now = datetime.datetime(2026, 1, 1, 12, 0)
        d2 = int(datetime.datetime(2026, 1, 3, 12).timestamp() * 1000)
        d10 = int(datetime.datetime(2026, 1, 11, 12).timestamp() * 1000)
        batches = [self._batch(8.32, d2), self._batch(100, d10)]
        s = cl.summarize(batches, warn_days=3, now=now)
        self.assertEqual(len(s["expiring_soon"]), 1)
        self.assertEqual(s["expiring_soon"][0]["remain"], 8.32)
        self.assertEqual(s["expiring_total"], 8.32)

    def test_no_expiring_returns_empty_list(self):
        now = datetime.datetime(2026, 1, 1)
        far = int(datetime.datetime(2026, 6, 1).timestamp() * 1000)
        s = cl.summarize([self._batch(100, far)], warn_days=3, now=now)
        self.assertEqual(s["expiring_soon"], [])
        self.assertEqual(s["expiring_total"], 0)


class GroupByExpiryTest(unittest.TestCase):
    def test_groups_same_day_and_sums(self):
        batches = [
            {"remain": 100, "expires_at": "2026-12-16 08:37", "expires_ts": 1},
            {"remain": 10, "expires_at": "2026-12-16 05:00", "expires_ts": 1},
            {"remain": 5, "expires_at": "2026-12-17 05:00", "expires_ts": 2},
        ]
        out = cl.group_by_expiry(batches)
        self.assertEqual(out[0]["date"], "2026-12-16")
        self.assertEqual(out[0]["credits"], 110.0)
        self.assertEqual(out[0]["count"], 2)

    def test_spent_batches_are_skipped(self):
        out = cl.group_by_expiry([{"remain": 0, "expires_at": "2026-12-16 08:37"}])
        self.assertEqual(out, [])

    def test_unlabelled_expiry_bucket(self):
        out = cl.group_by_expiry([{"remain": 3, "expires_at": None}])
        self.assertEqual(out[0]["date"], "未标注到期")


class LedgerTest(unittest.TestCase):
    def test_append_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ledger.jsonl")
            summary = {"total_remaining": 100, "batch_count": 1,
                       "expiring_total": 0, "soonest": None}
            rec = cl.build_ledger_record(summary, [], trigger="test")
            self.assertTrue(cl.append_ledger(path, rec))
            with open(path, encoding="utf-8") as f:
                back = json.loads(f.readline())
            self.assertEqual(back["total_remaining"], 100)
            self.assertEqual(back["trigger"], "test")

    def test_append_to_unwritable_path_returns_false(self):
        """记账失败不能抛异常打断签到主流程。"""
        ok = cl.append_ledger("Z:/no/such/dir/x.jsonl", {"a": 1})
        self.assertFalse(ok)

    def test_env_override_for_ledger_path(self):
        old = os.environ.get("SIGNMYBUDDY_LEDGER")
        try:
            os.environ["SIGNMYBUDDY_LEDGER"] = "/tmp/custom.jsonl"
            self.assertEqual(cl.ledger_path(), "/tmp/custom.jsonl")
        finally:
            if old is None:
                os.environ.pop("SIGNMYBUDDY_LEDGER", None)
            else:
                os.environ["SIGNMYBUDDY_LEDGER"] = old


class FormatReportTest(unittest.TestCase):
    def test_report_mentions_total_and_expiring(self):
        now = datetime.datetime(2026, 1, 1, 12, 0)
        soon = int(datetime.datetime(2026, 1, 3, 12).timestamp() * 1000)
        batches = [{"remain": 8.32, "expires_ts": soon,
                    "expires_at": "2026-01-03 12:00", "reason": "成长计划奖励",
                    "source": "growth_travel"}]
        s = cl.summarize(batches, warn_days=3, now=now)
        text = cl.format_report(s, batches, warn_days=3)
        self.assertIn("8.32", text)
        self.assertIn("到期", text)


if __name__ == "__main__":
    unittest.main()


class RecordSnapshotContractTest(unittest.TestCase):
    """_record_balance_snapshot 的三态契约。

    在 signin.py 里做，但断言的是判据本身：「skipped」与「failed」必须可区分，
    否则排查时无法判断「本来就不该记」还是「该记却没记成」。
    """

    def test_returns_distinct_states_not_bool(self):
        import inspect
        import signin
        src = inspect.getsource(signin._record_balance_snapshot)
        self.assertIn('"written"', src)
        self.assertIn('"skipped"', src)
        self.assertIn('"failed"', src)

    def test_failure_is_swallowed(self):
        """记账异常不能冒出到签到主流程。"""
        import signin
        # 用必然失败的 post：返回 500
        def bad_post(url, headers, payload=None, retry=False):
            return 500, {}
        out = signin._record_balance_snapshot(bad_post, {}, "https://x")
        self.assertEqual(out, "failed")
