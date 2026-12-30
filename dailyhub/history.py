"""最近 72 小时的抓取记录。只接收会展示的资讯文字，不保存请求、会话或配置。"""

import asyncio
import hashlib
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .kinds import ai_items
from .log import logger
from .sources import render_text

RETENTION = 72 * 3600
PAGE_SIZE = 15
ORIGINS = ("scheduled", "push", "command", "tool", "rss")
RESULTS = ("ok", "unchanged", "empty", "error")
_URL = re.compile(r"(?i)https?://[^\s<>]+")
_SECRET = re.compile(
    r"(?i)\b(token|api[_-]?key|secret|password|authorization)\s*[:=]\s*\S+"
)
_LIMIT = 24000


def _clean(value):
    text = _URL.sub("", str(value)).replace("\x00", "")
    text = _SECRET.sub(r"\1=***", text)
    return "\n".join(
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("🔗")
    ).strip()


@dataclass
class Fetch:
    name: str
    origin: str
    status: str = "error"
    note: str = "获取失败，请检查来源或网络。"
    body: str = ""

    def builtin(self, source, raw, limit):
        """复用各资讯源的文字版，图片推送也有可搜索的标题。"""
        if raw is None:
            return
        self.status, self.note = "ok", ""
        try:
            text = render_text(source, raw, limit)
            _, _, details = text.partition("\n")
            body = _clean(details)
            if source.key == "ai" and isinstance(raw, dict):
                # 摘要可能省略条目，记录中保留给用户检索的原始标题。
                if raw.get("summary"):
                    headings = [
                        f"{item['rank']}. {item['title']}"
                        for item in ai_items(raw, 99)
                        if item["title"]
                    ]
                    if headings:
                        body += "\n今日概览\n" + "\n".join(headings)
                if not body or body == "暂无概览数据":
                    body = _clean(raw.get("title") or "")
            if not body or body in {"暂无数据", "暂无概览数据", "暂无即将发售的游戏"}:
                self.status, self.note = "empty", "来源未返回可展示的条目。"
                return
            self.body = body
        except Exception:  # noqa: BLE001 - 预览格式问题不能阻断原有出图或发送。
            self.note = "已获取内容，无法生成文字预览。"

    @classmethod
    def rss(cls, name, items, initialized, fresh, queued):
        if not items:
            return cls(name, "rss", "empty", "订阅中没有文章。")
        if not initialized:
            status, note = (
                "ok",
                f"首次读取 {len(items)} 篇，已记录已有文章，不补发旧内容。",
            )
        elif fresh:
            status, note = "ok", f"新增 {len(fresh)} 篇，加入发送队列 {queued} 条。"
        else:
            status, note = "unchanged", f"读取 {len(items)} 篇，暂无新文章。"
        body = []
        for i, item in enumerate(fresh if initialized and fresh else items, 1):
            title = _clean(item["title"])
            excerpt = _clean(item.get("summary", ""))
            body.append(f"{i}. {title or '未命名文章'}")
            if excerpt and excerpt != title and status != "unchanged":
                body.append(excerpt[:150] + ("…" if len(excerpt) > 150 else ""))
        return cls(name, "rss", status, note, "\n".join(body))


class History:
    """每次写入和查询都清理过期数据。重复轮询的相同正文只占一份空间。"""

    def __init__(self, path, clock=time.time):
        self.path = Path(path)
        self._clock = clock
        self._lock = asyncio.Lock()
        self._task = None

    def _run(self, fn):
        cutoff = int(self._clock()) - RETENTION
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.executescript("""
                CREATE TABLE IF NOT EXISTS content (
                    digest BLOB PRIMARY KEY, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS fetches (
                    id INTEGER PRIMARY KEY, stamp INTEGER NOT NULL,
                    name TEXT NOT NULL, origin TEXT NOT NULL,
                    status TEXT NOT NULL, note TEXT NOT NULL, digest BLOB NOT NULL
                );
                CREATE INDEX IF NOT EXISTS fetch_time ON fetches(stamp);
                CREATE INDEX IF NOT EXISTS fetch_content ON fetches(digest);
            """)
            deleted = db.execute("DELETE FROM fetches WHERE stamp <= ?", (cutoff,))
            if deleted.rowcount:
                db.execute(
                    "DELETE FROM content WHERE NOT EXISTS (SELECT 1 FROM fetches f WHERE f.digest = content.digest)"
                )
            return fn(db) if fn else None

    async def _access(self, fn):
        async with self._lock:
            return await asyncio.to_thread(self._run, fn)

    async def write(self, *entries):
        if not entries:
            return
        stamp = int(self._clock())

        def insert(db):
            for item in entries:
                text = _clean(item.body)
                if len(text) > _LIMIT:
                    text = text[:_LIMIT] + "\n…（内容过长，已截取）"
                digest = hashlib.sha256(text.encode()).digest()
                db.execute("INSERT OR IGNORE INTO content VALUES(?,?)", (digest, text))
                db.execute(
                    "INSERT INTO fetches(stamp,name,origin,status,note,digest) VALUES(?,?,?,?,?,?)",
                    (
                        stamp,
                        _clean(item.name)[:120] or "未命名来源",
                        item.origin,
                        item.status,
                        _clean(item.note)[:200],
                        digest,
                    ),
                )

        try:
            await self._access(insert)
        except Exception as exc:  # noqa: BLE001 - 记录存储异常不影响抓取、推送或轮询。
            logger.warning("[feed_hub] 运营记录写入失败 %s", type(exc).__name__)

    async def query(self, payload):
        """来源和关键词先筛选，状态统计对应筛选后的全部页。"""
        origin = payload.get("origin", "")
        status = payload.get("status", "")
        name = payload.get("name", "")
        query = payload.get("query", "")
        page = payload.get("page", 1)
        if (
            origin not in ("", *ORIGINS)
            or status not in ("", *RESULTS)
            or type(page) is not int
            or page < 1
            or not isinstance(name, str)
            or not isinstance(query, str)
            or len(name) > 120
            or len(query) > 100
        ):
            raise ValueError("请检查运营记录筛选条件。")

        def read(db):
            names = [
                r[0]
                for r in db.execute("SELECT DISTINCT name FROM fetches ORDER BY name")
            ]
            args, filters = [], []
            if origin:
                filters.append("f.origin = ?")
                args.append(origin)
            if name:
                filters.append("f.name = ?")
                args.append(name)
            if query.strip():
                # RSS 频繁轮询会重复引用相同正文，每份正文只进行一次关键词匹配。
                filters.append(
                    "(instr(lower(f.name), lower(?)) > 0 OR instr(lower(f.note), lower(?)) > 0 "
                    "OR f.digest IN (SELECT digest FROM content WHERE instr(lower(body), lower(?)) > 0))"
                )
                args.extend([query.strip()] * 3)
            base = " WHERE " + (" AND ".join(filters) or "1")
            counts = dict.fromkeys(RESULTS, 0)
            counts.update(
                db.execute(
                    "SELECT f.status, count(*) FROM fetches f"
                    + base
                    + " GROUP BY f.status",
                    args,
                )
            )
            total = counts[status] if status else sum(counts.values())
            pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
            current = min(page, pages)
            if status:
                base += " AND f.status = ?"
                args.append(status)
            rows = db.execute(
                "SELECT f.stamp, f.name, f.origin, f.status, f.note, c.body"
                " FROM fetches f JOIN content c ON f.digest=c.digest"
                + base
                + " ORDER BY f.stamp DESC, f.id DESC LIMIT ? OFFSET ?",
                [*args, PAGE_SIZE, (current - 1) * PAGE_SIZE],
            )
            return {
                "rows": [dict(row) for row in rows],
                "names": names,
                "counts": counts,
                "page": current,
                "pages": pages,
                "total": total,
            }

        try:
            return await self._access(read)
        except (sqlite3.Error, OSError) as exc:
            raise ValueError("运营记录暂时无法读取，请检查插件数据目录。") from exc

    async def _cleanup(self):
        while True:
            if self.path.exists():
                try:
                    await self._access(None)
                except (sqlite3.Error, OSError) as exc:
                    logger.warning("[feed_hub] 运营记录清理失败 %s", type(exc).__name__)
            await asyncio.sleep(3600)

    def start(self):
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._cleanup())

    async def stop(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
