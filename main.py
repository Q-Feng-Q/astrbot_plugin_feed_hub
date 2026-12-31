"""astrbot_plugin_feed_hub 主入口（薄编排层）。

每日资讯：60秒新闻 / AI日报 / Epic / IT资讯 / 金价 / 抖音 / 小红书 / B站 / 微博 / 今日番剧 / 即将发售游戏 / Steam 国区折扣。
- 手动获取：/新闻 /ai /epic /微博 … （所有人，回显当前会话）
- 手动推送：/推送 [源名]（管理员，推给已订阅会话）
- 订阅管理：/订阅资讯 [源名]、/取消订阅资讯 [源名]、/订阅状态、/资讯菜单

业务逻辑在 dailyhub 子包中，本文件只做装配、指令路由与生命周期。
"""

import re
from pathlib import Path
from urllib.parse import urlparse

import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.api.web import json_response, request
from astrbot.core.star.filter.command import GreedyStr

from .dailyhub import game_watch, sources, steam, targets
from .dailyhub.actions import Actions
from .dailyhub.client import SixtyClient
from .dailyhub.config import Config
from .dailyhub.delivery import SessionDelivery
from .dailyhub.history import History
from .dailyhub.panel import Panel
from .dailyhub.render import Renderer
from .dailyhub.rss import RssSubscriptions
from .dailyhub.scheduler import HubScheduler
from .dailyhub.shortener import LinkShortener
from .dailyhub.store import JsonStore
from .dailyhub.subscription import SubscriptionStore
from .dailyhub.summarizer import DEFAULT_RSS_URL, AiDaily


# 元数据以 metadata.yaml 为唯一来源；此处保持与其一致，避免两份漂移。
@register(
    "astrbot_plugin_feed_hub",
    "Q-Feng-Q",
    "60s新闻 / AI日报 / Epic / IT资讯 / 金价 / 抖音 / 小红书 / B站 / 微博 / 今日番剧 / "
    "即将发售游戏 / Steam 折扣与史低提醒，支持会话分组、定时推送和合并早报。",
    "v1.1.0",
    "https://github.com/Q-Feng-Q/astrbot_plugin_feed_hub",
)
class FeedHub(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config if config is not None else {}
        self.cfg = Config(self.config)  # 配置统一入口（默认值集中、避免漂移）

        try:
            data_dir = Path(StarTools.get_data_dir("astrbot_plugin_feed_hub"))
        except Exception:  # noqa: BLE001
            data_dir = Path(__file__).parent
        data_dir.mkdir(parents=True, exist_ok=True)

        self.history = History(data_dir / "operations.sqlite3")
        self._dedup_store = JsonStore(str(data_dir / "push_cache.json"))
        self._ai_cache = JsonStore(str(data_dir / "ai_summary_cache.json"))
        self._rss_store = JsonStore(str(data_dir / "rss_subscriptions.json"))

        self.client = SixtyClient(
            base_url=self.cfg.get("api_base_url"),
            fallback_hosts=self.cfg.get("api_fallback_hosts"),
            timeout=self.cfg.int("request_timeout"),
        )
        self.ai = AiDaily(
            rss_url=self.cfg.get("ai_rss_url") or DEFAULT_RSS_URL,
            cache=self._ai_cache,
            timeout=self.cfg.int("request_timeout"),
        )
        self.shortener = LinkShortener(
            api_base=self.cfg.get("shortlink_api_base"),
            api_key=self.cfg.get("shortlink_api_key"),
            domain=self.cfg.get("shortlink_domain"),
            valid_days=self.cfg.int("shortlink_valid_days"),
            timeout=self.cfg.int("shortlink_timeout"),
        )
        self.renderer = Renderer(
            self.cfg, self.client, self.html_render, self.shortener
        )
        self.subs = SubscriptionStore(self.cfg, sources.all_keys(), self._platform)
        self.steam = steam.SteamStore(self.cfg)
        self.scheduler = HubScheduler(
            steam_store=self.steam,
            cfg=self.cfg,
            srcs=sources,
            client=self.client,
            renderer=self.renderer,
            subs=self.subs,
            ai_daily=self.ai,
            dedup_store=self._dedup_store,
            send_rendered=self._send_rendered,
            history=self.history,
            llm_ask_factory=self._make_llm_ask,
        )
        self.rss = RssSubscriptions(
            self._rss_store,
            self.client,
            self._send_rendered,
            cfg=self.cfg,
            platform=self._platform,
            history=self.history,
        )
        self.games = game_watch.GameWatch(self)
        self.delivery = SessionDelivery(self)
        self.scheduler.delivery = self.rss.delivery = self.delivery
        self.panel = Panel(self)
        self.actions = Actions(self)
        self.running = False

    def _platform(self):
        return targets.platform_id(self.context, self.cfg.get("group_platform"))

    # ------------------------------------------------------------------ #
    # 配置 / 工具
    # ------------------------------------------------------------------ #
    def _c(self, key, default=None):
        return self.cfg.get(key, default)

    def _int(self, key, default):
        return self.cfg.int(key, default)

    def _save_config(self) -> None:
        try:
            self.cfg.save()
        except Exception as e:  # noqa: BLE001
            logger.error("[feed_hub] 保存配置失败: %s", e)

    def _src_cfg(self, key: str) -> dict:
        return self.cfg.src(key)

    def _apply_bulk_ops(self) -> None:
        """统一群号和完整会话，无法识别的条目留待下次重载。"""
        platform = self._platform()
        changed = False
        for field, apply in (
            ("bulk_add_umo", self.subs.add_all),
            ("bulk_remove_umo", self.subs.remove_all),
        ):
            values = self.config.get(field)
            if not isinstance(values, list) or not values:
                continue
            pending = []
            for value in values:
                if not str(value).strip():
                    continue
                try:
                    umo = targets.target(value, platform)
                except ValueError:
                    pending.append(value)
                    continue
                apply(umo)
            if pending:
                logger.warning(
                    "[feed_hub] %s 保留了 %d 个未处理目标，请检查平台 ID 和会话格式",
                    field,
                    len(pending),
                )
            self.config[field] = pending
            changed = True
        if changed:
            self._save_config()

    def _make_llm_ask(self):
        """构造 AI 总结用的 llm_ask（留空配置=默认模型，否则用指定 provider）。无可用则返回 None。"""
        pid = self._src_cfg("ai").get("llm_provider_id", "") or ""
        provider = (
            self.context.get_provider_by_id(pid)
            if pid
            else self.context.get_using_provider()
        )
        if not provider:
            logger.warning("[feed_hub] 无可用 LLM Provider，AI 总结将回退原文摘要")
            return None

        async def llm_ask(prompt: str) -> str:
            resp = await provider.text_chat(prompt=prompt, session_id="feed_hub_ai")
            return getattr(resp, "completion_text", "") or ""

        return llm_ask

    def _parts_to_components(self, parts: list) -> list:
        comps = []
        for p in parts or []:
            ptype, val = p.get("type"), p.get("value")
            if not val:
                continue
            if ptype == "image_url":
                comps.append(Comp.Image.fromURL(val))
            else:
                comps.append(Comp.Plain(str(val)))
        return comps or [Comp.Plain("获取失败，请稍后再试 😢")]

    def _split_chains(self, parts: list) -> list:
        """把 parts 拆成多条消息链——每个 part 独立成一条消息。

        用于「图文」分开发：先发图片、再发文字，避免图片与长文本挤在同一条消息，
        被 QQ 平台的 forward_threshold 折叠成「合并转发（聊天记录）」。
        """
        chains = []
        for p in parts or []:
            if not p or not p.get("value"):
                continue
            chains.append(self._parts_to_components([p]))
        return chains or [[Comp.Plain("获取失败，请稍后再试 😢")]]

    async def _send_rendered(self, umo: str, parts: list) -> bool:
        """推送：逐条发送（「图文」=先图后文，各自成一条消息）。"""
        umo = targets.target(umo, self._platform())
        for comps in self._split_chains(parts):
            mc = MessageChain()
            mc.chain = comps
            if (
                not self.running
                or not self.cfg.bool("push_enabled")
                or self.subs.is_paused(umo)
                or self.delivery.quiet(umo)
            ):
                return False
            if await self.context.send_message(umo, mc) is False:
                return False
        return True

    def apply_settings(self, *, refresh_rss=True):
        self.client.configure(self.cfg)
        self.shortener.configure(self.cfg)
        self.ai.configure(self.cfg)
        self.scheduler.start(initial=False)
        if refresh_rss:
            self.rss.refresh()

    async def web_panel(self):
        headers = {"Cache-Control": "no-store"}
        user = (request.username or "").strip()
        if not self.running or not user or user.lower().startswith("api_key:"):
            return json_response(
                {"status": "error", "message": "请从 AstrBot 管理面板访问。"},
                status_code=403,
                headers=headers,
            )
        try:
            if request.method == "GET":
                result = self.panel.snapshot(await self._rss_store.read())
            else:
                body = await request.json(default=None)
                if not isinstance(body, dict):
                    raise ValueError("缺少配置内容。")
                if body.get("action") == "groups":
                    result = await targets.groups(self.context)
                elif body.get("action") == "history":
                    result = await self.history.query(body)
                elif body.get("action") == "watch":
                    result = await self.panel.watch(body, user)
                elif body.get("action") in ("sessions", "undo_sessions"):
                    result = await self.panel.edit_sessions(body, user)
                elif body.get("action") in ("export", "inspect_backup", "restore"):
                    result = await self.panel.archive(body, user)
                elif body.get("action") == "save":
                    result = await self.panel.save(body, user)
                elif body.get("action") == "preferences":
                    result = await self.panel.preferences(body, user)
                elif body.get("action") == "undo":
                    result = await self.panel.undo(body, user)
                else:
                    result = await self.actions.dispatch(body, user)
            return json_response({"status": "ok", "data": result}, headers=headers)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            message = (
                str(exc)
                if isinstance(exc, ValueError)
                else "配置结构异常，请刷新后重试。"
            )
            return json_response(
                {"status": "error", "message": message}, headers=headers
            )
        except Exception:  # noqa: BLE001 - 管理端仅返回通用错误，外部服务细节留在日志中。
            logger.exception("[feed_hub] 管理页操作失败")
            return json_response(
                {"status": "error", "message": "读写失败，请检查插件日志。"},
                status_code=500,
                headers=headers,
            )

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    async def initialize(self):
        if self.running:
            return
        self.context.register_web_api(
            "/astrbot_plugin_feed_hub/settings",
            self.web_panel,
            ["GET", "POST"],
            "每日资讯管理",
        )
        self.running = True
        self._apply_bulk_ops()
        self.delivery.configure((await self._rss_store.read()).get("ui", {}))
        self.history.start()
        self.scheduler.start()
        self.delivery.start()
        self.games.start()
        await self.rss.start()
        logger.info(
            "[feed_hub] 短链服务 enabled=%s（已填地址=%s，已填Key=%s）",
            self.shortener.enabled,
            bool(self._c("shortlink_api_base", "")),
            bool(self._c("shortlink_api_key", "")),
        )
        logger.info("[feed_hub] 每日资讯已初始化")

    async def terminate(self):
        self.running = False
        self.actions.previews.clear()
        routes = getattr(self.context, "registered_web_apis", None)
        if isinstance(routes, list):
            routes[:] = [
                r for r in routes if getattr(r[1], "__self__", None) is not self
            ]
        await self.games.stop()
        await self.delivery.stop()
        await self.scheduler.stop()
        await self.rss.stop()
        await self.history.stop()
        await self.steam.close()
        await self.client.close()
        await self.shortener.close()
        logger.info("[feed_hub] 已停用")

    # ================================================================== #
    # 手动获取指令（所有人，回显当前会话）
    # ================================================================== #
    async def _emit(self, event: AstrMessageEvent, key: str):
        if not self._c("enable_get_commands", True):
            return
        parts = await self.scheduler.get_one(sources.SOURCE_MAP[key])
        for comps in self._split_chains(parts):
            yield event.chain_result(comps)

    @filter.command("新闻", alias={"60s", "news", "每日新闻"})
    async def cmd_news(self, event: AstrMessageEvent):
        """获取每日60秒读懂世界"""
        async for r in self._emit(event, "news60s"):
            yield r

    @filter.command(
        "ai", alias={"ai日报", "ainews", "ai资讯", "AI", "AI日报", "AI资讯"}
    )
    async def cmd_ai(self, event: AstrMessageEvent):
        """获取 AI 日报（标题 + 链接，可选 AI 总结）"""
        if not self._c("enable_get_commands", True):
            return
        if self._src_cfg("ai").get("enabled", True) and self._src_cfg("ai").get(
            "enable_summary", False
        ):
            yield event.plain_result("🤖 正在获取并总结 AI 日报，请稍候…")
        parts = await self.scheduler.get_one(sources.SOURCE_MAP["ai"])
        for comps in self._split_chains(parts):
            yield event.chain_result(comps)

    @filter.command("epic", alias={"喜加一", "epic游戏"})
    async def cmd_epic(self, event: AstrMessageEvent):
        """获取 Epic 免费游戏"""
        async for r in self._emit(event, "epic"):
            yield r

    @filter.command("it资讯", alias={"itnews", "it新闻"})
    async def cmd_itnews(self, event: AstrMessageEvent):
        """获取实时 IT 资讯"""
        async for r in self._emit(event, "itnews"):
            yield r

    @filter.command("it热搜", alias={"IT热搜"})
    async def cmd_ithome(self, event: AstrMessageEvent):
        """获取 IT 之家热榜"""
        async for r in self._emit(event, "ithome"):
            yield r

    @filter.command("金价", alias={"黄金", "gold", "黄金价格"})
    async def cmd_gold(self, event: AstrMessageEvent):
        """获取黄金价格"""
        async for r in self._emit(event, "gold"):
            yield r

    @filter.command("抖音", alias={"抖音热搜"})
    async def cmd_douyin(self, event: AstrMessageEvent):
        """获取抖音热搜"""
        async for r in self._emit(event, "douyin"):
            yield r

    @filter.command("小红书", alias={"小红书热搜"})
    async def cmd_rednote(self, event: AstrMessageEvent):
        """获取小红书热搜"""
        async for r in self._emit(event, "rednote"):
            yield r

    @filter.command("b站", alias={"哔哩哔哩", "B站", "b站热搜", "B站热搜"})
    async def cmd_bili(self, event: AstrMessageEvent):
        """获取哔哩哔哩热搜"""
        async for r in self._emit(event, "bili"):
            yield r

    @filter.command("微博", alias={"微博热搜"})
    async def cmd_weibo(self, event: AstrMessageEvent):
        """获取微博热搜"""
        async for r in self._emit(event, "weibo"):
            yield r

    @filter.command("新番", alias={"番剧", "今日番剧", "bangumi", "新番放送"})
    async def cmd_bangumi(self, event: AstrMessageEvent):
        """获取今日番剧（Bangumi 番组计划）"""
        async for r in self._emit(event, "bangumi"):
            yield r

    # AstrBot 的 GreedyStr 省略参数时会给空串，声明默认值则会丢失第二个词及后续参数。
    @filter.command("游戏", alias={"新游", "游戏发售", "即将发售", "游戏发售日"})
    async def cmd_game(self, event: AstrMessageEvent, query: GreedyStr):
        """不带参数查看即将发售游戏，带游戏名或编号查 Steam 国区价格。"""
        if query.strip():
            if not self.cfg.bool("enable_get_commands"):
                return
            key = query.strip().lower()
            modes = {
                "史低": "low",
                "新史低": "new",
                "折扣": "hot",
                "冬促": "hot",
                "夏促": "hot",
                "steam": "hot",
            }
            if key not in modes:
                yield event.plain_result(await self._price_answer(query))
                return
            async for item in self._steam_board(event, modes[key]):
                yield item
            return
        async for r in self._emit(event, "game"):
            yield r

    async def _price_answer(self, query):
        if not query.strip():
            return "示例 /Steam查价 艾尔登法环、/Steam查价 1245620，也可以粘贴 Steam 商店链接。"
        try:
            result = await self.games.query(query, "command")
            if result.get("choices"):
                return game_watch.choices_text(result["choices"])
            return "🎮 Steam 国区\n" + steam.format_game(result["game"], detail=True)
        except ValueError as exc:
            return str(exc)

    async def _steam_board(self, event, mode):
        if self.cfg.bool("enable_get_commands"):
            parts = await self.scheduler.get_one(
                sources.SOURCE_MAP["steam"], board=mode
            )
            for comps in self._split_chains(parts):
                yield event.chain_result(comps)

    @filter.command(
        "Steam折扣",
        alias={
            "steam折扣",
            "游戏折扣",
            "Steam冬促",
            "steam冬促",
            "冬促",
            "Steam夏促",
            "steam夏促",
            "Steam热销",
            "Steam促销",
        },
    )
    async def cmd_steam(self, event: AstrMessageEvent):
        """获取 Steam 国区热销打折游戏。"""
        async for result in self._steam_board(event, "hot"):
            yield result

    @filter.command("Steam史低", alias={"steam史低", "史低", "史低游戏"})
    async def cmd_steam_low(self, event: AstrMessageEvent, query: GreedyStr):
        """获取史低榜，或查询单款游戏价格。"""
        if query.strip() and self.cfg.bool("enable_get_commands"):
            yield event.plain_result(await self._price_answer(query))
            return
        async for result in self._steam_board(event, "low"):
            yield result

    @filter.command("Steam新史低", alias={"steam新史低", "新史低", "新史低游戏"})
    async def cmd_steam_new(self, event: AstrMessageEvent):
        """仅获取本轮打破历史低价的热销游戏。"""
        async for result in self._steam_board(event, "new"):
            yield result

    @filter.command(
        "Steam查价",
        alias={"steam查价", "游戏价格", "查游戏价格", "Steam价格", "steam价格"},
    )
    async def cmd_steam_price(self, event: AstrMessageEvent, query: GreedyStr):
        """按名称、AppID、商店链接查单款游戏当前价格与史低。"""
        if self.cfg.bool("enable_get_commands"):
            yield event.plain_result(await self._price_answer(query))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("关注游戏", alias={"Steam关注", "steam关注"})
    async def cmd_watch(self, event: AstrMessageEvent, query: GreedyStr):
        """按当前会话关注单款游戏，可指定提醒条件。"""
        try:
            message = await game_watch.change_in_chat(
                self, event.unified_msg_origin, query
            )
        except ValueError as exc:
            message = str(exc)
        yield event.plain_result(message)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("取消关注游戏", alias={"取关游戏", "取消游戏关注"})
    async def cmd_unwatch(self, event: AstrMessageEvent, query: GreedyStr):
        """按 AppID 或已关注的完整名称取消当前会话的关注。"""
        try:
            message = await game_watch.change_in_chat(
                self, event.unified_msg_origin, query, remove=True
            )
        except ValueError as exc:
            message = str(exc)
        yield event.plain_result(message)

    @filter.command("关注列表", alias={"游戏关注列表", "我的关注游戏"})
    async def cmd_watches(self, event: AstrMessageEvent):
        """列出本会话的游戏和提醒条件。"""
        if self.cfg.bool("enable_get_commands"):
            yield event.plain_result(
                game_watch.listed(await self.games.list_for(event.unified_msg_origin))
            )

    @filter.command("关注游戏价格", alias={"关注价格", "关注游戏查价"})
    async def cmd_watched_prices(self, event: AstrMessageEvent):
        """仅获取本会话关注的游戏报价，不改变自动提醒。"""
        if not self.cfg.bool("enable_get_commands"):
            return
        try:
            games = await self.games.prices_for(event.unified_msg_origin, "command")
        except ValueError as exc:
            yield event.plain_result(str(exc))
            return
        if not games:
            yield event.plain_result(game_watch.listed([]))
        for start in range(0, len(games), 15):
            lines = ["🎮 本会话关注 · Steam 国区"]
            for game in games[start : start + 15]:
                text = (
                    game["name"] + " · 暂时无法查价"
                    if game.get("unavailable")
                    else steam.format_game(game)
                )
                lines.append(f"{game['id']}  {text}")
            yield event.plain_result("\n".join(lines))

    # ================================================================== #
    # LLM 函数工具（用户与 AI 对话时，AI 可自动调用获取资讯）
    # ================================================================== #
    @filter.llm_tool(name="get_daily_news")
    async def llm_get_news(self, event: AstrMessageEvent, source: str):
        """获取并直接发送指定资讯源/热榜的官方数据卡片（图/文/图文，与对应指令输出完全一致）。
        触发词：今天金价、黄金多少钱、金价、看看微博热搜、60秒新闻、今日新闻、AI日报、
        epic喜加一、epic免费游戏、IT资讯、IT热榜、抖音热搜、小红书热搜、B站热搜、
        今日番剧、新番放送、即将发售游戏、游戏发售、Steam 折扣、Steam 史低、Steam 新史低。

        当用户想看上述任一资讯时，优先调用本工具（直接返回对应官方源的现成数据卡片、自动
        发送给用户，比联网搜索更准更快），调用后不要自己再复述或总结卡片内容；只有当用户
        明确要求「用网络搜索 / 联网搜索查最新」时，才改用 web_search。

        Args:
            source(string): 资讯源名称。可选：新闻、60s、ai、epic、it资讯、it热搜、金价、抖音、小红书、b站、微博、新番、游戏、Steam折扣、Steam史低、Steam新史低；也支持中文全名如「微博热搜」「黄金价格」「今日番剧」「即将发售游戏」
        """
        if not self.cfg.bool("llm_tool_enabled"):
            return
        board = {
            "steam史低": "low",
            "史低": "low",
            "steam新史低": "new",
            "新史低": "new",
        }.get(source.strip().lower())
        key = "steam" if board else sources.resolve(source)
        if not key:
            names = "、".join(s.name for s in sources.SOURCES)
            yield event.plain_result(f"未识别的资讯源「{source}」。可用源：{names}")
            return
        src = sources.SOURCE_MAP[key]
        # 与指令同款渲染：按该源「输出形式」出图/文/图文
        for comps in self._split_chains(
            await self.scheduler.get_one(src, origin="tool", board=board or "hot")
        ):
            yield event.chain_result(comps)
        event.stop_event()  # 卡片已发，终止事件，避免 AI 再附加一段回复

    # ================================================================== #
    # 手动推送（管理员，推给已订阅会话）
    # ================================================================== #
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("推送", alias={"推送资讯"})
    async def cmd_push(self, event: AstrMessageEvent, name: str = ""):
        """/推送 [源名] —— 推送到已订阅会话；无参=推送所有源"""
        if not self.cfg.bool("push_enabled"):
            yield event.plain_result("主动推送已关闭，请在每日资讯面板中开启。")
            return
        if not name:
            res = await self.scheduler.push_all()
            pushed = {k: v for k, v in res.items() if v}
            if pushed:
                detail = "，".join(
                    f"{sources.SOURCE_MAP[k].name}×{v}" for k, v in pushed.items()
                )
                yield event.plain_result(f"✅ 推送完成：{detail}")
            else:
                yield event.plain_result(
                    "暂无可推送的更新，请检查会话开关、订阅、免打扰和推送计划。"
                )
            return
        key = sources.resolve(name)
        if not key:
            yield event.plain_result(
                f"未识别的源：「{name}」。发送 /资讯菜单 查看可用源。"
            )
            return
        source = sources.SOURCE_MAP[key]
        if not self._src_cfg(key).get("enabled", True):
            yield event.plain_result(f"【{source.name}】已关闭。")
            return
        recipients = self.subs.delivery_targets(key)
        if recipients and all(self.delivery.quiet(umo) for umo in recipients):
            yield event.plain_result(f"【{source.name}】的接收会话均处于免打扰时段。")
            return
        if self.subs.targets_of(key) and not recipients:
            yield event.plain_result(f"【{source.name}】的所有订阅会话均已暂停推送。")
            return
        n = await self.scheduler.push_source(source, force=True)
        if n > 0:
            yield event.plain_result(f"✅ 已推送【{source.name}】到 {n} 个订阅会话。")
        else:
            yield event.plain_result(
                f"【{source.name}】暂无会话订阅，或获取失败。可在目标会话 /订阅资讯 {source.aliases[0]}。"
            )

    # ================================================================== #
    # 订阅管理（管理员）
    # ================================================================== #
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("设置资讯推送", alias={"本会话推送"})
    async def cmd_session_push(self, event: AstrMessageEvent, selection: GreedyStr):
        """仅修改本会话。来源用逗号分隔，支持全部、暂停、恢复。"""
        umo = event.unified_msg_origin
        selection = selection.strip()
        if selection in {"暂停", "恢复"}:
            paused = selection == "暂停"
            if (
                paused
                and not self.subs.list_for_umo(umo)
                and not await self.rss.list_for(umo)
                and not await self.games.list_for(umo)
            ):
                yield event.plain_result(
                    "本会话暂无订阅。用 /订阅资讯 添加全部内置源。"
                )
                return
            self.subs.set_paused(umo, paused)
            self.rss.refresh()
            message = (
                "已暂停本会话的资讯、RSS 和游戏提醒，保留订阅。用 /设置资讯推送 恢复 重新开启。"
                if paused
                else "已恢复本会话的推送，按当前会话设置发送。"
            )
            if not paused and not self.cfg.bool("push_enabled"):
                message += "全局主动推送仍处于关闭状态。"
            yield event.plain_result(message)
            return
        if not selection:
            yield event.plain_result(
                "用 /设置资讯推送 新闻,AI,微博 替换本会话的内置源，RSS 和游戏关注保持不变。\n"
                "也可指定 全部、暂停 或 恢复。发送 /订阅状态 查看当前设置。"
            )
            return
        if selection == "全部":
            keys = sources.all_keys()
        else:
            keys = []
            for item in re.split(r"[,，、]", selection):
                key = sources.resolve(item)
                if not key:
                    yield event.plain_result(
                        f"未识别的来源「{item.strip()}」，未更改订阅。用 /资讯菜单 查看可用来源。"
                    )
                    return
                if key not in keys:
                    keys.append(key)
        if self.subs.set_for_umo(umo, keys):
            await self.panel.reconcile_plans(umo)
        names = "、".join(sources.SOURCE_MAP[key].name for key in keys)
        note = "\n".join(self._session_times(umo)) or "按各来源的开关和计划发送。"
        if self.subs.is_paused(umo):
            note = "本会话仍处于暂停状态。用 /设置资讯推送 恢复 重新开启。"
        elif not self.cfg.bool("push_enabled"):
            note = "全局主动推送已暂停。"
        yield event.plain_result(
            f"本会话的内置源已设为 {names}。RSS 订阅和游戏关注不变。\n{note}"
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("订阅资讯", alias={"订阅咨询", "dailyhub订阅"})
    async def cmd_sub(self, event: AstrMessageEvent, name: str = ""):
        """/订阅资讯 [源名] —— 订阅到本会话；无参=订阅全部源"""
        umo = event.unified_msg_origin
        if not name:
            n = self.subs.add_all(umo)
            if n:
                await self.panel.reconcile_plans(umo)
            total = len(sources.all_keys())
            yield event.plain_result(
                f"✅ 已订阅全部资讯（新增 {n}/{total} 个源），已开启定时计划的来源会按时推送。\n取消：/取消订阅资讯"
                if n
                else "本会话已订阅全部资讯。"
            )
            return
        key = sources.resolve(name)
        if not key:
            yield event.plain_result(
                f"未识别的源：「{name}」。发送 /资讯菜单 查看可订阅项。"
            )
            return
        src = sources.SOURCE_MAP[key]
        ok = self.subs.add(umo, key)
        if ok:
            await self.panel.reconcile_plans(umo)
        plan = self._plan(src, umo)
        yield event.plain_result(
            f"✅ 已订阅【{src.name}】。{plan}\n取消：/取消订阅资讯 {src.aliases[0]}"
            if ok
            else f"本会话已订阅【{src.name}】。"
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("取消订阅资讯", alias={"退订"})
    async def cmd_unsub(self, event: AstrMessageEvent, name: str = ""):
        """/取消订阅资讯 [源名] —— 取消；无参=取消全部资讯订阅"""
        umo = event.unified_msg_origin
        if not name:
            n = self.subs.remove_all(umo)
            if n:
                await self.panel.reconcile_plans(umo)
            yield event.plain_result(
                f"✅ 已退订全部资讯（移除 {n} 个源）。"
                if n
                else "本会话当前未订阅任何源。"
            )
            return
        key = sources.resolve(name)
        if not key:
            yield event.plain_result(f"未识别的源：「{name}」。")
            return
        src = sources.SOURCE_MAP[key]
        ok = self.subs.remove(umo, key)
        if ok:
            await self.panel.reconcile_plans(umo)
        yield event.plain_result(
            f"✅ 已取消订阅【{src.name}】。" if ok else f"本会话未订阅【{src.name}】。"
        )

    @filter.command("订阅状态", alias={"我的订阅"})
    async def cmd_substatus(self, event: AstrMessageEvent):
        """查看本会话订阅情况"""
        umo = event.unified_msg_origin
        keys = self.subs.list_for_umo(umo)
        feeds = await self.rss.list_for(umo)
        watched = await self.games.list_for(umo)
        if not keys and not feeds and not watched:
            yield event.plain_result(
                "本会话暂无订阅。用 /订阅资讯 订阅全部，或 /订阅资讯 微博 订阅单个源。"
            )
            return
        status = "已暂停" if self.subs.is_paused(umo) else "已开启"
        lines = [f"本会话推送 {status}", *self._session_times(umo)]
        if not self.cfg.bool("push_enabled"):
            lines.append("全局主动推送已暂停")
        if keys:
            names = "、".join(sources.SOURCE_MAP[k].name for k in keys)
            lines.append(f"内置源（{len(keys)}/{len(sources.SOURCES)}） {names}")
        if feeds:
            names = "、".join(
                f["name"] + ("" if f["enabled"] else "（已关闭）") for f in feeds
            )
            lines.append(f"RSS（{len(feeds)}） {names}")
            if not self.cfg.bool("rss_enabled"):
                lines.append("RSS 轮询已暂停")
        if watched:
            lines.append(f"Steam 关注 {len(watched)} 款 · /关注游戏价格")
        if "steam" in keys:
            lines.append("Steam 榜单 · " + steam.MODES[self.delivery.board_for(umo)])
        lines.append("用 /资讯菜单 查看各源推送时间。")
        yield event.plain_result("\n".join(lines))

    def _session_times(self, umo):
        rule = self.delivery.rules.get(umo, {})
        details = []
        if rule.get("time"):
            mode = "合并早报" if rule.get("mode") == "digest" else "逐条推送"
            details.append(f"内置资讯每天 {rule['time']} {mode}（服务器时间）")
        if quiet := rule.get("quiet"):
            action = "结束后延发" if quiet["action"] == "delay" else "跳过推送"
            details.append(f"免打扰 {quiet['start']} – {quiet['end']}，{action}")
        return details

    def _plan(self, source, umo=None):
        if not self._src_cfg(source.key).get("enabled", True):
            return "来源已关闭"
        if not self.cfg.bool("push_enabled"):
            return "主动推送已暂停"
        if not self.delivery.eligible(source.key):
            return "仅手动"
        if source.key == "game" and not self.cfg.src("game").get("rawg_api_key"):
            return "缺少密钥"
        rule = self.delivery.rules.get(umo, {})
        if rule.get("time"):
            mode = "早报" if rule.get("mode") == "digest" else "每天"
            return f"{mode} {rule['time']}"
        cron = self.scheduler._source_cron(source)
        if not cron:
            return "仅手动"
        fields = cron.split()
        if (
            len(fields) == 5
            and fields[2:] == ["*", "*", "*"]
            and all(v.isdigit() for v in fields[:2])
        ):
            return f"每天 {fields[1].zfill(2)}:{fields[0].zfill(2)}"
        return cron

    @filter.command("资讯菜单", alias={"资讯帮助", "每日资讯", "dailyhub"})
    async def cmd_menu(self, event: AstrMessageEvent):
        """列出全部可用源、获取指令与推送计划"""
        umo = event.unified_msg_origin
        my = set(self.subs.list_for_umo(umo))
        lines = ["📚 每日资讯 · 可用源", *self._session_times(umo), ""]
        if self.subs.is_paused(umo):
            lines.append("本会话推送已暂停，保留以下订阅。")
        for s in sources.SOURCES:
            flag = "🔔" if s.key in my else "·"
            tail = f"（{self._plan(s, umo if s.key in my else None)}）"
            lines.append(f"{flag} {s.emoji} {s.name}{tail} → /{s.aliases[0]}")
        lines += [
            "",
            "🔔=本会话已订阅",
            "Steam 国区 · /Steam折扣、/史低、/新史低、/Steam查价 游戏名",
            "游戏关注 · /关注列表、/关注游戏价格",
            "管理员 · /关注游戏 1245620 史低、/关注游戏 1245620 150元、/取关游戏 1245620",
            "本会话：/设置资讯推送 新闻,AI 或 全部、暂停、恢复",
            "RSS：/RSS列表 · /订阅RSS 地址 名称 · /退订RSS 名称",
            "订阅：/订阅资讯 [源名]（无参=全部） · 取消：/取消订阅资讯 [源名]",
            "推送：/推送 [源名]（管理员，推给订阅会话）",
        ]
        yield event.plain_result("\n".join(lines))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("订阅RSS", alias={"添加RSS", "RSS订阅"})
    async def cmd_rss_subscribe(
        self, event: AstrMessageEvent, url: str, name: str = ""
    ):
        """订阅任意 RSS/Atom：/订阅RSS <URL> [名称]"""
        try:
            label = name.strip() or urlparse(url).hostname or ""
            added = await self.rss.add(label, url.strip(), event.unified_msg_origin)
            if added:
                await self.panel.reconcile_plans(event.unified_msg_origin)
        except ValueError as exc:
            yield event.plain_result(f"❌ {exc}")
            return
        yield event.plain_result(
            f"✅ 已订阅 RSS「{label}」，首次抓取会建立去重游标，后续新内容将自动推送。"
            if added
            else f"本会话已订阅 RSS「{label}」。"
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("取消订阅RSS", alias={"退订RSS"})
    async def cmd_rss_unsubscribe(self, event: AstrMessageEvent, name: str):
        """取消本会话 RSS 订阅：/取消订阅RSS <名称>"""
        removed = await self.rss.remove(name, event.unified_msg_origin)
        if removed:
            await self.panel.reconcile_plans(
                event.unified_msg_origin, removed_feed=True
            )
        yield event.plain_result(
            "✅ 已取消 RSS 订阅。" if removed else "没有找到本会话对应的 RSS 订阅。"
        )

    @filter.command("RSS列表", alias={"我的RSS"})
    async def cmd_rss_list(self, event: AstrMessageEvent):
        """查看本会话的 RSS 订阅。"""
        feeds = await self.rss.list_for(event.unified_msg_origin)
        if not feeds:
            yield event.plain_result(
                "本会话暂无 RSS 订阅。用 /订阅RSS <URL> [名称] 添加。"
            )
            return
        active = self.rss.active() and not self.subs.is_paused(event.unified_msg_origin)
        yield event.plain_result(
            "📡 本会话 RSS 订阅：\n"
            + "\n".join(
                f"• {f['name']} · {'启用' if f['enabled'] and active else '暂停'}"
                for f in feeds
            )
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("RSS关键词", alias={"RSS包含"})
    async def cmd_rss_keywords(
        self, event: AstrMessageEvent, name: str, words: str = ""
    ):
        """仅推送包含关键词的条目；留空则清除条件。"""
        ok = await self.rss.set_filter(
            name,
            "keywords",
            words.replace("，", ",").split(","),
            event.unified_msg_origin,
        )
        yield event.plain_result(
            "✅ RSS 包含关键词已更新。" if ok else "找不到本会话订阅的该 RSS。"
        )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("RSS屏蔽词", alias={"RSS排除"})
    async def cmd_rss_exclude(
        self, event: AstrMessageEvent, name: str, words: str = ""
    ):
        """屏蔽标题或摘要含有指定词的条目；留空则清除条件。"""
        ok = await self.rss.set_filter(
            name,
            "exclude",
            words.replace("，", ",").split(","),
            event.unified_msg_origin,
        )
        yield event.plain_result(
            "✅ RSS 屏蔽词已更新。" if ok else "找不到本会话订阅的该 RSS。"
        )
