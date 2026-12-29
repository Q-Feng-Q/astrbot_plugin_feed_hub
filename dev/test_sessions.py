"""群聊页回归测试。运行 python -m unittest dev.test_sessions，使用临时目录。"""

import asyncio
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from dailyhub.config import Config
from dailyhub.panel import SCHEMA, Panel, settings
from dailyhub.sources import all_keys
from dailyhub.store import JsonStore
from dailyhub.subscription import SubscriptionStore
from dailyhub.targets import groups

GROUP = "qq:GroupMessage:100"
OTHER = "qq:GroupMessage:101"
PRIVATE = "qq:FriendMessage:100"


class TestSessions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = JsonStore(Path(temp.name) / "feeds.json")
        self.raw = deepcopy(settings(SCHEMA, {}))
        self.raw["group_platform"] = "qq"
        self.raw["shortlink_api_key"] = "fixture"
        self.raw["src_game"].update(rawg_api_key="private", future_field=42)
        self.cfg = Config(self.raw)
        self.cfg.save = Mock()
        self.subs = SubscriptionStore(self.cfg, all_keys(), lambda: "qq")
        self.plugin = SimpleNamespace(
            config=self.raw,
            cfg=self.cfg,
            context=SimpleNamespace(),
            rss=SimpleNamespace(store=self.store),
            apply_settings=Mock(),
        )
        self.panel = Panel(self.plugin)
        await self.store.write(
            {
                "feeds": {
                    "daily": {
                        "name": "Daily",
                        "url": "https://example.org/rss",
                        "enabled": True,
                        "targets": [PRIVATE],
                        "filters": {PRIVATE: {"keywords": ["news"]}},
                        "seen": ["first"],
                    }
                },
                "pending": [
                    {"id": "old", "key": "daily", "umo": PRIVATE, "attempts": 1}
                ],
            }
        )
        self.view = await self.snapshot()

    async def snapshot(self):
        return self.panel.snapshot(await self.store.read())

    async def edit(self, ids, **kwargs):
        self.view = await self.panel.edit_sessions(
            {
                "action": "sessions",
                "revision": self.view["revision"],
                "targets": ids,
                **kwargs,
            },
            "owner",
        )

    async def undo(self, user="owner"):
        self.view = await self.panel.edit_sessions(
            {
                "action": "undo_sessions",
                "revision": self.view["revision"],
                "token": self.view["undo_token"],
            },
            user,
        )

    async def test_new_group_all_sources_and_undo(self):
        old = deepcopy(self.raw)
        await self.edit(["100", GROUP], enabled=True)
        self.assertEqual(self.subs.list_for_umo(GROUP), all_keys())
        self.assertEqual(self.subs.delivery_targets("ai"), [GROUP])
        self.assertEqual(self.view["feeds"][0]["targets"], [PRIVATE, GROUP])
        self.assertIsNone(self.view["config"]["src_game"]["rawg_api_key"])
        self.assertIsNone(self.view["config"]["shortlink_api_key"])
        self.assertEqual(self.raw["src_game"]["rawg_api_key"], "private")
        self.assertEqual(self.raw["src_game"]["future_field"], 42)
        self.cfg.save.assert_called_once()
        self.plugin.apply_settings.assert_not_called()
        await self.store.edit(
            lambda d: d["pending"].append({"id": "later", "key": "daily", "umo": GROUP})
        )
        await self.undo()
        self.assertEqual(self.raw, old)
        self.assertEqual(self.view["feeds"][0]["targets"], [PRIVATE])
        self.assertEqual(self.view["pending"], 1)
        self.assertNotIn("undo_token", self.view)

    async def test_preselect_alone_never_enables_and_mixed_batch_preserves_each(self):
        await self.edit([GROUP], mode="replace", items=["src_ai", "src_itnews"])
        self.assertTrue(self.subs.is_paused(GROUP))
        self.assertEqual(self.subs.delivery_targets("ai"), [])
        await self.edit([GROUP, OTHER, PRIVATE], enabled=True)
        self.assertEqual(self.subs.list_for_umo(GROUP), ["ai", "itnews"])
        self.assertEqual(self.subs.list_for_umo(OTHER), all_keys())
        self.assertEqual(self.subs.list_for_umo(PRIVATE), [])
        self.assertEqual(self.view["feeds"][0]["targets"], [PRIVATE, OTHER])
        await self.edit([GROUP, OTHER], enabled=False)
        self.assertFalse(self.subs.is_paused(PRIVATE))
        self.assertEqual(self.subs.delivery_targets("itnews"), [])
        await self.edit(
            [GROUP, OTHER], mode="replace", items=["src_epic"], enabled=True
        )
        self.assertCountEqual(self.subs.delivery_targets("epic"), [GROUP, OTHER])
        self.assertEqual(self.view["feeds"][0]["targets"], [PRIVATE])
        await self.undo()
        self.assertTrue(self.subs.is_paused(OTHER))
        self.assertEqual(self.subs.list_for_umo(GROUP), ["ai", "itnews"])

    async def test_rss_pause_remove_undo_keeps_new_poll_state(self):
        await self.edit([PRIVATE], enabled=False)
        self.assertEqual(self.view["pending"], 1)
        self.assertTrue(self.view["feeds"][0]["filters"])
        await self.edit([PRIVATE], mode="forget")
        self.assertFalse(self.subs.is_paused(PRIVATE))
        self.assertEqual(self.view["feeds"][0]["filters"], {})
        self.assertEqual(self.view["pending"], 0)
        await self.store.edit(lambda d: d["feeds"]["daily"]["seen"].append("another"))
        await self.undo()
        data = await self.store.read()
        self.assertEqual(data["feeds"]["daily"]["seen"], ["first", "another"])
        self.assertEqual(data["pending"][0]["id"], "old")
        self.assertEqual(
            data["feeds"]["daily"]["filters"][PRIVATE], {"keywords": ["news"]}
        )
        self.assertTrue(self.subs.is_paused(PRIVATE))

    async def test_incremental_with_legacy_targets(self):
        self.raw["src_ai"]["targets"] = ["100", "unresolved"]
        self.view = await self.snapshot()
        await self.edit([GROUP, OTHER], mode="add", items=["src_ai", "src_weibo"])
        self.assertEqual(self.raw["src_ai"]["targets"], ["100", "unresolved", OTHER])
        await self.edit([GROUP], mode="remove", items=["src_ai"])
        self.assertEqual(self.raw["src_ai"]["targets"], ["unresolved", OTHER])
        self.assertEqual(self.raw["src_weibo"]["targets"], [GROUP, OTHER])

    async def test_reject_bad_batch_and_unauthorized_or_stale_undo(self):
        original = await self.snapshot()
        for args in [
            {"enabled": 1},
            {"targets": [GROUP, "bad"], "enabled": True},
            {"mode": "replace", "items": []},
            {"mode": "add", "items": ["src_ai", "rss:gone"]},
        ]:
            with self.assertRaises(ValueError):
                await self.edit(args.pop("targets", [GROUP]), **args)
        self.assertEqual(await self.snapshot(), original)
        await self.edit([GROUP], enabled=True)
        with self.assertRaises(ValueError):
            await self.undo("another")
        self.subs.add(OTHER, "news60s")
        with self.assertRaises(ValueError):
            await self.undo()
        self.assertEqual(self.subs.delivery_targets("news60s"), [GROUP, OTHER])

    async def test_concurrent_edits_only_one_wins(self):
        revision = self.view["revision"]
        results = await asyncio.gather(
            *(
                self.panel.edit_sessions(
                    {
                        "action": "sessions",
                        "revision": revision,
                        "enabled": True,
                        "targets": [umo],
                    },
                    "owner",
                )
                for umo in (GROUP, OTHER)
            ),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(r, ValueError) for r in results), 1)
        self.assertEqual(len(self.subs.delivery_targets("ai")), 1)

    async def test_store_failure_rolls_back_config(self):
        original = await self.snapshot()
        self.store._atomic_write = Mock(side_effect=OSError("disk full"))
        with self.assertRaises(OSError):
            await self.edit([GROUP], enabled=True)
        self.assertEqual(await self.snapshot(), original)
        self.assertEqual(self.cfg.save.call_count, 2)

    async def test_directory_skips_invalid_rows_and_isolates_adapters(self):
        def platform(name, client):
            return SimpleNamespace(
                meta=lambda: SimpleNamespace(name="aiocqhttp", id=name),
                get_client=lambda: client,
            )

        good = SimpleNamespace(
            api=SimpleNamespace(
                call_action=AsyncMock(
                    return_value={
                        "data": [
                            {"group_id": 0},
                            {"group_id": 100, "group_name": "Test"},
                            None,
                        ]
                    }
                )
            )
        )
        second = SimpleNamespace(
            get_group_list=AsyncMock(return_value=[{"group_id": 100}])
        )
        bad = SimpleNamespace(call_action=AsyncMock(side_effect=RuntimeError))
        context = SimpleNamespace(
            platform_manager=SimpleNamespace(
                platform_insts=[
                    platform("qq", good),
                    platform("second", second),
                    platform("bad", bad),
                ]
            )
        )
        directory = await groups(context)
        self.assertEqual(directory["failed"], 1)
        self.assertEqual(
            [g["umo"] for g in directory["groups"]], [GROUP, "second:GroupMessage:100"]
        )
        self.assertEqual(await self.snapshot(), self.view)
        self.cfg.save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
