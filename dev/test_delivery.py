"""用隔离时钟、模拟消息适配器验证分组、关联方案、会话调度和配置恢复。"""

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock

from dailyhub.delivery import SessionDelivery, in_quiet, slots
from dev.test_management import FRIEND, GROUP, NEWS, OWNER, ManagementCase

OTHER = "qq:GroupMessage:101"
QUIET = {"start": "23:00", "end": "07:00", "action": "delay"}


class TestDelivery(ManagementCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.plugin._dedup_store = self.scheduler._dedup
        self.policy = SessionDelivery(
            self.plugin, lambda: datetime.fromtimestamp(self.now)
        )
        self.plugin.delivery = self.rss.delivery = self.scheduler.delivery = self.policy

    async def update(self, ids, mode="settings", **params):
        view = await self.snapshot()
        return await self.panel.edit_sessions(
            {
                "action": "sessions",
                "revision": view["revision"],
                "targets": ids,
                "mode": mode,
                **params,
            },
            OWNER,
        )

    async def prefs(self, **params):
        view = await self.snapshot()
        return await self.panel.preferences(
            {"revision": view["revision"], **params}, OWNER
        )

    async def rollback(self, view):
        return await self.panel.edit_sessions(
            {
                "action": "undo_sessions",
                "token": view["undo_token"],
                "revision": view["revision"],
            },
            OWNER,
        )

    async def tick(self, hour, minute=0):
        self.now = int(datetime(2026, 12, 10, hour, minute).timestamp())
        await self.policy.tick(datetime.fromtimestamp(self.now))

    async def test_linked_plan_and_group_membership_reversible(self):
        await self.prefs(
            groups=[{"name": "工作", "targets": [GROUP]}],
            plans=[{"name": "早间", "items": ["src_news60s", "rss:weekly"]}],
        )
        edited = await self.update(
            [GROUP, OTHER],
            options={"plan": "早间", "mode": "fixed", "time": "06:30"},
            memberships=["工作"],
        )
        self.assertEqual(edited["ui"]["groups"][0]["targets"], [GROUP, OTHER])
        self.assertEqual(set(edited["feeds"][0]["targets"]), {FRIEND, GROUP, OTHER})
        self.assertTrue(self.subs.is_paused(OTHER))
        self.assertFalse(self.subs.is_paused(GROUP))
        await self.rss.set_filter("Weekly", "keywords", ["科技"], OTHER)
        await self.store.edit(
            lambda data: data.update(
                pending=[{"umo": OTHER, "key": "weekly", "id": "1", "attempts": 1}]
            )
        )
        saved = await self.prefs(
            plans=[{"name": "科技", "items": ["src_ai"]}],
            rename={"from": "早间", "to": "科技"},
        )
        self.assertEqual(saved["feeds"][0]["targets"], [FRIEND])
        self.assertEqual(saved["pending"], 0)
        self.assertEqual(self.subs.list_for_umo(GROUP), ["ai"])
        self.assertTrue(self.subs.is_paused(OTHER))
        self.assertFalse(self.subs.is_paused(GROUP))
        self.assertEqual(
            saved["ui"]["rules"][GROUP],
            {"plan": "科技", "mode": "fixed", "time": "06:30"},
        )
        restored = await self.undo(saved)
        self.assertEqual(restored["pending"], 1)
        self.assertEqual(restored["feeds"][0]["filters"][OTHER]["keywords"], ["科技"])
        self.assertEqual(self.subs.list_for_umo(GROUP), ["news60s"])
        self.assertEqual(restored["ui"], edited["ui"])
        detached = await self.update([GROUP], options={"plan": ""})
        self.assertNotIn("plan", detached["ui"]["rules"][GROUP])
        await self.prefs(plans=[{"name": "早间", "items": ["src_ai"]}])
        self.assertEqual(self.subs.list_for_umo(GROUP), ["news60s"])
        self.assertEqual(self.subs.list_for_umo(OTHER), ["ai"])
        await self.prefs(plans=[])
        self.assertEqual(self.subs.list_for_umo(OTHER), ["ai"])
        self.assertNotIn("plan", (await self.snapshot())["ui"]["rules"][OTHER])

    async def test_custom_edit_unlinks_and_does_not_follow_later_plan(self):
        await self.prefs(plans=[{"name": "日报", "items": ["src_news60s"]}])
        await self.update([GROUP], options={"plan": "日报"})
        self.subs.add(GROUP, "ai")
        await self.panel.reconcile_plans(GROUP)
        self.subs.remove(GROUP, "ai")
        self.assertNotIn("rules", (await self.snapshot())["ui"])
        self.subs.add(GROUP, "ai")
        await self.prefs(plans=[{"name": "日报", "items": ["src_epic"]}])
        self.assertEqual(self.subs.list_for_umo(GROUP), ["news60s", "ai"])
        self.assertNotIn("rules", (await self.snapshot())["ui"])
        await self.update([GROUP], options={"plan": "日报"})
        view = await self.snapshot()
        view["config"]["src_news60s"]["targets"] = [GROUP]
        updated = await self.panel.save(view, OWNER)
        self.assertNotIn("rules", updated["ui"])
        self.assertIn("rules", (await self.undo(updated))["ui"])

    async def test_undo_rule_only_and_forget_memberships(self):
        await self.prefs(
            groups=[{"name": "临时组", "targets": [GROUP]}], pinned=[GROUP]
        )
        start = await self.snapshot()
        changed = await self.update(
            [GROUP], options={"mode": "digest", "time": "08:31", "quiet": QUIET}
        )
        self.assertEqual(self.policy.rules[GROUP]["time"], "08:31")
        self.assertEqual((await self.rollback(changed))["revision"], start["revision"])
        self.assertFalse(self.policy.rules)
        removed = await self.update([GROUP], "forget")
        self.assertFalse(removed["ui"]["pinned"])
        self.assertFalse(removed["ui"]["groups"][0]["targets"])
        self.assertEqual((await self.rollback(removed))["ui"], start["ui"])

    async def test_invalid_time_plan_and_group_no_side_effects(self):
        old = await self.snapshot()
        for opts in (
            {"quiet": {**QUIET, "end": "23:00"}},
            {"plan": "missing"},
            {"mode": "fixed", "time": "25:01"},
            {"mode": "invalid"},
        ):
            with self.assertRaises(ValueError):
                await self.update([GROUP], options=opts)
        with self.assertRaises(ValueError):
            await self.prefs(
                groups=[
                    {"name": "团队", "targets": []},
                    {"name": "团队", "targets": []},
                ]
            )
        self.assertEqual((await self.snapshot())["revision"], old["revision"])
        self.send.assert_not_awaited()

    def test_quiet_boundaries_and_previous_day_weekly_cron(self):
        self.assertTrue(in_quiet(QUIET, "23:00"))
        self.assertTrue(in_quiet(QUIET, "00:00"))
        self.assertFalse(in_quiet(QUIET, "07:00"))
        morning = datetime(2026, 12, 10).date()
        self.assertEqual(slots("15 23 * * 3", morning, {"quiet": QUIET}), {"07:00"})
        self.assertEqual(slots("15 23 * * 4", morning, {"quiet": QUIET}), set())
        self.assertEqual(
            slots("15 23 * * 3", morning, {"quiet": {**QUIET, "action": "skip"}}), set()
        )
        self.assertEqual(
            slots("0 1,2,3,7,8 * * *", morning, {"quiet": QUIET}), {"07:00", "08:00"}
        )
        day = {"start": "11:00", "end": "13:00", "action": "delay"}
        self.assertEqual(slots("30 11,12 * * *", morning, {"quiet": day}), {"13:00"})

    async def test_independent_clock_does_not_replay_default_or_other_groups(self):
        await self.update(
            [GROUP, OTHER], "replace", items=["src_news60s"], enabled=True
        )
        await self.update([GROUP], options={"mode": "fixed", "time": "08:00"})
        await self.tick(8)
        await self.tick(8)
        self.send.assert_awaited_once_with(GROUP, self.parts)
        self.assertEqual(
            await self.scheduler.push_source(NEWS, force=True, origin="scheduled"), 1
        )
        self.assertEqual(self.send.await_args.args[0], OTHER)
        await self.update([OTHER], options={"mode": "fixed", "time": "12:00"})
        self.raw["enable_dedup"] = False
        await self.tick(12)
        self.assertEqual(self.send.await_count, 3)
        self.assertEqual(self.send.await_args.args[0], OTHER)
        self.assertEqual(await self.scheduler.push_source(NEWS, origin="scheduled"), 0)
        agenda = await self.actions.timetable(GROUP)
        self.assertEqual(agenda["times"], [{"clock": "08:00", "names": [NEWS.name]}])

    async def test_slow_minute_does_not_block_the_next_and_stop_cancels_jobs(self):
        await self.update([GROUP], options={"mode": "fixed", "time": "08:00"})
        await self.update(
            [OTHER],
            "replace",
            enabled=True,
            items=["src_ai"],
            options={"mode": "fixed", "time": "08:01"},
        )
        blocked, sent, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()
        minutes = iter([0, 1])

        async def advance():
            minute = next(minutes, None)
            if minute == 1:
                await blocked.wait()
            elif minute is None:
                await asyncio.Event().wait()
            self.now = int(datetime(2026, 12, 10, 8, minute).timestamp())

        async def fetch(src):
            if src.key == "news60s":
                blocked.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()
            return {"summary": "当天摘要", "headlines": [{"title": "上午新闻"}]}

        async def send(umo, parts):
            if umo == OTHER:
                sent.set()
            return True

        self.scheduler.fetch_raw = AsyncMock(side_effect=fetch)
        self.send.side_effect = send
        self.policy._wait_minute = advance
        self.policy.start()
        try:
            await asyncio.wait_for(sent.wait(), timeout=3)
        finally:
            await self.policy.stop()
        self.assertTrue(stopped.is_set())
        self.send.assert_awaited_once_with(OTHER, self.parts)
        self.assertIsNone(self.policy._task)

    async def test_digest_and_individual_push_share_delivery_lock(self):
        await self.update([GROUP], options={"mode": "digest", "time": "08:00"})
        entered, release = asyncio.Event(), asyncio.Event()

        async def send(umo, parts):
            entered.set()
            await release.wait()
            return True

        self.send.side_effect = send
        job = asyncio.create_task(self.tick(8))
        await asyncio.wait_for(entered.wait(), timeout=3)
        other = asyncio.create_task(self.scheduler.push_source(NEWS))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(job, other)
        self.assertEqual(other.result(), 0)
        self.send.assert_awaited_once()

    async def test_weekly_late_schedule_shows_next_day_in_agenda(self):
        self.raw["src_news60s"]["schedule"] = "15 23 * * 4"
        await self.update([GROUP], options={"quiet": QUIET})
        today = await self.actions.timetable(GROUP)
        self.assertFalse(today["times"])
        self.assertIn("次日 07:00", today["other"][0]["plan"])
        self.now = int(datetime(2026, 12, 11, 7).timestamp())
        tomorrow = await self.actions.timetable(GROUP)
        self.assertEqual(tomorrow["times"], [{"clock": "07:00", "names": [NEWS.name]}])
        await self.policy.tick(datetime.fromtimestamp(self.now))
        self.send.assert_awaited_once_with(GROUP, self.parts)

    async def test_quiet_skip_delay_and_paused(self):
        await self.update(
            [GROUP, OTHER],
            "replace",
            items=["src_news60s"],
            enabled=True,
            options={"mode": "fixed", "time": "01:00", "quiet": QUIET},
        )
        await self.update([OTHER], options={"quiet": {**QUIET, "action": "skip"}})
        await self.tick(1)
        self.assertEqual(await self.scheduler.push_source(NEWS, force=True), 0)
        preview = await self.actions.preview({"source": "src_news60s"}, OWNER)
        with self.assertRaisesRegex(ValueError, "免打扰"):
            await self.actions.send(
                {"token": preview["token"], "confirm": True, "target": GROUP}, OWNER
            )
        self.send.assert_not_awaited()
        await self.tick(7)
        self.send.assert_awaited_once_with(GROUP, self.parts)
        await self.update(
            [GROUP], "switch", enabled=False, options={"mode": "fixed", "time": "08:35"}
        )
        await self.tick(8, 35)
        self.send.assert_awaited_once()

    async def test_digest_one_message_multiple_sources_and_partial_failure(self):
        await self.update(
            [GROUP, OTHER],
            "replace",
            items=["src_news60s", "src_ai", "src_gold", "src_epic"],
            enabled=True,
            options={"mode": "digest", "time": "08:00"},
        )
        self.raw["src_epic"]["schedule"] = "off"

        async def fetch(src):
            if src.key == "gold":
                raise TimeoutError
            if src.key == "ai":
                return {"summary": "第二项 AI 动态", "headlines": [{"title": "新模型"}]}
            return {"news": ["第一项新闻"], "date": "2026-12-10"}

        self.scheduler.fetch_raw = AsyncMock(side_effect=fetch)
        await self.tick(8)
        self.assertEqual(self.scheduler.fetch_raw.await_count, 3)
        self.assertEqual(self.send.await_count, 2)
        for call in self.send.await_args_list:
            parts = call.args[1]
            self.assertEqual(len(parts), 1)
            self.assertEqual(parts[0]["type"], "text")
            self.assertIn("每日早报", parts[0]["value"])
            self.assertIn("第一项新闻", parts[0]["value"])
            self.assertIn("第二项 AI 动态", parts[0]["value"])
            self.assertNotIn("Epic", parts[0]["value"])
        summary = await self.actions.dispatch({"action": "overview"}, OWNER)
        self.assertEqual(summary["by_target"][GROUP]["sent"], 1)
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(await self.scheduler.push_source(NEWS), 0)
        await self.update([GROUP], options={"mode": "digest", "time": "09:00"})
        await self.tick(9)
        self.assertEqual(self.send.await_count, 2)

    async def test_preview_and_failed_digest_retry_only_original(self):
        await self.update([GROUP], options={"mode": "digest", "time": "08:10"})
        view = await self.actions.preview({"source": "digest", "target": GROUP}, OWNER)
        self.assertEqual(view["target"], GROUP)
        self.send.assert_not_awaited()
        self.send.return_value = False
        await self.tick(8, 10)
        row = (
            await self.history.query({"include_targets": True, "delivery": "failed"})
        )["rows"][0]
        token = (
            await self.actions.preview({"uid": row["deliveries"][0]["uid"]}, OWNER)
        )["token"]
        self.send.return_value = True
        with self.assertRaises(ValueError):
            await self.actions.send(
                {"token": token, "target": OTHER, "confirm": True}, OWNER
            )
        await self.actions.send(
            {"token": token, "target": GROUP, "confirm": True}, OWNER
        )
        self.assertEqual((await self.history.overview())["sent"], 1)
        self.assertEqual(await self.scheduler.push_source(NEWS), 0)

    async def test_delay_rss_only_for_opted_in_recipient(self):
        await self.rss.add("Weekly", "https://feed.invalid/rss", GROUP)
        await self.update([GROUP], options={"quiet": QUIET})
        await self.update([FRIEND], options={"quiet": {**QUIET, "action": "skip"}})
        await self.rss.poll_once()
        self.rss._fetch.return_value = (
            "周刊",
            [dict(self.story, id="3", title="凌晨新闻")],
        )
        await self.tick(3)
        await self.rss.poll_once()
        self.send.assert_not_awaited()
        self.assertEqual(
            [j["umo"] for j in (await self.store.read())["pending"]], [GROUP]
        )
        await self.tick(7)
        await self.rss.poll_once()
        self.send.assert_awaited_once()
        self.assertEqual(self.send.await_args.args[0], GROUP)
        self.assertEqual(
            (await self.history.query({"delivery": "skipped"}))["total"], 1
        )

    async def test_archive_masks_secrets_preview_no_write_restore_and_undo(self):
        await self.prefs(
            groups=[{"name": "备份组", "targets": [GROUP]}], pinned=[GROUP]
        )
        await self.update(
            [GROUP], options={"mode": "fixed", "time": "08:00", "quiet": QUIET}
        )
        self.raw["ai_rss_url"] = "https://news.invalid/?access_token=hidden"
        self.raw["api_fallback_hosts"] = ["https://example.invalid?secret=classified"]
        self.raw["shortlink_api_base"] = "https://short.example.invalid"
        await self.rss.add(
            "Keyed", "https://example.invalid/rss?api_key=classified", FRIEND
        )
        before = await self.snapshot()
        archive = await self.panel.archive(
            {"action": "export", "revision": before["revision"]}, OWNER
        )
        for text in (
            "private",
            "original",
            "rawg_api_key",
            "shortlink_api_key",
            "classified",
            "hidden",
            "pending",
            "revision",
        ):
            self.assertNotIn(text, str(archive))
        self.raw["shortlink_api_key"] = "still-local"
        self.raw["src_game"]["rawg_api_key"] = "keep"
        await self.rss.add("Local", "https://example.invalid/local", OTHER)
        changed = await self.update([GROUP], "forget")
        archive["config"]["shortlink_api_key"] = "foreign"
        archive["config"]["shortlink_api_base"] = "https://other.example.invalid"
        payload = {
            "action": "inspect_backup",
            "revision": changed["revision"],
            "backup": archive,
        }
        with self.assertRaisesRegex(ValueError, "备份"):
            await self.panel.archive(
                dict(
                    payload,
                    backup=None,
                    config=changed["config"],
                    feeds=changed["feeds"],
                ),
                OWNER,
            )
        description = await self.panel.archive(payload, OWNER)
        self.assertEqual(description["removed"], 1)
        self.assertEqual((await self.snapshot())["revision"], changed["revision"])
        with self.assertRaises(ValueError):
            await self.panel.archive(dict(payload, action="restore"), OWNER)
        with self.assertRaises(ValueError):
            await self.panel.archive(
                dict(payload, backup=dict(archive, plugin="wrong")), OWNER
            )
        result = await self.panel.archive(
            dict(payload, action="restore", confirm=True), OWNER
        )
        self.assertEqual(result["ui"], before["ui"])
        self.assertEqual(self.subs.list_for_umo(GROUP), ["news60s"])
        self.assertEqual(self.raw["shortlink_api_key"], "still-local")
        self.assertEqual(
            self.raw["shortlink_api_base"], "https://short.example.invalid"
        )
        self.assertIn("secret=classified", self.raw["api_fallback_hosts"][0])
        self.assertEqual(self.raw["src_game"]["rawg_api_key"], "keep")
        self.assertEqual((await self.undo(result))["revision"], changed["revision"])
        self.send.assert_not_awaited()
