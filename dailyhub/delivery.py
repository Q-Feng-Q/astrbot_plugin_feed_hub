"""独立会话时间、免打扰时段和合并早报。按服务器本地时间计算。"""

import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timedelta
from functools import lru_cache

from . import sources, steam
from .config import SCHEDULE_OFF
from .history import Fetch
from .log import logger


def in_quiet(window, clock):
    if not window:
        return False
    start, end = window["start"], window["end"]
    return start <= clock < end if start < end else clock >= start or clock < end


@lru_cache(maxsize=128)
def cron_times(cron, day):
    from croniter import croniter

    if not cron:
        return frozenset()
    start = datetime.combine(day, datetime.min.time())
    end = start + timedelta(days=1)
    times = set()
    it = croniter(cron, start - timedelta(seconds=1))
    while (tick := it.get_next(datetime)) < end:
        times.add(tick.strftime("%H:%M"))
    return frozenset(times)


@lru_cache(maxsize=256)
def _slots(cron, day, fixed, start, end, action):
    # 跨午夜的延后任务从前一天的实际 Cron 计算。相同来源在安静期命中多次只发送最新一期。
    raw = {fixed} if fixed else cron_times(cron, day)
    if not action:
        return frozenset(raw)
    window = {"start": start, "end": end}
    planned = {t for t in raw if not in_quiet(window, t)}
    if action == "delay":
        if start < end:
            due = any(start <= t < end for t in raw)
        else:
            yesterday = {fixed} if fixed else cron_times(cron, day - timedelta(days=1))
            due = any(t >= start for t in yesterday) or any(t < end for t in raw)
        if due:
            planned.add(end)
    return frozenset(planned)


def slots(cron, day, opts):
    quiet = opts.get("quiet", {})
    return _slots(
        cron,
        day,
        opts.get("time"),
        quiet.get("start"),
        quiet.get("end"),
        quiet.get("action"),
    )


def section(source, raw):
    """从该来源的文字版提取前三条，限制单消息长度。"""
    content = sources.render_text(source, raw, 3)
    first, sep, body = content.partition("\n")
    lines = [
        line.strip() for line in (body if sep else first).splitlines() if line.strip()
    ]
    lines = [
        line
        for line in lines
        if not line.startswith(("🔗", "http://", "https://", "==="))
        and line not in ("暂无数据", "暂无概览数据", "暂无即将发售的游戏")
    ]
    if not lines:
        return ""
    excerpt = "\n".join(lines[:3])
    if len(excerpt) > 205:
        excerpt = excerpt[:204] + "…"
    heading = first if source.key == "steam" else f"{source.emoji} {source.name}"
    return f"{heading}\n{excerpt}"


class SessionDelivery:
    def __init__(self, plugin, now=datetime.now):
        self.plugin = plugin
        self.now = now
        self.rules = {}
        self.boards = {}
        self._task = None
        self._last = None

    def board_for(self, umo):
        return self.boards.get(umo, "hot")

    def configure(self, ui):
        self.boards = {
            k: v["steam"]
            for k, v in ui.get("rules", {}).items()
            if v.get("steam") in steam.MODES
        }
        self.rules = {
            k: v
            for k, v in ui.get("rules", {}).items()
            if v.get("time") or v.get("quiet")
        }

    def quiet(self, umo, now=None):
        window = self.rules.get(umo, {}).get("quiet")
        if window and in_quiet(window, (now or self.now()).strftime("%H:%M")):
            return window["action"]
        return ""

    def eligible(self, key):
        cfg = self.plugin.cfg.src(key)
        return bool(
            cfg.get("enabled", True)
            and str(cfg.get("schedule", "")).strip().lower() not in SCHEDULE_OFF
        )

    def due(self, key, umo, when):
        rule = self.rules.get(umo)
        if not rule or not self.eligible(key):
            return False
        if key == "game" and not self.plugin.cfg.src(key).get("rawg_api_key"):
            return False
        cron = self.plugin.scheduler._source_cron(sources.SOURCE_MAP[key])
        return when.strftime("%H:%M") in slots(cron, when.date(), rule)

    def allows(self, key, umo, origin, override_at=None):
        if self.quiet(umo):
            return False
        if origin != "scheduled":
            return True
        if override_at is None:
            return umo not in self.rules
        return self.rules.get(umo, {}).get("mode") != "digest" and self.due(
            key, umo, override_at
        )

    def start(self):
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _wait_minute(self):
        now = self.now()
        await asyncio.sleep(60 - now.second - now.microsecond / 1000000)

    async def _loop(self):
        # 慢来源跨过下一分钟时，其他会话仍按点启动。停用插件时连同未完成的任务一起取消。
        async with asyncio.TaskGroup() as jobs:
            while True:
                await self._wait_minute()
                if self.rules:
                    jobs.create_task(self._run_tick(self.now()))

    async def _run_tick(self, when):
        try:
            await self.tick(when)
        except Exception:  # noqa: BLE001 - 保持其他会话和下轮调度可用。
            logger.exception("[feed_hub] 会话独立计划执行异常")

    async def tick(self, when):
        minute = when.replace(second=0, microsecond=0)
        if (
            self._last == minute
            or not self.rules
            or not self.plugin.cfg.bool("push_enabled")
        ):
            return
        self._last = minute
        by_source = {}
        by_digest = {}
        for key in sources.SOURCE_MAP:
            for umo in self.plugin.subs.delivery_targets(key):
                if umo not in self.rules:
                    continue
                try:
                    due = self.due(key, umo, when)
                except (ValueError, OverflowError):
                    logger.warning("[feed_hub] 会话计划无效 %s", key)
                    continue
                if not due:
                    continue
                if self.rules[umo].get("mode") == "digest":
                    by_digest.setdefault(umo, []).append(key)
                else:
                    by_source.setdefault(key, set()).add(umo)

        async def send_one(key, members):
            try:
                await self.plugin.scheduler.push_source(
                    sources.SOURCE_MAP[key],
                    origin="scheduled",
                    only=members,
                    override_at=when,
                )
            except Exception:  # noqa: BLE001 - 保持其他会话和下轮调度可用。
                logger.exception("[feed_hub] 会话独立推送失败 %s", key)

        jobs = [send_one(key, ids) for key, ids in by_source.items()]
        if by_digest:
            jobs.append(self._send_digests(by_digest, when))
        await asyncio.gather(*jobs)

    async def _collect(self, keys, origin):
        plugin = self.plugin
        gate = asyncio.Semaphore(4)

        async def fetch(key):
            src = sources.SOURCE_MAP[key]
            try:
                async with gate:
                    raw = await plugin.scheduler.fetch_raw(src)
                if raw is None:
                    raise ValueError
                variants = {}
                for mode in steam.MODES if key == "steam" else ("hot",):
                    content = steam.select_board(raw, mode) if key == "steam" else raw
                    if key == "steam" and not content["items"]:
                        continue
                    block = section(src, content)
                    if block:
                        variants[mode] = (
                            block,
                            plugin.scheduler._signature(src, content),
                        )
                return key, variants
            except Exception:  # noqa: BLE001 - 单个栏目失败不影响早报其他栏目。
                await plugin.history.write(
                    Fetch(
                        src.name,
                        origin,
                        "error",
                        "早报栏目获取失败。",
                        source="src_" + key,
                    )
                )
                return key, None

        return dict(await asyncio.gather(*(fetch(k) for k in dict.fromkeys(keys))))

    def _variant(self, results, key, umo):
        mode = self.board_for(umo) if key == "steam" else "hot"
        return (results.get(key) or {}).get(mode)

    @staticmethod
    def _text(when, blocks):
        return (
            "🗞 每日早报 · "
            + when.strftime("%m 月 %d 日")
            + "\n\n"
            + "\n\n".join(blocks)
        )

    async def preview(self, umo):
        keys = [
            k
            for k in self.plugin.subs.list_for_umo(umo)
            if self.eligible(k)
            and (k != "game" or self.plugin.cfg.src(k).get("rawg_api_key"))
        ]
        results = await self._collect(keys, "preview")
        sections = [
            data[0] for key in results if (data := self._variant(results, key, umo))
        ]
        if not sections:
            raise ValueError("没有可合并的内置资讯，请检查选择、来源开关或网络。")
        text = self._text(self.now(), sections)
        await self.plugin.history.write(
            Fetch("每日早报", "preview", "ok", "早报预览，未发送。", text, "digest")
        )
        return [{"type": "text", "value": text}]

    @asynccontextmanager
    async def _lock_sources(self, keys):
        # 与单条推送、预览补发使用同一组锁，按固定顺序获取，防止并发重复投递。
        async with AsyncExitStack() as stack:
            for key in sorted(keys):
                await stack.enter_async_context(
                    self.plugin.scheduler.delivery_lock(key)
                )
            yield

    async def _send_digests(self, by_digest, when):
        plugin = self.plugin
        results = await self._collect(
            (k for keys in by_digest.values() for k in keys), "scheduled"
        )
        async with self._lock_sources(results):
            cache = (
                await plugin._dedup_store.read()
                if plugin.cfg.bool("enable_dedup")
                else {}
            )
            sent = {}

            async def deliver(umo, keys):
                if (
                    self.rules.get(umo, {}).get("mode") != "digest"
                    or not plugin.cfg.bool("push_enabled")
                    or self.quiet(umo)
                    or plugin.subs.is_paused(umo)
                ):
                    return None
                sections = []
                signatures = {}
                for key in keys:
                    if (
                        not (result := self._variant(results, key, umo))
                        or not self.due(key, umo, when)
                        or umo not in plugin.subs.delivery_targets(key)
                    ):
                        continue
                    block, sig = result
                    old = cache.get(key, {})
                    if (old.get(umo) if isinstance(old, dict) else old) == sig:
                        continue
                    signatures[key] = sig
                    sections.append(block)
                if not sections:
                    record = Fetch(
                        "每日早报",
                        "scheduled",
                        "unchanged",
                        "没有可发送的新内容。",
                        source="digest",
                    )
                    record.delivery(umo, "skipped", "内容重复、来源不可用或会话已变更")
                else:
                    text = self._text(when, sections)
                    record = Fetch(
                        "每日早报",
                        "scheduled",
                        "ok",
                        f"合并 {len(sections)} 项资讯。",
                        text,
                        "digest",
                        signature=json.dumps(signatures),
                    )
                    try:
                        success = await plugin._send_rendered(
                            umo, [{"type": "text", "value": text}]
                        )
                    except Exception:  # noqa: BLE001 - 单一会话发送失败不能阻断其余会话。
                        success = False
                    if success:
                        record.delivery(umo, "sent", "合并早报")
                        for key, sig in signatures.items():
                            sent.setdefault((key, sig), []).append(umo)
                    else:
                        record.delivery(umo, "failed", "早报发送失败")
                return record

            # 控制并发并批量写历史，避免群较多时逐个等待消息平台。
            entries = list(by_digest.items())
            for offset in range(0, len(entries), 5):
                records = await asyncio.gather(
                    *(deliver(umo, keys) for umo, keys in entries[offset : offset + 5])
                )
                await plugin.history.write(*(r for r in records if r))
            for (key, signature), recipients in sent.items():
                await plugin.scheduler.remember_delivery(key, recipients, signature)

    async def retry_digest(self, uid, umo, parts):
        plugin = self.plugin
        row = await plugin.history.delivery(uid)
        signatures = json.loads(row["signature"])
        async with self._lock_sources(signatures):
            # 等锁时，另一个请求可能已补发，需重新读取记录。
            row = await plugin.history.delivery(uid)
            if (
                self.rules.get(umo, {}).get("mode") != "digest"
                or self.quiet(umo)
                or not plugin.cfg.bool("push_enabled")
                or not signatures
                or any(
                    not self.eligible(k) or umo not in plugin.subs.delivery_targets(k)
                    for k in signatures
                )
            ):
                raise ValueError("早报方案、免打扰或收件名单已变化，无法补发。")
            for key, sig in signatures.items():
                if await plugin.scheduler.already_sent(key, umo, sig):
                    raise ValueError(
                        "其中部分资讯已送达，请预览当前早报后再决定是否测试发送。"
                    )
            if not await plugin._send_rendered(umo, parts):
                raise ValueError("早报补发失败，请检查发送权限。")
            await plugin.history.finish("sent", "已手动补发文字版", uid=uid)
            if not row["newer"]:
                for key, sig in signatures.items():
                    await plugin.scheduler.remember_delivery(key, [umo], sig)
