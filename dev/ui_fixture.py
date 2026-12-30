"""仅供 test_settings.cjs 使用。通过标准输入输出连接临时配置，不启动 Web 服务。"""

import asyncio
import json
import sys

from dailyhub.delivery import SessionDelivery
from dev.test_management import FRIEND, GROUP, OWNER, ManagementCase


class SettingsFixture(ManagementCase):
    async def start_fixture(self):
        await self.asyncSetUp()
        self.raw["src_ai"]["targets"] = [GROUP]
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
