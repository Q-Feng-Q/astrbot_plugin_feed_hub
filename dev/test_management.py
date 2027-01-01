"""管理页回归测试。只使用临时存储、固定新闻和模拟的消息平台。"""

import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from dailyhub import sources
from dailyhub.actions import Actions, probe_feed
from dailyhub.config import Config
from dailyhub.history import RETENTION, Fetch, History
from dailyhub.panel import SCHEMA, Panel, settings
from dailyhub.rss import RssSubscriptions
from dailyhub.scheduler import HubScheduler
from dailyhub.store import JsonStore
from dailyhub.subscription import SubscriptionStore

GROUP = "qq:GroupMessage:100"
FRIEND = "qq:FriendMessage:100"
NEWS = sources.SOURCE_MAP["news60s"]
OWNER = "operator"


class ManagementCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.now = int(datetime(2026, 12, 10, 12).timestamp())
        self.history = History(root / "operations.sqlite3", lambda: self.now)
        self.store = JsonStore(root / "rss.json")
        self.raw = deepcopy(settings(SCHEMA, {}))
        self.raw.update(group_platform="qq", shortlink_api_key="original")
        self.raw["src_news60s"]["targets"] = [GROUP]
        self.raw["src_game"]["rawg_api_key"] = "private"
        self.cfg = Config(self.raw)
        self.send = AsyncMock(return_value=True)
        self.subs = SubscriptionStore(self.cfg, sources.all_keys(), lambda: "qq")
        self.rss = RssSubscriptions(
            self.store,
            None,
            self.send,
            cfg=self.cfg,
            platform=lambda: "qq",
            history=self.history,
        )
        await self.rss.add("Weekly", "https://feed.invalid/rss", FRIEND)
        self.story = {
            "id": "1",
            "title": "第一篇",
            "summary": "摘要",
            "link": "https://feed.invalid/post?token=hidden",
        }
        self.rss._fetch = AsyncMock(return_value=("周刊", [self.story]))
        self.parts = [
            {"type": "image_url", "value": "https://image.invalid/news"},
            {"type": "text", "value": "第一条头条"},
        ]
        renderer = SimpleNamespace(render=AsyncMock(return_value=self.parts))
        self.scheduler = HubScheduler(
            cfg=self.cfg,
            srcs=sources,
            client=None,
            renderer=renderer,
            subs=self.subs,
            ai_daily=None,
            dedup_store=JsonStore(root / "dedup.json"),
            send_rendered=self.send,
            history=self.history,
        )
        self.scheduler.fetch_raw = AsyncMock(
            return_value={"news": ["第一条头条"], "date": "2026-12-10"}
        )
        self.plugin = SimpleNamespace(
            config=self.raw,
            cfg=self.cfg,
            context=SimpleNamespace(),
            rss=self.rss,
            subs=self.subs,
            history=self.history,
            scheduler=self.scheduler,
            renderer=renderer,
            apply_settings=Mock(),
            _send_rendered=self.send,
            _platform=lambda: "qq",
        )
        self.panel = Panel(self.plugin)
        self.actions = Actions(self.plugin)

    async def snapshot(self):
        return deepcopy(self.panel.snapshot(await self.store.read()))

    async def undo(self, view, user=OWNER):
        return await self.panel.undo(
            {"revision": view["revision"], "token": view["undo_token"]}, user
        )


class TestManagement(ManagementCase):
    async def test_secret_presence_and_whitespace_match_fetch(self):
        view = await self.snapshot()
        self.assertIsNone(view["config"]["shortlink_api_key"])
        self.assertIsNone(view["config"]["src_game"]["rawg_api_key"])
        for value in ("", "   ", None):
            self.raw["src_game"]["rawg_api_key"] = value
            self.raw["shortlink_api_key"] = value
            config = (await self.snapshot())["config"]
            self.assertEqual(config["shortlink_api_key"], "")
            self.assertEqual(config["src_game"]["rawg_api_key"], "")
            self.assertEqual(self.cfg.rawg_key, "")
        self.raw["src_game"]["rawg_api_key"] = "  test-only  "
        self.assertEqual(self.cfg.rawg_key, "test-only")
        self.assertIsNone((await self.snapshot())["config"]["src_game"]["rawg_api_key"])

    async def test_setup_model_status_uses_metadata_without_generation(self):
        context = self.plugin.context
        chat = SimpleNamespace(
            meta=lambda: SimpleNamespace(id="test-chat"), text_chat=AsyncMock()
        )
        context.get_all_providers = lambda: [chat, chat]
        context.get_using_provider = lambda: chat
        view = await self.snapshot()
        self.assertEqual(view["providers"], ["test-chat"])
        self.assertEqual(view["provider_status"], {"listed": True, "default": True})
        chat.text_chat.assert_not_called()
        context.get_using_provider = lambda: None
        self.assertIs((await self.snapshot())["provider_status"]["default"], False)
        context.get_using_provider = Mock(side_effect=ValueError("bad model"))
        self.assertIs((await self.snapshot())["provider_status"]["default"], False)

    async def test_setup_unknown_model_list_is_not_missing(self):
        context = self.plugin.context
        unknown = {"listed": False, "default": None}
        self.assertEqual((await self.snapshot())["provider_status"], unknown)
        context.get_all_providers = Mock(side_effect=RuntimeError("starting"))
        context.get_using_provider = Mock(side_effect=RuntimeError("starting"))
        self.assertEqual((await self.snapshot())["provider_status"], unknown)
        chat = SimpleNamespace(meta=lambda: SimpleNamespace(id="found"))
        context.get_all_providers = lambda: [chat, object()]
        view = await self.snapshot()
        self.assertEqual(view["provider_status"], unknown)
        self.assertEqual(view["providers"], ["found"])
        context.get_all_providers = list
        self.assertEqual(
            (await self.snapshot())["provider_status"],
            {"listed": True, "default": False},
        )

    async def test_save_undo_does_not_rewind_poll_or_publish_keys(self):
        view = await self.snapshot()
        view["config"]["shortlink_api_key"] = "replacement"
        view["config"]["src_game"]["rawg_api_key"] = ""
        view["config"]["src_ai"]["schedule"] = "15 8 * * 1,3,6"
        result = await self.panel.save(view, OWNER)
        self.plugin.apply_settings.assert_called_once_with(refresh_rss=False)
        self.assertEqual(self.raw["src_ai"]["schedule"], "15 8 * * 1,3,6")
        self.assertIsNone(result["config"]["shortlink_api_key"])
        self.assertNotIn("replacement", str(result))
        with self.assertRaises(ValueError):
            await self.undo(result, "other")
        await self.rss.poll_once()
        restored = await self.undo(result)
        self.assertEqual(restored["revision"], view["revision"])
        self.assertEqual(self.raw["shortlink_api_key"], "original")
        self.assertEqual(self.raw["src_game"]["rawg_api_key"], "private")
        self.assertEqual((await self.store.read())["feeds"]["weekly"]["seen"], ["1"])
        with self.assertRaises(ValueError):
            await self.undo(result)

    async def test_preferences_follow_rename_preserve_queue_and_snapshot(self):
        old = await self.snapshot()
        plans = [{"name": "编辑部", "items": ["src_ai", "rss:weekly"]}]
        saved = await self.panel.preferences(
            {"revision": old["revision"], "plans": plans, "pinned": ["100", GROUP]},
            OWNER,
        )
        self.assertEqual(saved["ui"], {"plans": plans, "pinned": [GROUP]})
        self.assertEqual(saved["config"], old["config"])
        with self.assertRaises(ValueError):
            await self.panel.save(old, OWNER)
        await self.store.edit(
            lambda data: data.update(
                pending=[{"id": "old", "key": "weekly", "umo": FRIEND, "attempts": 1}]
            )
        )
        saved["feeds"][0]["name"] = "Brief"
        renamed = await self.panel.save(saved, OWNER)
        self.assertEqual(renamed["ui"]["plans"][0]["items"], ["src_ai", "rss:brief"])
        self.assertEqual((await self.store.read())["pending"][0]["key"], "brief")
        await self.store.edit(lambda data: data["pending"][0].update(attempts=3))
        restored = await self.undo(renamed)
        self.assertEqual(restored["ui"], saved["ui"])
        self.assertEqual((await self.store.read())["pending"][0]["attempts"], 3)
        restored["feeds"][0]["url"] = "https://other.invalid/feed"
        changed = await self.panel.save(restored, OWNER)
        self.assertEqual(changed["ui"], saved["ui"])
        self.assertEqual(changed["pending"], 0)
        restored = await self.undo(changed)
        self.assertEqual(restored["pending"], 1)
        restored["feeds"] = []
        deleted = await self.panel.save(restored, OWNER)
        self.assertEqual(deleted["ui"]["plans"][0]["items"], ["src_ai"])
        self.assertEqual((await self.undo(deleted))["ui"], saved["ui"])

    async def test_reject_duplicate_or_unknown_plans_and_bad_cron(self):
        view = await self.snapshot()
        plan = {"name": "My", "items": ["src_ai"]}
        for plans in [
            [plan, dict(plan, name="my")],
            [dict(plan, items=[])],
            [dict(plan, items=["rss:missing"])],
            [dict(plan, name=" ")],
        ]:
            with self.assertRaises(ValueError):
                await self.panel.preferences(
                    {"revision": view["revision"], "plans": plans}, OWNER
                )
        view["config"]["src_ai"]["schedule"] = "93 27 * * *"
        with self.assertRaises(ValueError):
            await self.panel.save(view, OWNER)
        self.assertEqual((await self.snapshot())["revision"], view["revision"])
        self.plugin.apply_settings.assert_not_called()

    async def test_timetable_inheritance_intervals_manual_and_pause(self):
        for key in ("ai", "epic", "itnews", "ithome", "gold"):
            self.raw["src_" + key]["targets"] = [GROUP]
        self.raw["src_ithome"]["enabled"] = False
        self.raw["src_itnews"]["schedule"] = "0 */6 * * *"
        self.raw["src_gold"]["schedule"] = "off"
        self.raw["daily_push_time"] = "23:59"
        self.raw["paused_targets"] = [GROUP]
        await self.rss.add("Weekly", "https://feed.invalid/rss", GROUP)
        plan = await self.actions.dispatch(
            {"action": "timetable", "target": "100"}, OWNER
        )
        self.assertFalse(plan["enabled"])
        times = {t["clock"]: t["names"] for t in plan["times"]}
        self.assertEqual(
            set(times), {"00:00", "00:01", "06:00", "12:00", "18:00", "23:59"}
        )
        self.assertIn(sources.SOURCE_MAP["ai"].name, times["00:00"])
        self.assertEqual(
            {entry["plan"] for entry in plan["other"]},
            {"来源已关闭", "仅手动", "RSS 有更新时"},
        )
        self.send.assert_not_awaited()
        self.scheduler.fetch_raw.assert_not_awaited()

    async def test_preview_isolated_until_confirmation_and_single_use(self):
        preview = await self.actions.dispatch(
            {"action": "preview", "source": "src_news60s"}, OWNER
        )
        self.assertEqual(preview["parts"], self.parts)
        token = preview["token"]
        send = {
            "action": "send_preview",
            "token": token,
            "confirm": True,
            "target": FRIEND,
        }
        for invalid in (
            dict(send, confirm=False),
            dict(send, target=[GROUP]),
            dict(send, target=GROUP + "," + FRIEND),
            dict(send, target=""),
        ):
            with self.assertRaises(ValueError):
                await self.actions.dispatch(invalid, OWNER)
        with self.assertRaises(ValueError):
            await self.actions.dispatch(send, "other")
        self.raw["paused_targets"] = [FRIEND]
        with self.assertRaises(ValueError):
            await self.actions.dispatch(send, OWNER)
        self.raw.update(paused_targets=[], push_enabled=False)
        with self.assertRaises(ValueError):
            await self.actions.dispatch(send, OWNER)
        self.send.assert_not_awaited()
        self.raw["push_enabled"] = True
        result = await asyncio.gather(
            *(self.actions.dispatch(send, OWNER) for _ in range(2)),
            return_exceptions=True,
        )
        self.assertEqual(result.count({"sent": True}), 1)
        self.send.assert_awaited_once_with(FRIEND, self.parts)
        self.assertEqual(self.subs.list_for_umo(FRIEND), [])
        self.assertEqual((await self.history.overview())["sent"], 1)
        preview = await self.actions.preview({"source": "src_news60s"}, OWNER)
        with (
            patch(
                "dailyhub.actions.time.monotonic",
                return_value=self.actions.previews[preview["token"]]["expires"] + 1,
            ),
            self.assertRaises(ValueError),
        ):
            await self.actions.send(dict(send, token=preview["token"]), OWNER)
        self.send.assert_awaited_once()

    async def failed_uid(self):
        result = await self.history.query(
            {"delivery": "failed", "include_targets": True}
        )
        return next(
            d["uid"]
            for r in result["rows"]
            for d in r["deliveries"]
            if d["state"] == "failed"
        )

    async def test_failed_delivery_rechecks_subscription_and_updates_dedup(self):
        self.send.return_value = False
        self.assertEqual(await self.scheduler.push_source(NEWS), 0)
        uid = await self.failed_uid()
        preview = await self.actions.preview({"uid": uid}, OWNER)
        self.assertEqual(preview["target"], GROUP)
        self.assertEqual([part["type"] for part in preview["parts"]], ["text"])
        self.assertIn("第一条头条", preview["parts"][0]["value"])
        send = {"token": preview["token"], "target": GROUP, "confirm": True}
        with self.assertRaises(ValueError):
            await self.actions.send(dict(send, target=FRIEND), OWNER)
        self.raw["src_news60s"]["targets"] = []
        with self.assertRaises(ValueError):
            await self.actions.send(send, OWNER)
        self.send.assert_awaited_once()
        self.raw["src_news60s"]["targets"] = [GROUP]
        self.send.return_value = True
        one = await self.actions.preview({"uid": uid}, OWNER)
        two = await self.actions.preview({"uid": uid}, OWNER)
        results = await asyncio.gather(
            *(
                self.actions.send(dict(send, token=p["token"]), OWNER)
                for p in (one, two)
            ),
            return_exceptions=True,
        )
        self.assertEqual(results.count({"sent": True}), 1)
        self.assertEqual(await self.scheduler.push_source(NEWS), 0)
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual(
            await self.history.overview(), {"sent": 1, "failed": 0, "errors": 0}
        )
        self.assertEqual(
            (await self.history.query({"delivery": "skipped"}))["total"], 1
        )

    async def test_auto_delivery_while_confirming_blocks_duplicate(self):
        self.send.return_value = False
        await self.scheduler.push_source(NEWS)
        preview = await self.actions.preview({"uid": await self.failed_uid()}, OWNER)
        self.send.return_value = True
        self.assertEqual(await self.scheduler.push_source(NEWS), 1)
        with self.assertRaisesRegex(ValueError, "已送达"):
            await self.actions.send(
                {"target": GROUP, "confirm": True, "token": preview["token"]}, OWNER
            )
        self.assertEqual(self.send.await_count, 2)

    async def test_rss_preview_preserves_cursor_retry_clears_only_its_job(self):
        before = await self.store.read()
        view = await self.actions.preview({"source": "rss:weekly"}, OWNER)
        self.assertIn("第一篇", view["parts"][0]["value"])
        self.assertEqual(await self.store.read(), before)
        await self.rss.poll_once()
        self.send.assert_not_awaited()
        self.rss._fetch.return_value = (
            "周刊",
            [
                dict(self.story, id="2", title="第二篇"),
                dict(self.story, id="3", title="第三篇"),
                self.story,
            ],
        )
        self.send.return_value = False
        await self.rss.poll_once()
        self.assertEqual(len((await self.store.read())["pending"]), 2)
        uid = await self.failed_uid()
        retry = await self.actions.preview({"uid": uid}, OWNER)
        self.assertNotIn("hidden", str(retry))
        self.assertFalse("第二篇" in str(retry) and "第三篇" in str(retry))
        self.send.return_value = True
        await self.actions.send(
            {"token": retry["token"], "confirm": True, "target": FRIEND}, OWNER
        )
        self.assertEqual(len((await self.store.read())["pending"]), 1)
        await self.rss._deliver()
        self.assertEqual(self.send.await_count, 4)
        self.assertEqual((await self.store.read())["pending"], [])
        self.assertEqual((await self.history.overview())["sent"], 2)
        self.assertNotIn(
            "hidden", str(await self.history.query({"include_targets": True}))
        )

    async def test_removed_rss_jobs_stop_showing_as_pending_until_undo(self):
        entry = Fetch("Weekly", "rss", "ok", "", "文章", source="rss:weekly")
        entry.delivery(FRIEND, "pending", "第一篇", job="queue-1")
        await self.history.write(entry)
        await self.store.edit(
            lambda data: data.update(
                pending=[
                    {"id": "queue-1", "key": "weekly", "umo": FRIEND, "attempts": 0}
                ]
            )
        )
        view = await self.snapshot()
        view["feeds"][0]["targets"] = []
        changed = await self.panel.save(view, OWNER)
        self.assertEqual(
            (await self.history.query({"delivery": "pending"}))["total"], 0
        )
        self.assertEqual(
            (await self.history.query({"delivery": "skipped"}))["total"], 1
        )
        await self.undo(changed)
        self.assertEqual(
            (await self.history.query({"delivery": "pending"}))["total"], 1
        )
        await self.rss.remove("Weekly", FRIEND)
        self.assertEqual(
            (await self.history.query({"delivery": "skipped"}))["total"], 1
        )

    async def test_upgrade_filter_merge_and_expiry(self):
        with closing(sqlite3.connect(self.history.path)) as db:
            db.execute(
                "CREATE TABLE fetches (id INTEGER PRIMARY KEY, stamp INTEGER NOT NULL, name TEXT NOT NULL, origin TEXT NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL, digest BLOB NOT NULL)"
            )
            db.execute(
                "CREATE TABLE content (digest BLOB PRIMARY KEY,body TEXT NOT NULL)"
            )
            db.execute("INSERT INTO content VALUES(?,?)", (b"old", "旧记录"))
            db.execute(
                "INSERT INTO fetches VALUES(?,?,?,?,?,?,?)",
                (1, self.now - 86400, "旧版", "command", "ok", "", b"old"),
            )
            db.commit()
        item = Fetch("日报", "scheduled", "ok", "", "正文", source="src_news60s")
        error = deepcopy(item)
        error.delivery(GROUP, "failed", "超时")
        await self.history.write(
            item, item, error, error, Fetch("订阅", "rss", "error", "抓取失败")
        )
        old = await self.history.query({"period": "yesterday"})
        self.assertEqual(old["rows"][0]["body"], "旧记录")
        self.assertEqual(old["rows"][0]["source"], "")
        result = await self.history.query(
            {"period": "today", "status": "ok", "merge": True}
        )
        self.assertEqual((result["groups"], result["total"]), (3, 4))
        self.assertEqual(sorted(r["repeats"] for r in result["rows"]), [1, 1, 2])
        group = next(row for row in result["rows"] if row["repeats"] == 2)
        detail = await self.history.query({"repeat_of": group["id"]})
        self.assertEqual((detail["groups"], detail["total"]), (2, 2))
        self.assertNotIn(GROUP, str(result))
        self.assertEqual(
            (await self.history.query({"target": GROUP, "include_targets": True}))[
                "total"
            ],
            2,
        )
        self.assertEqual(
            (await self.history.query({"delivery": "issues", "period": "today"}))[
                "total"
            ],
            3,
        )
        with self.assertRaises(ValueError):
            await self.history.query({"target": GROUP})
        uid = await self.failed_uid()
        self.now += int(timedelta(days=1).total_seconds())
        await self.history.finish("sent", "补发", uid=uid)
        self.assertEqual(
            (await self.history.query({"period": "today", "delivery": "sent"}))[
                "total"
            ],
            1,
        )
        self.now += RETENTION
        self.assertEqual((await self.history.query({}))["total"], 0)
        with self.assertRaises(ValueError):
            await self.history.delivery(uid)
        with closing(sqlite3.connect(self.history.path)) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 0
            )

    async def test_probe_parses_three_items_and_rechecks_redirect(self):
        async def chunks(limit):
            data = "".join(f"<item><title>文章{i}</title></item>" for i in range(5))
            yield f"<rss><channel><title>站点</title>{data}</channel></rss>".encode()

        with patch("aiohttp.ClientSession") as session:
            get = session.return_value.__aenter__.return_value.get = Mock()
            response = AsyncMock(
                status=200, headers={}, url="https://public.invalid/feed"
            )
            response.content.iter_chunked = chunks
            response.__aenter__.return_value = response
            get.return_value = response
            try:
                loaded = await probe_feed("https://public.invalid/feed", 5)
                self.assertEqual(loaded["name"], "站点")
                self.assertEqual(len(loaded["items"]), 3)
            finally:
                await session.call_args.kwargs["connector"].close()
            response.status = 302
            response.headers = {"Location": "http://127.0.0.1/private"}
            try:
                with self.assertRaisesRegex(ValueError, "公网"):
                    await probe_feed("https://public.invalid/feed", 5)
            finally:
                await session.call_args.kwargs["connector"].close()
            self.assertEqual(get.call_count, 2)
