"""运营记录在临时目录中运行，不访问真实资讯源或聊天平台。"""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from dailyhub import sources
from dailyhub.config import Config
from dailyhub.history import PAGE_SIZE, RETENTION, Fetch, History
from dailyhub.rss import RssSubscriptions
from dailyhub.scheduler import HubScheduler
from dailyhub.store import JsonStore
from dailyhub.subscription import SubscriptionStore

GROUP = "fake:GroupMessage:1234"
NEWS = sources.SOURCE_MAP["news60s"]


class TestHistory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = 1800000000
        self.history = History(self.root / "operations.sqlite3", lambda: self.now)
        self.cfg = Config({"src_news60s": {"enabled": True, "targets": [GROUP]}})
        self.send = AsyncMock(return_value=True)
        self.client = SimpleNamespace(
            fetch=AsyncMock(
                return_value={
                    "news": ["标题一", "资讯二"],
                    "date": "2026-12-28",
                    "ignored": "not-for-history",
                }
            )
        )
        self.scheduler = HubScheduler(
            cfg=self.cfg,
            srcs=sources,
            client=self.client,
            renderer=SimpleNamespace(
                render=AsyncMock(
                    return_value=[
                        {"type": "image_url", "value": "https://image.invalid/hidden"}
                    ]
                )
            ),
            subs=SubscriptionStore(self.cfg, sources.all_keys()),
            ai_daily=None,
            dedup_store=JsonStore(self.root / "dedup.json"),
            send_rendered=self.send,
            history=self.history,
        )

    def test_every_builtin_source_produces_searchable_text(self):
        examples = {
            "news60s": {"news": ["样例新闻"]},
            "ai": {"headlines": [{"title": "样例概览"}], "summary": "摘要"},
            "gold": {"metals": [{"name": "样例金价", "today_price": "100"}]},
            "game": [{"name": "样例新游", "released": "2026-12-01"}],
            "steam": {
                "mode": "hot",
                "scanned": 1,
                "items": [
                    {
                        "name": "样例优惠",
                        "price": 990,
                        "base": 9900,
                        "discount": 90,
                        "tag": "new",
                        "low": 990,
                        "url": "https://example.org/hidden",
                    }
                ],
            },
            "bangumi": [{"name_cn": "样例番剧"}],
            "epic": [{"title": "样例喜加一", "is_free_now": True}],
        }
        for source in sources.SOURCES:
            with self.subTest(source=source.key):
                raw = examples.get(
                    source.key,
                    [{"title": "样例资讯", "link": "https://example.org/hidden"}],
                )
                entry = Fetch(source.name, "command")
                entry.builtin(source, raw, 15)
                self.assertEqual(entry.status, "ok")
                self.assertIn("样例", entry.body)
                self.assertNotIn("hidden", entry.body)
        entry = Fetch("AI 日报", "tool")
        entry.builtin(sources.SOURCE_MAP["ai"], {"title": "仅有标题"}, 15)
        self.assertEqual(entry.body, "仅有标题")

    async def test_cutoff_and_restart_keep_only_still_used_content(self):
        entry = Fetch("测试", "command", "ok", "", "重复的内容")
        await self.history.write(entry, Fetch("旧记录", "tool", "ok", "", "过期文本"))
        self.now += 1
        await self.history.write(entry)
        self.now += RETENTION - 2
        self.assertEqual((await self.history.query({}))["total"], 3)
        self.now += 1
        fresh = History(self.history.path, lambda: self.now)
        data = await fresh.query({})
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["names"], ["测试"])
        self.assertEqual(data["rows"][0]["body"], "重复的内容")
        with closing(sqlite3.connect(fresh.path)) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM content").fetchone()[0], 1
            )
        self.now += 1
        self.assertEqual((await fresh.query({}))["total"], 0)
        with closing(sqlite3.connect(fresh.path)) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM content").fetchone()[0], 0
            )

    async def test_search_counts_pages_and_literal_special_characters(self):
        await self.history.write(
            *(
                Fetch("日报", "command", "ok", "", f"条目 {n}")
                for n in range(PAGE_SIZE + 1)
            )
        )
        await self.history.write(
            Fetch("订阅", "rss", "error", "超时"),
            Fetch("日报", "tool", "empty", "测试空结果"),
        )
        first = await self.history.query({"name": "日报", "origin": "command"})
        self.assertEqual(first["pages"], 2)
        self.assertEqual(len(first["rows"]), PAGE_SIZE)
        self.assertEqual(first["rows"][0]["body"], f"条目 {PAGE_SIZE}")
        last = await self.history.query({"status": "ok", "page": 9999})
        self.assertEqual(last["rows"][0]["body"], "条目 0")
        self.assertEqual(last["counts"]["error"], 1)
        self.assertEqual((await self.history.query({"query": "超时"}))["total"], 1)
        self.assertEqual((await self.history.query({"query": "%_[]'"}))["total"], 0)
        for bad in [
            {"status": "unknown"},
            {"origin": "invalid"},
            {"page": False},
            {"page": 0},
            {"query": 123},
            {"query": "x" * 101},
        ]:
            with self.assertRaises(ValueError):
                await self.history.query(bad)

    async def test_commands_tool_push_and_scheduled_dedup(self):
        await self.scheduler.get_one(NEWS)
        await self.scheduler.get_one(NEWS, origin="tool")
        self.assertEqual(await self.scheduler.push_source(NEWS), 1)
        await self.scheduler._safe_push(NEWS)
        data = await self.history.query({})
        self.assertEqual(
            [r["origin"] for r in data["rows"]],
            ["scheduled", "push", "tool", "command"],
        )
        self.assertEqual(data["rows"][0]["status"], "unchanged")
        self.assertIn("1 / 1", data["rows"][1]["note"])
        self.assertEqual(data["counts"]["ok"], 3)
        text = json.dumps(data, ensure_ascii=False)
        self.assertIn("资讯二", text)
        for secret in (GROUP, "not-for-history", "image.invalid"):
            self.assertNotIn(secret, text)
        self.assertEqual(self.send.await_count, 1)
        self.cfg.raw["src_news60s"]["enabled"] = False
        await self.scheduler.get_one(NEWS)
        self.assertEqual((await self.history.query({}))["total"], 4)

    async def test_returned_failure_exception_empty_and_no_recipient(self):
        self.client.fetch.side_effect = [None, TimeoutError("secret diagnostic"), []]
        await self.scheduler.get_one(NEWS)
        with self.assertRaises(TimeoutError):
            await self.scheduler.get_one(NEWS)
        await self.scheduler.get_one(NEWS)
        self.cfg.raw["paused_targets"] = [GROUP]
        self.assertEqual(await self.scheduler.push_source(NEWS), 0)
        data = await self.history.query({})
        self.assertEqual(
            data["counts"], {"error": 2, "empty": 1, "ok": 0, "unchanged": 0}
        )
        self.assertNotIn("secret diagnostic", str(data))

    async def test_rss_baseline_changes_filters_no_update_timeout_and_no_extra_send(
        self,
    ):
        rss = RssSubscriptions(
            JsonStore(self.root / "rss.json"),
            None,
            self.send,
            cfg=self.cfg,
            platform=lambda: "",
            history=self.history,
        )
        await rss.add("订阅", "https://example.org/rss?token=private-token", GROUP)
        await rss.set_filter("订阅", "keywords", ["关键词"], GROUP)
        old = {
            "id": "0",
            "title": "原有条目",
            "summary": "旧摘要",
            "link": "https://example.org/0",
        }
        item = {**old, "id": "1", "title": "关键词命中", "summary": "新文章摘要"}
        other = {**old, "id": "2", "title": "其他内容", "summary": "未匹配"}
        rss._fetch = AsyncMock(
            side_effect=[
                ("订阅", [old]),
                ("订阅", [item, other, old]),
                ("订阅", [item, other, old]),
                TimeoutError("private-token"),
            ]
        )
        for _ in range(4):
            await rss.poll_once()
        data = await self.history.query({"origin": "rss"})
        self.assertEqual(
            [r["status"] for r in data["rows"]], ["error", "unchanged", "ok", "ok"]
        )
        self.assertIn("首次读取", data["rows"][-1]["note"])
        new = data["rows"][2]
        self.assertIn("新增 2 篇", new["note"])
        self.assertIn("队列 1 条", new["note"])
        self.assertIn("新文章摘要", new["body"])
        self.assertIn("其他内容", new["body"])
        self.assertNotIn("原有条目", new["body"])
        self.send.assert_awaited_once()
        self.assertNotIn("private-token", str(data))
        self.assertNotIn(GROUP, str(data))

    async def test_concurrent_recording_is_bounded_and_scrubbed(self):
        await asyncio.gather(
            *(
                self.history.write(
                    Fetch(
                        "示例",
                        "command",
                        "ok",
                        "",
                        "标题 https://example.org/api?key=secret token=protected "
                        + "样" * 30000,
                    )
                )
                for _ in range(12)
            )
        )
        data = await self.history.query({})
        self.assertEqual(data["total"], 12)
        self.assertLess(len(data["rows"][0]["body"]), 24100)
        self.assertNotIn("secret", str(data))
        self.assertNotIn("protected", str(data))
        with closing(sqlite3.connect(self.history.path)) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM content").fetchone()[0], 1
            )

    async def test_unwritable_storage_does_not_prevent_delivery(self):
        self.history.path = self.root
        self.assertEqual(await self.scheduler.push_source(NEWS), 1)
        self.send.assert_awaited_once()
        with self.assertRaises(ValueError):
            await self.history.query({})


if __name__ == "__main__":
    unittest.main()
