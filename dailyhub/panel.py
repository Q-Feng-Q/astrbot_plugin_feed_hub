"""管理页使用的配置快照与保存逻辑。"""

import hashlib
import json
import re
import secrets
from copy import deepcopy
from pathlib import Path

from . import backup, game_watch, profiles, routing, sources, steam
from .config import SCHEDULE_OFF
from .rss import http_url, words
from .targets import platform_id, platforms, targets

SCHEMA = json.loads(
    (Path(__file__).parents[1] / "_conf_schema.json").read_text("utf-8")
)
SCHEMA = {k: v for k, v in SCHEMA.items() if not k.startswith(("_grp_", "bulk_"))}
SECRETS = {"shortlink_api_key", "rawg_api_key"}


def settings(spec, raw):
    return {
        k: settings(v["items"], raw.get(k, {}))
        if v["type"] == "object"
        else raw.get(k, v["default"])
        for k, v in spec.items()
    }


def check_field(key, spec, value, old, platform):
    if key in SECRETS and value is None:
        return old
    label = spec["description"]
    kind = spec["type"]
    if kind == "bool" and isinstance(value, bool):
        return value
    if kind == "int" and type(value) is int:
        bounds = spec.get("slider", {"min": 1, "max": 100})
        if bounds["min"] <= value <= bounds["max"]:
            return value
        raise ValueError(f"{label} 应在 {bounds['min']} 到 {bounds['max']} 之间。")
    if kind == "list":
        values = words(value)
        if key in {"targets", "paused_targets"}:
            return targets(values, platform)
        return [http_url(url) for url in values]
    if kind == "string" and isinstance(value, str):
        value = value.strip()
        if "options" in spec and value not in spec["options"]:
            raise ValueError(f"请选择有效的{label}。")
        if key == "group_platform" and value and not re.fullmatch(r"[^:\s]+", value):
            raise ValueError("请检查平台 ID。")
        if key in {"api_base_url", "ai_rss_url", "shortlink_api_base"} and value:
            return http_url(value)
        if key in {"schedule", "hot_push_cron"} and value:
            if key == "schedule" and value.lower() in SCHEDULE_OFF:
                return "off"
            from croniter import croniter

            if len(value.split()) != 5 or not croniter.is_valid(value):
                raise ValueError("请填写有效的五段 Cron，例如 0 9 * * *。")
        if (
            key == "daily_push_time"
            and value
            and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)
        ):
            raise ValueError("每日推送时间应为 HH:MM。")
        return value
    raise ValueError(f"请检查{label}。")


def feed_list(data):
    return [
        {
            "key": key,
            "name": f["name"],
            "url": f["url"],
            "enabled": f.get("enabled", True),
            "targets": f["targets"],
            "keywords": f.get("keywords", []),
            "exclude": f.get("exclude", []),
            "filters": f.get("filters", {}),
        }
        for key, f in data.get("feeds", {}).items()
    ]


def preferences(data, config=None, platform=""):
    raw = data.get("ui", {})
    available = {"src_" + s.key for s in sources.SOURCES} | {
        "rss:" + key for key in data.get("feeds", {})
    }
    plans = []
    for plan in raw.get("plans", []):
        items = [key for key in plan["items"] if key in available]
        if items:
            plans.append({"name": plan["name"], "items": items})
    ui = {
        "plans": plans,
        "pinned": raw.get("pinned", []),
        "groups": deepcopy(raw.get("groups", [])),
        "watches": deepcopy(raw.get("watches", {})),
        "rules": deepcopy(raw.get("rules", {})),
    }
    return (
        profiles.clean_links(ui, data, config, platform)
        if config is not None
        else profiles.compact(ui)
    )


def revision(config, feeds, ui=None):
    body = json.dumps(
        [config, feeds, ui or {"plans": [], "pinned": []}],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(body.encode()).hexdigest()


def rebuild(data, rows, platform):
    if not isinstance(rows, list):
        raise TypeError("RSS 列表缺失，请刷新。")
    old = data.get("feeds", {})
    fresh, renamed, identities = {}, {}, {}
    for row in rows:
        name = row["name"].strip()
        key = name.casefold()
        if not name or len(name) > 100 or key in fresh:
            raise ValueError("RSS 名称不可为空、重复或超过 100 个字符。")
        url = http_url(row["url"].strip())
        previous = row.get("key")
        feed = old.get(previous, {})
        if previous and (previous not in old or previous in identities):
            raise ValueError("RSS 订阅已变更，请刷新。")
        if previous:
            identities[previous] = key
        if feed.get("url") != url:
            feed = {}
        elif previous:
            renamed[previous] = key
        if type(row["enabled"]) is not bool:
            raise ValueError("请检查 RSS 开关。")
        dest = targets(words(row["targets"]), platform)
        overrides = {}
        for umo, rules in row.get("filters", {}).items():
            if umo in dest:
                overrides[umo] = {
                    k: words(rules[k]) for k in ("keywords", "exclude") if k in rules
                }
        fresh[key] = dict(
            feed,
            name=name,
            url=url,
            enabled=row["enabled"],
            targets=dest,
            keywords=words(row["keywords"]),
            exclude=words(row["exclude"]),
            filters=overrides,
        )
    ui = preferences(data)
    for plan in ui["plans"]:
        plan["items"] = [
            "rss:" + identities[k[4:]] if k.startswith("rss:") else k
            for k in plan["items"]
            if not k.startswith("rss:") or k[4:] in identities
        ]
    data["feeds"] = fresh
    if "ui" in data:
        data["ui"] = {
            **ui,
            "plans": [plan for plan in ui["plans"] if plan["items"]],
            "pinned": ui["pinned"],
        }
    data["pending"] = [
        {**p, "key": renamed[p["key"]]}
        for p in data.get("pending", [])
        if p.get("key") in renamed and p["umo"] in fresh[renamed[p["key"]]]["targets"]
    ]
    return renamed


def restore_feeds(data, undo):
    # 还原配置而保留自保存以来的轮询游标、重试次数和新任务。
    old = dict(undo["feeds"])
    current = data.get("feeds", {})
    reverse = {new: key for key, new in undo["renamed"].items()}
    for name, key in reverse.items():
        previous = old[key]
        old[key] = {
            **current[name],
            **{
                k: previous.get(k, default)
                for k, default in (
                    ("name", key),
                    ("enabled", True),
                    ("targets", []),
                    ("keywords", []),
                    ("exclude", []),
                    ("filters", {}),
                )
            },
        }
    data["feeds"] = old
    queue = []
    for job in data.get("pending", []):
        key = reverse.get(job["key"])
        if key in old and job["umo"] in old[key]["targets"]:
            queue.append({**job, "key": key})
    known = {p.get("id") for p in queue}
    queue.extend(p for p in undo["pending"] if not p.get("id") or p["id"] not in known)
    data["pending"] = queue


def provider_info(context):
    """只读取本机的对话模型标识和默认模型状态，不进行推理或联网验证。"""
    ids = []
    status = {"listed": False, "default": None}
    try:
        providers = context.get_all_providers()
        if providers is not None:
            status["listed"] = True
            for provider in providers:
                try:
                    ident = provider.meta().id
                    if isinstance(ident, str) and ident.strip():
                        ids.append(ident)
                    else:
                        status["listed"] = False
                except Exception:  # noqa: BLE001 - 个别适配器不可用时不能断言模型缺失。
                    status["listed"] = False
    except Exception:  # noqa: BLE001 - 模型列表可能仍在加载。
        status["listed"] = False
    try:
        status["default"] = context.get_using_provider() is not None
    except ValueError:
        # 当前默认项并非对话模型，AI 日报将回退至原文。
        status["default"] = False
    except Exception:  # noqa: BLE001 - 老版本缺少接口时保留未知状态。
        if status["listed"] and not ids:
            status["default"] = False
    return {"providers": list(dict.fromkeys(ids)), "provider_status": status}


class Panel:
    def __init__(self, plugin):
        self.plugin = plugin
        self._undo = None

    def snapshot(self, data):
        config = settings(SCHEMA, self.plugin.config)
        feeds = feed_list(data)
        platform = platform_id(self.plugin.context, config["group_platform"])
        ui = preferences(data, config, platform)
        rev = revision(config, feeds, ui)
        for obj, key in [
            (config, "shortlink_api_key"),
            (config["src_game"], "rawg_api_key"),
        ]:
            # null 只代表已保存的密钥，缺失或仅空白的值统一视为未配置。
            obj[key] = None if str(obj[key] or "").strip() else ""
        return {
            "config": config,
            "ui": ui,
            "feeds": feeds,
            "revision": rev,
            "schema": SCHEMA,
            **provider_info(self.plugin.context),
            "platforms": [name for name, _ in platforms(self.plugin.context)],
            "sources": [
                {
                    "key": s.key,
                    "name": s.name,
                    "category": s.category,
                    "cadence": s.cadence,
                    "uses_60s": bool(s.endpoint),
                    "command": s.aliases[0],
                }
                for s in sources.SOURCES
            ],
            "pending": len(data.get("pending", [])),
            "feed_status": {
                key: {"checked": f.get("checked"), "failed": f.get("failed", False)}
                for key, f in data.get("feeds", {}).items()
            },
        }

    async def archive(self, payload, user):
        data = await self.plugin.rss.store.read()
        view = self.snapshot(data)
        if payload.get("revision") != view["revision"]:
            raise ValueError("配置已更新，请刷新后重新操作。")
        if payload["action"] == "export":
            return backup.export(view)
        if payload.get("backup") is None:
            raise ValueError("请选择每日资讯导出的配置备份。")
        if payload["action"] == "restore" and payload.get("confirm") is not True:
            raise ValueError("请先检查备份内容并确认恢复。")
        return await self.save(
            payload,
            user,
            archive=payload["backup"],
            inspect=payload["action"] == "inspect_backup",
        )

    async def save(self, payload, user="", *, archive=None, inspect=False):
        plugin = self.plugin
        refresh_rss = False

        def build(data, old):
            nonlocal refresh_rss
            if archive is not None:
                incoming, feed_rows, import_ui = backup.unpack(
                    archive, old, feed_list(data)
                )
            else:
                incoming = payload["config"]
                feed_rows = payload["feeds"]
                import_ui = None
            platform = platform_id(plugin.context, incoming["group_platform"])
            new = {}
            for key, spec in SCHEMA.items():
                if spec["type"] == "object":
                    try:
                        new[key] = {
                            **plugin.config.get(key, {}),
                            **{
                                k: check_field(
                                    k, v, incoming[key][k], old[key][k], platform
                                )
                                for k, v in spec["items"].items()
                            },
                        }
                    except ValueError as exc:
                        raise ValueError(f"{spec['description']} · {exc}") from exc
                else:
                    new[key] = check_field(key, spec, incoming[key], old[key], platform)
            before = feed_list(data)
            previous_feeds = data.get("feeds", {})
            previous_queue = data.get("pending", [])
            previous_ui = preferences(
                data, old, platform_id(plugin.context, old["group_platform"])
            )
            renamed = rebuild(data, feed_rows, platform)
            if import_ui is not None:
                data["ui"] = profiles.checked_ui(import_ui, data, new, platform)
            if inspect:
                return backup.describe(new, feed_list(data), data["ui"], before)
            # 只暂存被修改的配置和移出的任务。撤销令牌只发给当前管理端。
            original = {
                k: plugin.config.get(k, old[k])
                for k in new
                if new[k] != plugin.config.get(k, old[k])
            }
            removed = [
                job
                for job in previous_queue
                if job["key"] not in renamed
                or job["umo"] not in data["feeds"][renamed[job["key"]]]["targets"]
            ]
            # 文本编辑会自动保存。仅在订阅或轮询条件变化时唤醒 RSS 循环。
            feeds_changed = before != feed_list(data)
            refresh_rss = feeds_changed or any(
                k in original
                for k in (
                    "push_enabled",
                    "rss_enabled",
                    "rss_poll_interval",
                    "group_platform",
                )
            )
            record = {
                "user": user,
                "token": secrets.token_urlsafe(18),
                "config": original,
                "ui": previous_ui,
                "refresh_rss": refresh_rss,
            }
            if feeds_changed:
                record.update(feeds=previous_feeds, renamed=renamed, pending=removed)
            return {k: new[k] for k in original}, record

        if inspect:
            return build(await plugin.rss.store.read(), settings(SCHEMA, plugin.config))
        result = await self._commit(payload, build)
        if result.get("undo_token"):
            plugin.apply_settings(refresh_rss=refresh_rss)
        return result

    async def watch(self, payload, user):
        """网页与管理员指令共用的按会话关注。写入前重新检查修订号。"""
        plugin = self.plugin
        id_ = steam.app_id(payload["id"])
        if not id_:
            raise ValueError("请先选择正确的游戏。")
        platform = plugin._platform()
        recipients = targets(words(payload["targets"]), platform)
        if not recipients:
            raise ValueError("请先选择接收会话。")
        remove = payload.get("remove", False)
        if type(remove) is not bool:
            raise TypeError("关注操作不正确。")
        if not remove:
            plugin.games.ensure_enabled()
            game = await plugin.steam.details(id_)
            watch = game_watch.make_watch(
                id_,
                game["name"],
                payload.get("condition", "sale"),
                payload.get("limit"),
            )

        def build(data, old):
            ui = preferences(data, old, platform)
            record = {
                "user": user,
                "token": secrets.token_urlsafe(18),
                "ui": deepcopy(ui),
            }
            watching = ui.setdefault("watches", {})
            for umo in recipients:
                rows = watching.get(umo, [])
                existing = next((i for i, v in enumerate(rows) if v["id"] == id_), None)
                if remove:
                    if existing is not None:
                        rows.pop(existing)
                    if not rows:
                        watching.pop(umo, None)
                elif existing is None:
                    if len(rows) >= game_watch.MAX_GAMES:
                        raise ValueError(
                            f"每个会话最多关注 {game_watch.MAX_GAMES} 款游戏。"
                        )
                    watching.setdefault(umo, []).append(watch)
                else:
                    rows[existing] = watch
            data["ui"] = profiles.compact(ui)
            return {}, record

        return await self._commit(payload, build)

    async def reconcile_plans(self, umo, *, removed_feed=False):
        """聊天指令修改名单后，立即解除已不匹配的关联，避免再次订回后意外恢复同步。"""
        plugin = self.plugin
        data = await plugin.rss.store.read()
        ui = data.get("ui", {})
        if not ui.get("plans") or (
            not removed_feed and not ui.get("rules", {}).get(umo, {}).get("plan")
        ):
            return

        def update(data):
            config = settings(SCHEMA, plugin.config)
            data["ui"] = preferences(data, config, plugin._platform())
            return data["ui"]

        current = await plugin.rss.store.edit(update)
        if getattr(plugin, "delivery", None):
            plugin.delivery.configure(current)

    async def preferences(self, payload, user):
        def build(data, old):
            platform = platform_id(self.plugin.context, old["group_platform"])
            ui = preferences(data, old, platform)
            previous = deepcopy(ui)
            record = {"user": user, "token": secrets.token_urlsafe(18), "ui": previous}
            patch = {}
            if "pinned" in payload:
                ui["pinned"] = targets(words(payload["pinned"]), platform)
            if "groups" in payload:
                ui["groups"] = profiles.groups(payload["groups"], platform)
            if "plans" in payload:
                ui["plans"] = profiles.plans(payload["plans"], data)
                feeds = deepcopy(data.get("feeds", {}))
                queue = data.get("pending", [])
                patch = profiles.sync_plans(
                    ui, previous, old, data, platform, payload.get("rename")
                )
                record["config"] = {k: self.plugin.config.get(k, old[k]) for k in patch}
                for key in patch:
                    if key.startswith("src_"):
                        patch[key] = {**self.plugin.config.get(key, {}), **patch[key]}
                if feeds != data.get("feeds", {}):
                    ids = {job.get("id") for job in data.get("pending", [])}
                    record.update(
                        feeds=feeds,
                        renamed={k: k for k in feeds},
                        pending=[job for job in queue if job.get("id") not in ids],
                    )
            data["ui"] = profiles.compact(ui)
            return patch, record

        return await self._commit(payload, build)

    async def undo(self, payload, user):
        refresh = None

        def build(data, old):
            nonlocal refresh
            undo = self._undo
            if (
                not undo
                or undo["user"] != user
                or undo["revision"] != payload.get("revision")
                or undo["token"] != payload.get("token")
                or "ui" not in undo
            ):
                raise ValueError("只能撤销最近一次修改，请刷新后确认当前设置。")
            refresh = undo.get("refresh_rss")
            if "feeds" in undo:
                restore_feeds(data, undo)
            data["ui"] = undo["ui"]
            game_watch.restore_marks(data, undo)
            return undo.get("config", {}), None

        result = await self._commit(payload, build)
        if refresh is not None:
            self.plugin.apply_settings(refresh_rss=refresh)
        return result

    async def edit_sessions(self, payload, user):
        def build(data, old):
            platform = platform_id(self.plugin.context, old["group_platform"])
            ui = preferences(data, old, platform)
            previous = deepcopy(ui)
            undoing = payload["action"] == "undo_sessions"
            if undoing:
                undo = self._undo
                if (
                    not undo
                    or "change" not in undo
                    or (
                        undo["user"] != user
                        or undo["platform"] != platform
                        or undo["revision"] != payload["revision"]
                        or undo["token"] != payload.get("token")
                    )
                ):
                    raise ValueError("只能撤销最近一次会话修改，请刷新后确认当前设置。")
                change = undo["change"]
                ui = undo["previous_ui"]
                game_watch.restore_marks(data, undo)
            else:
                command = profiles.update_session(ui, payload, platform)
                if command.get("mode") == "settings":
                    change = routing.Changes()
                else:
                    change = routing.plan(old, data, platform, command)
            if ui != previous:
                data["ui"] = ui
            patch, reverse = routing.apply(old, data, platform, change)
            for key in patch:
                if key.startswith("src_"):
                    patch[key] = {**self.plugin.config.get(key, {}), **patch[key]}
            record = None
            if not undoing and (reverse.lists or previous != ui):
                record = {
                    "previous_ui": previous,
                    "user": user,
                    "platform": platform,
                    "token": secrets.token_urlsafe(18),
                    "change": reverse,
                }
            return patch, record

        # 定时任务发送前会重新读取会话名单。调整名单无需重建计划或触发即时抓取。
        return await self._commit(payload, build)

    async def _commit(self, payload, build):
        plugin = self.plugin
        backup = record = None
        removed, restored = set(), {}

        def commit(data):
            nonlocal backup, record
            old = settings(SCHEMA, plugin.config)
            if payload.get("revision") != revision(
                old,
                feed_list(data),
                preferences(
                    data, old, platform_id(plugin.context, old["group_platform"])
                ),
            ):
                raise ValueError("配置已被其他页面或聊天指令修改，请刷新后重试。")
            prior = {job["id"] for job in data.get("pending", []) if job.get("id")}
            new, record = build(data, old)
            after = {
                job["id"]: job.get("attempts", 0)
                for job in data.get("pending", [])
                if job.get("id")
            }
            removed.update(prior - after.keys())
            restored.update({key: after[key] for key in after.keys() - prior})
            if new:
                backup = dict(plugin.config)
                plugin.config.update(new)
                plugin.cfg.save()
            result = self.snapshot(data)
            if "ui" in data:
                data["ui"] = result["ui"]
                dropped = game_watch.prune_marks(data)
                if dropped and record:
                    record["removed_alerts"] = dropped
            if result["revision"] == payload.get("revision"):
                record = None
            if record:
                record["revision"] = result["revision"]
                result["undo_token"] = record["token"]
            return result

        try:
            result = await plugin.rss.store.edit(commit)
        except Exception:
            if backup is not None:
                plugin.config.clear()
                plugin.config.update(backup)
                plugin.cfg.save()
            raise
        self._undo = record
        if getattr(plugin, "delivery", None):
            plugin.delivery.configure(result["ui"])
        if (removed or restored) and getattr(plugin, "history", None):
            await plugin.history.sync_jobs(removed, restored)
        return result
