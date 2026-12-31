"""最近 72 小时的抓取记录。推送明细只存目标标识、状态与必要的补发文字。"""

import asyncio
import hashlib
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from .kinds import ai_items
from .log import logger
from .sources import render_text

RETENTION = 72 * 3600
PAGE_SIZE = 15
ORIGINS = (
    "scheduled",
    "push",
    "command",
    "tool",
    "rss",
    "preview",
    "test",
    "retry",
    "watch",
)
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
    source: str = ""
    outcomes: list = field(default_factory=list)
    signature: str = ""

    def delivery(self, target, state, reason="", *, job="", article=""):
        self.outcomes.append((target, state, reason, job, article))

    def builtin(self, source, raw, limit):
        """复用各资讯源的文字版，图片推送也有可搜索的标题。"""
        if raw is None:
            return
        if source.key == "steam" and not raw.get("items"):
            self.status, self.note = (
                "empty",
                f"检查 {raw['scanned']} 款游戏，没有可核实的匹配折扣。",
            )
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
                CREATE TABLE IF NOT EXISTS deliveries (
                    uid TEXT PRIMARY KEY, fetch_id INTEGER NOT NULL, stamp INTEGER NOT NULL,
                    target TEXT NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL,
                    job TEXT NOT NULL, article TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS delivery_fetch ON deliveries(fetch_id);
                CREATE INDEX IF NOT EXISTS delivery_stamp ON deliveries(stamp, state);
                CREATE INDEX IF NOT EXISTS delivery_job ON deliveries(job) WHERE job != '';
                CREATE INDEX IF NOT EXISTS fetch_time ON fetches(stamp);
                CREATE INDEX IF NOT EXISTS fetch_content ON fetches(digest);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(fetches)")}
            if "source" not in columns:
                db.execute(
                    "ALTER TABLE fetches ADD COLUMN source TEXT NOT NULL DEFAULT ''"
                )
            if "signature" not in columns:
                db.execute(
                    "ALTER TABLE fetches ADD COLUMN signature TEXT NOT NULL DEFAULT ''"
                )
            expired = db.execute(
                "SELECT 1 FROM fetches WHERE stamp <= ? LIMIT 1", (cutoff,)
            ).fetchone()
            if expired:
                db.execute(
                    "DELETE FROM deliveries WHERE fetch_id IN (SELECT id FROM fetches WHERE stamp <= ?)",
                    (cutoff,),
                )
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
                cursor = db.execute(
                    "INSERT INTO fetches(stamp,name,origin,status,note,digest,source,signature) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        stamp,
                        _clean(item.name)[:120] or "未命名来源",
                        item.origin,
                        item.status,
                        _clean(item.note)[:200],
                        digest,
                        item.source,
                        item.signature,
                    ),
                )
                for target, state, reason, job, article in item.outcomes:
                    db.execute(
                        "INSERT INTO deliveries VALUES(?,?,?,?,?,?,?,?)",
                        (
                            uuid4().hex,
                            cursor.lastrowid,
                            stamp,
                            target,
                            state,
                            _clean(reason)[:160],
                            job,
                            _clean(article)[:1200],
                        ),
                    )

        try:
            await self._access(insert)
        except Exception as exc:  # noqa: BLE001 - 记录存储异常不影响抓取、推送或轮询。
            logger.warning("[feed_hub] 运营记录写入失败 %s", type(exc).__name__)

    async def finish(self, state, reason, *, job="", uid=""):
        """RSS 任务和手动补发使用稳定标识，避免重新记成一次抓取。"""
        if not job and not uid:
            return

        def update(db):
            selector = "uid=?" if uid else "job=? AND job != ''"
            db.execute(
                "UPDATE deliveries SET state=?,reason=?,stamp=? WHERE " + selector,
                (state, _clean(reason)[:160], int(self._clock()), uid or job),
            )

        try:
            await self._access(update)
        except (sqlite3.Error, OSError) as exc:
            logger.warning("[feed_hub] 更新推送结果失败 %s", type(exc).__name__)

    async def sync_jobs(self, removed, restored):
        """随退订或撤销更新排队状态，保留已送达的结果。"""
        if not removed and not restored:
            return

        def update(db):
            now = int(self._clock())
            db.executemany(
                "UPDATE deliveries SET state='skipped', reason='订阅已变更，任务已取消', stamp=? "
                "WHERE job=? AND state IN ('pending','failed')",
                [(now, key) for key in removed if key],
            )
            db.executemany(
                "UPDATE deliveries SET state=?,reason='已恢复待发任务', stamp=? "
                "WHERE job=? AND state='skipped' AND reason='订阅已变更，任务已取消'",
                [
                    ("failed" if attempts else "pending", now, key)
                    for key, attempts in restored.items()
                    if key
                ],
            )

        try:
            await self._access(update)
        except (sqlite3.Error, OSError) as exc:
            logger.warning("[feed_hub] 更新取消的待发记录失败 %s", type(exc).__name__)

    async def delivery(self, uid):
        def read(db):
            row = db.execute(
                """SELECT d.*, f.name, f.source, f.origin, f.signature, c.body,
                EXISTS (SELECT 1 FROM deliveries later JOIN fetches n ON later.fetch_id=n.id
                    WHERE later.target=d.target AND n.source=f.source AND n.id>f.id
                    AND later.state='sent' AND n.origin IN ('scheduled','push')) newer
                FROM deliveries d
                JOIN fetches f ON f.id=d.fetch_id JOIN content c ON c.digest=f.digest
                WHERE d.uid=? AND d.state='failed'""",
                (uid,),
            ).fetchone()
            return dict(row) if row else None

        if not isinstance(uid, str) or not (row := await self._access(read)):
            raise ValueError("失败记录已过期或已处理，请刷新记录。")
        return row

    def _range(self, period):
        now = datetime.fromtimestamp(self._clock())
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if period == "yesterday":
            start -= timedelta(days=1)
        return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())

    async def overview(self, *, by_target=False):
        def read(db):
            bounds = self._range("today")
            counts = dict(
                db.execute(
                    "SELECT state,count(*) FROM deliveries WHERE stamp>=? AND stamp<? GROUP BY state",
                    bounds,
                )
            )
            errors = db.execute(
                "SELECT count(*) FROM fetches WHERE stamp>=? AND stamp<? AND status='error'",
                bounds,
            ).fetchone()[0]
            result = {
                "sent": counts.get("sent", 0),
                "failed": counts.get("failed", 0),
                "errors": errors,
            }
            if by_target:
                result["by_target"] = {
                    target: {"sent": sent, "failed": failed}
                    for target, sent, failed in db.execute(
                        "SELECT target,sum(state='sent'),sum(state='failed') FROM deliveries WHERE stamp>=? AND stamp<? GROUP BY target",
                        bounds,
                    )
                }
            return result

        return await self._access(read)

    async def query(self, payload):
        origin = payload.get("origin", "")
        status = payload.get("status", "")
        name = payload.get("name", "")
        query = payload.get("query", "")
        page = payload.get("page", 1)
        period = payload.get("period", "recent")
        delivery = payload.get("delivery", "")
        target = payload.get("target", "")
        repeat_of = payload.get("repeat_of", 0)
        merge = payload.get("merge", False)
        if (
            origin not in ("", *ORIGINS)
            or status not in ("", *RESULTS)
            or period not in ("recent", "today", "yesterday")
            or delivery not in ("", "sent", "failed", "skipped", "pending", "issues")
            or not isinstance(target, str)
            or len(target) > 1024
            or (target and payload.get("include_targets") is not True)
            or type(repeat_of) is not int
            or not 0 <= repeat_of < 2**63
            or type(merge) is not bool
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
            if repeat_of:
                # 展开合并组时只查所点的同日同来源记录，仍可按原分页浏览。
                filters.append("""(date(f.stamp,'unixepoch','localtime'),f.name,f.source,f.origin,f.status,f.digest,f.note)
                    = (SELECT date(stamp,'unixepoch','localtime'),name,source,origin,status,digest,note FROM fetches WHERE id=?)
                    AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.fetch_id=f.id AND d.state IN ('failed','pending'))""")
                args.append(repeat_of)
            if target:
                filters.append(
                    "EXISTS (SELECT 1 FROM deliveries d WHERE d.fetch_id=f.id AND d.target=?)"
                )
                args.append(target)
            if origin:
                filters.append("f.origin=?")
                args.append(origin)
            if name:
                filters.append("f.name=?")
                args.append(name)
            if query.strip():
                filters.append(
                    "(instr(lower(f.name),lower(?))>0 OR instr(lower(f.note),lower(?))>0 "
                    "OR f.digest IN (SELECT digest FROM content WHERE instr(lower(body),lower(?))>0))"
                )
                args.extend([query.strip()] * 3)
            bounds = self._range(period) if period != "recent" else ()
            if delivery:
                condition = "EXISTS (SELECT 1 FROM deliveries d WHERE d.fetch_id=f.id AND d.state=?"
                args.append("failed" if delivery == "issues" else delivery)
                if target:
                    condition += " AND d.target=?"
                    args.append(target)
                if bounds:
                    condition += " AND d.stamp>=? AND d.stamp<?"
                    args.extend(bounds)
                condition += ")"
                if delivery == "issues":
                    condition = "(" + condition + " OR (f.status='error'"
                    if bounds:
                        condition += " AND f.stamp>=? AND f.stamp<?"
                        args.extend(bounds)
                    condition += "))"
                filters.append(condition)
            elif bounds:
                filters.append("f.stamp>=? AND f.stamp<?")
                args.extend(bounds)
            base = " FROM fetches f WHERE " + (" AND ".join(filters) or "1")
            counts = dict.fromkeys(RESULTS, 0)
            counts.update(
                db.execute(
                    "SELECT f.status,count(*)" + base + " GROUP BY f.status", args
                )
            )
            total = counts[status] if status else sum(counts.values())
            if status:
                base += " AND f.status=?"
                args.append(status)
            # 合并同一天相同的数据。存在失败或待发送目标时保留单次入口，以免隐藏待处理任务。
            if merge and not delivery and not repeat_of:
                base += """ GROUP BY date(f.stamp,'unixepoch','localtime'), f.name, f.source, f.origin, f.status, f.digest, f.note,
                       CASE WHEN EXISTS(SELECT 1 FROM deliveries d WHERE d.fetch_id=f.id AND d.state IN ('failed','pending')) THEN f.id ELSE 0 END"""
                sub = (
                    "SELECT max(f.id) id, count(*) repeats, min(f.stamp) first_stamp"
                    + base
                )
                groups = db.execute(
                    "SELECT count(*) FROM (" + sub + ")", args
                ).fetchone()[0]
            else:
                sub = "SELECT f.id,1 repeats,f.stamp first_stamp" + base
                groups = total
            pages = max(1, (groups + PAGE_SIZE - 1) // PAGE_SIZE)
            current = min(page, pages)
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT f.id,f.source,f.stamp,f.name,f.origin,f.status,f.note,c.body,s.repeats,s.first_stamp FROM ("
                    + sub
                    + ") s JOIN fetches f ON f.id=s.id JOIN content c ON f.digest=c.digest "
                    "ORDER BY f.stamp DESC, f.id DESC LIMIT ? OFFSET ?",
                    [*args, PAGE_SIZE, (current - 1) * PAGE_SIZE],
                )
            ]
            for row in rows:
                row["deliveries"] = (
                    [
                        dict(d)
                        for d in db.execute(
                            "SELECT uid,target,state,reason,stamp FROM deliveries WHERE fetch_id=? ORDER BY rowid",
                            (row["id"],),
                        )
                    ]
                    if payload.get("include_targets") is True
                    else []
                )
                for item in row["deliveries"]:
                    item["local_time"] = datetime.fromtimestamp(
                        item["stamp"]
                    ).isoformat(timespec="seconds")
                row["local_time"] = datetime.fromtimestamp(row["stamp"]).isoformat(
                    timespec="seconds"
                )
            return {
                "rows": rows,
                "names": names,
                "counts": counts,
                "page": current,
                "pages": pages,
                "total": total,
                "groups": groups,
                "today": datetime.fromtimestamp(self._clock()).date().isoformat(),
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
