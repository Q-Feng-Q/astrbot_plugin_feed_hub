"""仅供 test_settings.cjs 使用。通过标准输入输出连接临时配置，不启动 Web 服务。"""

import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

from dailyhub import steam
from dailyhub.delivery import SessionDelivery
from dailyhub.game_watch import GameWatch
from dev.test_management import FRIEND, GROUP, OWNER, ManagementCase


def install_games(plugin):
    """固定三种价格状态，测试不访问外部服务。"""
    api = plugin.steam = plugin.scheduler.steam = steam.SteamStore(plugin.cfg)
    plugin.games = GameWatch(plugin)
    quotes = [
        dict(
            steam._offer(42, "星海远航 <标准版>", price=5900, base=11800, discount=50),
            tag="new",
            low=5900,
            prior=7500,
            low_date="2026-12-18",
            changes=[
                ("2026-12-18", 5900),
                ("2026-12-05", 11800),
                ("2026-11-24", 7500),
                ("2026-10-03", 11800),
            ],
        ),
        dict(
            steam._offer(43, "长夜研究所", price=9900, base=19800, discount=50),
            tag="equal",
            low=9900,
            prior=9900,
            low_date="2025-07-03",
        ),
        steam._offer(44, "星海远航：失落的灯塔", price=2990, base=4600, discount=35),
    ]
    by_id = {g["id"]: g for g in quotes}
    api.board = AsyncMock(
        return_value={
            "mode": "hot",
            "items": quotes,
            "scanned": 3,
            "fallback": False,
            "missing": 1,
        }
    )

    def details(id_):
        if id_ not in by_id:
            raise steam.SteamError("未找到该游戏。")
        return by_id[id_]

    def lookup(url, params):
        assert url.endswith("/storesearch/")
        return {
            "items": [
                {
                    "type": "app",
                    "name": g["name"],
                    "id": g["id"],
                    "price": {
                        "currency": "CNY",
                        "initial": g["base"],
                        "final": g["price"],
                    },
                }
                for g in quotes
                if params["term"] in g["name"]
            ]
        }

    api.details = AsyncMock(side_effect=details)
    api._request = AsyncMock(side_effect=lookup)
    original = plugin.scheduler.fetch_raw

    async def fetch(source):
        if source.key == "steam":
            return await api.board()
        return await original(source)

    plugin.scheduler.fetch_raw = fetch


class SettingsFixture(ManagementCase):
    async def start_fixture(self):
        await self.asyncSetUp()
        self.raw["src_ai"]["targets"] = [GROUP]
        model = SimpleNamespace(meta=lambda: SimpleNamespace(id="日报测试模型"))
        self.plugin.context.get_all_providers = lambda: [model]
        self.plugin.context.get_using_provider = lambda: None
        install_games(self.plugin)
        self.plugin._dedup_store = self.scheduler._dedup
        delivery = SessionDelivery(self.plugin)
        self.plugin.delivery = self.rss.delivery = self.scheduler.delivery = delivery

    async def handle(self, body):
        action = body.get("action")
        if not action:
            return await self.snapshot()
        if action == "groups":
            names = ["读报 <群>", "游戏群", "小伙伴", "技术讨论组"] + [
                f"社区 {n}" for n in range(104, 162)
            ]
            return {
                "groups": [
                    {"umo": f"qq:GroupMessage:{i}", "name": name}
                    for i, name in enumerate(names, 100)
                ],
                "recent": [{"umo": FRIEND, "name": "读者"}],
                "failed": 0,
            }
        if action == "history":
            return await self.history.query(body)
        if action == "sends":
            return {"count": self.send.await_count}
        if action in ("sessions", "undo_sessions"):
            return await self.panel.edit_sessions(body, OWNER)
        if action == "watch":
            return await self.panel.watch(body, OWNER)
        if action == "preferences":
            return await self.panel.preferences(body, OWNER)
        if action == "undo":
            return await self.panel.undo(body, OWNER)
        if action in ("export", "inspect_backup", "restore"):
            return await self.panel.archive(body, OWNER)
        if action == "save":
            return await self.panel.save(body, OWNER)
        return await self.actions.dispatch(body, OWNER)


async def main():
    fixture = SettingsFixture()
    await fixture.start_fixture()
    try:
        for line in sys.stdin:
            try:
                data = await fixture.handle(json.loads(line))
                reply = {"status": "ok", "data": data}
            except (ValueError, TypeError, KeyError) as error:
                reply = {"status": "error", "message": str(error)}
            print(json.dumps(reply), flush=True)
        fixture.send.assert_not_awaited()
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    asyncio.run(main())
