"""调度与推送引擎。

职责：
- 为每个"已启用"的源按其 cron 独立定时（每源一个 asyncio 任务，便于热更配置）；
- 推送管线（拉取 → 去重 → 渲染 → 推送订阅者）由定时与手动 ``/推送`` 共用；
- 手动获取 ``get_one`` 复用拉取+渲染（不走订阅/去重）。

与 AstrBot 解耦：发送、LLM 调用、html_render 均由 main 注入。仅依赖标准库 + croniter。

cron 取值（每源）：
- ``src_<key>.schedule`` 为 ``off``/空白/cron：off=不推送；空=类别默认；其余=自定义 cron；
- 类别默认：daily → 由 ``daily_push_time`` (HH:MM) 推导；hot → ``hot_push_cron``。
"""

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from . import kinds, steam
from .config import SCHEDULE_OFF
from .history import Fetch
from .log import logger

try:
    from croniter import croniter

    HAS_CRONITER = True
except ImportError:
    HAS_CRONITER = False

_RECHECK_SEC = 1800  # 长等待时分段睡眠，便于热更配置


class HubScheduler:
    def __init__(
        self,
        *,
        cfg,  # Config
        srcs,  # sources 模块
        client,  # SixtyClient
        renderer,  # Renderer
        subs,  # SubscriptionStore
        ai_daily,  # AiDaily
        dedup_store,  # JsonStore（push_cache）
        send_rendered: Callable,  # async (umo, rendered_dict) -> bool
        history=None,
        steam_store=None,
        llm_ask_factory: Callable | None = None,  # () -> (async (prompt)->str) | None
    ):
        self._cfg = cfg
        self._srcs = srcs
        self._client = client
        self._renderer = renderer
        self._subs = subs
        self._ai = ai_daily
        self.steam = steam_store
        self._dedup = dedup_store
        self._send_rendered = send_rendered
        self._llm_ask_factory = llm_ask_factory
        self._history = history
        self.delivery = None
        self._tasks: dict[str, tuple[str, asyncio.Task]] = {}
        self._locks = {s.key: asyncio.Lock() for s in srcs.SOURCES}

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    def start(self, *, initial=True) -> None:
        """只重新安排计划已变化的来源，其他来源可以继续发送。"""
        if not HAS_CRONITER:
            logger.warning("[feed_hub] 未安装 croniter，定时推送不可用")
            return
        plans = {}
        if self._cfg.bool("push_enabled"):
            for source in self._enabled_sources():
                cron = self._source_cron(source)
                if cron:
                    plans[source.key] = cron
        for key, (cron, task) in list(self._tasks.items()):
            if task.done() or plans.get(key) != cron:
                task.cancel()
                del self._tasks[key]
        delay = self._cfg.int("startup_delay") if initial else 0
        for key, cron in plans.items():
            if key not in self._tasks:
                source = self._srcs.SOURCE_MAP[key]
                self._tasks[key] = (
                    cron,
                    asyncio.create_task(self._source_task(source, delay)),
                )
        logger.info("[feed_hub] 已安排 %d 个定时资讯源", len(self._tasks))

    async def stop(self) -> None:
        tasks = [task for _, task in self._tasks.values()]
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ #
    # 配置读取
    # ------------------------------------------------------------------ #
    def _src_cfg(self, source_key: str) -> dict:
        return self._cfg.src(source_key)

    def _is_enabled(self, source) -> bool:
        return bool(self._src_cfg(source.key).get("enabled", True))

    def _enabled_sources(self) -> list:
        return [s for s in self._srcs.SOURCES if self._is_enabled(s)]

    def _source_cron(self, source) -> str | None:
        """返回该源的 cron；None 表示不定时推送（off / 留空且类别默认也空）。"""
        ov = str(self._src_cfg(source.key).get("schedule", "") or "").strip()
        if ov.lower() in SCHEDULE_OFF:
            return None
        if ov:
            return ov
        # 留空 → 用类别默认；类别默认也留空则不推送（仅手动获取/推送）
        if source.cadence == "daily":
            return self._daily_cron(source)
        cron = str(self._cfg.get("hot_push_cron") or "").strip()
        return cron or None

    def _daily_cron(self, source) -> str | None:
        """由 daily_push_time (HH:MM) 推导 cron；留空/非法则不推送（None）。
        日级源按序号错峰分钟，避免同刻并发。"""
        t = str(self._cfg.get("daily_push_time") or "").strip()
        if not t:
            return None
        try:
            hh, mm = t.split(":")
            hour, minute = int(hh), int(mm)
        except Exception:  # noqa: BLE001
            return None
        daily_keys = [s.key for s in self._srcs.SOURCES if s.cadence == "daily"]
        idx = daily_keys.index(source.key) if source.key in daily_keys else 0
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            return None
        hour = (hour + (minute + idx) // 60) % 24
        minute = (minute + idx) % 60
        return f"{minute} {hour} * * *"

    # ------------------------------------------------------------------ #
    # 每源定时任务
    # ------------------------------------------------------------------ #
    async def _source_task(self, source, startup_delay: int) -> None:
        await asyncio.sleep(max(startup_delay, 0))
        while True:
            try:
                if not self._is_enabled(source):
                    await asyncio.sleep(600)
                    continue
                cron = self._source_cron(source)
                if not cron:
                    await asyncio.sleep(600)
                    continue
                try:
                    nxt = croniter(cron, datetime.now()).get_next(datetime)
                except Exception as e:  # noqa: BLE001
                    logger.error(
                        "[scheduler] 源 %s cron 无效 '%s': %s", source.key, cron, e
                    )
                    await asyncio.sleep(600)
                    continue
                wait = (nxt - datetime.now()).total_seconds()
                if wait > _RECHECK_SEC:
                    await asyncio.sleep(_RECHECK_SEC)
                    continue
                if wait > 0:
                    await asyncio.sleep(wait)
                await self._safe_push(source)
                await asyncio.sleep(1)  # 跨过触发分钟
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                logger.error("[scheduler] 源 %s 调度异常: %s", source.key, e)
                await asyncio.sleep(60)

    async def _safe_push(self, source) -> None:
        try:
            n = await self.push_source(source, origin="scheduled")
            if n > 0:
                logger.info(
                    "[scheduler] 源 %s 定时推送成功，覆盖 %d 个会话", source.key, n
                )
        except Exception as e:  # noqa: BLE001
            logger.error("[scheduler] 源 %s 推送失败: %s", source.key, e)

    # ------------------------------------------------------------------ #
    # 推送管线（定时 + 手动 /推送 共用）
    # ------------------------------------------------------------------ #
    async def fetch_raw(self, source) -> Any:
        if source.special == "steam":
            if not self.steam:
                return None
            try:
                return await self.steam.board()
            except steam.SteamError as exc:
                logger.warning("[feed_hub] Steam 国区折扣读取失败 %s", exc)
                return None
        if source.special == "ai":
            enable = bool(self._src_cfg("ai").get("enable_summary", False))
            llm_ask = None
            if enable and self._llm_ask_factory:
                try:
                    llm_ask = self._llm_ask_factory()
                except Exception as exc:  # noqa: BLE001 - 模型适配器失败时回退到原文。
                    logger.warning("[feed_hub] AI 总结不可用 %s", type(exc).__name__)
            return await self._ai.build(llm_ask, enable_summary=enable)
        if source.special == "bangumi":
            return await self._client.fetch_bangumi_today()
        if source.special == "game":
            gc = self._src_cfg("game")  # RAWG key/窗口 已挪进游戏源卡片
            return await self._client.fetch_rawg_games(
                str(gc.get("rawg_api_key") or "").strip(),
                int(gc.get("game_window_days") or 180),
                self._cfg.int("list_top_n"),
            )
        return await self._client.fetch(source.endpoint)

    @asynccontextmanager
    async def _tracked_fetch(self, source, origin, board="hot", *, shared=None):
        entry = Fetch(source.name, origin, source="src_" + source.key)
        if source.key == "steam":
            entry.name = "Steam " + steam.MODES[board]
            entry.source = "steam:" + board
        try:
            if shared is not None and source.key in shared:
                raw = shared[source.key]
            else:
                raw = await self.fetch_raw(source)
                if shared is not None:
                    shared[source.key] = raw
            if raw is not None and source.key == "steam":
                raw = steam.select_board(raw, board)
            if raw is not None and self._history:
                entry.builtin(source, raw, self._cfg.int("list_top_n"))
            yield raw, entry
        except asyncio.CancelledError:
            entry.note = "插件停止，任务中断。"
            raise
        except Exception:
            if entry.status != "error":
                entry.note = "已获取内容，后续处理失败。"
            raise
        finally:
            if self._history:
                await self._history.write(entry)

    async def get_one(self, source, *, origin="command", board="hot") -> list:
        """手动获取：拉取 + 渲染，返回 part 列表（不涉及订阅/去重）。"""
        if not self._is_enabled(source):
            return [{"type": "text", "value": f"【{source.name}】已关闭。"}]
        if (
            source.special == "game"
            and not str(self._src_cfg("game").get("rawg_api_key") or "").strip()
        ):
            return [
                {
                    "type": "text",
                    "value": f"{source.emoji} {source.name}\n需先在「🕹【游戏】即将发售游戏」"
                    "源卡片里填写 RAWG API Key（https://rawg.io/apidocs 免费注册获取）。"
                    + (
                        "\n查 Steam 价格无需此密钥。试试 /游戏 艾尔登法环、/Steam折扣、/史低、/新史低 或 /关注游戏价格。"
                        if self._src_cfg("steam").get("enabled", True)
                        else ""
                    ),
                }
            ]
        async with self._tracked_fetch(source, origin, board) as (raw, _):
            if raw is None:
                return [
                    {
                        "type": "text",
                        "value": f"{source.emoji} {source.name}\n获取失败，请稍后再试 😢",
                    }
                ]
            return await self._renderer.render(source, raw)

    async def push_source(
        self, source, force: bool = False, *, origin="push", only=None, override_at=None
    ) -> int:
        """拉取 → 去重 → 渲染 → 推送订阅者。返回成功推送的会话数。"""
        async with self._locks[source.key]:
            if not self._cfg.bool("push_enabled") or not self._is_enabled(source):
                return 0

            def allowed(umo):
                return (only is None or umo in only) and (
                    not self.delivery
                    or self.delivery.allows(source.key, umo, origin, override_at)
                )

            def variant(umo):
                if self.delivery and source.key == "steam":
                    return self.delivery.board_for(umo)
                return "hot"

            # 不同会话的榜单独立渲染、去重及记账，底层使用同一份折扣报价缓存。
            groups = {}
            for umo in self._subs.delivery_targets(source.key):
                if allowed(umo):
                    groups.setdefault(variant(umo), []).append(umo)
            total = 0
            shared = {} if len(groups) > 1 else None
            for board, members in groups.items():

                def eligible(umo, expected=board):
                    return allowed(umo) and variant(umo) == expected

                total += await self._push_group(
                    source, origin, board, members, force, eligible, shared
                )
            return total

    async def _push_group(self, source, origin, board, targets, force, allowed, shared):
        async with self._tracked_fetch(source, origin, board, shared=shared) as (
            raw,
            entry,
        ):
            active = set(targets)
            for umo in self._subs.targets_of(source.key):
                if umo not in active and allowed(umo):
                    entry.delivery(umo, "skipped", "会话已暂停")
            if raw is None:
                return 0
            if source.key == "steam" and not raw["items"]:
                for umo in targets:
                    entry.delivery(umo, "skipped", "没有可核实的匹配折扣")
                return 0
            dedup = self._cfg.bool("enable_dedup")
            sig = self._signature(source, raw) if dedup else None
            entry.signature = sig or ""
            if dedup and not force:
                previous = await self._dedup_get(source.key)
                if isinstance(previous, dict):
                    targets = [t for t in targets if previous.get(t) != sig]
                elif previous == sig:
                    targets = []
                remaining = set(targets)
                for umo in active - remaining:
                    entry.delivery(umo, "skipped", "相同内容已发送")
            if not targets:
                if entry.status == "ok":
                    entry.status = "unchanged"
                    entry.note = "已推送过相同内容，跳过重复发送。"
                return 0
            rendered = await self._renderer.render(source, raw)
            delivered = await self._send_to(source, targets, rendered, entry, allowed)
            if not entry.note:
                entry.note = f"已推送至 {len(delivered)} / {len(targets)} 个会话。"
            if delivered and dedup:
                await self.remember_delivery(source.key, delivered, sig)
            return len(delivered)

    def delivery_lock(self, key):
        """手动补发与定时推送共用同一来源锁。"""
        return self._locks[key]

    async def already_sent(self, key, umo, signature):
        if not signature or not self._cfg.bool("enable_dedup"):
            return False
        previous = await self._dedup_get(key)
        return (
            previous.get(umo) if isinstance(previous, dict) else previous
        ) == signature

    async def remember_delivery(self, key, delivered, signature):
        if not signature or not self._cfg.bool("enable_dedup"):
            return
        current = self._subs.targets_of(key)

        def record(cache):
            old = cache.get(key)
            stamps = old if isinstance(old, dict) else {}
            stamps.update(dict.fromkeys(delivered, signature))
            cache[key] = {k: v for k, v in stamps.items() if k in current}
            return cache

        try:
            await self._dedup.update(record)
        except OSError:
            logger.warning("[feed_hub] 已发送，但去重记录未能保存")

    async def push_all(self, force: bool = False) -> dict:
        """手动 ``/推送``：推送所有已启用且未设为 off 的源。返回 {key: 推送会话数}。

        设为 ``off`` 的源不参与批量推送（保持"仅手动获取"）；如需强制推送单个 off 源，
        用 ``/推送 <源名>`` 显式指定（见 push_source）。
        """
        result = {}
        for s in self._enabled_sources():
            if self._source_cron(s) is None:  # off：不参与批量推送
                continue
            try:
                result[s.key] = await self.push_source(s, force=force)
            except Exception as e:  # noqa: BLE001
                logger.error("[scheduler] /推送 源 %s 失败: %s", s.key, e)
                result[s.key] = 0
        return result

    async def _send_to(self, source, targets, rendered, entry, allowed) -> list:
        sem = asyncio.Semaphore(5)
        sent = []

        async def one(umo):
            async with sem:
                try:
                    if (
                        not self._cfg.bool("push_enabled")
                        or not self._is_enabled(source)
                        or not allowed(umo)
                        or umo not in self._subs.delivery_targets(source.key)
                    ):
                        entry.delivery(umo, "skipped", "发送前已暂停或取消订阅")
                        return
                    if await self._send_rendered(umo, rendered):
                        sent.append(umo)
                        entry.delivery(umo, "sent")
                    else:
                        entry.delivery(umo, "failed", "平台未确认发送成功")
                except Exception as e:  # noqa: BLE001
                    entry.delivery(umo, "failed", "平台发送异常")
                    logger.error("[scheduler] 推送到 %s 失败: %s", umo, e)

        await asyncio.gather(*[one(u) for u in targets])
        return sent

    # ------------------------------------------------------------------ #
    # 去重签名
    # ------------------------------------------------------------------ #
    def _signature(self, source, raw) -> str:
        """去重签名：委托给 kind 策略（时效内容按日期，榜单按标题哈希）。"""
        return kinds.kind_for(source).signature(raw)

    async def _dedup_get(self, key: str):
        try:
            return (await self._dedup.read()).get(key)
        except Exception:  # noqa: BLE001
            return None
