import sys
import unittest
from datetime import datetime
from http.client import RemoteDisconnected
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import main  # noqa: E402


class NetworkTests(unittest.TestCase):
    def test_network_disconnect_becomes_a_retryable_data_error(self):
        with patch.object(main, "urlopen", side_effect=RemoteDisconnected("source closed connection")):
            with self.assertRaises(main.DataSourceError):
                main.request_text("https://example.test/page", retries=1)


class TiantianParserTests(unittest.TestCase):
    def test_paused_page_wins_over_a_displayed_historical_limit(self):
        page = """
        <table><tr><td>申购状态</td><td>暂停申购</td><td>定投状态</td><td>不支持</td></tr></table>
        <table><tr><td>日累计申购限额</td><td>100.00元</td></tr></table>
        """
        status, limit, dca_status, note = main.parse_tiantian_page(page)
        self.assertEqual(status, "suspended")
        self.assertEqual(limit, "¥100")
        self.assertEqual(dca_status, "不可定投")
        self.assertIn("当前已暂停申购", note)
        state = main.FundState("015299", "华夏测试A", status, limit, dca_status, "天天基金", None, "", "公开交易页", note)
        self.assertEqual(main.display_limit(state), "—")

    def test_limited_page_extracts_channel_quota_and_dca_status(self):
        page = """
        <table><tr><td class="th">申购状态</td><td class="w135">限大额</td>
        <td class="th">定投状态</td><td class="w135">支持</td></tr>
        <tr><td>日累计申购限额</td><td>10.00元</td></tr></table>
        """
        status, limit, dca_status, note = main.parse_tiantian_page(page)
        self.assertEqual((status, limit, dca_status, note), ("limited", "¥10", "可定投", None))

    def test_open_page_without_cap_is_unlimited(self):
        page = """
        <table><tr><td>申购状态</td><td>开放申购</td><td>定投状态</td><td>支持</td></tr>
        <tr><td>日累计申购限额</td><td>无限额</td></tr></table>
        """
        status, limit, dca_status, _note = main.parse_tiantian_page(page)
        state = main.FundState("000001", "测试基金", status, limit, dca_status, "天天基金", None, "", "公开交易页")
        self.assertEqual(status, "open")
        self.assertEqual(main.display_limit(state), "无限额")


class AnnouncementReferenceTests(unittest.TestCase):
    def test_direct_only_notice_is_not_used_as_channel_cross_check(self):
        self.assertTrue(main.is_direct_only_reference("关于在基金管理人直销电子交易平台暂停申购业务的公告"))
        self.assertFalse(main.is_direct_only_reference("关于暂停各销售机构申购业务的公告"))

    def test_full_pause_and_large_purchase_limit_are_distinguished(self):
        self.assertEqual(main.status_from_reference_title("关于暂停申购及定期定额投资业务的公告"), "suspended")
        self.assertEqual(main.status_from_reference_title("关于调整大额申购及定期定额投资业务的公告"), "limited")


class DiscoveryTests(unittest.TestCase):
    def test_discovery_keeps_overseas_fund_without_qdii_label_and_excludes_etf(self):
        settings = {
            "sources": {"fund_code_table": {"url": "https://example.test/funds", "referer": "https://example.test/"}},
            "universe": {"name_pattern": "(?:纳斯达克|纳指)100", "exclude_codes": [], "pinned_funds": []},
            "safety": {"min_fund_count": 1},
        }
        source = '''var r = [
          ["000834","dc","大成纳斯达克100ETF联接(QDII)A","指数型-海外股票","dc"],
          ["160213","gt","国泰纳斯达克100指数","指数型-海外股票","gt"],
          ["021778","gf","广发纳指100ETF联接(QDII)人民币F","指数型-海外股票","gf"],
          ["513300","hx","华夏纳斯达克100ETF(QDII)","指数型-海外股票","hx"],
          ["000001","x","普通基金","混合型-偏股","x"]
        ];'''
        with patch.object(main, "request_text", return_value=source):
            funds = main.discover_funds(settings)
        self.assertEqual(
            {item.code: item.name for item in funds},
            {
                "000834": "大成纳斯达克100ETF联接(QDII)A",
                "160213": "国泰纳斯达克100指数",
                "021778": "广发纳指100ETF联接(QDII)人民币F",
            },
        )

    def test_discovery_fails_closed_if_a_required_fund_disappears(self):
        settings = {
            "sources": {"fund_code_table": {"url": "https://example.test/funds", "referer": "https://example.test/"}},
            "universe": {
                "name_pattern": "(?:纳斯达克|纳指)100",
                "exclude_codes": [],
                "pinned_funds": [],
                "required_codes": ["160213"],
            },
            "safety": {"min_fund_count": 1},
        }
        source = 'var r = [["000834","dc","大成纳斯达克100ETF联接(QDII)A","指数型-海外股票","dc"]];'
        with patch.object(main, "request_text", return_value=source):
            with self.assertRaisesRegex(main.DataSourceError, "160213"):
                main.discover_funds(settings)


class SnapshotAndPresentationTests(unittest.TestCase):
    def test_status_and_dca_changes_are_detected(self):
        before = main.FundState("000834", "测试基金", "limited", "¥10", "可定投", "天天基金", None, "", "公开交易页")
        after = main.FundState("000834", "测试基金", "suspended", "¥10", "不可定投", "天天基金", None, "", "公开交易页")
        change = main.compare_snapshots([before], [after])[0]
        self.assertEqual(change.kind, "status")
        self.assertEqual(main.change_label(change), "限额申购 → 暂停申购")

    def test_message_names_only_the_verified_channel(self):
        state = main.FundState("000834", "测试<script>", "limited", "¥10", "可定投", "天天基金", None, "", "公开交易页")
        title, body = main.build_message_html(
            [state], [], datetime(2026, 8, 29, 8, 37, tzinfo=main.BEIJING), is_digest=True, initial=False
        )
        self.assertEqual(title, "天天基金纳指100｜每日汇总")
        self.assertIn("天天基金", body)
        self.assertIn("天天基金单日申购上限", body)
        self.assertIn("不是支付宝/蚂蚁基金", body)
        self.assertIn("该金额不是支付宝/蚂蚁基金、理财通或其他平台", body)
        self.assertIn("测试&lt;script&gt;", body)
        self.assertNotIn("测试<script>", body)

    def test_display_sorts_dca_funds_by_daily_limit_descending(self):
        states = [
            main.FundState("000001", "低额基金A", "limited", "¥5", "可定投", "天天基金", None, "", "公开交易页"),
            main.FundState("000002", "暂停基金A", "suspended", "¥500", "不可定投", "天天基金", None, "", "公开交易页"),
            main.FundState("000003", "高额基金A", "limited", "¥50", "可定投", "天天基金", None, "", "公开交易页"),
            main.FundState("000004", "无限额基金A", "open", None, "可定投", "天天基金", None, "", "公开交易页"),
            main.FundState("000005", "不可定投基金A", "limited", "¥100", "不可定投", "天天基金", None, "", "公开交易页"),
        ]
        grouped = main.group_for_display(states)
        self.assertEqual([members[0].code for _name, members in grouped], ["000004", "000003", "000001", "000005", "000002"])

    def test_reference_conflict_is_explicit_without_overriding_channel_state(self):
        state = main.FundState(
            "015299", "华夏测试", "suspended", "¥100", "不可定投", "天天基金", None, "", "公开交易页",
            reference_status="limited", reference_title="旧的限额公告"
        )
        self.assertTrue(main.has_reference_conflict(state))
        self.assertEqual(main.reference_label(state), "公告有差异")
        self.assertEqual(main.display_limit(state), "—")



class PushLayoutTests(unittest.TestCase):
    now = datetime(2026, 12, 15, 9, tzinfo=main.BEIJING)

    def state(self, i, *, extended=False):
        return main.FundState(
            f"{900000 + i}", f"第{i}只纳指基金<&>" + (" 渠道说明" * 45 if extended else ""),
            "suspended" if i % 3 == 0 else "limited", "¥157", "可定投", "天天基金",
            None, "", "公开交易页", note="保留核验说明<&>" * (18 if extended else 1),
            reference_status="open",
        )

    def test_historical_snapshot_keeps_each_share_visible(self):
        saved = main.load_json(main.STATE_PATH, {})
        states = [main.deserialise_state(item) for item in saved["funds"]]
        parts = main.build_push_messages(states, [], self.now, is_digest=True, initial=False)
        body = "".join(content for _, content in parts)
        self.assertTrue(all(len(content) <= main.PUSH_CONTENT_LIMIT for _, content in parts))
        for state in states:
            self.assertEqual(body.count(state.code), 1, state.code)
        self.assertIn("完整清单", body)
        self.assertIn("公告交叉核验", body)

    def test_compact_single_card_preserves_notes_and_all_changes(self):
        states = [self.state(i) for i in range(35)]
        changes = [main.Change(item.code, item.name, "limit", None, item) for item in states[:18]]
        _, full = main.build_full_message_html(states, changes, self.now, is_digest=True, initial=False)
        parts = main.build_push_messages(states, changes, self.now, is_digest=True, initial=False)
        self.assertGreater(len(full), main.PUSH_CONTENT_LIMIT)
        self.assertEqual(len(parts), 1)
        body = parts[0][1]
        self.assertLessEqual(len(body), main.PUSH_CONTENT_LIMIT)
        self.assertIn("保留核验说明&lt;&amp;&gt;", body)
        for i, state in enumerate(states):
            self.assertEqual(body.count(state.code), 2 if i < len(changes) else 1)

    def test_paginated_payloads_preserve_every_code_change_and_note(self):
        states = [self.state(i, extended=True) for i in range(96)]
        changes = [main.Change(item.code, item.name, "new", None, item) for item in states]
        parts = main.build_push_messages(states, changes, self.now, is_digest=True, initial=False)
        self.assertGreater(len(parts), 1)
        for number, (title, body) in enumerate(parts, 1):
            self.assertTrue(title.endswith(f"（{number}/{len(parts)}）"))
            self.assertIn(f"第 {number}/{len(parts)} 页", body)
            self.assertLessEqual(len(body), main.PUSH_CONTENT_LIMIT)
            self.assertIn("开放 0 · 限额 64 · 暂停 32 · 待核验 0", body)
            self.assertEqual(body.count("<tr"), body.count("</tr>"))
        joined = "".join(body for _, body in parts)
        for state in states:
            self.assertEqual(joined.count(state.code), 2)
        self.assertEqual(joined.count("保留核验说明&lt;&amp;&gt;" * 18), len(states))
        self.assertIn("—", joined)

    def test_push_failure_on_later_page_does_not_advance_snapshot(self):
        states = [self.state(i, extended=True) for i in range(96)]
        saved = main.load_json(main.STATE_PATH, {})
        settings = main.load_json(main.CONFIG_PATH, {})
        with (
            patch.object(main, "load_json", side_effect=[settings, saved]),
            patch.object(main, "discover_funds", return_value=states),
            patch.object(main, "resolve_current_state", return_value=(states, [])),
            patch.object(main, "REPORT_PATH") as report,
            patch.object(main, "write_json") as write_state,
            patch.object(main.os, "getenv", return_value="not-a-real-token"),
            patch.object(main, "send_pushplus", side_effect=[None, main.DataSourceError("模拟第二页失败")]) as send,
        ):
            with self.assertRaisesRegex(main.DataSourceError, "模拟第二页失败"):
                main.run(dry_run=False, force_digest=True)
            self.assertEqual(send.call_count, 2)
            report.write_text.assert_called_once()
            write_state.assert_not_called()

    def test_oversized_individual_record_fails_before_sending(self):
        item = main.replace(self.state(1), note="甲" * main.PUSH_CONTENT_LIMIT)
        with self.assertRaisesRegex(RuntimeError, "单条"):
            main.build_push_messages([item], [], self.now, is_digest=True, initial=False)


if __name__ == "__main__":
    unittest.main()
