"""按会话保存的 Steam 游戏关注。手动查看不修改自动提醒的状态。"""

import asyncio
import re
import time
from collections import defaultdict

from . import steam
from .history import Fetch
from .log import logger
from .targets import target

CONDITIONS = {
    "sale": "打折提醒",
    "low": "史低提醒",
    "new": "新史低提醒",
    "budget": "到价提醒",
    "manual": "仅收藏",
}
MAX_GAMES = 50


def make_watch(id_, name, condition, limit=None):
    if (
        type(id_) is not int
        or not 0 < id_ <= 4294967295
        or not isinstance(name, str)
        or not name.strip()
    ):
        raise ValueError("请先查找并选择一款 Steam 游戏。")
    if condition not in CONDITIONS:
        raise ValueError("请选择有效的游戏提醒条件。")
    watch = {"id": id_, "name": steam.clean_name(name), "condition": condition}
    if condition == "budget":
        if type(limit) is not int or not 0 <= limit <= 100000000:
            raise ValueError("请填写有效的人民币目标价，最多两位小数。")
        watch["limit"] = limit
    return watch


def checked(values, platform):
    if not isinstance(values, dict):
        raise TypeError("请检查游戏关注列表。")
    result = {}
    for value, items in values.items():
        umo = target(value, platform)
        if not isinstance(items, list) or len(items) > MAX_GAMES or umo in result:
            raise ValueError(f"请检查会话，每个会话最多关注 {MAX_GAMES} 款游戏。")
        rows = [
            make_watch(i["id"], i["name"], i["condition"], i.get("limit"))
            for i in items
        ]
        if len({r["id"] for r in rows}) != len(rows):
            raise ValueError("同一会话内的游戏不能重复。")
        if rows:
            result[umo] = rows
    return result


def label(watch):
    if watch["condition"] == "budget":
        return "不高于 " + steam.money(watch["limit"])
    return CONDITIONS[watch["condition"]]


def parse_follow(raw):
    """末尾价格要求显式单位或运算符，避免把游戏名中的 2077 识别为目标价。"""
    term = raw.strip()
    rules = {
        "打折": "sale",
        "史低": "low",
        "平史低": "low",
        "新史低": "new",
        "仅收藏": "manual",
        "收藏": "manual",
        "仅查询": "manual",
    }
    parts = term.rsplit(maxsplit=1)
    if len(parts) == 2:
        game, suffix = parts
        if suffix in rules:
            return game, rules[suffix], None
        amount = re.fullmatch(
            r"(?:¥|￥|<=|≤|到价|目标价)(\d+(?:\.\d{1,2})?)元?|(\d+(?:\.\d{1,2})?)元",
            suffix,
        )
        if amount:
            return game, "budget", steam.cents(amount[1] or amount[2])
        if re.fullmatch(r"\d+(?:\.\d{1,2})?", suffix) and (
            game.isdecimal() or game.startswith(("https://", "http://"))
        ):
            return game, "budget", steam.cents(suffix)
        if (
            suffix.startswith(("¥", "￥", "<=", "≤", "到价", "目标价"))
            or re.fullmatch(r"[.\d-]+元", suffix)
            or (
                (game.isdecimal() or game.startswith(("https://", "http://")))
                and re.fullmatch(r"[-+.\d]+", suffix)
            )
        ):
            raise ValueError("目标价格式有误，例如 /关注游戏 1245620 150元。")
    return term, "sale", None


def matches(watch, game):
    price = game["price"]
    if price is None:
        return None
    condition = watch["condition"]
    if condition == "budget":
        return price <= watch["limit"]
    if not game["discount"]:
        return False
    if condition in ("low", "new") and game["low"] is None:
        return None
    if condition == "new":
        return game["tag"] == "new"
    if condition == "low":
        return game["tag"] in steam.LOW_TAGS
    return condition == "sale"


def records(data):
    return data.get("ui", {}).get("watches", {})


def watch_mark(watch):
    return [watch["condition"], watch.get("limit")]


def prune_marks(data):
    """只保留仍有效的提醒进度，进度不计入配置修订号或导出。"""
    if "steam_alerts" not in data:
        return {}
    old = data["steam_alerts"]
    result = {}
    for umo, rows in records(data).items():
        for watch in rows:
            key = str(watch["id"])
            saved = old.get(umo, {}).get(key)
            if saved and saved.get("rule") == watch_mark(watch):
                result.setdefault(umo, {})[key] = saved
    if result:
        data["steam_alerts"] = result
    else:
        data.pop("steam_alerts", None)
    return {
        (umo, key): mark
        for umo, alerts in old.items()
        for key, mark in alerts.items()
        if key not in result.get(umo, {})
    }


def restore_marks(data, undo):
    """撤销移除或修改关注时恢复原进度。保留其他游戏最近的提醒记录。"""
    for (umo, key), mark in undo.get("removed_alerts", {}).items():
        data.setdefault("steam_alerts", {}).setdefault(umo, {})[key] = mark


def price_record(game, origin="preview"):
    return Fetch(
        "Steam · " + game["name"],
        origin,
        "ok",
        "国区查价",
        steam.format_game(game, detail=True),
        "steam:" + str(game["id"]),
    )


class GameWatch:
    def __init__(self, plugin, clock=time.time):
        self.plugin = plugin
        self.clock = clock
        self._task = None
        self._lock = asyncio.Lock()

    @property
    def store(self):
        return self.plugin.rss.store

    @property
    def api(self):
        return self.plugin.steam

    def enabled(self):
        return self.plugin.cfg.src("steam").get("enabled", True)

    def ensure_enabled(self):
        if not self.enabled():
            raise steam.SteamError("Steam 国区折扣已关闭，请在资讯源中开启。")

    def active(self):
        return self.enabled() and self.plugin.cfg.bool("push_enabled")

    def start(self):
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _loop(self):
        while True:
            await asyncio.sleep(60)
            try:
                await self.poll()
            except Exception:  # noqa: BLE001 - 下一次检查仍应运行。
                logger.exception("[feed_hub] 游戏关注检查失败")

    async def list_for(self, umo):
        return records(await self.store.read()).get(umo, [])

    async def query(self, value, origin="preview"):
        self.ensure_enabled()
        try:
            found = await self.api.search(value)
        except steam.SteamError as exc:
            await self.plugin.history.write(
                Fetch("Steam 游戏查价", origin, "error", str(exc))
            )
            raise
        if game := found.get("game"):
            await self.plugin.history.write(price_record(game, origin))
        return found

    async def board(self, mode):
        self.ensure_enabled()
        if mode not in steam.MODES:
            raise ValueError("未知的 Steam 榜单。")
        from .sources import SOURCE_MAP

        async with self.plugin.scheduler._tracked_fetch(
            SOURCE_MAP["steam"], "preview", mode
        ) as (raw, entry):
            if raw is None:
                raise steam.SteamError("无法读取 Steam 折扣，请稍后再试。")
            if raw["items"]:
                entry.note = steam.board_note(raw)
            return raw

    async def prices_for(self, umo, origin="preview"):
        self.ensure_enabled()
        rows = await self.list_for(umo)
        games = await self._lookup([r["id"] for r in rows])
        result = []
        entries = []
        for row in rows:
            game = games.get(row["id"])
            if game:
                entries.append(price_record(game, origin))
                result.append(game)
            else:
                entries.append(
                    Fetch(
                        "Steam · " + row["name"],
                        origin,
                        "error",
                        "暂时无法查价。",
                        source="steam:" + str(row["id"]),
                    )
                )
                result.append(
                    {"id": row["id"], "name": row["name"], "unavailable": True}
                )
        await self.plugin.history.write(*entries)
        return result

    async def _lookup(self, ids):
        gate = asyncio.Semaphore(4)

        async def one(id_):
            try:
                async with gate:
                    return id_, await self.api.details(id_)
            except (ValueError, TimeoutError, KeyError, TypeError, AttributeError):
                return id_, None

        return dict(await asyncio.gather(*(one(i) for i in dict.fromkeys(ids))))

    async def poll(self):
        """按游戏合并查询。提醒只在首次命中、进一步降价或重新满足条件后发送。"""
        async with self._lock:
            if not self.active():
                return
            data = await self.store.read()
            now = int(self.clock())
            interval = (
                max(30, int(self.plugin.cfg.src("steam").get("watch_minutes", 180)))
                * 60
            )
            due = defaultdict(list)
            for umo, rows in records(data).items():
                if (
                    self.plugin.subs.is_paused(umo)
                    or self.plugin.delivery.quiet(umo) == "delay"
                ):
                    continue
                for row in rows:
                    if row["condition"] == "manual":
                        continue
                    mark = (
                        data.get("steam_alerts", {})
                        .get(umo, {})
                        .get(str(row["id"]), {})
                    )
                    age = now - mark.get("at", 0)
                    if mark.get("rule") == watch_mark(row) and 0 <= age < interval:
                        continue
                    due[row["id"]].append((umo, row))
            ids = list(due)
            for start in range(0, len(ids), 12):
                if not self.active():
                    break
                games = await self._lookup(ids[start : start + 12])
                if self.active():
                    await self._evaluate(games, due, now)

    async def _evaluate(self, games, due, now):
        data = await self.store.read()
        updates = {}
        queued = defaultdict(list)
        entries = []
        for id_, game in games.items():
            entry = (
                price_record(game, "watch")
                if game
                else Fetch(
                    "Steam · " + due[id_][0][1]["name"],
                    "watch",
                    "error",
                    "本轮查价失败，保留上次提醒状态。",
                    source=f"steam:{id_}",
                )
            )
            entries.append(entry)
            for umo, row in due[id_]:
                if row not in records(data).get(umo, []) or self.plugin.subs.is_paused(
                    umo
                ):
                    continue
                quiet = self.plugin.delivery.quiet(umo)
                if quiet == "delay":
                    continue
                previous = data.get("steam_alerts", {}).get(umo, {}).get(str(id_), {})
                price = (
                    previous.get("price")
                    if previous.get("rule") == watch_mark(row)
                    else None
                )
                mark = {"rule": watch_mark(row), "at": now, "price": price}
                updates[(umo, id_)] = (row, mark)
                if not game:
                    continue
                hit = matches(row, game)
                if hit is None:
                    entry.delivery(umo, "skipped", "缺少现价或历史数据，保留提醒状态")
                elif not hit:
                    mark["price"] = None
                    entry.delivery(umo, "skipped", "尚未达到提醒条件")
                elif price is not None and game["price"] >= price:
                    entry.delivery(umo, "skipped", "该优惠已提醒")
                elif quiet == "skip":
                    mark["price"] = game["price"]
                    entry.delivery(umo, "skipped", "免打扰时段，跳过本次优惠")
                else:
                    queued[umo].append((row, game, mark))
        for umo, hits in queued.items():
            current = records(await self.store.read()).get(umo, [])
            if (
                not self.active()
                or self.plugin.subs.is_paused(umo)
                or self.plugin.delivery.quiet(umo)
            ):
                for row, _, _ in hits:
                    updates.pop((umo, row["id"]), None)
                continue
            hits = [item for item in hits if item[0] in current]
            if not hits:
                continue
            lines = ["🎮 Steam 国区 · 关注提醒"]
            for row, game, _ in hits:
                lines.extend(
                    [f"【{label(row)}】{steam.format_game(game)}", game["url"]]
                )
            text = "\n".join(lines)
            try:
                ok = await self.plugin._send_rendered(
                    umo, [{"type": "text", "value": text}]
                )
            except Exception:  # noqa: BLE001 - 单个会话发言失败不影响其他会话。
                ok = False
            alert = Fetch(
                "Steam 关注提醒", "watch", "ok", f"{len(hits)} 款游戏满足条件。", text
            )
            if ok:
                for _, game, mark in hits:
                    mark["price"] = game["price"]
                alert.delivery(umo, "sent", "关注游戏达到提醒条件")
            else:
                alert.delivery(umo, "failed", "平台未确认，下轮检查时重新核价")
            entries.append(alert)

        def save(data):
            for (umo, id_), (row, mark) in updates.items():
                if row in records(data).get(umo, []):
                    data.setdefault("steam_alerts", {}).setdefault(umo, {})[
                        str(id_)
                    ] = mark

        if updates:
            await self.store.edit(save)
        await self.plugin.history.write(*entries)


def choices_text(items):
    lines = ["匹配到多款游戏，请使用 AppID 指定版本。"]
    for game in items:
        amount = " · " + steam.money(game["price"]) if game["price"] is not None else ""
        lines.append(f"{game['id']}  {game['name']}{amount}")
    lines.append("查价示例 /Steam查价 " + str(items[0]["id"]))
    return "\n".join(lines)


def listed(rows):
    if not rows:
        return "本会话还没有关注游戏。可用 /Steam查价 游戏名 查询，用 /关注游戏 AppID 史低 添加提醒。"
    lines = [f"🎮 本会话关注了 {len(rows)} 款游戏"]
    for row in rows:
        lines.append(f"{row['id']}  {row['name']} · {label(row)}")
    lines.append("查看现价 /关注游戏价格  ·  取消 /取消关注游戏 AppID")
    return "\n".join(lines)


async def change_in_chat(plugin, umo, raw, *, remove=False):
    """只更新发出指令的会话。遇到多个搜索结果时要求精确选择。"""
    view = plugin.panel.snapshot(await plugin.rss.store.read())
    rows = view["ui"].get("watches", {}).get(umo, [])
    query = raw.strip()
    body = {"revision": view["revision"], "targets": [umo], "remove": remove}
    if remove:
        if not query:
            return listed(rows)
        id_ = steam.app_id(query)
        found = [
            r
            for r in rows
            if (r["id"] == id_ if id_ else r["name"].casefold() == query.casefold())
        ]
        if len(found) != 1:
            return "请用 /关注列表 查看该会话的 AppID，再执行 /取消关注游戏 AppID。"
        body["id"] = found[0]["id"]
        message = f"已从本会话移除《{found[0]['name']}》的关注。"
    else:
        if not query:
            return "用 /关注游戏 游戏名或AppID [打折/史低/新史低/目标价/仅收藏]，例如 /关注游戏 1245620 150元。"
        query, condition, limit = parse_follow(query)
        result = await plugin.games.query(query, "command")
        if result.get("choices"):
            return choices_text(result["choices"])
        game = result["game"]
        watch = make_watch(game["id"], game["name"], condition, limit)
        body.update(id=game["id"], condition=condition, limit=limit)
        message = f"本会话已关注《{game['name']}》 · {label(watch)}\n{steam.format_game(game)}"
        if condition != "manual":
            if plugin.subs.is_paused(umo) or not plugin.cfg.bool("push_enabled"):
                message += "\n推送当前已暂停，恢复后按条件提醒。"
            else:
                message += "\n首次满足或进一步降价时提醒，可用 /关注游戏价格 随时查询。"
    await plugin.panel.watch(body, "chat:" + umo)
    return message
