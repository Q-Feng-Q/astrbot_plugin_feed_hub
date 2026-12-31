"""Steam 国区开关、历史低价、榜单、会话关注与定时提醒。全程只使用模拟报价。"""

import asyncio
import unittest
from copy import deepcopy
from datetime import datetime
from unittest.mock import AsyncMock

from dailyhub import game_watch, sources, steam
from dailyhub.config import Config
from dailyhub.delivery import SessionDelivery
from dailyhub.scheduler import HubScheduler
from dev.test_management import FRIEND, GROUP, OWNER, ManagementCase

CARD = sources.SOURCE_MAP["steam"]
OTHER = "qq:GroupMessage:101"


def offer(price=6000, id_=42, name="测试游戏"):
    return steam.parse_details(
        {
            str(id_): {
                "success": True,
                "data": {
                    "name": name,
                    "type": "game",
                    "steam_appid": id_,
                    "price_overview": {
                        "currency": "CNY",
                        "initial": 10000,
                        "final": price,
                        "discount_percent": 100 - price // 100,
                    },
                },
            }
        },
        id_,
    )


def history(*prices, floor=None, first=None):
    dates = [datetime(2026, 12, n + 1, tzinfo=steam.CN) for n in range(len(prices))]
    floor = min(prices) if floor is None else floor
    return {
        "prices": [
            {"date": str(int(day.timestamp())), "price": str(price), "currency": "CNY"}
            for day, price in zip(dates, prices, strict=True)
        ],
        "lowest_info": {
            "price": str(floor),
            "date": first or dates[prices.index(floor)].strftime("%Y-%m-%d"),
        },
        "lowest_info_v2": {"currency": "CNY", "price": str(prices[-1])},
    }


class SteamDataTest(unittest.TestCase):
    def test_whole_campaign_not_latest_sample(self):
        game = steam.with_history(offer(), history(100, 80, 100, 60, 60, 60))
        self.assertEqual((game["tag"], game["prior"], game["low"]), ("new", 8000, 6000))
        self.assertIn("上次最低 ¥80", steam.format_game(game, detail=True))
        detail = steam.with_history(
            offer(), history(100, 80, 100, 60, 60, 60), include_changes=True
        )
        self.assertEqual(detail["changes"][0], ("2026-12-04", 6000))
        self.assertEqual([v for _, v in detail["changes"]], [6000, 10000, 8000, 10000])
        self.assertNotIn("changes", game)
        game = steam.with_history(offer(), history(100, 60, 100, 60, 60))
        self.assertEqual(game["tag"], "equal")
        game = steam.with_history(
            offer(), history(100, 80, 100, 60, 60, floor=50, first="2022-03-03")
        )
        self.assertEqual((game["tag"], game["low"]), ("sale", 5000))
        self.assertEqual(
            steam.with_history(offer(), history(100, 80, 100))["tag"], "new"
        )
        self.assertEqual(steam.with_history(offer(), history(60, 60))["tag"], "low")
        self.assertEqual(
            steam.with_history(offer(10000), history(100, 100))["tag"], "regular"
        )

    def test_foreign_or_missing_history_never_proves_low(self):
        wrong = history(100, 80)
        for row in wrong["prices"]:
            row["currency"] = "USD"
        incomplete = history(100, 60)
        del incomplete["lowest_info"]
        for sample in (
            None,
            {},
            wrong,
            incomplete,
            {"prices": [None], "lowest_info": {}},
        ):
            game = steam.with_history(offer(), sample)
            self.assertIsNone(game["low"])
            self.assertEqual(game["tag"], "sale")
            self.assertIsNone(game_watch.matches({"condition": "low"}, game))
        with self.assertRaisesRegex(ValueError, "人民币"):
            steam.parse_details(
                {
                    "1": {
                        "success": True,
                        "data": {
                            "steam_appid": 1,
                            "name": "test",
                            "price_overview": {"currency": "USD", "final": 250},
                        },
                    }
                },
                1,
            )
        with self.assertRaisesRegex(ValueError, "未找到"):
            steam.parse_details({"1": {"success": False}}, 1)

    def test_id_input_and_cents(self):
        for term in (
            "123",
            "steam:123",
            "AppID 123",
            "https://store.steampowered.com/app/123/name/?snr=x",
            "store.steampowered.com/app/123",
        ):
            self.assertEqual(steam.app_id(term), 123)
        for bad in (
            "0",
            "4294967296",
            "http://localhost/app/42",
            "https://store.steampowered.com/bundle/42/",
            "https://store.steampowered.com.example/app/42/",
        ):
            with self.assertRaises(ValueError):
                steam.app_id(bad)
        for invalid in ("NaN", "Infinity", -1, "0.005", "x"):
            self.assertIsNone(steam.cents(invalid))
        self.assertEqual(steam.money(steam.cents("99.90")), "¥99.9")
        self.assertEqual(
            game_watch.parse_follow("赛博朋克 2077"), ("赛博朋克 2077", "sale", None)
        )
        self.assertEqual(
            game_watch.parse_follow("赛博朋克 2077 新史低"),
            ("赛博朋克 2077", "new", None),
        )
        for term in ("42 99.9元", "42 ¥99.9", "42 99.90", "42 <=99.90"):
            self.assertEqual(game_watch.parse_follow(term), ("42", "budget", 9990))
        with self.assertRaises(ValueError):
            game_watch.parse_follow("42 -10元")

    def test_steam_hot_excludes_bundles_currency_duplicates_and_non_discounts(self):
        block = '<a data-ds-appid="42"><span class="title">A &amp; B</span><div data-price-final="5990" data-discount="40"><div class="discount_original_price">¥ 100.00</div></div></a>'
        data = {
            "results_html": block * 2
            + block.replace("42", "43").replace("¥", "$")
            + block.replace("42", "44").replace("5990", "10000")
            + block.replace("42", "45").replace("<a ", '<a data-ds-bundleid="4" ')
        }
        games = steam.parse_hot(data)
        self.assertEqual(len(games), 1)
        self.assertEqual(
            (games[0]["name"], games[0]["price"], games[0]["discount"]),
            ("A & B", 5990, 40),
        )
        self.assertEqual(
            steam.featured(
                {"specials": {"items": [{"id": 8, "type": 0, "currency": "USD"}]}}
            ),
            [],
        )


class TestSteamRequests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = steam.SteamStore(Config({}))
        self.addAsyncCleanup(self.api.close)
        self.response = {
            "42": {
                "success": True,
                "data": {
                    "steam_appid": 42,
                    "name": "Northern Seas",
                    "price_overview": {
                        "currency": "CNY",
                        "initial": 10000,
                        "final": 6000,
                        "discount_percent": 40,
                    },
                },
            }
        }

    async def test_overlapping_search_id_and_link_share_store_and_history(self):
        async def service(url, params):
            self.assertEqual(params["cc"], "cn")
            if url == steam.HISTORY_URL:
                self.assertEqual(params["appid"], 42)
                return {"status": "ok", "result": history(100, 80, 100, 60, 60)}
            self.assertEqual(params["l"], "schinese")
            if url.endswith("/storesearch/"):
                self.assertEqual(params["term"], "Northern Seas")
                return {
                    "items": [
                        {"type": "app", "id": 42, "name": "Northern Seas"},
                        {"type": "app", "id": 43, "name": "Northern Seas OST"},
                    ]
                }
            self.assertEqual(params["appids"], 42)
            return self.response

        self.api._request = AsyncMock(side_effect=service)
        queries = [
            "Northern Seas",
            "42",
            "https://store.steampowered.com/app/42/Name/?foo=1",
        ] * 4
        results = await asyncio.gather(*(self.api.search(v) for v in queries))
        self.assertEqual(self.api._request.await_count, 3)
        self.assertTrue(all(r["game"]["tag"] == "new" for r in results))
        self.assertEqual(results[0]["game"]["changes"][0][1], 6000)
        await self.api.enrich(offer(4000))
        self.assertEqual(self.api._request.await_count, 4)

    async def test_history_outage_does_not_hide_current_price(self):
        self.api._request = AsyncMock(side_effect=[self.response, TimeoutError()])
        for _ in range(2):
            game = await self.api.details(42)
            self.assertEqual(game["price"], 6000)
            self.assertEqual(game["tag"], "sale")
            self.assertIsNone(game["low"])
            self.assertTrue(
                game_watch.matches({"condition": "budget", "limit": 6000}, game)
            )
            self.assertIsNone(game_watch.matches({"condition": "new"}, game))
        self.assertEqual(self.api._request.await_count, 2)

    async def test_unavailable_hot_list_uses_labelled_featured_fallback(self):
        featured = {
            "top_sellers": None,
            "specials": {
                "items": [
                    None,
                    {
                        "id": 42,
                        "type": 0,
                        "currency": "CNY",
                        "name": "促销游戏",
                        "original_price": 10000,
                        "final_price": 6000,
                        "discount_percent": 40,
                    },
                ]
            },
        }
        self.api._request = AsyncMock(
            side_effect=[steam.SteamError("blocked"), featured, {}]
        )
        board = await self.api.board()
        self.assertTrue(board["fallback"])
        self.assertIn("精选", steam.board_note(board))
        self.assertEqual((board["scanned"], board["missing"]), (1, 1))
        self.assertEqual(steam.select_board(board, "low")["items"], [])
        self.assertEqual(steam.select_board(board, "new")["items"], [])
        self.assertIn("待核实", sources.render_text(CARD, board, 1))
        self.assertEqual(board["items"][0]["price"], 6000)

    async def test_free_unavailable_foreign_and_bad_inputs(self):
        data = self.response["42"]["data"]
        del data["price_overview"]
        self.assertIsNone(steam.parse_details(self.response, 42)["price"])
        data["is_free"] = True
        self.assertEqual(steam.parse_details(self.response, 42)["price"], 0)
        self.api._request = AsyncMock(return_value=self.response)
        game = await self.api.details(42)
        self.assertEqual(game["tag"], "free")
        self.api._request.assert_awaited_once()
        for value in (
            "",
            None,
            "foo" * 200,
            "https://invalid.example/app/42/",
            "4294967297",
        ):
            with self.assertRaises(steam.SteamError):
                await self.api.search(value)
        self.api._request.assert_awaited_once()
        data["price_overview"] = "wrong"
        with self.assertRaises(steam.SteamError):
            steam.parse_details(self.response, 42)

    async def test_no_invented_prices_or_html_in_rendering(self):
        from dailyhub import kinds

        game = offer(name='A <b> & "D"')
        board = {"mode": "hot", "scanned": 1, "items": [game], "missing": 1}
        kind = kinds.kind_for(CARD)
        ctx = kind.html_ctx(CARD, board, 15, "浅色")
        self.assertIn("&lt;b&gt;", ctx["items"][0]["title"])
        self.assertNotIn("<b>", ctx["items"][0]["title"])
        self.assertIn(
            "暂无匹配游戏", kind.to_text(CARD, steam.select_board(board, "new"), 10)
        )


class TestGameWatch(ManagementCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.api = self.plugin.steam = self.scheduler.steam = steam.SteamStore(self.cfg)
        self.addAsyncCleanup(self.api.close)
        self.api._request = AsyncMock(side_effect=AssertionError("unexpected HTTP"))
        self.quotes = {42: offer(), 43: offer(7000, 43, "另一个游戏")}
        self.api.details = AsyncMock(
            side_effect=lambda id_: deepcopy(self.quotes[int(id_)])
        )
        self.watch = self.plugin.games = game_watch.GameWatch(
            self.plugin, lambda: self.now
        )
        self.policy = self.plugin.delivery = self.scheduler.delivery = SessionDelivery(
            self.plugin, lambda: datetime.fromtimestamp(self.now)
        )
        self.plugin._dedup_store = self.scheduler._dedup
        self.plugin.panel = self.panel
        self.scheduler.fetch_raw = HubScheduler.fetch_raw.__get__(self.scheduler)

    async def update(self, ids=None, **options):
        view = await self.snapshot()
        return await self.panel.watch(
            {
                "id": 42,
                "targets": ids or [GROUP],
                "revision": view["revision"],
                **options,
            },
            OWNER,
        )

    async def session(self, id_, **options):
        view = await self.snapshot()
        return await self.panel.edit_sessions(
            {
                "action": "sessions",
                "targets": [id_],
                "revision": view["revision"],
                **options,
            },
            OWNER,
        )

    def advance(self):
        self.now += 3 * 3600

    async def test_per_session_conditions_dedup_rearm_and_reboot(self):
        await self.update(condition="sale")
        await self.update([FRIEND], condition="budget", limit=5000)
        await self.update([OTHER], condition="manual")
        self.api.details.reset_mock()
        await asyncio.gather(self.watch.poll(), self.watch.poll())
        self.api.details.assert_awaited_once_with(42)
        self.assertEqual([c.args[0] for c in self.send.await_args_list], [GROUP])
        self.advance()
        await game_watch.GameWatch(self.plugin, lambda: self.now).poll()
        self.send.assert_awaited_once()
        self.quotes[42] = offer(5000)
        self.advance()
        await self.watch.poll()
        self.assertCountEqual(
            [c.args[0] for c in self.send.await_args_list], [GROUP, GROUP, FRIEND]
        )
        self.quotes[42] = offer(10000)
        self.advance()
        await self.watch.poll()
        self.quotes[42] = offer(5000)
        self.advance()
        await self.watch.poll()
        self.assertEqual(self.send.await_count, 5)
        self.assertEqual(
            (await self.history.query({"origin": "watch", "delivery": "sent"}))[
                "total"
            ],
            5,
        )
        self.assertGreater((await self.history.query({"origin": "watch"}))["total"], 0)

    async def test_watch_only_switch_without_subscribing_all_and_cancel(self):
        await self.update([OTHER])
        view = await self.session(OTHER, enabled=False)
        self.assertIn(OTHER, view["config"]["paused_targets"])
        await self.watch.poll()
        self.send.assert_not_awaited()
        await self.session(OTHER, enabled=True)
        self.assertEqual(self.subs.list_for_umo(OTHER), [])
        self.assertFalse(await self.rss.list_for(OTHER))
        await self.watch.poll()
        self.send.assert_awaited_once()
        removed = await self.update([OTHER], remove=True)
        self.assertEqual(await self.watch.list_for(OTHER), [])
        self.assertNotIn("steam_alerts", await self.store.read())
        await self.undo(removed)
        self.assertEqual((await self.watch.list_for(OTHER))[0]["id"], 42)
        self.advance()
        await self.watch.poll()
        self.send.assert_awaited_once()
        await self.session(OTHER, mode="forget")
        self.assertFalse(await self.watch.list_for(OTHER))

    async def test_only_real_lows_and_missing_history_keeps_progress(self):
        await self.update(condition="low")
        await self.update([OTHER], condition="new")
        await self.watch.poll()
        self.send.assert_not_awaited()
        self.quotes[42] = steam.with_history(offer(), history(100, 60, 100, 60))
        self.advance()
        await self.watch.poll()
        self.send.assert_awaited_once()
        self.quotes[42] = offer()
        self.advance()
        await self.watch.poll()
        self.quotes[42] = steam.with_history(offer(), history(100, 60, 100, 60))
        self.advance()
        await self.watch.poll()
        self.send.assert_awaited_once()
        self.quotes[42] = steam.with_history(offer(4000), history(100, 60, 100, 40))
        self.advance()
        await self.watch.poll()
        self.assertEqual(self.send.await_count, 3)

    async def test_quiet_delay_skip_manual_and_send_failure(self):
        await self.update([GROUP, OTHER, FRIEND])

        def quiet(action):
            return {"quiet": {"start": "11:00", "end": "13:00", "action": action}}

        await self.session(OTHER, mode="settings", options=quiet("skip"))
        await self.session(FRIEND, mode="settings", options=quiet("delay"))
        self.send.return_value = False
        await self.watch.poll()
        self.send.assert_awaited_once()
        self.assertEqual(self.send.await_args.args[0], GROUP)
        self.assertEqual((await self.history.overview())["failed"], 1)
        self.send.return_value = True
        self.advance()
        await self.watch.poll()
        self.assertCountEqual(
            [c.args[0] for c in self.send.await_args_list], [GROUP, GROUP, FRIEND]
        )
        self.quotes[42] = offer(5000)
        self.advance()
        await self.watch.poll()
        self.assertEqual(self.send.await_count, 6)
        await self.update([OTHER], condition="manual")
        self.quotes[42] = offer(4000)
        self.advance()
        await self.watch.poll()
        self.assertEqual(self.send.await_count, 8)
        self.assertEqual(sum(c.args[0] == OTHER for c in self.send.await_args_list), 1)

    async def test_unwatch_during_lookup_and_global_switches(self):
        await self.update([OTHER])
        self.api.details.reset_mock()
        self.raw["push_enabled"] = False
        await self.watch.poll()
        self.api.details.assert_not_awaited()
        self.raw["push_enabled"] = True
        self.raw["src_steam"]["enabled"] = False
        await self.watch.poll()
        with self.assertRaises(ValueError):
            await self.watch.query("42")
        self.api.details.assert_not_awaited()
        self.raw["src_steam"]["enabled"] = True

        async def during_lookup(id_):
            await self.update([OTHER], remove=True)
            return self.quotes[id_]

        self.api.details.side_effect = during_lookup
        await self.watch.poll()
        self.send.assert_not_awaited()
        self.assertNotIn("steam_alerts", await self.store.read())

    async def test_one_game_failure_does_not_lose_other_prices(self):
        await self.update(condition="budget", limit=6000)
        await self.update(id=43)
        self.api.details.side_effect = [self.quotes[42], steam.SteamError("网络异常")]
        await self.watch.poll()
        self.send.assert_awaited_once()
        self.assertIn("测试游戏", str(self.send.await_args))
        self.assertNotIn("另一个游戏", str(self.send.await_args))
        self.assertEqual((await self.history.overview())["errors"], 1)
        self.advance()
        self.api.details.side_effect = lambda id_: deepcopy(self.quotes[id_])
        await self.watch.poll()
        self.assertIn("另一个游戏", str(self.send.await_args))
        self.assertNotIn("测试游戏", str(self.send.await_args))
        self.advance()
        self.quotes[42] = offer(5000)
        self.quotes[43] = offer(3000, 43, "另一个游戏")
        await self.watch.poll()
        self.assertEqual(self.send.await_count, 3)
        for name in ("测试游戏", "另一个游戏"):
            self.assertIn(name, str(self.send.await_args))

    async def test_chat_only_affects_invoking_session_and_preview_is_read_only(self):
        self.assertIn(
            "已关注", await game_watch.change_in_chat(self.plugin, GROUP, "42 65元")
        )
        await game_watch.change_in_chat(self.plugin, FRIEND, "42 仅收藏")
        self.assertEqual((await self.watch.list_for(GROUP))[0]["limit"], 6500)
        self.assertEqual((await self.watch.list_for(FRIEND))[0]["condition"], "manual")
        result = await self.actions.dispatch(
            {
                "action": "steam_query",
                "query": "https://store.steampowered.com/app/42/",
            },
            OWNER,
        )
        self.assertEqual(result["game"]["price"], 6000)
        preview = await self.actions.dispatch(
            {"action": "preview", "source": "steam:42"}, OWNER
        )
        self.assertIn("AppID 42", str(preview["parts"]))
        self.assertFalse(
            (
                await self.actions.dispatch(
                    {"action": "steam_watched", "target": OTHER}, OWNER
                )
            )["items"]
        )
        self.assertEqual((await self.watch.prices_for(GROUP))[0]["price"], 6000)
        self.assertNotIn("steam_alerts", await self.store.read())
        self.send.assert_not_awaited()
        await self.watch.poll()
        self.send.assert_awaited_once()
        self.assertIn(
            "移除",
            await game_watch.change_in_chat(
                self.plugin, GROUP, "测试游戏", remove=True
            ),
        )
        self.assertFalse(await self.watch.list_for(GROUP))
        self.assertEqual(len(await self.watch.list_for(FRIEND)), 1)
        self.api._request.return_value = {
            "items": [
                {"type": "app", "name": g["name"], "id": g["id"]}
                for g in self.quotes.values()
            ]
        }
        self.api._request.side_effect = None
        self.assertIn(
            "AppID", await game_watch.change_in_chat(self.plugin, GROUP, "游戏")
        )
        self.assertFalse(await self.watch.list_for(GROUP))

    def board(self):
        new = steam.with_history(
            offer(5000, 44, "破纪录游戏"), history(100, 80, 100, 50)
        )
        equal = steam.with_history(self.quotes[43], history(100, 70, 100, 70))
        quotes = [self.quotes[42], equal, new]
        self.api.board = AsyncMock(
            return_value={"scanned": 3, "items": quotes, "mode": "hot", "missing": 1}
        )
        self.plugin.renderer.render = AsyncMock(
            side_effect=lambda source, raw: [
                {"type": "text", "value": sources.render_text(source, raw, 10)}
            ]
        )

    async def test_three_boards_one_fetch_and_independent_dedup(self):
        self.board()
        for id_, mode in ((GROUP, "hot"), (OTHER, "low"), (FRIEND, "new")):
            await self.session(
                id_,
                mode="replace",
                items=["src_steam"],
                enabled=True,
                options={"steam": mode},
            )
        self.assertEqual(await self.scheduler.push_source(CARD), 3)
        self.api.board.assert_awaited_once()
        texts = {c.args[0]: c.args[1][0]["value"] for c in self.send.await_args_list}
        self.assertIn("测试游戏", texts[GROUP])
        self.assertNotIn("测试游戏", texts[OTHER])
        self.assertIn("另一个游戏", texts[OTHER])
        self.assertNotIn("另一个游戏", texts[FRIEND])
        for t in texts.values():
            self.assertIn("破纪录游戏", t)
        self.assertEqual(await self.scheduler.push_source(CARD), 0)
        self.api.board.return_value["items"].pop()
        self.assertEqual(await self.scheduler.push_source(CARD), 2)
        self.assertEqual(
            await self.scheduler.push_source(CARD, force=True, only=[FRIEND]), 0
        )
        self.assertEqual((await self.watch.board("new"))["items"], [])
        self.assertEqual(
            (await self.history.query({"origin": "preview", "status": "empty"}))[
                "total"
            ],
            1,
        )

    async def test_history_preview_keeps_original_board_and_retry_honors_changes(self):
        self.board()
        await self.session(
            OTHER,
            mode="replace",
            items=["src_steam"],
            enabled=True,
            options={"steam": "new"},
        )
        self.send.return_value = False
        await self.scheduler.push_source(CARD)
        row = (
            await self.history.query({"delivery": "failed", "include_targets": True})
        )["rows"][0]
        self.assertEqual(row["source"], "steam:new")
        preview = await self.actions.preview({"source": row["source"]}, OWNER)
        self.assertIn("破纪录游戏", str(preview["parts"]))
        self.assertNotIn("测试游戏", str(preview["parts"]))
        token = (
            await self.actions.preview({"uid": row["deliveries"][0]["uid"]}, OWNER)
        )["token"]
        await self.session(OTHER, mode="settings", options={"steam": "low"})
        with self.assertRaisesRegex(ValueError, "榜单已变更"):
            await self.actions.send(
                {"confirm": True, "target": OTHER, "token": token}, OWNER
            )
        self.send.assert_awaited_once()

    async def test_same_digest_time_shows_different_steam_sections(self):
        self.board()
        for id_, mode in ((GROUP, "hot"), (OTHER, "new")):
            await self.session(
                id_,
                mode="replace",
                items=["src_steam"],
                enabled=True,
                options={"steam": mode, "mode": "digest", "time": "12:00"},
            )
        self.assertIn("新史低", str(await self.policy.preview(OTHER)))
        self.send.assert_not_awaited()
        self.api.board.reset_mock()
        await self.policy.tick(datetime.fromtimestamp(self.now))
        self.api.board.assert_awaited_once()
        texts = {c.args[0]: c.args[1][0]["value"] for c in self.send.await_args_list}
        self.assertIn("测试游戏", texts[GROUP])
        self.assertNotIn("测试游戏", texts[OTHER])
        self.assertIn("破纪录游戏", texts[OTHER])
        self.assertIn("新史低", texts[OTHER])

    async def test_backup_without_delivery_progress_and_v1_restore(self):
        await self.update([OTHER], condition="budget", limit=5599)
        await self.watch.poll()
        before = await self.snapshot()
        self.assertNotIn("steam_alerts", before)
        base = {"revision": before["revision"]}
        saved = await self.panel.archive({**base, "action": "export"}, OWNER)
        self.assertNotIn("steam_alerts", saved)
        self.assertEqual(saved["ui"]["watches"][OTHER][0]["limit"], 5599)
        inspect = {**base, "action": "inspect_backup", "backup": saved}
        self.assertEqual((await self.panel.archive(inspect, OWNER))["watches"], 1)
        saved["ui"]["watches"][OTHER].append(saved["ui"]["watches"][OTHER][0])
        with self.assertRaises(ValueError):
            await self.panel.archive(inspect, OWNER)
        del saved["config"]["src_steam"]
        del saved["ui"]["watches"]
        restored = await self.panel.archive(
            {**inspect, "action": "restore", "confirm": True}, OWNER
        )
        self.assertEqual(restored["config"]["src_steam"]["targets"], [])
        self.assertFalse(await self.watch.list_for(OTHER))
        back = await self.undo(restored)
        self.assertEqual(back["revision"], before["revision"])
        self.assertIn("steam_alerts", await self.store.read())

    async def test_stale_and_out_of_range_watch_edits_are_atomic(self):
        original = await self.snapshot()
        await self.update([GROUP, FRIEND], condition="low")
        with self.assertRaises(ValueError):
            await self.panel.watch(
                {
                    "id": 42,
                    "revision": original["revision"],
                    "targets": [GROUP],
                    "condition": "sale",
                },
                OWNER,
            )
        for options in (
            {"condition": "invalid"},
            {"condition": "budget", "limit": False},
            {"condition": "budget", "limit": -100},
        ):
            with self.assertRaises(ValueError):
                await self.update([GROUP, OTHER], **options)
        self.assertEqual((await self.watch.list_for(GROUP))[0]["condition"], "low")
        self.assertFalse(await self.watch.list_for(OTHER))
        with self.assertRaises(ValueError):
            await self.session(GROUP, mode="settings", options={"steam": "bad"})
