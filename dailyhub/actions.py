"""管理面板的只读试读、今日时间表和经确认的单会话发送。"""

import asyncio
import ipaddress
import secrets
import socket
import time
from datetime import datetime, timedelta
from urllib.parse import urljoin

from . import sources, steam
from .delivery import slots
from .history import Fetch
from .rss import http_url, parse_feed
from .targets import target


async def probe_feed(url, timeout):
    """试读尚未保存的订阅。只访问公网 HTTP(S)，逐跳检查重定向，限制响应大小。"""
    import aiohttp
    from yarl import URL

    def public(address):
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast:
            raise ValueError("快速检测仅支持公网订阅。内网地址请手动配置。")

    class Resolver(aiohttp.resolver.ThreadedResolver):
        async def resolve(self, host, port=0, family=socket.AF_INET):
            rows = await super().resolve(host, port, family)
            for row in rows:
                public(row["host"])
            return rows

    connector = aiohttp.TCPConnector(resolver=Resolver())
    async with aiohttp.ClientSession(
        connector=connector, cookie_jar=aiohttp.DummyCookieJar()
    ) as session:
        async with asyncio.timeout(timeout):
            for _ in range(6):
                address = URL(http_url(url))
                if address.user is not None or not address.host:
                    raise ValueError("请填写不含账号信息的订阅地址。")
                if aiohttp.helpers.is_ip_address(address.host):
                    public(address.host)
                async with session.get(address, allow_redirects=False) as response:
                    if response.status in {
                        301,
                        302,
                        303,
                        307,
                        308,
                    } and response.headers.get("Location"):
                        url = urljoin(str(response.url), response.headers["Location"])
                        continue
                    if response.status != 200:
                        raise ValueError(f"订阅服务返回 HTTP {response.status}。")
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > 4 * 1024 * 1024:
                            raise ValueError("订阅内容超过 4 MB。")
                    title, items = parse_feed(
                        bytes(body), limit=3, base=str(response.url)
                    )
                    return {
                        "name": title or address.host,
                        "items": [
                            {"title": i["title"], "summary": i["summary"][:160]}
                            for i in items
                        ],
                    }
    raise ValueError("订阅重定向次数过多。")


class Actions:
    def __init__(self, plugin):
        self.plugin = plugin
        self.previews = {}

    async def dispatch(self, payload, user):
        kind = payload.get("action")
        if kind == "steam_board":
            return await self.plugin.games.board(payload.get("mode", "hot"))
        if kind == "steam_query":
            return await self.plugin.games.query(payload["query"])
        if kind == "steam_watched":
            umo = target(payload["target"], self.plugin._platform())
            return {"items": await self.plugin.games.prices_for(umo)}
        if kind == "overview":
            return await self.plugin.history.overview(by_target=True)
        if kind == "timetable":
            return await self.timetable(payload["target"])
        if kind == "probe":
            try:
                return await probe_feed(
                    payload["url"].strip(), self.plugin.cfg.int("request_timeout")
                )
            except TimeoutError as exc:
                raise ValueError("连接超时，请稍后重试或手动添加。") from exc
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(
                    "无法读取 RSS 或 Atom，请检查地址和订阅格式。"
                ) from exc
        if kind == "preview":
            return await self.preview(payload, user)
        if kind == "send_preview":
            return await self.send(payload, user)
        raise ValueError("不支持此操作。")

    async def timetable(self, value):
        from croniter import croniter

        plugin = self.plugin
        umo = target(value, plugin._platform())
        policy = getattr(plugin, "delivery", None)
        opts = policy.rules.get(umo, {}) if policy else {}
        now = policy.now() if policy else datetime.now()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        enabled = plugin.cfg.bool("push_enabled") and not plugin.subs.is_paused(umo)
        times = {}
        other = []
        for key in plugin.subs.list_for_umo(umo):
            source = sources.SOURCE_MAP[key]
            cron = plugin.scheduler._source_cron(source)
            reason = ""
            if not plugin.cfg.src(key).get("enabled", True):
                reason = "来源已关闭"
            elif (policy and not policy.eligible(key)) or (
                not cron and not opts.get("time")
            ):
                reason = "仅手动"
            elif key == "game" and not plugin.cfg.src(key).get("rawg_api_key"):
                reason = "缺少密钥"
            if not reason:
                try:
                    clocks = slots(cron, now.date(), opts)
                    if not clocks:
                        if opts.get("time") or slots(cron, now.date(), {}):
                            quiet = opts.get("quiet", {})
                            if quiet.get("action") == "delay":
                                reason = f"免打扰，次日 {quiet['end']} 延发"
                            else:
                                reason = "免打扰时段，已跳过"
                        else:
                            nxt = croniter(
                                cron, midnight - timedelta(seconds=1)
                            ).get_next(datetime)
                            reason = nxt.strftime("下次 %m-%d %H:%M")
                    for clock in clocks:
                        label = source.name
                        if key == "steam" and policy:
                            label = "Steam " + steam.MODES[policy.board_for(umo)]
                        times.setdefault(clock, []).append(label)
                except (ValueError, OverflowError):
                    reason = "计划无效"
            if reason:
                other.append({"name": source.name, "plan": reason})
        if opts.get("mode") == "digest":
            times = {k: ["合并早报 · " + "、".join(v)] for k, v in times.items()}
        if getattr(plugin, "games", None):
            watched = await plugin.games.list_for(umo)
            alerts = sum(w["condition"] != "manual" for w in watched)
            if watched:
                interval = plugin.cfg.src("steam").get("watch_minutes", 180)
                other.append(
                    {
                        "name": f"Steam 关注 {len(watched)} 款",
                        "plan": (
                            "已关闭"
                            if not plugin.games.enabled()
                            else f"{alerts} 款每 {interval} 分钟检查"
                            if alerts
                            else "仅收藏"
                        ),
                    }
                )
        for feed in await plugin.rss.list_for(umo):
            other.append(
                {
                    "name": feed["name"],
                    "plan": "RSS 有更新时"
                    if feed["enabled"] and plugin.cfg.bool("rss_enabled")
                    else "RSS 已暂停",
                }
            )
        return {
            "date": now.strftime("%Y-%m-%d"),
            "now": now.strftime("%H:%M"),
            "enabled": enabled,
            "quiet": opts.get("quiet"),
            "times": [{"clock": k, "names": times[k]} for k in sorted(times)],
            "other": other,
        }

    async def preview(self, payload, user):
        plugin = self.plugin
        source = payload.get("source", "")
        uid = payload.get("uid")
        recipient = ""
        if uid:
            row = await plugin.history.delivery(uid)
            source, name, recipient = row["source"], row["name"], row["target"]
            if source in steam.BOARD_KEYS:
                source = "src_steam"
            if row["origin"] == "test":
                raise ValueError("测试发送失败，请重新预览并选择测试会话。")
            if not (
                source == "digest"
                or source.startswith("rss:")
                or (source.startswith("src_") and source[4:] in sources.SOURCE_MAP)
            ):
                raise ValueError("原来源已不可用。")
            text = row["article"] or row["body"]
            if not text:
                raise ValueError("未留存可补发的文字，请重新预览来源。")
            parts = [{"type": "text", "value": f"【{name}】\n{text}"}]
        elif source == "digest":
            name = "每日早报"
            recipient = target(payload["target"], plugin._platform())
            parts = await plugin.delivery.preview(recipient)
        elif source in steam.BOARD_KEYS:
            mode = steam.BOARD_KEYS[source]
            name = "Steam " + steam.MODES[mode]
            raw = await plugin.games.board(mode)
            parts = await plugin.renderer.render(sources.SOURCE_MAP["steam"], raw)
        elif source.startswith("steam:"):
            if not source[6:].isdecimal():
                raise ValueError("请选择有效的 Steam 游戏。")
            result = await plugin.games.query(source[6:])
            game = result["game"]
            name = game["name"]
            parts = [{"type": "text", "value": steam.format_game(game, detail=True)}]
        elif source.startswith("src_") and source[4:] in sources.SOURCE_MAP:
            card = sources.SOURCE_MAP[source[4:]]
            name = card.name
            if card.key == "steam":
                plugin.games.ensure_enabled()
            if card.key == "game" and not plugin.cfg.src("game").get("rawg_api_key"):
                raise ValueError("请先在即将发售游戏中配置 RAWG API Key。")
            try:
                async with plugin.scheduler._tracked_fetch(card, "preview") as (
                    raw,
                    entry,
                ):
                    if raw is None:
                        raise LookupError
                    parts = await plugin.renderer.render(card, raw)
                    entry.note = "面板预览，未发送。"
            except Exception as exc:
                raise ValueError("暂时无法预览，请检查来源配置或稍后重试。") from exc
        elif source.startswith("rss:"):
            feeds = (await plugin.rss.store.read()).get("feeds", {})
            feed = feeds.get(source[4:])
            if not feed:
                raise ValueError("此订阅已删除或改名。")
            name = feed["name"]
            try:
                title, items = await plugin.rss._fetch(feed["url"])
            except Exception as exc:
                await plugin.history.write(
                    Fetch(name, "preview", note="订阅预览失败。", source=source)
                )
                raise ValueError("读取订阅失败，请检查地址或稍后重试。") from exc
            entry = Fetch.rss(name, items, False, [], 0)
            entry.source = source
            entry.origin = "preview"
            entry.note = "试读最新文章，未修改轮询进度。" if items else "暂无文章。"
            await plugin.history.write(entry)
            if not items:
                raise ValueError("订阅有效，但暂时没有文章。")
            story = items[0]
            text = "\n".join(
                filter(
                    None,
                    [
                        "📰 " + (title or name),
                        story["title"],
                        story["summary"],
                        story["link"],
                    ],
                )
            )
            parts = [{"type": "text", "value": text}]
        else:
            raise ValueError("无法找到该来源，请检查配置。")
        now = time.monotonic()
        self.previews = {
            key: v for key, v in self.previews.items() if v["expires"] > now
        }
        if len(self.previews) >= 32:
            self.previews.pop(next(iter(self.previews)))
        token = secrets.token_urlsafe(24)
        result = {"name": name, "source": source, "parts": parts, "target": recipient}
        self.previews[token] = {
            **result,
            "expires": now + 600,
            "user": user,
            "uid": uid,
        }
        return {**result, "token": token}

    async def send(self, payload, user):
        plugin = self.plugin
        token = payload.get("token", "")
        item = self.previews.get(token)
        if not item or item["user"] != user or item["expires"] <= time.monotonic():
            raise ValueError("预览已过期或已使用，请重新预览。")
        if payload.get("confirm") is not True or not isinstance(
            payload.get("target"), str
        ):
            raise ValueError("请先确认唯一的接收会话。")
        if any(c in payload["target"] for c in ",，"):
            raise ValueError("只能选择一个接收会话。")
        umo = target(payload["target"], plugin._platform())
        if item["target"] and item["target"] != umo:
            raise ValueError("不能更换原接收会话。")
        if getattr(plugin, "delivery", None) and plugin.delivery.quiet(umo):
            raise ValueError("该会话目前处于免打扰时段，本次未发送。")
        if not plugin.cfg.bool("push_enabled") or plugin.subs.is_paused(umo):
            raise ValueError("全局或所选会话已暂停，请先恢复推送。")
        # 请求只能引用本管理员刚刚看到的内容。先消耗令牌，防止双击重复发送。
        self.previews.pop(token)
        source = item["source"]
        if source == "src_steam" or source.startswith("steam:"):
            plugin.games.ensure_enabled()
        if item["uid"] and source == "digest":
            await plugin.delivery.retry_digest(item["uid"], umo, item["parts"])
        elif item["uid"]:
            key = source[4:]
            is_rss = source.startswith("rss:")
            lock = (
                plugin.rss.delivery_lock
                if is_rss
                else plugin.scheduler.delivery_lock(key)
            )
            async with lock:
                row = await plugin.history.delivery(item["uid"])
                if (
                    key == "steam"
                    and row["source"] in steam.BOARD_KEYS
                    and plugin.delivery.board_for(umo)
                    != steam.BOARD_KEYS[row["source"]]
                ):
                    raise ValueError(
                        "此会话的 Steam 榜单已变更，请按当前设置重新预览。"
                    )
                if is_rss:
                    data = await plugin.rss.store.read()
                    feed = data.get("feeds", {}).get(source[4:])
                    if (
                        not feed
                        or not plugin.rss.active()
                        or not feed.get("enabled", True)
                        or umo not in plugin.rss.recipients(feed)
                    ):
                        raise ValueError("原订阅已关闭、改名或移除该会话。")
                elif not plugin.cfg.src(source[4:]).get(
                    "enabled", True
                ) or umo not in plugin.subs.delivery_targets(source[4:]):
                    raise ValueError("来源已关闭或会话已退订。")
                elif await plugin.scheduler.already_sent(key, umo, row["signature"]):
                    await plugin.history.finish(
                        "skipped", "相同内容已送达，无需补发", uid=row["uid"]
                    )
                    raise ValueError("相同内容已送达，已跳过重复补发。")
                if not await self._deliver(umo, item["parts"]):
                    raise ValueError("补发失败，请确认机器人仍可在此会话发言。")
                await plugin.history.finish("sent", "已手动补发文字版", uid=row["uid"])
                if not is_rss and not row["newer"]:
                    await plugin.scheduler.remember_delivery(
                        key, [umo], row["signature"]
                    )
                if row["job"]:

                    def drop(data):
                        data["pending"] = [
                            job
                            for job in data.get("pending", [])
                            if job.get("id") != row["job"]
                        ]

                    await plugin.rss.store.edit(drop)
        else:
            success = await self._deliver(umo, item["parts"])
            result = Fetch(
                item["name"],
                "test",
                "ok",
                "测试发送成功。" if success else "测试发送失败。",
                source=source,
            )
            result.body = "\n".join(
                p["value"] for p in item["parts"] if p["type"] == "text"
            )
            result.delivery(umo, "sent" if success else "failed", result.note)
            await plugin.history.write(result)
            if not success:
                raise ValueError("测试发送失败，请检查平台状态和机器人发言权限。")
        return {"sent": True}

    async def _deliver(self, umo, parts):
        try:
            return await self.plugin._send_rendered(umo, parts)
        except Exception:  # noqa: BLE001 - 发送异常由面板展示，不记录聊天内容。
            return False
