"""RSS 与 Atom。轮询仅更新游标和发送队列，管理操作只修改订阅。"""

import asyncio
import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

from .history import Fetch
from .log import logger
from .targets import targets


def http_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
        raise ValueError("请填写不含账号密码的 HTTP 或 HTTPS 地址。")
    if any(c.isspace() for c in url) or parsed.port == 0:
        raise ValueError("请检查网址中的空格或端口。")
    return url


def clean(text):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def tag(node):
    return node.tag.rsplit("}", 1)[-1].lower()


def content(node, *names):
    for name in names:
        for child in node:
            if tag(child) == name:
                value = "".join(child.itertext()).strip()
                if value:
                    return value
    return ""


def parse_feed(payload, limit=50, base=""):
    root = ET.fromstring(payload)
    if tag(root) not in {"rss", "feed", "rdf"}:
        raise ValueError("无法识别订阅格式")
    channel = next((n for n in root if tag(n) == "channel"), root)
    if tag(root) == "rss" and channel is root:
        raise ValueError("订阅缺少 channel")
    entries = {}
    for node in root if tag(root) == "rdf" else channel:
        if tag(node) not in {"item", "entry"}:
            continue
        title = clean(content(node, "title"))[:300]
        summary = clean(content(node, "description", "summary", "content", "encoded"))[
            :500
        ]
        title = title or summary[:80]
        uid = content(node, "guid", "id")
        link = next(
            (
                c.get("href") or (c.text or "").strip()
                for c in node
                if tag(c) == "link" and c.get("rel", "alternate") == "alternate"
            ),
            "",
        )
        link = urljoin(base, link) if link else uid
        if not link.lower().startswith(("https://", "http://")):
            link = ""
        key = (uid or link or title)[:2048]
        if title and key:
            entries[key] = {
                "id": key,
                "title": title,
                "link": link[:2048],
                "summary": summary,
            }
        if len(entries) >= limit:
            break
    return clean(content(channel, "title"))[:100], list(entries.values())


def words(values):
    if not isinstance(values, list) or any(not isinstance(w, str) for w in values):
        raise ValueError("请逐行填写列表。")
    return list(dict.fromkeys(w.strip() for w in values if w.strip()))


def accepts(item, rules):
    text = (item["title"] + "\n" + item["summary"]).casefold()
    deny = rules.get("exclude", [])
    allow = rules.get("keywords", [])
    return not any(x.casefold() in text for x in deny) and (
        not allow or any(x.casefold() in text for x in allow)
    )


class RssSubscriptions:
    def __init__(self, store, client, send_rendered, *, cfg, platform, history=None):
        self.store = store
        self.history = history
        self.client = client
        self.send_rendered = send_rendered
        self.cfg = cfg
        self.platform = platform
        self._task = None
        self._wake = asyncio.Event()
        self.delivery_lock = asyncio.Lock()
        self.delivery = None

    def active(self):
        return self.cfg.bool("push_enabled") and self.cfg.bool("rss_enabled")

    def recipients(self, feed):
        return targets(feed.get("targets", []), self.platform(), strict=False)

    async def add(self, name, url, umo):
        name = name.strip()
        if not name or len(name) > 100:
            raise ValueError("订阅名称应为 1 到 100 个字符。")
        key = name.casefold()
        http_url(url)

        def change(data):
            feeds = data.setdefault("feeds", {})
            feed = feeds.setdefault(
                key, {"name": name, "url": url, "enabled": True, "targets": []}
            )
            if feed["url"] != url:
                raise ValueError("该名称已被使用，请换一个名称。")
            if umo not in self.recipients(feed):
                feed["targets"].append(umo)
                return True
            return False

        added = await self.store.edit(change)
        if added:
            self._wake.set()
        return added

    async def remove(self, name, umo):
        key = name.strip().casefold()
        removed = set()

        def change(data):
            feed = data.get("feeds", {}).get(key)
            if not feed or umo not in self.recipients(feed):
                return False
            feed["targets"] = [
                t
                for t in feed["targets"]
                if umo not in targets([t], self.platform(), strict=False)
            ]
            feed.get("filters", {}).pop(umo, None)
            if not feed["targets"]:
                del data["feeds"][key]
            removed.update(
                p["id"]
                for p in data.get("pending", [])
                if p.get("id") and (p.get("key"), p["umo"]) == (key, umo)
            )
            data["pending"] = [
                p
                for p in data.get("pending", [])
                if (p.get("key"), p["umo"]) != (key, umo)
            ]
            return True

        result = await self.store.edit(change)
        if self.history and removed:
            await self.history.sync_jobs(removed, {})
        return result

    async def set_filter(self, name, field, values, umo):
        def change(data):
            feed = data.get("feeds", {}).get(name.strip().casefold())
            if not feed or umo not in self.recipients(feed):
                return False
            feed.setdefault("filters", {}).setdefault(umo, {})[field] = words(values)
            return True

        return await self.store.edit(change)

    async def list_for(self, umo):
        data = await self.store.read()
        return [
            {"name": f["name"], "enabled": f.get("enabled", True)}
            for f in data.get("feeds", {}).values()
            if umo in self.recipients(f)
        ]

    async def start(self):
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def refresh(self):
        self._wake.set()

    async def _fetch(self, url):
        session = await self.client._get_session()
        async with session.get(
            url,
            headers={"User-Agent": "AstrBot-feed-hub/1.1"},
            timeout=self.cfg.int("request_timeout"),
        ) as response:
            response.raise_for_status()
            payload = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                payload.extend(chunk)
                if len(payload) > 4 * 1024 * 1024:
                    raise ValueError("订阅内容超过 4 MB")
            return parse_feed(bytes(payload), base=str(response.url))

    def _enqueue(self, data, key, url, title, entries):
        feed = data.get("feeds", {}).get(key)
        if (
            not self.active()
            or not feed
            or not feed.get("enabled", True)
            or feed["url"] != url
        ):
            return
        recipients = self.recipients(feed)
        if not recipients:
            return
        # 暂停的会话不积压新文章，仍推进共享游标，恢复后不会集中补发。
        paused = self.cfg.paused_targets(self.platform())
        paused_here = [umo for umo in recipients if umo in paused]
        recipients = [umo for umo in recipients if umo not in paused]
        outcomes = []
        muted = [
            u for u in recipients if self.delivery and self.delivery.quiet(u) == "skip"
        ]
        recipients = [u for u in recipients if u not in muted]
        filtered = {umo: 0 for umo in recipients}
        seen = feed.get("seen", [])
        initialized = feed.get("initialized", bool(seen))
        pending = data.setdefault("pending", [])
        initial_queue_size = len(pending)
        fresh = []
        for item in reversed(entries):
            if item["id"] in seen:
                continue
            fresh.append(item)
            if initialized:
                for umo in recipients:
                    rules = {**feed, **feed.get("filters", {}).get(umo, {})}
                    if accepts(item, rules):
                        pending.append(
                            {
                                "id": uuid4().hex,
                                "key": key,
                                "umo": umo,
                                "item": item,
                                "attempts": 0,
                            }
                        )
                        outcomes.append(
                            (
                                umo,
                                "pending",
                                item["title"],
                                pending[-1]["id"],
                                item["title"] + "\n" + item.get("summary", ""),
                            )
                        )
                    else:
                        filtered[umo] += 1
            seen.append(item["id"])
        feed.update(
            title=title,
            seen=seen[-500:],
            initialized=True,
            checked=datetime.now().isoformat(timespec="seconds"),
            failed=False,
        )

        if initialized and fresh:
            outcomes.extend((u, "skipped", "免打扰时段", "", "") for u in muted)
            outcomes.extend(
                (umo, "skipped", "会话已暂停", "", "") for umo in paused_here
            )
            outcomes.extend(
                (umo, "skipped", f"过滤规则排除 {n} 篇", "", "")
                for umo, n in filtered.items()
                if n
            )
        return (
            feed["name"],
            initialized,
            fresh[::-1],
            len(pending) - initial_queue_size,
            outcomes,
        )

    async def _deliver(self):
        # 与管理页单条补发共用锁，防止同一个待发送任务被取出两次。
        async with self.delivery_lock:
            await self._deliver_locked()

    async def _deliver_locked(self):
        snapshot = await self.store.read()
        for job in snapshot.get("pending", []):
            if not self.active():
                return
            key, umo = job.get("key"), job["umo"]
            data = await self.store.read()
            feed = data.get("feeds", {}).get(key)
            if job not in data.get("pending", []):
                continue
            if feed and (
                not feed.get("enabled", True)
                or umo in self.cfg.paused_targets(self.platform())
                or (self.delivery and self.delivery.quiet(umo))
            ):
                continue
            retry = False
            attempted = False
            item = job.get("item")
            if (
                feed
                and item
                and umo in self.recipients(feed)
                and accepts(item, {**feed, **feed.get("filters", {}).get(umo, {})})
            ):
                attempted = True
                message = "\n".join(
                    filter(
                        None,
                        [
                            "📰 " + (feed.get("title") or feed["name"]),
                            item["title"],
                            item["summary"],
                            item["link"],
                        ],
                    )
                )
                try:
                    retry = not await self.send_rendered(
                        umo, [{"type": "text", "value": message}]
                    )
                except Exception as exc:  # noqa: BLE001 - 单个平台的发送异常不能阻塞其他会话。
                    logger.warning("[feed_hub] RSS 发送失败 %s", type(exc).__name__)
                    retry = True

            def finish(current, job=job, retry=retry, key=key):
                queue = current.get("pending", [])
                # 发送过程中订阅可能改名或被移除，用稳定标识定位当前任务。
                for index, entry in enumerate(queue):
                    if (job.get("id") and entry.get("id") == job["id"]) or entry == job:
                        queue.pop(index)
                        if retry and job["attempts"] < 5:
                            queue.append({**entry, "attempts": entry["attempts"] + 1})
                        elif retry:
                            logger.warning("[feed_hub] RSS 已达补发上限，订阅 %s", key)
                        break

            await self.store.edit(finish)
            if self.history and job.get("id"):
                state = "failed" if retry else "sent" if attempted else "skipped"
                reason = (
                    "规则已变更"
                    if not attempted
                    else ("发送失败" if retry else "已送达")
                )
                title = (item or {}).get("title", "")
                await self.history.finish(state, reason + " · " + title, job=job["id"])

    async def poll_once(self):
        if not self.active():
            return
        data = await self.store.read()
        by_url = {}
        for key, feed in data.get("feeds", {}).items():
            if feed.get("enabled", True) and self.recipients(feed):
                by_url.setdefault(feed["url"], []).append(key)
        sem = asyncio.Semaphore(4)

        async def poll(url, keys):
            async with sem:
                if not self.active():
                    return
                try:
                    title, items = await self._fetch(url)
                except Exception as exc:  # noqa: BLE001 - 隔离第三方订阅源和解析器异常。
                    logger.warning(
                        "[feed_hub] 订阅 %s 抓取失败 %s", keys, type(exc).__name__
                    )

                    def failed(current):
                        for key in keys:
                            feed = current.get("feeds", {}).get(key)
                            if (
                                feed
                                and feed.get("url") == url
                                and feed.get("enabled", True)
                            ):
                                feed.update(
                                    checked=datetime.now().isoformat(
                                        timespec="seconds"
                                    ),
                                    failed=True,
                                )

                    await self.store.edit(failed)
                    if self.history:
                        reason = "订阅获取失败，请检查订阅地址或网络。"
                        if isinstance(exc, TimeoutError):
                            reason = "订阅请求超时。"
                        elif isinstance(exc, (ET.ParseError, ValueError)):
                            reason = "无法解析订阅内容，请检查 RSS 或 Atom 格式。"
                        await self.history.write(
                            *(
                                Fetch(
                                    data["feeds"][key]["name"],
                                    "rss",
                                    "error",
                                    reason,
                                    source="rss:" + key,
                                )
                                for key in keys
                            )
                        )
                    return

                def enqueue(current):
                    return [
                        self._enqueue(current, key, url, title, items) for key in keys
                    ]

                results = await self.store.edit(enqueue)
                if self.history:
                    records = []
                    for key, result in zip(keys, results, strict=True):
                        if result is None:
                            entry = Fetch(
                                data["feeds"][key]["name"],
                                "rss",
                                "ok",
                                "订阅已变更，本次结果未入队。",
                            )
                        else:
                            name, initialized, fresh, queued, outcomes = result
                            entry = Fetch.rss(name, items, initialized, fresh, queued)
                            for umo, state, reason, job, article in outcomes:
                                entry.delivery(
                                    umo, state, reason, job=job, article=article
                                )
                        entry.source = "rss:" + key
                        records.append(entry)
                    await self.history.write(*records)

        await asyncio.gather(*(poll(url, keys) for url, keys in by_url.items()))
        await self._deliver()

    async def _loop(self):
        while True:
            self._wake.clear()
            try:
                await self.poll_once()
            except Exception:  # noqa: BLE001 - 保留轮询任务，下个周期继续。
                logger.exception("[feed_hub] RSS 轮询异常")
            try:
                await asyncio.wait_for(
                    self._wake.wait(), max(60, self.cfg.int("rss_poll_interval"))
                )
            except TimeoutError:
                pass
